//! The ledger: each entry of the shared data with who asked for it, from where, its size and
//! what became of it. Every change of it is one locked step.

use std::fs;
use std::io;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::files::{Hold, hold, write_atomic};
use ct_sys::proc::{Call, outcome};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, parse};
use ct_text::number::float;

use super::config::Config;
use super::usage;
use crate::handles::remove_quietly;
use crate::names;

/// An entry still waiting this long after it was asked for has its unit, or lost it.
const STARTED_BY: f64 = 120.0;
/// How long systemd has to say what a unit is.
const SHOW: Duration = Duration::from_secs(20);
/// The longest wait for the ledger, which an adoption or a removal holds while it goes through
/// its files: a request of the bot's waits no longer than a listing does.
const WAIT: Duration = Duration::from_secs(3600);

/// The entries by "kind/name", in the order of the file.
#[derive(Debug, Clone, Default)]
pub(super) struct Ledger(pub(super) Map);

/// What an entry's state says.
pub(super) fn is(entry: &Json, state: &str) -> bool {
    entry.get("state").text() == state
}

/// The first of its times there is one of; 0 for none.
pub(super) fn time_of(entry: &Json, keys: &[&str]) -> f64 {
    let mut times = keys.iter().filter_map(|key| entry.get(key).as_float());
    times.find(|&time| time != 0.0).unwrap_or(0.0)
}

fn read(config: &Config) -> Result<Map, Failure> {
    let path = &config.ledger;
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Map::new()),
        Err(error) => return Err(Failure::file(path, error)),
    };
    let text = String::from_utf8_lossy(&bytes);
    // Never taken for an empty one: the next step would write that over it.
    match parse(&names::from_json(&text)) {
        Ok(Json::Map(map)) => Ok(map),
        Ok(_) => Err(Failure::CannotRun(format!(
            "{}: not a ledger",
            path.display()
        ))),
        Err(error) => Err(Failure::CannotRun(format!("{}: {error}", path.display()))),
    }
}

impl Ledger {
    pub(super) fn read(config: &Config) -> Result<Self, Failure> {
        read(config).map(Ledger)
    }

    /// Changes the ledger under one lock for the whole read, change and write; nothing is
    /// written on an error. The lock is the service's alone, and no answer after [`WAIT`]
    /// without it.
    pub(super) fn change<T>(
        config: &Config,
        change: impl FnOnce(&mut Map) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        Ledger::change_within(config, WAIT, change)
    }

    /// [`Ledger::change`] with a wait of one's own.
    pub(super) fn change_within<T>(
        config: &Config,
        wait: Duration,
        change: impl FnOnce(&mut Map) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        let _held = match hold(&config.ledger, "shared-data", Some(wait))? {
            Hold::Ours(held) => held,
            Hold::Theirs(holder) => {
                return Err(Failure::NoAnswer(format!(
                    "the ledger of the shared data was in use for {} s: {holder}",
                    wait.as_secs()
                )));
            }
        };
        let mut entries = read(config)?;
        let done = change(&mut entries)?;
        let style = Style {
            indent: Some(1),
            sort_keys: true,
            ..Style::default()
        };
        let text = names::to_json(&dumps(&Json::Map(entries), style)) + "\n";
        write_atomic(&config.ledger, &text, 0o644)?;
        Ok(done)
    }

    /// Changes one entry; one that is gone meanwhile is left so.
    pub(super) fn update<const N: usize>(
        config: &Config,
        part: &str,
        values: [(&str, Json); N],
    ) -> Result<(), Failure> {
        Ledger::change(config, |entries| {
            if let Some(Json::Map(entry)) = entries.get_mut(part) {
                entry.extend(values);
            }
            Ok(())
        })
    }

