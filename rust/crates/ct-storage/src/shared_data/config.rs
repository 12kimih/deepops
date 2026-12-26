//! The config `roles/shared_space` writes.

use std::path::PathBuf;

use ct_site::config::{Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;

const KEYS: Keys<'static> = Keys {
    needed: &[
        ("root", Kind::Text),
        ("kinds", Kind::List),
        ("writer", Kind::Text),
        ("budget", Kind::Whole),
        ("warn_fraction", Kind::Number),
        ("ledger", Kind::Text),
        ("hosts", Kind::List),
        ("command", Kind::Text),
        ("config", Kind::Text),
        ("project", Kind::Text),
        ("usage_metrics", Kind::Flag),
        ("textfile", Kind::Text),
        ("textfile_kept", Kind::Text),
    ],
    optional: &[
        ("people", Kind::List),
        ("declared", Kind::List),
        ("cleanup", Kind::Text),
        ("watch", Kind::Map),
        ("slice", Kind::Text),
        ("stale_days", Kind::Number),
    ],
    // A list of owners written by hand (2026-12-04), and whether the listing's stamp was
    // exported (2026-12-10).
    retired: &["owners", "bot_service"],
};

/// The hosts' open watch (`roles/shared_data_watch`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Watch {
    pub(super) prometheus: String,
    /// The hosts it runs on.
    pub(super) hosts: Vec<String>,
}

#[derive(Debug, Clone)]
pub(super) struct Config {
    pub(super) root: PathBuf,
    pub(super) kinds: Vec<String>,
    pub(super) writer: String,
    /// In bytes.
    pub(super) budget: i64,
    pub(super) warn_fraction: f64,
    pub(super) ledger: PathBuf,
    /// The sources taken, or those below them; none: any public one.
    pub(super) hosts: Vec<String>,
    pub(super) command: String,
    /// This config's own path, for the units started.
    pub(super) path: String,
    pub(super) project: String,
    pub(super) usage_metrics: bool,
    pub(super) textfile: PathBuf,
    pub(super) textfile_kept: Option<PathBuf>,
    /// The active logins; none: whoever asked is taken as active.
    pub(super) people: Vec<String>,
    /// The "kind/name" another role of the site writes.
    pub(super) declared: Vec<String>,
    pub(super) cleanup: Mode,
    pub(super) watch: Option<Watch>,
    pub(super) slice: String,
    /// The days without use after which an entry counts as unused.
    pub(super) stale_days: Option<f64>,
}

/// A plain name of a kind or an entry.
pub(super) fn is_name(name: &str) -> bool {
    let own = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    let mut bytes = name.bytes();
    bytes.next().is_some_and(own)
        && name.len() <= 64
        && bytes.all(|b| own(b) || matches!(b, b'.' | b'_' | b'-'))
}

fn texts(value: Option<&Json>) -> Vec<String> {
    let items = value.map_or(&[][..], Json::items).iter();
    items
        .filter_map(|item| item.as_str().map(str::to_owned))
        .collect()
}

fn watch(value: &Json) -> Option<Watch> {
    let map = value.as_map()?;
    let prometheus = value.get("prometheus").as_str()?;
    let listed = matches!(value.get("hosts"), Json::List(_)).then(|| value.get("hosts").items())?;
    let named = |host: &Json| {
        host.as_str()
            .filter(|host| !host.is_empty())
            .map(str::to_owned)
    };
    let hosts = listed.iter().map(named).collect::<Option<Vec<String>>>()?;
    let whole = map.len() == 2 && (!prometheus.is_empty() || hosts.is_empty());
    whole.then(|| Watch {
        prometheus: prometheus.to_owned(),
        hosts,
    })
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let map = require(path, KEYS)?;
        let wrong = |why: &str| Err(Failure::CannotRun(format!("{path}: {why}")));
        let text = |key: &str| map.get(key).map_or("", Json::text).to_owned();
        let cleanup = match map.get("cleanup") {
            Some(mode) => Mode::read(mode, "cleanup", path, Allowed::Any)?,
            None => Mode::Enforce,
        };
        let (root, listed) = (text("root"), map.get("kinds").map_or(&[][..], Json::items));
        let named = |kind: &Json| kind.as_str().is_some_and(is_name);
        if !root.starts_with('/') || !listed.iter().all(named) {
            return wrong("root is an absolute path and kinds are plain names");
        }
        let budget = map.get("budget").and_then(Json::as_int).unwrap_or(0);
        let warn_fraction = map
            .get("warn_fraction")
            .and_then(Json::as_float)
            .unwrap_or(0.0);
        if budget < 1 || warn_fraction <= 0.0 || warn_fraction > 1.0 {
            return wrong("budget is 1 or more and warn_fraction in (0, 1]");
        }
        let watched = match map.get("watch").filter(|value| value.truthy()) {
            Some(value) => match watch(value) {
                Some(found) => Some(found),
                None => {
                    return wrong(
                        "watch is {prometheus: URL, hosts: [names]}, a URL when hosts are named",
                    );
                }
            },
            None => None,
        };
        let kept = text("textfile_kept");
        let mut kinds = texts(map.get("kinds"));
        let mut seen = std::collections::BTreeSet::new();
        kinds.retain(|kind| seen.insert(kind.clone()));
        Ok(Config {
            root: root.into(),
            kinds,
            writer: text("writer"),
            budget,
            warn_fraction,
            ledger: text("ledger").into(),
            hosts: texts(map.get("hosts")),
            command: text("command"),
            path: text("config"),
            project: text("project"),
            usage_metrics: map.get("usage_metrics").is_some_and(Json::truthy),
            textfile: text("textfile").into(),
            textfile_kept: (!kept.is_empty()).then(|| kept.into()),
            people: texts(map.get("people")),
            declared: texts(map.get("declared")),
            cleanup,
            watch: watched.filter(|watch| !watch.hosts.is_empty()),
            slice: text("slice"),
            stale_days: map.get("stale_days").and_then(Json::as_float),
        })
    }

    /// The place of an entry; a refusal for what can be none.
    pub(super) fn place(&self, kind: &str, name: &str) -> Result<PathBuf, Failure> {
        if !self.kinds.iter().any(|own| own == kind) || !is_name(name) {
            return Err(Failure::CannotRun(format!(
                "not a shared data entry: {kind}/{name}"
            )));
        }
        Ok(self.root.join(kind).join(name))
    }

    /// Where an entry is written until it is whole: hidden, beside its place.
    pub(super) fn partial(&self, kind: &str, name: &str) -> PathBuf {
        self.root.join(kind).join(format!(".{name}.partial"))
    }

    /// Where adopt collects a person's files until all are there: not a download's directory,
    /// which every download begins by removing. What is in it is nowhere else.
    pub(super) fn adopting(&self, kind: &str, name: &str) -> PathBuf {
        self.root.join(kind).join(format!(".{name}.adopting"))
    }

    /// A file kept beside the ledger, by what its name has more.
    pub(super) fn beside_ledger(&self, more: &str) -> PathBuf {
        let mut path = self.ledger.clone().into_os_string();
        path.push(more);
        path.into()
    }

    /// Where an adopted entry's manifest is kept.
    pub(super) fn manifest(&self, kind: &str, name: &str) -> PathBuf {
        self.ledger
            .with_file_name(format!("{kind}-{name}.manifest.json"))
    }

    /// What its check found so far.
    pub(super) fn found(&self, kind: &str, name: &str) -> PathBuf {
        self.ledger
            .with_file_name(format!("{kind}-{name}.manifest.json.found"))
    }
}
