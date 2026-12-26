//! `egress-policy-metrics`: what the egress policy cannot block, tunnel programs ended and the
//! rest as `node_exporter` metrics.
//!
//! The policy limits where users' connections may go. It cannot stop a user from serving on
//! every address, nor a tunnel over a port it allows. So this ends each tunnel program a person
//! runs (on the config's mode, but for those the site allows; nobody is exempt), and reports
//! the rest, read from /proc and the policy's nftables tables.

mod policy;
mod sockets;
mod tunnels;

use std::collections::BTreeMap;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_prom::textfile::{self, line};
use ct_site::config::{Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::proc::{Failed, How};
use ct_sys::{files, output, procfs, time};
use ct_text::Json;
use ct_text::json;
use ct_text::number::{parse_int, truncate};
use ct_text::text::{lines, partition};

use crate::ask;
use crate::forbidden::{Labels, Values, ended_series};
use crate::host::name_of;
use crate::metric_head;
use crate::networks::Network;
use crate::settings::{Settings, wrong};
use policy::Policy;
use tunnels::Spent;

const NAME: &str = "egress-policy-metrics";
const TIMEOUT: Duration = Duration::from_secs(10);
const PROC: &str = "/proc";
const KEYS: Keys<'_> = Keys {
    needed: &[
        ("table", Kind::Text),
        ("inbound_table", Kind::Text),
        ("user_uids", Kind::List),
        ("tunnel_programs", Kind::List),
    ],
    optional: &[
        ("connection_rate", Kind::Text),
        ("connection_burst", Kind::Whole),
        ("tunnel_programs_allowed", Kind::List),
        ("cluster_hosts", Kind::List),
        ("cluster_networks", Kind::List),
        ("tunnel_mode", Kind::Text),
    ],
    // The limit covers every port but the web's and no person is exempt, both since 2026-12-14.
    retired: &["ssh_rate", "ssh_burst", "exempt_uids"],
};

/// The limit of one user's new connections to one address, as the table is loaded with it.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Limit {
    rate: i64,
    per: String,
    burst: i64,
}

#[derive(Debug, Clone)]
struct Config {
    table: String,
    inbound_table: String,
    /// The numbers of the accounts the policy is for, each range its first and last.
    users: Vec<(i64, i64)>,
    programs: Vec<String>,
    /// Of the programs, what the site lets people run.
    allowed: Vec<String>,
    /// The cluster's host names, where an `ssh -R` stays inside.
    hosts: Vec<String>,
    /// The cluster's own networks, where an address is not outside.
    networks: Vec<Network>,
    mode: Mode,
    limit: Option<Limit>,
    spent: Spent,
}

/// "20/minute" as its two parts.
fn rate(text: &str) -> Option<(i64, &str)> {
    let (rate, per) = text.split_once('/')?;
    let digits = !rate.is_empty() && rate.bytes().all(|b| b.is_ascii_digit());
    let known = matches!(per, "second" | "minute" | "hour" | "day");
    parse_int(rate)
        .filter(|_| digits && known)
        .map(|rate| (rate, per))
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(path, KEYS)?;
        let settings = Settings::new(path, &config);
        let wrong = |what| wrong(path, what);
        let text = |key| settings.text(key).map(Option::unwrap_or_default);
        let texts = |key| settings.texts(key);
        let connections = text("connection_rate")?;
        let limited = rate(&connections);
        if !connections.is_empty() && limited.is_none() {
            let what = "connection_rate is N/second, N/minute, N/hour or N/day";
            return Err(wrong(what.to_owned()));
        }
        let mode = match config.get("tunnel_mode") {
            Some(mode) => Mode::read(mode, "tunnel_mode", path, Allowed::Any)?,
            None => Mode::Report,
        };
        let range = |spec: &Json| {
            let spec = match spec {
                Json::Str(own) => own.clone(),
                other => other.repr(),
            };
            let (low, high) = partition(&spec, "-");
            let low = parse_int(low);
            let range = low.zip(if high.is_empty() {
                low
            } else {
                parse_int(high)
            });
            range.ok_or_else(|| wrong(format!("user_uids: {spec} is no A-B and no number")))
        };
        let users = settings.items("user_uids")?;
        let network = |own: String| {
            Network::read(&own)
                .ok_or_else(|| wrong(format!("cluster_networks: {own} is no network")))
        };
        let networks = texts("cluster_networks")?.into_iter().map(network);
        let burst = settings.whole("connection_burst")?;
        Ok(Config {
            table: text("table")?,
            inbound_table: text("inbound_table")?,
            users: users.iter().map(range).collect::<Result<_, _>>()?,
            programs: texts("tunnel_programs")?,
            allowed: texts("tunnel_programs_allowed")?,
            hosts: texts("cluster_hosts")?,
            networks: networks.collect::<Result<_, _>>()?,
            mode,
            spent: Spent::default(),
            limit: limited.zip(burst).map(|((rate, per), burst)| Limit {
                rate,
                per: per.to_owned(),
                burst,
            }),
        })
    }

    fn is_user(&self, uid: i64) -> bool {
        self.users
            .iter()
            .any(|(low, high)| (*low..=*high).contains(&uid))
    }
}

