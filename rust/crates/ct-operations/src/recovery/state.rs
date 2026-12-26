//! What is remembered of a node between two runs.

use std::collections::BTreeMap;
use std::path::Path;

use ct_sys::exits::Failure;
use ct_sys::files::write_atomic;
use ct_sys::kept::{self, Reader};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};

use super::config::Config;
use super::{NAME, metrics, stop};
use crate::folders;
use crate::stamp::Stamp;

/// What a run found for a node that has not responded for too long.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Status {
    /// A reservation, a reboot or power saving has it.
    Planned,
    /// Somebody set its reason.
    Person,
    /// It was cycled, or without power, a short while ago.
    Cooldown,
    /// Its operating system answers.
    Answers,
    /// Whether it answers could not be asked.
    Unasked,
    /// Its power is off.
    Off,
    /// Its BMC, or Slurm, did not do what was asked.
    BmcError,
    /// Silent with its power on, not yet for long enough.
    Silent,
    /// Cycled so often that it is left for a person.
    Capped,
    /// One of too many at once.
    Held,
    WouldCycle,
    Cycled,
}

impl Status {
    const ALL: [Status; 12] = [
        Status::Planned,
        Status::Person,
        Status::Cooldown,
        Status::Answers,
        Status::Unasked,
        Status::Off,
        Status::BmcError,
        Status::Silent,
        Status::Capped,
        Status::Held,
        Status::WouldCycle,
        Status::Cycled,
    ];

    pub(super) fn word(self) -> &'static str {
        match self {
            Status::Planned => "planned",
            Status::Person => "person",
            Status::Cooldown => "cooldown",
            Status::Answers => "answers",
            Status::Unasked => "unasked",
            Status::Off => "off",
            Status::BmcError => "bmc_error",
            Status::Silent => "silent",
            Status::Capped => "capped",
            Status::Held => "held",
            Status::WouldCycle => "would_cycle",
            Status::Cycled => "cycled",
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub(super) struct Record {
    /// Since when Slurm has had the node not responding.
    pub(super) since: Option<Stamp>,
    /// Since when every run found it silent with its power on.
    pub(super) silent: Option<Stamp>,
    /// Its power cycles, those within the window.
    pub(super) cycles: Vec<Stamp>,
    /// All its power cycles.
    pub(super) total: i64,
    /// The last of them.
    pub(super) last: Stamp,
    /// When its BMC last did not say the power was on.
    pub(super) unpowered: Stamp,
    /// What the last run found, None for a node that is not looked at.
    pub(super) status: Option<Status>,
}

impl Default for Record {
    fn default() -> Self {
        Record {
            since: None,
            silent: None,
            cycles: Vec::new(),
            total: 0,
            last: Stamp::NEVER,
            unpowered: Stamp::NEVER,
            status: None,
        }
    }
}

impl Record {
    fn read(record: &Json) -> Result<Self, Failure> {
        let stamp = |key: &str| Stamp::read(record.get(key));
        let cycles: Vec<Stamp> = match record.get("cycles") {
            Json::List(cycles) => cycles.iter().filter_map(Stamp::read).collect(),
            Json::Str(_) | Json::Map(_) => Vec::new(),
            other if other.truthy() => {
                return Err(stop(&format!("no list of cycles: {}", other.repr())));
            }
            _ => Vec::new(),
        };
        // The first of the latest, as two of one moment may be written in two ways.
        let latest = cycles.iter().copied().reduce(|latest, cycle| {
            if cycle.seconds() > latest.seconds() {
                cycle
            } else {
                latest
            }
        });
        let count = i64::try_from(cycles.len()).unwrap_or(i64::MAX);
        let status = record.get("status").text();
        Ok(Record {
            since: stamp("since"),
            silent: stamp("silent"),
            total: record.get("total").as_int().unwrap_or(count),
            last: latest.or_else(|| stamp("last")).unwrap_or(Stamp::NEVER),
            unpowered: stamp("unpowered").unwrap_or(Stamp::NEVER),
            status: Status::ALL.into_iter().find(|own| own.word() == status),
            cycles,
        })
    }

    fn json(&self) -> Json {
        object([
            ("since", self.since.map(Stamp::json).into()),
            ("silent", self.silent.map(Stamp::json).into()),
            (
                "cycles",
                Json::List(self.cycles.iter().map(|cycle| cycle.json()).collect()),
            ),
            ("total", self.total.into()),
            ("last", self.last.json()),
            ("unpowered", self.unpowered.json()),
            ("status", self.status.map_or("", Status::word).into()),
        ])
    }

    /// The cycles within the window before a moment. One in the future, of a clock that was
    /// ahead, counts: it holds the node back.
    pub(super) fn recent(&self, now: f64, window: f64) -> Vec<Stamp> {
        self.cycles
            .iter()
            .copied()
            .filter(|cycle| now - cycle.seconds() < window)
            .collect()
    }
}

pub(super) type Kept = BTreeMap<String, Record>;

/// The state of every node. A missing or damaged file is a fresh start: since counts again from
/// this run, which only delays. One that cannot be read is a failure: no node is cycled past a
/// limit nobody can count.
pub(super) fn read(path: &Path, reader: Reader) -> Result<Kept, Failure> {
    let state = kept::read(path, NAME, "every node is counted afresh", reader)?;
    let state = Json::Map(state.unwrap_or_default());
    let nodes = match state.get("nodes") {
        Json::Map(nodes) => nodes,
        nodes if nodes.truthy() => {
            return Err(stop(&format!("no object of nodes: {}", nodes.repr())));
        }
        _ => return Ok(Kept::new()),
    };
    nodes
        .iter()
        .filter(|(_, record)| matches!(record, Json::Map(_)))
        .map(|(name, record)| Ok((name.to_owned(), Record::read(record)?)))
        .collect()
}

/// Writes the state (each node's cycles within the window alone, the total kept) and publishes
/// its metrics.
pub(super) fn keep(kept: &mut Kept, config: &Config, now: f64) -> Result<(), Failure> {
    for record in kept.values_mut() {
        record.cycles = record.recent(now, config.window);
    }
    if let Some(directory) = config.state_file.parent() {
        folders::make(directory, 0o777)?;
    }
    let nodes = kept
        .iter()
        .map(|(name, record)| (name.as_str(), record.json()));
    let style = Style {
        indent: Some(1),
        sort_keys: true,
        ..Style::default()
    };
    let state = object([("nodes", Json::Map(nodes.collect()))]);
    write_atomic(&config.state_file, &dumps(&state, style), 0o600)?;
    write_atomic(&config.textfile, &metrics::text(kept, config, now), 0o644)
}
