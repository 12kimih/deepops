//! What is remembered between two looks: each node's last try, and when it was first seen.

use std::collections::BTreeMap;
use std::fs;
use std::io;

use ct_sys::exits::Failure;
use ct_sys::files::{self, Hold, write_atomic};
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use indexmap::IndexMap;

use super::config::Config;
use super::node::Node;
use super::run::Diagnosis;
use super::{NAME, metrics};
use crate::ended::unplanned;
use crate::folders;
use crate::stamp::Stamp;

/// How a node's last try ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Result {
    Pass,
    Fail,
    /// It failed, then passed in the same hold.
    Flaky,
    /// The tool could not run, which says nothing of the GPUs.
    Error,
}

impl Result {
    pub(super) fn word(self) -> &'static str {
        match self {
            Result::Pass => "pass",
            Result::Fail => "fail",
            Result::Flaky => "flaky",
            Result::Error => "error",
        }
    }

    /// Whether it is a diagnosis, which counts for the period.
    fn is_diagnosis(self) -> bool {
        self != Result::Error
    }
}

/// What is recorded of a node's last try. It is written back as it was read, with whatever
/// another version of this program put in it.
#[derive(Debug, Clone, Default)]
pub(super) struct Record(Map);

impl Record {
    fn get(&self, key: &str) -> &Json {
        self.0.get(key).unwrap_or(&Json::Null)
    }

    fn stamp(&self, key: &str) -> Stamp {
        Stamp::read(self.get(key)).unwrap_or(Stamp::NEVER)
    }

    /// When its GPUs were last diagnosed.
    pub(super) fn diagnosed(&self) -> Stamp {
        self.stamp("diagnosed")
    }

    /// When a diagnosis was last tried.
    pub(super) fn attempted(&self) -> Stamp {
        self.stamp("attempted")
    }

    /// Whether the failure drained the node.
    pub(super) fn drained(&self) -> bool {
        self.get("drained").truthy()
    }

    pub(super) fn result(&self) -> Option<Result> {
        [Result::Pass, Result::Fail, Result::Flaky, Result::Error]
            .into_iter()
            .find(|result| result.word() == self.get("result").text())
    }

    /// The word its result was written with; None where it has none.
    pub(super) fn result_word(&self) -> Option<&str> {
        self.0.get("result").map(Json::text)
    }

    pub(super) fn failed(&self) -> Vec<&str> {
        self.get("failed").items().iter().map(Json::text).collect()
    }
}

#[derive(Debug, Clone, Default)]
pub(super) struct State {
    /// When the last look ended.
    pub(super) looked: Option<Stamp>,
    /// When each node was first seen.
    pub(super) seen: BTreeMap<String, Stamp>,
    /// When each node's reservation begins.
    pub(super) reserved: BTreeMap<String, Stamp>,
    pub(super) nodes: BTreeMap<String, Record>,
}

impl State {
    pub(super) fn read(config: &Config) -> std::result::Result<Self, Failure> {
        let path = &config.state_file;
        let text = match fs::read(path) {
            Ok(bytes) => ct_text::text::of_file(bytes).map_err(|error| error.to_string()),
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(State::default()),
            Err(error) => return Err(Failure::file(path, error)),
        };
        let state = text
            .and_then(|text| json::parse(&text).map_err(|error| error.to_string()))
            .map_err(|why| unplanned(NAME, &why))?;
        if !matches!(state, Json::Map(_)) {
            return Err(unplanned(NAME, "'list' object has no attribute 'get'"));
        }
        let stamps = |key: &str| {
            let entries = state.get(key).as_map().into_iter().flatten();
            entries
                .filter_map(|(name, at)| Some((name.to_owned(), Stamp::read(at)?)))
                .collect()
        };
        let nodes = state.get("nodes").as_map().into_iter().flatten();
        Ok(State {
            looked: Stamp::read(state.get("looked")),
            seen: stamps("seen"),
            reserved: stamps("reserved"),
            nodes: nodes
                .filter_map(|(name, record)| {
                    Some((name.to_owned(), Record(record.as_map()?.clone())))
                })
                .collect(),
        })
    }

