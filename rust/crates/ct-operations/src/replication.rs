//! Whether this directory server holds what each other one does.
//!
//! With more than one directory server each takes changes and reads the others' (multi-provider
//! syncrepl), and nothing shows when one stops: its people log in with the passwords of that
//! moment. A timer runs this on each server. It reads the place each server says it is at
//! (contextCSN, one stamp for every server that ever wrote) here and from each peer over `StartTLS`
//! as the replicator, and writes what the alerts read. A change on its way makes one run differ,
//! so the alert waits. Changes nothing.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use ct_prom::textfile::{Series, render};
use ct_site::config::{Error, Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, OK};
use ct_sys::proc::{Call, outcome};
use ct_sys::{at_once, files, output, time};
use ct_text::Json;
use ct_text::text::{lines, strip};

use crate::ended::{UNPLANNED, shown, unplanned, words};

const NAME: &str = "ldap-replication";
const USAGE: &str = "    ldap-replication CONFIG.json";
/// Seconds for one server's answer.
const TIMEOUT: u64 = 20;

const KEYS: [(&str, Kind); 7] = [
    ("uri", Kind::Text),
    ("suffix", Kind::Text),
    ("peers", Kind::List),
    ("bind_dn", Kind::Text),
    ("password_file", Kind::Text),
    ("ca_file", Kind::Text),
    ("textfile", Kind::Text),
];

struct Config {
    uri: String,
    suffix: String,
    peers: Vec<String>,
    bind_dn: String,
    password_file: String,
    ca_file: String,
    textfile: PathBuf,
}

impl Config {
    fn load(path: &str) -> Result<Self, Error> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                ..Keys::default()
            },
        )?);
        let problems: Vec<String> = KEYS
            .iter()
            .filter(|(key, _)| !config.get(key).truthy())
            .map(|(key, _)| format!("{key} is not set"))
            .collect();
        if !problems.is_empty() {
            return Err(Error::Wrong {
                path: path.to_owned(),
                what: problems.join("; "),
            });
        }
        let text = |key: &str| config.get(key).text().to_owned();
        let peers = config.get("peers").items().iter();
        Ok(Config {
            uri: text("uri"),
            suffix: text("suffix"),
            peers: peers.map(shown).collect(),
            bind_dn: text("bind_dn"),
            password_file: text("password_file"),
            ca_file: text("ca_file"),
            textfile: PathBuf::from(text("textfile")),
        })
    }
}

/// The server a question goes to.
#[derive(Debug, Clone, Copy)]
enum Server<'a> {
    This,
    Peer(&'a str),
}

/// The contextCSN values of an ldapsearch answer.
fn places(text: &str) -> BTreeSet<String> {
    lines(text)
        .into_iter()
        .filter_map(|line| line.split_once(':'))
        .filter(|(name, _)| name.to_lowercase() == "contextcsn")
        .map(|(_, value)| strip(value).to_owned())
        .collect()
}

/// The place of a server, or why it gave no answer.
fn asked(config: &Config, server: Server<'_>) -> Result<BTreeSet<String>, String> {
    let suffix = config.suffix.as_str();
    let mut argv: Vec<String> = [
        "ldapsearch",
        "-LLL",
        "-o",
        "ldif-wrap=no",
        "-s",
        "base",
        "-b",
        suffix,
    ]
    .map(str::to_owned)
    .to_vec();
    match server {
        Server::This => argv.extend(["-Q", "-Y", "EXTERNAL", "-H", &config.uri].map(str::to_owned)),
        Server::Peer(peer) => argv.extend([
            "-x".to_owned(),
            "-ZZ".to_owned(),
            "-o".to_owned(),
            format!("tls_cacert={}", config.ca_file),
            "-o".to_owned(),
            format!("nettimeout={TIMEOUT}"),
            "-D".to_owned(),
            config.bind_dn.clone(),
            "-y".to_owned(),
            config.password_file.clone(),
            "-H".to_owned(),
            format!("ldap://{peer}"),
        ]),
    }
    argv.push("contextCSN".to_owned());
    let done = outcome(Call::new(argv, Duration::from_secs(TIMEOUT)));
    if done.status == 0 {
        return Ok(places(&done.stdout));
    }
    Err(if done.stderr.is_empty() {
        done.status.to_string()
    } else {
        done.stderr
    })
}

/// The answer of a server; what there is instead is said.
fn heard(who: &str, answer: Result<BTreeSet<String>, String>) -> Option<BTreeSet<String>> {
    answer
        .inspect_err(|why| output::say(&format!("{NAME}: {who}: {why}")))
        .ok()
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let [path] = arguments.as_slice() else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    let config = match Config::load(path) {
        Ok(config) => config,
        Err(error) => {
            output::say(&format!("{NAME}: {error}"));
            return ExitCode::from(CANNOT_RUN);
        }
    };
    let Some(mine) = heard("this server", asked(&config, Server::This)) else {
        // slapd's own unit says it is down; the stale time says the rest.
        return ExitCode::from(UNPLANNED);
    };
    let written = write(&config.textfile, &compared(&config, &mine));
    ExitCode::from(written.map_or_else(|failure| failure.status().0, |()| OK))
}

/// What each peer holds beside this server's place. The peers are asked at once: in turn, each
/// that is off held up the news of the others.
fn compared(config: &Config, mine: &BTreeSet<String>) -> BTreeMap<Series, String> {
    let mut values = BTreeMap::new();
    let answers = at_once(&config.peers, config.peers.len(), |peer| {
        asked(config, Server::Peer(peer))
    });
    for (peer, answer) in config.peers.iter().zip(answers) {
        let theirs = heard(peer, answer);
        let mut put = |name: &str, on: bool| {
            values.insert(
                Series::new(name, &[("peer", peer)]),
                i32::from(on).to_string(),
            );
        };
        // Two servers that hold no change at all are not in step: neither replicates.
        let in_step = !mine.is_empty() && theirs.as_ref() == Some(mine);
        put("ldap_replication_in_step", in_step);
        put("ldap_replication_peer_answers", theirs.is_some());
    }
    values.insert(
        Series::new("ldap_replication_last_success_timestamp_seconds", &[]),
        time::seconds_now().to_string(),
    );
    values
}

fn write(path: &Path, values: &BTreeMap<Series, String>) -> Result<(), ct_sys::exits::Failure> {
    files::write_textfile(path, &render(values), None)
        .map_err(|failure| unplanned(NAME, &words(&failure)))
}
