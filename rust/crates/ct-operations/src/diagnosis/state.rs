//! What is remembered between two looks: each node's last try, and when it was first seen.

use std::collections::BTreeMap;
use std::fs;
use std::io;

use ct_sys::exits::Failure;
use ct_sys::files::{self, Hold, write_atomic};
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use indexmap::IndexMap;

use super::config::Config;
use super::node::Node;
use super::run::Diagnosis;
use super::{NAME, metrics};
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

    /// The word its result was written with.
    pub(super) fn result_word(&self) -> &str {
        self.get("result").text()
    }

    /// The record in a state file; None for what [`note`] never wrote.
    fn read(value: &Json) -> Option<Self> {
        let record = value.as_map()?;
        let time = |key: &str| record.get(key).is_none_or(|at| time_of(at).is_some());
        let text = |value: &Json| matches!(value, Json::Str(_));
        let whole = record.get("result").is_some_and(text)
            && time("attempted")
            && time("diagnosed")
            && match record.get("failed") {
                None => true,
                Some(Json::List(failed)) => failed.iter().all(text),
                Some(_) => false,
            };
        whole.then(|| Record(record.clone()))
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

/// A time as a state file has it, None for what is none.
fn time_of(value: &Json) -> Option<Stamp> {
    Stamp::read(value).filter(|at| at.seconds().is_finite())
}

/// Who asks for the state.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Reader {
    /// One that only reads: a damaged file is said and left as it is.
    Passing,
    /// One that holds the file's lock, about to write it anew: a damaged one is set aside first.
    Holding,
}

impl State {
    /// The state on file. What is whole in a damaged file goes on, the rest afresh: a node
    /// without its record is due, one diagnosis a look, where a look that ends over it would
    /// diagnose none ever again.
    pub(super) fn read(config: &Config, reader: Reader) -> std::result::Result<Self, Failure> {
        let path = &config.state_file;
        let text = match fs::read(path) {
            Ok(bytes) => ct_text::text::of_file(bytes).map_err(|error| error.to_string()),
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(State::default()),
            Err(error) => return Err(Failure::file(path, error)),
        };
        let mut wrong = None;
        let found = match text.and_then(|text| json::parse(&text).map_err(|why| why.to_string())) {
            Ok(Json::Map(found)) => found,
            Ok(_) => {
                wrong = Some("not a JSON object".to_owned());
                Map::new()
            }
            Err(why) => {
                wrong = Some(format!("not JSON ({why})"));
                Map::new()
            }
        };
        let mut state = State::default();
        if let Some(looked) = found.get("looked") {
            state.looked = time_of(looked);
            if state.looked.is_none() {
                wrong = Some("looked is no time".to_owned());
            }
        }
        state.seen = part(&found, "seen", time_of, &mut wrong);
        state.reserved = part(&found, "reserved", time_of, &mut wrong);
        state.nodes = part(&found, "nodes", Record::read, &mut wrong);
        if let Some(wrong) = wrong {
            let aside = match reader {
                Reader::Passing => String::new(),
                Reader::Holding => format!("; set aside as {}", files::set_aside(path)?.display()),
            };
            output::say(&format!(
                "{NAME}: {}: {wrong}{aside}, going on with what is whole in it",
                path.display()
            ));
        }
        Ok(state)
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

/// What the state holds of each node under a key, without what is damaged of it, which is said.
fn part<T>(
    state: &Map,
    key: &str,
    read: impl Fn(&Json) -> Option<T>,
    wrong: &mut Option<String>,
) -> BTreeMap<String, T> {
    let Some(found) = state.get(key) else {
        return BTreeMap::new();
    };
    let Some(found) = found.as_map() else {
        *wrong = Some(format!("{key} is not an object"));
        return BTreeMap::new();
    };
    let (mut whole, mut lost) = (BTreeMap::new(), Vec::new());
    for (node, value) in found {
        match read(value) {
            Some(value) => {
                whole.insert(node.to_owned(), value);
            }
            None => lost.push(node),
        }
    }
    if !lost.is_empty() {
        lost.sort_unstable();
        *wrong = Some(format!("{key}: damaged for {}", lost.join(", ")));
    }
    whole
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
    let mut state = State::read(config, Reader::Holding)?;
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
    let mut state = State::read(config, Reader::Holding)?;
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
