//! The fast scratch space's cleanup, and what each person sees of it.
//!
//! What nobody has used for the stale days is listed in its owner's list file, gets a removal
//! date, and goes on it unless it is used before. What goes is a unit, never part of one: a
//! directory whose every entry is unused and one person's, or a stale file of a directory that
//! has something in use. Under a directory that is one thing (a repository, an environment, a
//! dataset) nothing goes while any of it is in use.
//!
//! A unit goes only when it is still the one listed and, read whole again just before, nothing
//! of it was used; only after a notice that reached its owner; and never while a running job
//! may read it, which defers it once. Whoever can write below the root may change it while the
//! cleanup runs, so the way to an entry is opened one directory at a time without following a
//! link, and what is removed is named below a directory held open.

mod config;
mod lists;
mod metrics;
mod plan;
mod remove;
mod show;
mod tree;
mod walk;

use std::collections::BTreeMap;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, OK};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps};
use ct_text::text::of_file;
use ct_walk::{Folders, clock_known};

pub use show::{Fate, Listed, Unit, Unused, listed, removed_record, removed_units};

use crate::bot_serve::{asked, joined, request};
use crate::fault::Error;
use crate::names;
use config::Config;
use plan::{Plan, State};
use remove::Done;

const PROGRAM: &str = "scratch-space-purge";
const USAGE: &str =
    "usage: python3 -m cluster_tools.scratch_space CONFIG.json purge [--check] | serve";
/// The service the cleanup's host offers the bot, and its one request.
const SERVICE: &str = "scratch-cleanup";
const REMOVED: &str = "removed";
const DAY: f64 = 86400.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Action {
    Purge,
    /// Says what would go and changes nothing.
    Check,
    Serve,
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "every program's main is given its arguments"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || {
        let words: Vec<&str> = arguments.iter().map(String::as_str).collect();
        let (path, action) = match *words.as_slice() {
            [path, "purge"] => (path, Action::Purge),
            [path, "purge", "--check"] => (path, Action::Check),
            [path, "serve"] => (path, Action::Serve),
            _ => {
                output::say(USAGE);
                return Ok(CANNOT_RUN);
            }
        };
        let done = Config::load(path).and_then(|config| match action {
            Action::Serve => serve(&config),
            _ => purge(&config, time::now(), action == Action::Check),
        });
        done.map(|()| OK).map_err(|error| error.ends(PROGRAM))
    })
}

/// A line of the run, a name in it as its own bytes.
fn say(line: &str) -> Result<(), Error> {
    let mut bytes = names::bytes(line);
    bytes.push(b'\n');
    Ok(output::write_bytes(&bytes)?)
}

/// The words of the system for an error, or our own.
fn reason(error: &Error) -> String {
    match error {
        Error::System { error, .. } => ct_sys::exits::reason(error),
        other => other.to_string(),
    }
}

/// One daily run. First of all the file system must record what the clock reads: where it does
/// not, nothing is listed or removed, every list goes, and every clock starts again once it does.
fn purge(config: &Config, now: f64, check: bool) -> Result<(), Error> {
    ct_sys::shares::require([names::path(&config.root)])?;
    let known = ct_sys::mounts::Table::read().map_or_else(
        |error| {
            let error = Error::at(ct_sys::mounts::MOUNTINFO, error);
            let why = format!("the mount table cannot be read: {error}");
            ct_walk::Known { known: false, why }
        },
        |table| clock_known(&names::path(&config.root), config.clock, &table),
    );
    let clock = config.clock_name();
    say(&format!(
        "clock: {clock} ({}); mode: {}",
        known.why, config.mode
    ))?;
    let state = State::load(&config.state)?;
    let own = config
        .people
        .keys()
        .map(|login| joined(&config.root, login));
    let shared = walk::project_folders(config);
    let bases: Vec<String> = own.chain(shared).collect();
    let mut folders = Folders::new(&bases);
    let found = walk::scan(config, now, &mut folders)?;
    let (mut plan, mut done, mut candidates) = (Plan::new(), Done::default(), Vec::new());
    if known.known {
        let restart = state.restart_why(config.mode);
        if let Some(why) = &restart {
            say(&format!("every date starts again: {why}"))?;
        }
        candidates = folders.ranked(now, config.stale_days, config.cleanup_top);
        plan = plan::plan(&found, &state, now, restart.is_some());
        match plan::schedule(config, &mut plan, now) {
            Ok(fill) => done = remove::remove(config, &mut plan, now, check, fill)?,
            Err(error @ Error::System { .. }) => say(&format!(
                "the fill of {} could not be read ({}): no date is given and nothing is removed this run",
                config.root,
                reason(&error)
            ))?,
            Err(error) => return Err(error),
        }
    } else {
        say(&format!(
            "the {clock} clock is unknown here: nothing is listed or removed this run"
        ))?;
    }
    if found.truncated {
        say(&format!(
            "the walk stopped at max_entries ({}): what it did not reach keeps its dates",
            config.max_entries
        ))?;
    }
    if check {
        return Ok(());
    }
    files::write_atomic(
        &names::path(&config.state),
        &plan::state_text(&plan, config.mode),
        0o600,
    )?;
    if !config.removed.is_empty() {
        files::write_atomic(&names::path(&config.removed), &done.record(now), 0o600)?;
    }
    lists::write_all(config, &plan, now)?;
    let run = metrics::Run {
        found: &found,
        done: &done,
        candidates: &candidates,
        folders: &folders,
        clock_known: known.known,
    };
    let kept = Some(config.textfile_kept.as_str()).filter(|kept| !kept.is_empty());
    files::write_textfile(
        &names::path(&config.textfile),
        &metrics::text(config, &plan, &run, now),
        kept.map(names::path).as_deref(),
    )?;
    Ok(())
}

/// Answers the service's one request: the record of the last run's removals, {} before the
/// first run.
fn serve(config: &Config) -> Result<(), Error> {
    request(asked().as_deref(), &[(REMOVED, 0..=0)])?;
    if config.removed.is_empty() {
        return Err(Error::Refused(
            "this host keeps no record of the cleanup's removals".to_owned(),
        ));
    }
    let text = match read_record(&names::path(&config.removed), &config.removed)? {
        Some(record) => dumps(&in_order(record), Style::default()),
        None => "{}".to_owned(),
    };
    say(&text)
}

/// The JSON of a record's file, None where there is none.
fn read_record(path: &Path, name: &str) -> Result<Option<Json>, Error> {
    let bytes = match std::fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(Error::at(name, error)),
    };
    let text = of_file(bytes).map_err(|error| Error::Broken(error.to_string()))?;
    let record = json::parse(&text).map_err(|error| Error::Broken(error.to_string()))?;
    Ok(Some(record))
}

/// The value with the keys of every object in order (`sort_keys=True`).
fn in_order(value: Json) -> Json {
    match value {
        Json::Map(map) => {
            let sorted: BTreeMap<_, _> = map.into_iter().collect();
            let values = sorted
                .into_iter()
                .map(|(key, value)| (key, in_order(value)));
            Json::Map(values.collect::<Map>())
        }
        Json::List(items) => Json::List(items.into_iter().map(in_order).collect()),
        other => other,
    }
}