/// What a program prints as JSON; None where it fails (no such table, no addresses to say).
fn printed(argv: &[&str]) -> Result<Option<Json>, Failure> {
    let said = match ask::answer(argv, TIMEOUT) {
        Ok(said) => said,
        Err(Failed {
            how: How::Ended(_), ..
        }) => return Ok(None),
        Err(failed) => return Err(ask::failure(failed)),
    };
    let program = argv.first().copied().unwrap_or_default();
    // ip prints nothing at all where there is nothing to say.
    let said = if said.is_empty() && program == "ip" {
        "[]"
    } else {
        &said
    };
    let json = json::parse(said);
    json.map(Some)
        .map_err(|error| Failure::NoAnswer(format!("{program}: {error}")))
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let [config, path] = arguments else {
        return usage();
    };
    if config.starts_with('-') {
        return usage();
    }
    run_main(NAME, || {
        let config = Config::load(config)?;
        let path = Path::new(path);
        let kept = textfile::parse(&files::read_textfile(path, None)?);
        let proc_root = Path::new(PROC);
        let ended = tunnels::end(&config, proc_root);
        let table = printed(&["nft", "-j", "list", "table", "inet", &config.table])?;
        let inbound = printed(&["nft", "-j", "list", "table", "inet", &config.inbound_table])?;
        let links = printed(&["ip", "-j", "addr"])?;
        let policies = Policies {
            egress: Policy::read(&table.unwrap_or_default()),
            inbound: Policy::read(&inbound.unwrap_or_default()),
        };
        let outside = links.and_then(|links| sockets::outside_addresses(&links, &config.networks));
        let moment = time::now();
        let ends = ended_series(tunnels::RULE, &ended, &kept, moment);
        let text = report(
            &config,
            &policies,
            outside.as_deref(),
            &ends,
            proc_root,
            moment,
        );
        files::write_atomic(path, &text, 0o644)?;
        Ok(OK)
    })
}

fn usage() -> ExitCode {
    output::say("usage: egress-policy-metrics CONFIG.json PATH  (a node_exporter textfile)");
    ExitCode::from(CANNOT_RUN)
}

struct Policies {
    egress: Policy,
    inbound: Policy,
}

/// The lines of the textfile.
#[derive(Default)]
struct Lines(String);

impl Lines {
    fn head(&mut self, name: &str, kind: &str, help: &str) {
        self.0 += &metric_head(name, kind, help);
    }

    fn put(&mut self, name: &str, labels: &[(&str, &str)], value: impl std::fmt::Display) {
        self.0 += &(line(name, labels, &value.to_string()) + "\n");
    }
}