    /// Bytes on disk by kind, as the metrics run last measured them, with what arrived since: a
    /// listing never walks every file itself. Measured here when no run has yet; no answer
    /// when the figure is older than `oldest`.
    pub(super) fn measured(
        &self,
        config: &Config,
        oldest: Option<f64>,
    ) -> Result<Vec<(String, i64)>, Failure> {
        let text = fs::read_to_string(config.beside_ledger(".measured")).unwrap_or_default();
        let document = parse(&text).unwrap_or_default();
        let (Some(at), Some(kinds)) = (
            document.get("at").as_float(),
            document.get("kinds").as_map(),
        ) else {
            return Ok(usage::by_kind(&usage::sizes(config)));
        };
        if oldest.is_some_and(|oldest| at < oldest) {
            return Err(Failure::NoAnswer(
                "the shared data was last measured too long ago (shared-data-metrics.service)"
                    .to_owned(),
            ));
        }
        let mut kinds: Vec<(String, i64)> = kinds
            .iter()
            .map(|(kind, bytes)| (kind.to_owned(), bytes.as_int().unwrap_or(0)))
            .collect();
        for (_, entry) in &self.0 {
            if !is(entry, "done") || entry.get("ended").as_float().unwrap_or(0.0) < at {
                continue;
            }
            let own = entry.get("kind").text();
            for (_, bytes) in kinds.iter_mut().filter(|(kind, _)| kind == own) {
                *bytes += entry.get("bytes").as_int().unwrap_or(0);
            }
        }
        Ok(kinds)
    }

    /// What the downloads still running may grow to.
    pub(super) fn coming(entries: &Map) -> i64 {
        let running = entries.iter().filter(|(_, entry)| is(entry, "fetching"));
        running
            .map(|(_, entry)| entry.get("max_bytes").as_int().unwrap_or(0))
            .sum()
    }
}

pub(super) fn unit_name(kind: &str, name: &str) -> String {
    format!("shared-data-{kind}-{name}")
}

/// Whether systemd knows no running unit of the entry; not when it does not say.
fn unit_gone(kind: &str, name: &str) -> bool {
    let unit = format!("{}.service", unit_name(kind, name));
    let show = [
        "systemctl",
        "show",
        "--property=ActiveState",
        "--value",
        &unit,
    ];
    let done = outcome(Call::new(show, SHOW));
    done.status == 0 && matches!(done.stdout.as_str(), "inactive" | "failed")
}

/// Marks the downloads failed whose unit ended without a word (a reboot, its time limit, a
/// kill) and removes what they left, so that the name and the budget are free again.
pub(super) fn settle(config: &Config, now: f64) -> Result<(), Failure> {
    let lost = |entry: &Json| {
        let (kind, name) = (entry.get("kind").text(), entry.get("name").text());
        is(entry, "fetching")
            && now - entry.get("asked").as_float().unwrap_or(0.0) > STARTED_BY
            && unit_gone(kind, name)
    };
    if !Ledger::read(config)?.0.iter().any(|(_, entry)| lost(entry)) {
        return Ok(());
    }
    Ledger::change(config, |entries| {
        for entry in entries.values_mut() {
            if !lost(entry) {
                continue;
            }
            remove_quietly(&config.partial(entry.get("kind").text(), entry.get("name").text()));
            if let Json::Map(entry) = entry {
                let why = "the download was stopped before its end";
                entry.extend([
                    ("state", Json::from("failed")),
                    ("error", why.into()),
                    ("ended", whole(now).into()),
                ]);
            }
        }
        Ok(())
    })
}

/// A moment in whole seconds, as the ledger has them.
pub(super) fn whole(time: f64) -> i64 {
    ct_text::number::truncate(time)
}

/// The sum of the kinds.
pub(super) fn total(kinds: &[(String, i64)]) -> i64 {
    kinds.iter().map(|(_, bytes)| bytes).sum()
}

/// How far back a figure may be: a download is refused on sizes older than this, since the
/// hourly run that measures them has stopped.
pub(super) fn oldest(now: f64) -> f64 {
    now - float(86400)
}