    /// When a node was last diagnosed, or first seen: now for one not seen before.
    pub(super) fn waiting_since(&self, node: &str, now: Stamp) -> Stamp {
        let diagnosed = self.nodes.get(node).map(Record::diagnosed);
        diagnosed
            .filter(|at| !at.is_never())
            .or_else(|| self.seen.get(node).copied())
            .unwrap_or(now)
    }

    /// Writes the state and publishes its metrics.
    fn keep(self, config: &Config) -> std::result::Result<(), Failure> {
        let path = &config.state_file;
        if let Some(directory) = path.parent() {
            folders::make(directory, 0o777)?;
        }
        let stamps = |stamps: &BTreeMap<String, Stamp>| -> Json {
            let entries = stamps.iter().map(|(name, at)| (name.as_str(), at.json()));
            Json::Map(entries.collect())
        };
        let nodes = self.nodes.iter();
        let nodes = nodes.map(|(name, record)| (name.as_str(), Json::Map(record.0.clone())));
        let state = object([
            ("looked", self.looked.unwrap_or(Stamp::NEVER).json()),
            ("seen", stamps(&self.seen)),
            ("reserved", stamps(&self.reserved)),
            ("nodes", Json::Map(nodes.collect())),
        ]);
        let style = Style {
            indent: Some(1),
            sort_keys: true,
            ..Style::default()
        };
        write_atomic(path, &dumps(&state, style), 0o644)?;
        metrics::publish(&self, config)
    }
}

/// The state file held by this process alone, for as long as it takes to get it.
fn held(config: &Config) -> std::result::Result<Hold, Failure> {
    files::hold(&config.state_file, NAME, None)
}

/// Keeps a node's diagnosis beside the others', and what dcgmi wrote.
pub(super) fn note(
    config: &Config,
    node: &str,
    diagnosis: &Diagnosis,
) -> std::result::Result<(), Failure> {
    if !diagnosis.raw.is_empty() {
        folders::make(&config.raw, 0o777)?;
        let path = config.raw.join(format!("{node}.json"));
        write_atomic(&path, &diagnosis.raw, 0o644)?;
    }
    let _turn = held(config)?;
    let mut state = State::read(config)?;
    let now = time::seconds_now();
    let diagnosed = if diagnosis.result.is_diagnosis() {
        Stamp::Whole(now)
    } else {
        let before = state.nodes.get(node);
        before.map_or(Stamp::NEVER, Record::diagnosed)
    };
    let record = [
        ("result", diagnosis.result.word().into()),
        ("failed", diagnosis.failed.clone().into()),
        ("why", diagnosis.why.as_str().into()),
        ("drained", diagnosis.drained.into()),
        ("attempted", now.into()),
        ("diagnosed", diagnosed.json()),
    ];
    let record = Record(record.into_iter().collect());
    state.nodes.insert(node.to_owned(), record);
    state.keep(config)
}

/// Keeps that a look ended, with the holds it left. A node gone from Slurm (renamed, removed) is
/// forgotten, or it would be overdue for ever.
pub(super) fn looked(
    config: &Config,
    found: &IndexMap<String, Node>,
    reserved: BTreeMap<String, Stamp>,
    now: Stamp,
) -> std::result::Result<(), Failure> {
    let _turn = held(config)?;
    let mut state = State::read(config)?;
    state.looked = Some(Stamp::Whole(time::seconds_now()));
    state.reserved = reserved;
    state.nodes.retain(|name, _| found.contains_key(name));
    let first = Stamp::Whole(now.whole());
    state.seen = found
        .keys()
        .map(|name| {
            let seen = state.seen.get(name).copied();
            (name.clone(), seen.unwrap_or(first))
        })
        .collect();
    state.keep(config)
}