/// The metrics of this moment.
fn report(
    config: &Config,
    policies: &Policies,
    outside: Option<&[std::net::IpAddr]>,
    ends: &Values,
    proc_root: &Path,
    now: f64,
) -> String {
    let mut out = Lines::default();
    let egress = &policies.egress;
    let name = "egress_policy_rejected_packets_total";
    out.head(
        name,
        "counter",
        "Connection attempts the egress policy rejected, by rule.",
    );
    for (counter, packets) in &egress.counters {
        if let Some(reason) = counter.strip_prefix("rejected_") {
            out.put(name, &[("reason", reason)], packets);
        }
    }
    let name = "egress_policy_user_rejected_packets";
    let help = "Connection attempts of a user the egress policy rejected, by rule, since their first; gone 10 minutes after their last.";
    out.head(name, "gauge", help);
    for (reason, rows) in &egress.rejected {
        let mut rows: Vec<(String, i64)> = rows.iter().map(|(user, n)| (user.name(), *n)).collect();
        rows.sort();
        for (user, packets) in rows {
            out.put(name, &[("reason", reason), ("user", &user)], packets);
        }
    }
    let name = "egress_policy_connection_destinations";
    let help = "Addresses a user opened new outbound connections to in the last 10 minutes.";
    out.head(name, "gauge", help);
    let destinations = egress.destinations.iter();
    let mut destinations: Vec<(String, u64)> =
        destinations.map(|(user, n)| (user.name(), *n)).collect();
    destinations.sort();
    for (user, count) in destinations {
        out.put(name, &[("user", &user)], count);
    }
    if let Some(limit) = &config.limit {
        let name = "egress_policy_connection_user_limit";
        let help = "New outbound connections of one user to one address the policy lets through in each PER, after the burst.";
        out.head(name, "gauge", help);
        out.put(name, &[("per", &limit.per)], limit.rate);
        let name = "egress_policy_connection_user_burst";
        let help =
            "New outbound connections of one user to one address the policy lets through at once.";
        out.head(name, "gauge", help);
        out.put(name, &[], limit.burst);
    }
    let name = "egress_policy_audit_packets_total";
    let help = "Packets the egress policy would have rejected (audit mode lets them through), by rule, user, protocol and port.";
    out.head(name, "counter", help);
    for (reason, rows) in &egress.audit {
        for row in rows {
            let (user, port) = (row.user.name(), row.port.to_string());
            let labels = [
                ("reason", reason.as_str()),
                ("user", &user),
                ("proto", &row.protocol),
                ("port", &port),
            ];
            out.put(name, &labels, row.packets);
        }
    }
    let people = tunnels::processes(config, proc_root);
    sockets::report(
        config,
        &policies.inbound,
        outside,
        &people,
        proc_root,
        &mut out,
    );
    let mut running: BTreeMap<(String, String, bool), u64> = BTreeMap::new();
    for person in people.values() {
        for hit in tunnels::hits(person, config, proc_root) {
            let key = (
                policy::User::Number(person.uid).name(),
                hit.program,
                hit.allowed,
            );
            *running.entry(key).or_default() += 1;
        }
    }
    let name = "egress_policy_tunnel_processes";
    let help = "Running tunnel programs of a user; allowed: the site lets them run it.";
    out.head(name, "gauge", help);
    for ((user, program, allowed), count) in &running {
        let allowed = allowed.to_string();
        let labels = [
            ("user", user.as_str()),
            ("process", program),
            ("allowed", &allowed),
        ];
        out.put(name, &labels, count);
    }
    let name = "egress_policy_tailscaled_silent";
    let help = "Tailscaleds of a user whose socket is on a filesystem that does not answer: a process of ours waits there in the kernel.";
    out.head(name, "gauge", help);
    let mut silent: BTreeMap<String, u64> = BTreeMap::new();
    for whose in tunnels::waiting(proc_root) {
        let uid = whose.split(':').next().and_then(parse_int);
        *silent.entry(name_of(uid.unwrap_or(-1))).or_default() += 1;
    }
    for (user, count) in &silent {
        out.put(name, &[("user", user)], count);
    }
    out.0 += &textfile::render(ends);
    let name = "egress_policy_metrics_timestamp_seconds";
    out.head(name, "gauge", "When these metrics were measured.");
    out.put(name, &[], truncate(now));
    out.0
}

/// The labels of an end of a tunnel program.
fn ended_labels(user: String, program: String) -> Labels {
    vec![("user", user), ("process", program)]
}

/// The first cgroup below the root of a process (user.slice), "" if unknown.
fn top_cgroup(text: &str) -> &str {
    // The unified hierarchy, cgroups(7).
    let path = procfs::lines(text).find_map(|line| line.strip_prefix("0::/"));
    path.and_then(|path| path.split('/').next())
        .unwrap_or_default()
}

/// The lines of a kernel table after its head.
fn rows(text: &str) -> Vec<&str> {
    lines(text).into_iter().skip(1).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn a_rule_of_the_wrong_shape_is_refused() {
        let config = |key: &str, value: &str| {
            let mut all = BTreeMap::from([
                ("table", r#""egress""#),
                ("inbound_table", r#""ingress""#),
                ("user_uids", r#"["1000-60000"]"#),
                ("tunnel_programs", r#"["ngrok"]"#),
            ]);
            all.insert(key, value);
            let all: Vec<String> = all
                .iter()
                .map(|(key, value)| format!(r#""{key}": {value}"#))
                .collect();
            refused(&format!("{{{}}}", all.join(", ")), Config::load)
        };
        for (key, value, said) in [
            (
                "tunnel_programs",
                r#""ngrok""#,
                "tunnel_programs is missing or not a list",
            ),
            (
                "tunnel_programs",
                r#"["ngrok", 5]"#,
                "tunnel_programs: 5 is not a text",
            ),
            (
                "tunnel_programs_allowed",
                "[null]",
                "tunnel_programs_allowed: None is not a text",
            ),
            (
                "cluster_hosts",
                r#"[["a"]]"#,
                "cluster_hosts: ['a'] is not a text",
            ),
            (
                "cluster_networks",
                "[10]",
                "cluster_networks: 10 is not a text",
            ),
            (
                "user_uids",
                "[null]",
                "user_uids: None is no A-B and no number",
            ),
            (
                "connection_burst",
                r#""5""#,
                "connection_burst is not a int",
            ),
        ] {
            assert_eq!(config(key, value), format!("CONFIG: {said}"));
        }
    }
}
