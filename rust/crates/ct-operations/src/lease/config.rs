//! The lease's settings, as `roles/failover_lease` writes them.

use std::fs;
use std::path::PathBuf;
use std::time::Duration;

use ct_state::Database;
use ct_sys::exits::Failure;
use ct_text::json::{self, Json};
use ct_text::number;
use ct_text::text::of_file;

use super::{Error, MARGIN};
use crate::ended::{integer, words};

/// The keys a config must have, in the order a missing one is named.
const KEYS: [&str; 7] = [
    "host", "place", "ttl", "interval", "target", "database", "socket",
];

pub(super) struct Config {
    pub(super) host: String,
    /// Its place in the failover order, the first host's 0.
    pub(super) place: i64,
    /// Seconds a lease lasts without renewal.
    pub(super) ttl: i64,
    /// Seconds between two rounds.
    pub(super) interval: i64,
    /// The systemd target the one-host services are part of.
    pub(super) target: String,
    pub(super) textfile: Option<PathBuf>,
    database: Database,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let bytes =
            fs::read(path).map_err(|error| Error::Unplanned(words(&Failure::file(path, error))))?;
        let text = of_file(bytes).map_err(|error| Error::Unplanned(error.to_string()))?;
        let config = json::parse(&text).map_err(|error| Error::Unplanned(error.to_string()))?;
        if let Some(missing) = KEYS.iter().find(|key| config.find(key).is_none()) {
            return Err(Error::Config(format!("{path}: no {missing}")));
        }
        let text = |key: &str| {
            config
                .get(key)
                .as_str()
                .map(str::to_owned)
                .ok_or_else(|| Error::Unplanned(format!("{path}: {key} is no text")))
        };
        let whole = |key: &str| whole(config.get(key)).map_err(Error::Unplanned);
        let read = Config {
            place: whole("place")?,
            ttl: whole("ttl")?,
            interval: whole("interval")?,
            host: text("host")?,
            target: text("target")?,
            textfile: Some(config.get("textfile").text())
                .filter(|path| !path.is_empty())
                .map(PathBuf::from),
            database: Database {
                name: text("database")?,
                socket: text("socket")?,
            },
        };
        // The wait of a round would end at once, and the database be asked without a pause.
        if read.interval < 0 {
            return Err(Error::Config(format!("{path}: interval must be 0 or more")));
        }
        let least = MARGIN + 2;
        if read.ttl < read.interval.saturating_mul(least) {
            return Err(Error::Config(format!(
                "{path}: ttl must be {least} intervals or more"
            )));
        }
        Ok(read)
    }

    /// The rows of a statement in the lease's database, or its failure in words, a time that is
    /// over among them.
    pub(super) fn sql(&self, statement: &str, time: Duration) -> Result<Vec<Vec<String>>, String> {
        self.database
            .run_within(statement, time)
            .map_err(|why| format!("database {why}"))
    }
}

/// `int(value)` of a setting: a number, cut to a whole one, or a text that is one.
fn whole(value: &Json) -> Result<i64, String> {
    match value {
        Json::Int(n) => Ok(*n),
        Json::Float(n) if n.is_finite() => Ok(number::truncate(*n)),
        Json::Bool(on) => Ok(i64::from(*on)),
        Json::Str(text) => integer(text),
        other => Err(format!("not a whole number: {}", other.repr())),
    }
}
