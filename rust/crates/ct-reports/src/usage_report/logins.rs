//! A person's logins on a node, for the rule on a disk: the node itself measures which of their
//! processes load the mount and ends the largest (`cluster_tools.io_logins`), asked over its key.

use std::time::Duration;

use ct_prom::api::Prometheus;
use ct_site::enforcement::Mode;
use ct_storage::bot_serve;
use ct_sys::accounts;
use ct_sys::proc::Call;
use ct_text::Json;
use ct_usage::io_report::{Person, Source, What, login_load};

const SERVICE: &str = "io-logins";
/// How long the node may take: the measure, and an end with its grace for each of a few processes.
const TIMEOUT: u64 = 180;
/// How the node says a process went, and how its reason begins where nothing could be measured.
const ENDED: &str = "ended";
const WOULD: &str = "would";
const UNMEASURED: &str = "not measured";

/// What a node answered of a person's logins there.
#[derive(Debug, Default)]
pub(super) struct Shed {
    /// The processes that ended.
    pub ended: Vec<Source>,
    /// Those that would have, on report only.
    pub would: Vec<Source>,
    pub failures: Vec<String>,
}

/// Asks a node (`way`, as the report's config says it is reached) to end such a part of a person's
/// logins there: its command run here where its address is "", else over the key.
fn ask(
    way: &Json,
    host: &str,
    person: &Person,
    (take, load): (f64, f64),
    mode: Mode,
) -> Result<Json, String> {
    let Some(address) = way.get("hosts").find(host) else {
        return Err(format!("{host} offers no {SERVICE}"));
    };
    let Some(user) = accounts::by_name(&person.user) else {
        return Err(format!("{} has no account here", person.user));
    };
    let request = format!(
        "end {} {} {} {take:.4} {load:.1} {mode}",
        user.uid, person.mount, person.measure
    );
    let setting = |name: &str| way.get(name).text();
    let wait = Duration::from_secs(TIMEOUT);
    let call = if address.text().is_empty() {
        let argv = way.get("argv").items().iter();
        Call::new(argv.map(|word| word.text().to_owned()), wait)
            .env("SSH_ORIGINAL_COMMAND", &request)
    } else {
        let argv = bot_serve::client_argv(
            address.text(),
            setting("key"),
            setting("user"),
            setting("known_hosts"),
            &format!("{SERVICE} {request}"),
        );
        Call::new(argv, wait)
    };
    let answer = bot_serve::record(call, host, TIMEOUT)?;
    if matches!(answer.get("rows"), Json::List(_)) {
        Ok(answer)
    } else {
        Err(format!("{host} answered no processes"))
    }
}

/// Has the node of a login source end what is to go of it. That nothing there does a material part
/// any more is no failure.
pub(super) fn shed(
    way: &Json,
    prometheus: &Prometheus,
    source: &Source,
    person: &Person,
    mode: Mode,
) -> Shed {
    let host = source.hosts.first().map_or("", String::as_str);
    let who = format!("{}'s logins on {host}", person.user);
    let take = match source.what {
        What::Login { take } => take,
        _ => 1.0,
    };
    let asked = match login_load(prometheus, person, host) {
        // Gone since the mean was taken.
        Ok(load) if load <= 0.0 => return Shed::default(),
        Ok(load) => ask(way, host, person, (take, load), mode),
        Err(why) => Err(why.to_string()),
    };
    let mut shed = Shed::default();
    let answer = match asked {
        Ok(answer) => answer,
        Err(why) => {
            shed.failures
                .push(format!("ending processes of {who}: {why}"));
            return shed;
        }
    };
    let why = answer.get("why").text();
    if why.starts_with(UNMEASURED) {
        shed.failures
            .push(format!("{who}: {why}, so none was ended"));
    }
    for row in answer.get("rows").items() {
        let (pid, comm) = (row.get("pid").as_int().unwrap_or(0), row.get("comm").text());
        let one = source.ended(pid, comm, row.get("part").as_float().unwrap_or(0.0));
        match row.get("done").text() {
            ENDED => shed.ended.push(one),
            WOULD => shed.would.push(one),
            why => shed
                .failures
                .push(format!("{who}: process {pid} ({comm}): {why}")),
        }
    }
    shed
}
