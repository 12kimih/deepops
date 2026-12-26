//! The config `roles/host_drift` writes.

use std::path::{Path, PathBuf};

use ct_site::config::{Error, Keys, Kind as Holds, require};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::text::repr;
use jiff::civil::Date;
use regex::Regex;

use super::Kind;
use crate::audit::history::Tools;

const DNF_HISTORY: &str = "/var/lib/dnf/history.sqlite";
const NEW_HOURS: i64 = 24;
const KEYS: Keys<'_> = Keys {
    needed: &[
        ("textfile", Holds::Text),
        ("state", Holds::Text),
        ("config_dirs", Holds::List),
        ("records", Holds::Text),
        ("manifests", Holds::Text),
        ("apt_history", Holds::Text),
        ("apt_tools", Holds::List),
        ("allowed", Holds::List),
        ("full_hours", Holds::Whole),
        ("info_limit", Holds::Whole),
    ],
    optional: &[
        ("new_hours", Holds::Whole),
        ("data_conffiles", Holds::List),
        // apt_days until dnf's history was read too: one of the two is needed.
        ("history_days", Holds::Whole),
        ("apt_days", Holds::Whole),
        ("dnf_history", Holds::Text),
        ("dnf_tools", Holds::List),
        ("package_mark", Holds::Text),
    ],
    // What deepops' own roles changed in place, before each role recorded it.
    retired: &["known"],
};

/// What the site accepts as it is.
#[derive(Debug, Clone)]
pub(super) struct Allowance {
    /// A shell pattern on the item's text.
    pub(super) pattern: String,
    /// Of every kind without one.
    pub(super) kind: Option<Kind>,
    /// The last day it holds, YYYY-MM-DD.
    pub(super) until: Option<String>,
    /// As the config has it.
    pub(super) entry: Json,
}

impl Allowance {
    fn read(entry: &Json) -> Result<Self, String> {
        let pattern = entry.get("item").as_str();
        let Some(pattern) = pattern.filter(|_| entry.get("reason").truthy()) else {
            let said = "allowed: each entry needs an item pattern and a reason";
            return Err(format!("{said}: {}", entry.repr()));
        };
        let known = |key: &str| matches!(key, "item" | "reason" | "kind" | "until");
        if !entry.as_map().is_some_and(|entry| entry.keys().all(known)) {
            return Err(format!("allowed: unknown keys in {}", entry.repr()));
        }
        let until = entry.find("until").map(|until| match until {
            Json::Str(day) => day.clone(),
            other => other.repr(),
        });
        // Python takes this one form of a day alone.
        let is_day = |day: &String| day.len() == 10 && day.parse::<Date>().is_ok();
        if until.as_ref().is_some_and(|until| !is_day(until)) {
            let said = "allowed: until is a day, YYYY-MM-DD";
            return Err(format!("{said}: {}", entry.repr()));
        }
        let kind = match entry.find("kind") {
            None => None,
            Some(name) => {
                let kind = name.as_str().and_then(Kind::named);
                Some(kind.ok_or_else(|| format!("allowed: no kind {}", name.repr()))?)
            }
        };
        Ok(Allowance {
            pattern: pattern.to_owned(),
            kind,
            until,
            entry: entry.clone(),
        })
    }
}

#[derive(Debug, Clone)]
pub(super) struct Config {
    pub(super) textfile: String,
    pub(super) state: String,
    pub(super) directories: Vec<String>,
    /// The component records' fact file, and the staged installs' manifests.
    pub(super) records: String,
    pub(super) manifests: String,
    apt_history: String,
    pub(super) apt_tools: Tools,
    pub(super) dnf_history: String,
    pub(super) dnf_tools: Tools,
    pub(super) history_days: i64,
    pub(super) allowed: Vec<Allowance>,
    pub(super) full_hours: i64,
    pub(super) new_hours: i64,
    pub(super) info_limit: usize,
    /// The conffiles their own service rewrites: data, never a hand change.
    pub(super) data: Vec<String>,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = require(path, KEYS)?;
        let wrong = |what: String| {
            Failure::from(Error::Wrong {
                path: path.to_owned(),
                what,
            })
        };
        let text = |key: &str| config.get(key).and_then(Json::as_str).map(str::to_owned);
        let needed = |key| text(key).unwrap_or_default();
        let whole = |key: &str| config.get(key).and_then(Json::as_int);
        let items = |key: &str| config.get(key).map(Json::items).unwrap_or_default();
        let texts = |key: &str| -> Vec<String> {
            let texts = items(key).iter().filter_map(Json::as_str);
            texts.map(str::to_owned).collect()
        };
        let Some(history_days) = whole("history_days").or_else(|| whole("apt_days")) else {
            return Err(wrong("history_days is missing or not an int".to_owned()));
        };
        let allowed = items("allowed").iter().map(Allowance::read);
        let allowed = allowed.collect::<Result<_, _>>().map_err(wrong)?;
        // One this reader does not take is refused, never passed over: the runs it stands for
        // would all be a person's.
        let patterns = |key: &str| -> Result<Vec<Regex>, Failure> {
            let patterns = texts(key).into_iter().map(|own| {
                Regex::new(&own).map_err(|error| {
                    let error = error.to_string();
                    let why = error.lines().last().unwrap_or_default().trim();
                    wrong(format!("{key}: {} is no pattern: {why}", repr(&own)))
                })
            });
            patterns.collect()
        };
        Ok(Config {
            textfile: needed("textfile"),
            state: needed("state"),
            directories: texts("config_dirs"),
            records: needed("records"),
            manifests: needed("manifests"),
            apt_history: needed("apt_history"),
            apt_tools: Tools {
                patterns: patterns("apt_tools")?,
                mark: String::new(),
            },
            dnf_history: text("dnf_history").unwrap_or_else(|| DNF_HISTORY.to_owned()),
            dnf_tools: Tools {
                patterns: patterns("dnf_tools")?,
                mark: needed("package_mark"),
            },
            history_days,
            allowed,
            full_hours: whole("full_hours").unwrap_or_default(),
            new_hours: whole("new_hours").unwrap_or(NEW_HOURS),
            info_limit: whole("info_limit")
                .and_then(|limit| usize::try_from(limit).ok())
                .unwrap_or_default(),
            data: texts("data_conffiles"),
        })
    }

    /// apt's history and its rotated copies.
    pub(super) fn apt_logs(&self) -> Vec<PathBuf> {
        // Without the directory there is no apt here.
        let entries = std::fs::read_dir(Path::new(&self.apt_history))
            .into_iter()
            .flatten();
        let paths = entries.filter_map(Result::ok);
        let mut logs: Vec<PathBuf> = paths
            .filter(|entry| {
                entry
                    .file_name()
                    .to_string_lossy()
                    .starts_with("history.log")
            })
            .map(|entry| entry.path())
            .collect();
        logs.sort();
        logs
    }
}
