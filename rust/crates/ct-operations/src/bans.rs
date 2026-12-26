//! fail2ban's bans on this host, read, added and lifted, for the cluster bot.
//!
//! Through fail2ban-client, the interface fail2ban documents: `status` names the jails, `get JAIL
//! banip --with-time` lists each jail's bans with when they began, and `unban IP` lifts one in
//! every jail and in fail2ban's database, so a restart does not bring it back; `set sshd banip`
//! bans whatever it is given, the ignored too, so [`ban`] looks first. The bot passes on the bans
//! other hosts made and decides who may ask for an unban; this tool takes only well-formed
//! addresses.

mod address;

use std::collections::HashMap;
use std::env;
use std::fs;
use std::io::ErrorKind;
use std::ops::RangeInclusive;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_storage::bot_serve::{self, Error as Refused};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_sys::proc::{Call, How};
use ct_text::Json;
use ct_text::chars::is_space;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::text::{lines, of_file, partition, repr, strip};

use crate::ended::{integer, unplanned};
use address::{Address, networks};

const NAME: &str = "cluster-bans";
const USAGE: &str =
    "    cluster-bans list         every banned address, as JSON: [{\"ip\", \"jail\", \"since\"}]; one
                              the site declares (jail \"blocklist\") with the day it was first
                              banned as its since, and where and why as its \"note\"
    cluster-bans unban IP     IP's ban lifted in every jail, as JSON: {\"ip\", \"unbanned\"}
    cluster-bans ban IP...    each IP banned in the sshd jail, as that jail bans (for its
                              ban time, on its ports), as JSON: {\"banned\": [IP, ...]}; one
                              the jail ignores (the cluster's own) is left out
    cluster-bans serve        one of the above, from SSH_ORIGINAL_COMMAND (cluster-bot-serve)";
const CLIENT: &str = "fail2ban-client";
const TIMEOUT: Duration = Duration::from_secs(30);
/// The jail a ban passed on goes in: every host that bans has it.
const JAIL: &str = "sshd";
/// The jail of the bans the site declares, which every host has from its configuration.
const BLOCKLIST: &str = "blocklist";
/// That jail's log, the declared list as the deploy writes it: each line "YYYY-MM-DD ADDRESS NOTE".
/// fail2ban keeps the address alone, and a time of its own for the day.
const DECLARED: &str = "/etc/fail2ban/deepops-blocklist";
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

/// The site's declared list: each address with its day and its note; empty where the host has none.
fn declared() -> Result<HashMap<String, (String, String)>, Failure> {
    let bytes = match fs::read(DECLARED) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(HashMap::new()),
        Err(error) => return Err(Failure::file(DECLARED, error)),
    };
    let text = of_file(bytes).map_err(|why| unplanned(NAME, &why.to_string()))?;
    let mut found = HashMap::new();
    for line in text.split('\n') {
        if strip(line).is_empty() || line.starts_with('#') {
            continue;
        }
        let (day, rest) = word(line);
        let (ip, note) = word(rest);
        if ip.is_empty() {
            let why = "not enough values to unpack (expected at least 2, got 1)";
            return Err(unplanned(NAME, why));
        }
        let known = (day.to_owned(), strip(note).to_owned());
        found.insert(address(ip)?.to_string(), known);
    }
    Ok(found)
}

/// The first word of a text, and what follows it.
fn word(text: &str) -> (&str, &str) {
    let text = strip(text);
    text.split_once(is_space).unwrap_or((text, ""))
}

/// Every jail's bans, each with when it began: a line of `get JAIL banip --with-time` is
/// "IP \tBEGIN + BANTIME = END". One the site declares has the day it was first banned, and why.
fn list() -> Result<Json, Failure> {
    let mut found = Vec::new();
    let mut known = None;
    for jail in jails(&client(&["status"])?) {
        let bans = client(&["get", jail, "banip", "--with-time"])?;
        for line in lines(&bans) {
            let (ip, rest) = partition(strip(line), " ");
            if !ip.is_empty() {
                let since = strip(partition(rest, " + ").0);
                found.push(Ban {
                    ip: ip.to_owned(),
                    jail: jail.to_owned(),
                    since: since.to_owned(),
                    note: None,
                });
            }
        }
    }
    // Read after every jail, and only for a host that has one of them.
    for ban in found.iter_mut().filter(|ban| ban.jail == BLOCKLIST) {
        let known = match &known {
            Some(known) => known,
            None => known.insert(declared()?),
        };
        if let Some((day, note)) = known.get(&address(&ban.ip)?.to_string()) {
            (ban.since, ban.note) = (day.clone(), Some(note.clone()));
        }
    }
    Ok(Json::List(found.into_iter().map(Ban::json).collect()))
}

/// An address a jail bans.
struct Ban {
    ip: String,
    jail: String,
    since: String,
    /// Where and why, of one the site declares.
    note: Option<String>,
}

impl Ban {
    fn json(self) -> Json {
        let mut ban = Map::from_iter([
            ("ip", Json::from(self.ip)),
            ("jail", self.jail.into()),
            ("since", self.since.into()),
        ]);
        if let Some(note) = self.note {
            ban.insert("note", note.into());
        }
        Json::Map(ban)
    }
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
        count => integer(count).map_err(|why| unplanned(NAME, &why))?,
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
