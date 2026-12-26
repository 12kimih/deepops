//! Backs up the Slurm controller's irreplaceable state, and proves that it restores.
//!
//! What is backed up: the accounting database where this controller holds it (mariadb-dump, one
//! consistent snapshot, compressed as it streams), the `StateSaveLocation` tree (queued jobs,
//! reservations), the directories of other controller records the configuration names and, where
//! a destination asks for it, the MUNGE key. How the sets are kept is [`crate::sets`]'.
//!
//! Every external step is bounded by `step_timeout`: a hung NFS destination fails that
//! destination, recorded as status 0, instead of blocking the run. Any failure, one before the
//! first copy included, still writes the metrics, so a stale or failed backup raises an alert.
//!
//! Runs as root on the controller: mariadb's root authenticates over the unix socket, so no
//! password is ever on a command line.

mod config;
mod database;

use std::fs::{self, File};
use std::io::{self, Write as _};
use std::iter;
use std::path::Path;
use std::process::ExitCode;

use ct_sys::exits::{CANNOT_RUN, OK};
use ct_sys::{output, shares};

use crate::sets::archive::Archive;
use crate::sets::publish::Values;
use crate::sets::read::{check_whole, has_entries};
use crate::sets::run::{Refused, run};
use crate::sets::{Error, Producer, SUMS_FILE, sums};
use config::Config;
use database::Database;

const NAME: &str = "slurm-backup";
const USAGE: &str = "    slurm-backup backup CONFIG.json        daily: dump, archive, copy, prune, report
    slurm-backup restore-test CONFIG.json  monthly: load the newest dump into a scratch
                                           database and compare it with the live one
    slurm-backup publish CONFIG.json       at deploy: write the metrics for the configured destinations";

const DB_FILE: &str = "slurm_acct_db.sql.gz";
const STATE_FILE: &str = "statesave.tar.gz";
const MUNGE_FILE: &str = "munge.key";
const DIRS_FILE: &str = "dirs.tar.gz";
const PRODUCER: Producer = Producer {
    folder: "slurm",
    prefix: "slurm_backup_",
    files: &[DB_FILE, STATE_FILE, MUNGE_FILE, DIRS_FILE],
};

/// What the first word asks for.
type Action = fn(&Config) -> Result<u8, Error>;

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let words: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let (action, path): (Action, &str) = match words.as_slice() {
        ["backup", path] => (backup, path),
        ["restore-test", path] => (restore_test, path),
        ["publish", path] => (publish, path),
        _ => {
            output::say(USAGE);
            return ExitCode::from(CANNOT_RUN);
        }
    };
    run(NAME, || {
        let config = Config::load(path)?;
        action(&config).map_err(Refused::from)
    })
}

fn publish(config: &Config) -> Result<u8, Error> {
    config.plan.publish(Values::new())?;
    Ok(OK)
}

fn backup(config: &Config) -> Result<u8, Error> {
    config.plan.backup(
        |staging| build(config, staging),
        |destination, name| name != MUNGE_FILE || destination.munge_key,
    )
}

/// Dumps, archives and checksums into the staging directory; the names of the files. A source whose
/// file server gives no answer fails the backup whole, before the dump, as one that cannot be read
/// does: a set that lacks it and says it is whole is none.
fn build(config: &Config, staging: &Path) -> Result<Vec<&'static str>, Error> {
    // Several controllers keep their state on a share: each place read here is asked for its answer
    // before the first look at any, which would wait for a file server that is gone.
    let beside = config.dirs.iter().map(Path::new);
    let sources = iter::once(config.state_dir.as_path()).chain(beside);
    shares::require(sources.chain(config.munge_key.as_deref()))?;
    let mut files = Vec::new();
    if !config.database.is_empty() {
        let database = Database {
            time: config.plan.time,
        };
        database.wait_until_ready()?;
        database.dump(&config.database, &staging.join(DB_FILE))?;
        files.push(DB_FILE);
    }
    archive(&staging.join(STATE_FILE), [config.state_dir.as_path()])?;
    files.push(STATE_FILE);
    let dirs: Vec<&Path> = config
        .dirs
        .iter()
        .map(AsRef::as_ref)
        .filter(|dir: &&Path| dir.is_dir())
        .collect();
    if !dirs.is_empty() {
        archive(&staging.join(DIRS_FILE), dirs)?;
        files.push(DIRS_FILE);
    }
    if let Some(key) = config.munge_key.as_deref().filter(|key| key.exists()) {
        let key = fs::read(key).map_err(|error| Error::file(key, error))?;
        written(&staging.join(MUNGE_FILE), &key)?;
        files.push(MUNGE_FILE);
    }
    let sums = sums(staging, &files)?;
    written(&staging.join(SUMS_FILE), sums.as_bytes())?;
    Ok(files)
}

fn archive<'a>(path: &Path, trees: impl IntoIterator<Item = &'a Path>) -> Result<(), Error> {
    let mut archive = Archive::create(path)?;
    for tree in trees {
        archive.add_tree(tree)?;
    }
    archive.finish()
}

/// Writes a file of the staging directory, which nobody reads before the run is over.
pub(crate) fn written(path: &Path, bytes: &[u8]) -> Result<(), Error> {
    File::create(path)
        .and_then(|mut file| file.write_all(bytes))
        .map_err(|error: io::Error| Error::file(path, error))
}

/// Fetches the first destination's newest set, verifies it, restores it and compares.
fn restore_test(config: &Config) -> Result<u8, Error> {
    // The dump only where this controller holds the database.
    let required: &[&str] = if config.database.is_empty() {
        &[STATE_FILE]
    } else {
        &[DB_FILE, STATE_FILE]
    };
    config.plan.restore_test(
        required,
        |place| Ok(place.to_owned()),
        |files| restore(config, files),
    )
}

/// Loads the dump into a scratch database and compares it with the live one; the problems. A
/// controller without the database has its state archive checked alone.
fn restore(config: &Config, files: &Path) -> Result<Vec<String>, Error> {
    let mut problems = Vec::new();
    for archive in [STATE_FILE, DIRS_FILE].map(|name| files.join(name)) {
        if archive.exists() {
            check_whole(&archive)?;
        }
    }
    if !has_entries(&files.join(STATE_FILE))? {
        problems.push(format!("{STATE_FILE}: empty"));
    }
    if !config.database.is_empty() {
        let database = Database {
            time: config.plan.time,
        };
        let (dump, scratch) = (files.join(DB_FILE), &config.restore_database);
        problems.extend(database.compared(&dump, &config.database, scratch)?);
    }
    Ok(problems)
}
