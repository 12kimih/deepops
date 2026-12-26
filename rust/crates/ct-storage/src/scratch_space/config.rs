//! The config `roles/scratch_space` writes.

use std::collections::{BTreeMap, BTreeSet};

use ct_site::config::{Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_site::people::People;
use ct_sys::exits::Failure;
use ct_text::json::Map;
use ct_text::{Json, number};
use ct_walk::Clock;
use indexmap::IndexMap;

use crate::fault::Error;

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("root", Kind::Text),
        ("textfile_kept", Kind::Text),
        ("projects", Kind::Text),
        ("people", Kind::Map),
        ("list_name", Kind::Text),
        ("stale_days", Kind::Whole),
        ("grace_days", Kind::Whole),
        ("max_entries", Kind::Whole),
        ("cleanup_top", Kind::Whole),
        ("state", Kind::Text),
        ("textfile", Kind::Text),
    ],
    optional: &[
        ("notice_required", Kind::Flag),
        ("prometheus_url", Kind::Text),
        ("notice_host", Kind::Text),
        ("mode", Kind::Text),
        ("clock", Kind::Text),
        ("markers", Kind::ListOrNull),
        ("mixed", Kind::Text),
        ("keep_marker", Kind::Text),
        ("above_fill", Kind::NumberOrNull),
        ("down_to_fill", Kind::NumberOrNull),
        ("removed", Kind::Text),
        ("projects_kept", Kind::Flag),
    ],
    retired: &["burst_files", "burst_share", "burst_window"],
};

/// A directory that holds one of these is one thing, never taken apart while any of it is in
/// use: version control, Python environments, projects and build trees, and datasets with an
/// index. A marker in a plain folder only keeps more: it never makes anything go.
const MARKERS: &[&str] = &[
    ".git",
    ".hg",
    ".svn",
    "pyvenv.cfg",
    "conda-meta",
    "node_modules",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "Cargo.toml",
    "CMakeLists.txt",
    "CMakeCache.txt",
    "dataset_info.json",
    "dataset_dict.json",
    "snapshots",
    ".zgroup",
    ".zarray",
    "zarr.json",
    "data.mdb",
    "_metadata",
    "_common_metadata",
];

/// What a directory with something in use loses.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Mixed {
    /// Each of its stale units.
    Split,
    /// Nothing.
    Keep,
}

/// Removal dates by how full the file system is.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Fill {
    /// Dates are given, and kept, only while it is fuller than this fraction.
    pub(super) above: f64,
    /// To as many units as bring it down to this one.
    pub(super) down_to: f64,
}

#[derive(Debug, Clone)]
pub(super) struct Config {
    pub(super) root: String,
    pub(super) projects: String,
    /// Each active person's uid.
    pub(super) people: BTreeMap<String, i64>,
    /// Who a uid is; of two people of one uid the last in the config.
    logins: IndexMap<i64, String>,
    pub(super) list_name: String,
    pub(super) stale_days: i64,
    pub(super) grace_days: i64,
    pub(super) max_entries: i64,
    pub(super) cleanup_top: usize,
    pub(super) state: String,
    pub(super) textfile: String,
    pub(super) textfile_kept: String,
    /// The record of each run's removals by person, "" for none.
    pub(super) removed: String,
    /// A unit goes only once its owner's notice is recorded as delivered.
    pub(super) notice_required: bool,
    pub(super) prometheus_url: String,
    /// This host as the notices' record names it; "" takes any host's.
    pub(super) notice_host: String,
    pub(super) mode: Mode,
    pub(super) clock: Clock,
    pub(super) markers: BTreeSet<String>,
    pub(super) mixed: Mixed,
    /// A name people may put in a directory to keep it whole, "" for none.
    pub(super) keep_marker: String,
    pub(super) fill: Option<Fill>,
    /// The collaboration folders are walked and measured, never listed nor removed.
    pub(super) projects_kept: bool,
    /// Whose numbers are no person's on this host.
    /// Who is a service here, or why the site facts do not say.
    accounts: Result<People, String>,
}

