//! cluster-shared-data: the shared data space's downloads, its ledger and its budget
//! (`roles/shared_space`).
//!
//! The data (ROOT/KIND/NAME) is written by one account and read by everyone. People ask the
//! cluster bot for something public and an administrator approves; `fetch` checks the request
//! again here, records it and starts the download as a unit of the writer's, so that a long
//! download outlives the bot's request and never runs as root. Whose each part of the data is,
//! is the ledger's fact: an entry is its requester's as long as they are active.

mod config;
mod ledger;
mod requests;
mod source;
mod usage;

use std::fs::OpenOptions;
use std::process::ExitCode;
use std::sync::mpsc::{RecvTimeoutError, channel};
use std::thread;
use std::time::Duration;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{output, signals, time};
use ct_text::Json;

use crate::bot_serve;
use crate::shared_data_adopt::Taken;
use config::Config;
use requests::Asked;

pub use source::{file_name, is_public};

const USAGE: &str =
    "    cluster-shared-data CONFIG.json serve      (root: the cluster bot's service, the
                                                request in SSH_ORIGINAL_COMMAND)
        list                                     the ledger and the usage, as JSON
        fetch KIND NAME URL SHA256|- MAX_BYTES REQUESTER
                                                 record the entry, start its download
        remove KIND NAME                         its directory and its entry go
    cluster-shared-data CONFIG.json download KIND NAME
                                               (the writer; fetch starts it as a unit)
    cluster-shared-data CONFIG.json adopt KIND NAME SOURCE MANIFEST REQUESTER [--part]
                                               (root, an administrator) what REQUESTER
                                                already has below SOURCE, moved here; with
                                                --part, the published files it has
                                                (cluster_tools.shared_data_adopt)
    cluster-shared-data CONFIG.json verify KIND NAME
                                               (the writer; adopt starts it as a unit)
    cluster-shared-data CONFIG.json metrics    (root, a daily timer) the usage against
                                                the budget";
/// The bot gives up on a listing after 120 seconds, and the command it started would go on
/// reading a disk that is already behind: it ends itself before that.
const LIST_LIMIT: Duration = Duration::from_secs(100);
const LOOK: Duration = Duration::from_millis(100);

/// One listing reads the disk at a time, and none for longer than [`LIST_LIMIT`], its wait for
/// another included.
fn one_listing(config: &Config, now: f64) -> Result<Json, Failure> {
    let (tell, told) = channel();
    let own = config.clone();
    // A read of a disk that does not answer cannot be broken off: it ends with the process.
    thread::spawn(move || {
        let path = own.beside_ledger(".list.lock");
        let failed = |error| Failure::file(&path, error);
        let listed = OpenOptions::new()
            .append(true)
            .create(true)
            .open(&path)
            .map_err(failed)
            .and_then(|lock| {
                lock.lock().map_err(failed)?;
                ledger::settle(&own, now)?;
                usage::listing(&own, now)
            });
        // Nobody waits for it once the time is up.
        _ = tell.send(listed);
    });
    let mut left = LIST_LIMIT;
    loop {
        signals::check()?;
        match told.recv_timeout(LOOK) {
            Ok(listed) => return listed,
            Err(RecvTimeoutError::Timeout) if !left.is_zero() => {
                left = left.saturating_sub(LOOK);
            }
            Err(_) => {
                return Err(Failure::NoAnswer(format!(
                    "no listing within {} s: the shared data's disk is slow",
                    LIST_LIMIT.as_secs()
                )));
            }
        }
    }
}

fn serve(config: &Config, now: f64) -> Result<Json, Failure> {
    let arity = [("list", 0..=0), ("fetch", 6..=6), ("remove", 2..=2)];
    let asked = bot_serve::asked();
    let words = bot_serve::request(asked.as_deref(), &arity)
        .map_err(|error| error.ends("cluster-shared-data"))?;
    let words: Vec<&str> = words.iter().map(String::as_str).collect();
    match words.as_slice() {
        ["fetch", kind, name, url, sha256, most, requester] => {
            let asked = Asked {
                kind,
                name,
                requester,
            };
            requests::fetch(config, &asked, (url, sha256, most), now)
        }
        ["remove", kind, name] => requests::remove(config, kind, name),
        _ => one_listing(config, now),
    }
}

/// What the command line asks for.
fn run(words: &[&str], taken: Taken) -> Result<u8, Failure> {
    let [path, action @ ..] = words else {
        return Ok(CANNOT_RUN);
    };
    let config = Config::load(path)?;
    let now = time::now();
    let answer = match action {
        ["serve"] => serve(&config, now)?,
        ["download", kind, name] => requests::download(&config, kind, name)?,
        ["adopt", kind, name, source, manifest, requester] => {
            let asked = Asked {
                kind,
                name,
                requester,
            };
            requests::adopt(&config, &asked, (source, manifest), taken, now)?
        }
        ["verify", kind, name] => requests::verify(&config, kind, name)?,
        ["metrics"] => {
            usage::metrics(&config, now)?;
            return Ok(OK);
        }
        _ => return Ok(CANNOT_RUN),
    };
    requests::say(&answer)?;
    Ok(OK)
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let mut words: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let part = words.get(1) == Some(&"adopt") && words.last() == Some(&"--part");
    let taken = if part {
        words.pop();
        Taken::Part
    } else {
        Taken::All
    };
    let known = matches!(
        words.as_slice(),
        [_, "serve" | "metrics"] | [_, "download" | "verify", _, _] | [_, "adopt", _, _, _, _, _]
    );
    if !known {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    }
    run_main("cluster-shared-data", || run(&words, taken))
}
