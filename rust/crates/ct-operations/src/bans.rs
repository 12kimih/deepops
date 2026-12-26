//! fail2ban's bans on this host, read, added and lifted, for the cluster bot.
//!
//! Through fail2ban-client, the interface fail2ban documents: `status` names the jails, `get JAIL
//! banip --with-time` lists each jail's bans with when they began, and `unban IP` lifts one in
//! every jail and in fail2ban's database, so a restart does not bring it back; `set sshd banip`
//! bans whatever it is given, the ignored too, so [`ban`] looks first. The bot passes on the bans
//! other hosts made and decides who may ask for an unban; this tool takes only well-formed
//! addresses.

mod address;

use std::env;
use std::ops::RangeInclusive;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_storage::bot_serve::{self, Error as Refused};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_sys::proc::{Call, How};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};
use ct_text::number::parse_int;
use ct_text::text::{lines, partition, repr, strip};

use crate::ended::unplanned;
use address::{Address, networks};

const NAME: &str = "cluster-bans";
const USAGE: &str =
    "    cluster-bans list         every banned address, as JSON: [{\"ip\", \"jail\", \"since\"}]
    cluster-bans unban IP     IP's ban lifted in every jail, as JSON: {\"ip\", \"unbanned\"}
    cluster-bans ban IP...    each IP banned in the sshd jail, as that jail bans (for its
                              ban time, on its ports), as JSON: {\"banned\": [IP, ...]}; one
                              the jail ignores (the cluster's own) is left out
    cluster-bans serve        one of the above, from SSH_ORIGINAL_COMMAND (cluster-bot-serve)";
const CLIENT: &str = "fail2ban-client";
const TIMEOUT: Duration = Duration::from_secs(30);
/// The jail a ban passed on goes in: every host that bans has it.
const JAIL: &str = "sshd";
/// Each operation, with how many addresses it takes; one request bans no more than the last.
const ARITY: [(&str, RangeInclusive<usize>); 3] =
    [("list", 0..=0), ("unban", 1..=1), ("ban", 1..=100)];

pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(NAME, || {
        let words = if arguments == ["serve"] {
            served()?
        } else {
            arguments
        };
        let known = words.split_first().filter(|(operation, addresses)| {
            ARITY
                .iter()
                .any(|(name, counts)| name == operation && counts.contains(&addresses.len()))
        });
        let Some((operation, addresses)) = known else {
            output::say(USAGE);
            return Ok(CANNOT_RUN);
        };
        let found = match (operation.as_str(), addresses) {
            ("list", _) => list()?,
            ("unban", [address]) => unban(address)?,
            _ => ban(addresses)?,
        };
        let style = Style {
            sort_keys: true,
            ..Style::default()
        };
        output::write(&(dumps(&found, style) + "\n"))?;
        Ok(OK)
    })
}

/// The words a request over SSH stands for.
fn served() -> Result<Vec<String>, Failure> {
    let asked =
        env::var_os("SSH_ORIGINAL_COMMAND").map(|asked| asked.to_string_lossy().into_owned());
    bot_serve::request(asked.as_deref(), &ARITY).map_err(|error| match error {
        Refused::Refused(why) => Failure::CannotRun(why),
        other => unplanned(NAME, &other.to_string()),
    })
}

/// fail2ban-client's output; its failure (fail2ban not running, say) is a source that did not
/// answer.
fn client(words: &[&str]) -> Result<String, Failure> {
    let argv = [CLIENT].into_iter().chain(words.iter().copied());
    let failed = match Call::new(argv, TIMEOUT).check() {
        Ok(raw) => return Ok(raw.text().stdout),
        Err(failed) => failed,
    };
    let word = words.first().copied().unwrap_or_default();
    match failed.how {
        How::Ended(raw) => {
            let done = raw.text();
            let said = if done.stderr.is_empty() {
                done.stdout
            } else {
                done.stderr
            };
            let why = match strip(&said) {
                "" => done.status.to_string(),
                why => why.to_owned(),
            };
            Err(Failure::NoAnswer(format!("{CLIENT} {word}: {why}")))
        }
        How::Timeout(limit) => Err(Failure::NoAnswer(format!(
            "{CLIENT} {word}: no answer within {}s",
            limit.as_secs()
        ))),
        How::NotStarted(error) => Err(Failure::file(CLIENT, error)),
        How::Stopped => {
            ct_sys::signals::check()?;
            Err(Failure::NoAnswer(format!("{CLIENT} {word}: interrupted")))
        }
    }
}

/// The jails of `fail2ban-client status`, whose last line lists them: "Jail list:\tsshd, recidive".
fn jails(status: &str) -> Vec<&str> {
    let listed = lines(status)
        .into_iter()
        .find(|line| line.contains("Jail list:"));
    listed
        .map_or("", |line| partition(line, ":").1)
        .split(',')
        .map(strip)
        .filter(|jail| !jail.is_empty())
        .collect()
}

/// Every jail's bans, each with when it began: a line of `get JAIL banip --with-time` is
/// "IP \tBEGIN + BANTIME = END".
fn list() -> Result<Json, Failure> {
    let mut found = Vec::new();
    for jail in jails(&client(&["status"])?) {
        let bans = client(&["get", jail, "banip", "--with-time"])?;
        for line in lines(&bans) {
            let (ip, rest) = partition(strip(line), " ");
            if !ip.is_empty() {
                let since = strip(partition(rest, " + ").0);
                found.push(object([
                    ("ip", ip.into()),
                    ("jail", jail.into()),
                    ("since", since.into()),
                ]));
            }
        }
    }
    Ok(Json::List(found))
}

fn address(text: &str) -> Result<Address, Failure> {
    let read = Address::read(strip(text)).map(Address::unmapped);
    read.ok_or_else(|| Failure::CannotRun(format!("not an IP address: {}", repr(text))))
}

/// Lifts an address's ban in every jail.
fn unban(text: &str) -> Result<Json, Failure> {
    let ip = address(text)?.to_string();
    let said = client(&["unban", &ip])?;
    let count = match strip(&said) {
        "" => 0,
        count => parse_int(count).ok_or_else(|| {
            let why = format!("invalid literal for int() with base 10: {}", repr(count));
            unplanned(NAME, &why)
        })?,
    };
    Ok(object([("ip", ip.into()), ("unbanned", count.into())]))
}

/// Bans the addresses, those the jail ignores left out.
fn ban(texts: &[String]) -> Result<Json, Failure> {
    let ignored = networks(&client(&["get", JAIL, "ignoreip"])?);
    let addresses: Vec<Address> = texts
        .iter()
        .map(|text| address(text))
        .collect::<Result<_, _>>()?;
    let banned: Vec<String> = addresses
        .iter()
        .filter(|address| !ignored.iter().any(|network| network.holds(address)))
        .map(Address::to_string)
        .collect();
    if !banned.is_empty() {
        let words: Vec<&str> = ["set", JAIL, "banip"]
            .into_iter()
            .chain(banned.iter().map(String::as_str))
            .collect();
        client(&words)?;
    }
    Ok(object([("banned", banned.into())]))
}