fn uid(value: &Json) -> Option<i64> {
    match value {
        Json::Int(n) => Some(*n),
        Json::Float(f) => Some(number::truncate(*f)),
        Json::Str(text) => number::parse_int(text),
        _ => None,
    }
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let map = require(path, KEYS)?;
        let wrong = |what: &str| Error::Refused(format!("{path}: {what}"));
        let int = |key: &str| map.get(key).and_then(Json::as_int).unwrap_or(0);
        let text = |key: &str| map.get(key).map_or("", Json::text).to_owned();
        let (stale_days, grace_days) = (int("stale_days"), int("grace_days"));
        if stale_days < 1 || grace_days < 1 {
            return Err(wrong("stale_days and grace_days are 1 or more"));
        }
        // A slash at the end is no part of the name: nothing would count as below the root.
        let directory = |key: &str| text(key).trim_end_matches('/').to_owned();
        let (root, projects) = (directory("root"), directory("projects"));
        if !(root.starts_with('/') && projects.starts_with('/')) {
            return Err(wrong("root and projects are absolute paths below /"));
        }
        let removed = text("removed");
        if !removed.is_empty() && !removed.starts_with('/') {
            return Err(wrong("removed is an absolute path or empty"));
        }
        let mode = map.get("mode").map_or(Ok(Mode::Enforce), |mode| {
            Mode::read(mode, "mode", path, Allowed::On)
        })?;
        let clock = match map.get("clock").map(Json::text) {
            None | Some("access") => Some(Clock::Access),
            Some("modification") => Some(Clock::Modification),
            Some(_) => None,
        };
        let mixed = match map.get("mixed").map(Json::text) {
            None | Some("split") => Some(Mixed::Split),
            Some("keep") => Some(Mixed::Keep),
            Some(_) => None,
        };
        let (Some(clock), Some(mixed)) = (clock, mixed) else {
            return Err(wrong(
                "clock is one of access, modification and mixed split or keep",
            ));
        };
        let keep_marker = text("keep_marker");
        let markers = markers(&map)
            .filter(|_| !keep_marker.contains('/'))
            .ok_or_else(|| wrong("markers and keep_marker are names, not paths"))?;
        let mut people = BTreeMap::new();
        let mut logins = IndexMap::new();
        for (login, value) in map
            .get("people")
            .and_then(Json::as_map)
            .into_iter()
            .flatten()
        {
            let uid = uid(value).ok_or_else(|| wrong(&format!("people: {login} has no uid")))?;
            people.insert(login.to_owned(), uid);
            logins.insert(uid, login.to_owned());
        }
        Ok(Config {
            root,
            projects,
            people,
            logins,
            list_name: text("list_name"),
            stale_days,
            grace_days,
            max_entries: int("max_entries"),
            cleanup_top: usize::try_from(int("cleanup_top")).unwrap_or(0),
            state: text("state"),
            textfile: text("textfile"),
            textfile_kept: text("textfile_kept"),
            removed,
            notice_required: map
                .get("notice_required")
                .and_then(Json::as_bool)
                .unwrap_or(true),
            prometheus_url: text("prometheus_url"),
            notice_host: text("notice_host"),
            mode,
            clock,
            markers,
            mixed,
            keep_marker,
            fill: fill(&map).map_err(|what| wrong(&what))?,
            projects_kept: map.get("projects_kept").is_some_and(Json::truthy),
            accounts: People::of_host().map_err(|error| error.to_string()),
        })
    }

    pub(super) fn acts(&self) -> bool {
        self.mode == Mode::Enforce
    }

    pub(super) fn clock_name(&self) -> &'static str {
        match self.clock {
            Clock::Access => "access",
            Clock::Modification => "modification",
        }
    }

    /// The roster's person with a uid.
    pub(super) fn login_of(&self, uid: i64) -> Option<&str> {
        self.logins.get(&uid).map(String::as_str)
    }

    /// Refuses a run that would judge files where the site facts do not say who is a service.
    pub(super) fn tells_services(&self) -> Result<(), Failure> {
        let known = self.accounts.as_ref().map(|_| ());
        known.map_err(|why| Failure::CannotRun(why.clone()))
    }

    /// Whether a uid is root's, a system account's or a service's: its files are never a
    /// person's to lose. So is anybody's where that is not known.
    pub(super) fn is_service(&self, uid: i64) -> bool {
        let accounts = self.accounts.as_ref();
        accounts.map_or(true, |accounts| accounts.is_service(uid))
    }
}

/// The names that make the directory holding one whole; None for what is no name.
fn markers(map: &Map) -> Option<BTreeSet<String>> {
    match map.get("markers") {
        Some(Json::List(names)) => names
            .iter()
            .map(|name| {
                let name = name.as_str()?;
                (!name.is_empty() && !name.contains('/')).then(|| name.to_owned())
            })
            .collect(),
        _ => Some(MARKERS.iter().map(|&name| name.to_owned()).collect()),
    }
}

fn fill(map: &Map) -> Result<Option<Fill>, String> {
    let level = |key: &str| {
        let value = map.get(key).filter(|value| !matches!(value, Json::Null));
        let level = value.map(|value| value.as_float().filter(|&level| 0.0 < level && level < 1.0));
        level.map_or(Ok(None), |level| {
            level.map(Some).ok_or_else(|| {
                "above_fill and down_to_fill are null (off) or fractions above 0 and below 1"
                    .to_owned()
            })
        })
    };
    let (above, down_to) = (level("above_fill")?, level("down_to_fill")?);
    match (above, down_to) {
        (None, None) => Ok(None),
        (Some(above), down_to) if down_to.is_none_or(|down_to| down_to <= above) => {
            Ok(Some(Fill {
                above,
                down_to: down_to.unwrap_or(above),
            }))
        }
        _ => Err("down_to_fill goes with an above_fill no lower than it".to_owned()),
    }
}
