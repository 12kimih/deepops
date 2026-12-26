//! What one run remembers for the next: who was seen when, each tree's CPU time and since when
//! each process is in its state, and what was said already.

use std::collections::BTreeMap;
use std::path::Path;

use ct_sys::exits::Failure;
use ct_sys::{files, output, procfs};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use ct_text::number;

use super::RULE;

/// A moment in seconds since 1970, written back as it was read (a whole number stays one).
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum Moment {
    Whole(i64),
    Exact(f64),
}

impl Moment {
    pub(crate) fn read(value: &Json) -> Option<Self> {
        match value {
            Json::Int(n) => Some(Moment::Whole(*n)),
            Json::Float(f) => Some(Moment::Exact(*f)),
            _ => None,
        }
    }

    pub(crate) fn seconds(self) -> f64 {
        match self {
            Moment::Whole(n) => number::float(n),
            Moment::Exact(f) => f,
        }
    }

    pub(crate) fn json(self) -> Json {
        match self {
            Moment::Whole(n) => n.into(),
            Moment::Exact(f) => f.into(),
        }
    }
}

/// A process's tree at the last look.
#[derive(Debug, Clone, Default)]
pub(super) struct Look {
    pub(super) cpu: Option<f64>,
    pub(super) at: Option<f64>,
    /// When the tree last used more CPU than an idle one.
    pub(super) busy: Option<Moment>,
    /// Since when it is in the state, and which.
    pub(super) since: Option<Moment>,
    pub(super) state: Option<String>,
}

impl Look {
    fn read(value: &Json) -> Self {
        Look {
            cpu: value.get("cpu").as_float(),
            at: value.get("at").as_float(),
            busy: Moment::read(value.get("busy")),
            since: Moment::read(value.get("since")),
            state: value.get("st").as_str().map(str::to_owned),
        }
    }

    fn json(&self) -> Json {
        object([
            ("cpu", self.cpu.into()),
            ("at", self.at.into()),
            ("busy", self.busy.map(Moment::json).into()),
            ("since", self.since.map(Moment::json).into()),
            ("st", self.state.clone().into()),
        ])
    }
}

/// By uid, by "uid program", by process or by "kind process".
pub(super) type Moments = BTreeMap<String, Moment>;

#[derive(Debug, Clone, Default)]
pub(super) struct State {
    /// When each person last had a login.
    pub(super) seen: Moments,
    /// When each person last ran a client of each multiplexer.
    pub(super) clients: Moments,
    pub(super) processes: BTreeMap<String, Look>,
    /// Since when each finding is told.
    pub(super) told: Moments,
}

fn moments(value: &Json) -> Moments {
    let entries = value.as_map().map(Map::iter).into_iter().flatten();
    entries
        .filter_map(|(key, value)| Some((key.to_owned(), Moment::read(value)?)))
        .collect()
}

fn written(moments: &Moments) -> Json {
    let entries = moments.iter();
    Json::Map(
        entries
            .map(|(key, moment)| (key.as_str(), moment.json()))
            .collect(),
    )
}

impl State {
    /// What the last run remembered; empty where there is none or it does not read, which is
    /// said: every span then starts again.
    pub(super) fn load(path: &str) -> Self {
        let text = procfs::read(Path::new(path)).unwrap_or_default();
        let state = if text.is_empty() {
            Ok(Json::Null)
        } else {
            json::parse(&text)
        };
        let state = state.unwrap_or_else(|_| {
            output::say(&format!(
                "host-evidence: {RULE}: {path} does not read; every span starts again"
            ));
            Json::Null
        });
        let looks = state
            .get("procs")
            .as_map()
            .map(Map::iter)
            .into_iter()
            .flatten();
        State {
            seen: moments(state.get("seen")),
            clients: moments(state.get("clients")),
            processes: looks
                .map(|(key, look)| (key.to_owned(), Look::read(look)))
                .collect(),
            told: moments(state.get("told")),
        }
    }

    pub(super) fn save(&self, path: &str) -> Result<(), Failure> {
        let looks = self.processes.iter();
        let state = object([
            ("seen", written(&self.seen)),
            ("clients", written(&self.clients)),
            (
                "procs",
                Json::Map(
                    looks
                        .map(|(key, look)| (key.as_str(), look.json()))
                        .collect(),
                ),
            ),
            ("told", written(&self.told)),
        ]);
        let style = Style {
            sort_keys: true,
            ..Style::default()
        };
        files::write_atomic(Path::new(path), &(dumps(&state, style) + "\n"), 0o600)
    }
}
