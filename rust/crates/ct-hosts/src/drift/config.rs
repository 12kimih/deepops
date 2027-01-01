//! The config `roles/host_drift` writes.

use std::path::{Path, PathBuf};

use ct_site::config::{Keys, Kind as Holds, require};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::text::repr;
use ct_walk::names_in;
use jiff::civil::Date;
use regex::Regex;

use super::Kind;
use crate::audit::history::Tools;
use crate::settings::{Settings, wrong};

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
        ("software_dir", Holds::Text),
        ("software_claims", Holds::List),
    ],
    retired: &[],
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
    /// The shared software tree; empty: none is looked at. And the directories there that another
    /// host's components own.
    pub(super) software: String,
    pub(super) software_claims: Vec<String>,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = require(path, KEYS)?;
        let settings = Settings::new(path, &config);
        let wrong = |what| wrong(path, what);
        let needed = |key| settings.text(key).map(Option::unwrap_or_default);
        let whole = |key| settings.whole(key);
        let texts = |key: &str| settings.texts(key);
        let Some(history_days) = whole("history_days")?.or(whole("apt_days")?) else {
            return Err(wrong("history_days is missing or not an int".to_owned()));
        };
        let allowed = settings.items("allowed")?.iter().map(Allowance::read);
        let allowed = allowed.collect::<Result<_, _>>().map_err(wrong)?;
        // One this reader does not take is refused, never passed over: the runs it stands for
        // would all be a person's.
        let patterns = |key: &str| -> Result<Vec<Regex>, Failure> {
            let patterns = texts(key)?.into_iter().map(|own| {
                Regex::new(&own).map_err(|error| {
                    let error = error.to_string();
                    let why = error.lines().last().unwrap_or_default().trim();
                    wrong(format!("{key}: {} is no pattern: {why}", repr(&own)))
                })
            });
            patterns.collect()
        };
        let info_limit = whole("info_limit")?.unwrap_or_default();
        let Ok(info_limit) = usize::try_from(info_limit) else {
            return Err(wrong(format!("info_limit: {info_limit} is below 0")));
        };
        Ok(Config {
            textfile: needed("textfile")?,
            state: needed("state")?,
            directories: texts("config_dirs")?,
            records: needed("records")?,
            manifests: needed("manifests")?,
            apt_history: needed("apt_history")?,
            apt_tools: Tools {
                patterns: patterns("apt_tools")?,
                mark: String::new(),
            },
            dnf_history: settings
                .text("dnf_history")?
                .unwrap_or_else(|| DNF_HISTORY.to_owned()),
            dnf_tools: Tools {
                patterns: patterns("dnf_tools")?,
                mark: needed("package_mark")?,
            },
            history_days,
            allowed,
            full_hours: whole("full_hours")?.unwrap_or_default(),
            new_hours: whole("new_hours")?.unwrap_or(NEW_HOURS),
            info_limit,
            data: texts("data_conffiles")?,
            software: needed("software_dir")?,
            software_claims: texts("software_claims")?,
        })
    }

    /// apt's history and its rotated copies.
    pub(super) fn apt_logs(&self) -> Result<Vec<PathBuf>, Failure> {
        // Without the directory there is no apt here.
        let directory = Path::new(&self.apt_history);
        let mut names = names_in(directory)?;
        names.retain(|name| name.to_string_lossy().starts_with("history.log"));
        Ok(names.iter().map(|name| directory.join(name)).collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn a_list_of_other_things_is_refused() {
        let config = |key: &str, value: &str| {
            let mut all = std::collections::BTreeMap::from([
                ("allowed", "[]"),
                ("apt_history", r#""/x""#),
                ("apt_tools", "[]"),
                ("config_dirs", "[]"),
                ("full_hours", "1"),
                ("history_days", "1"),
                ("info_limit", "1"),
                ("manifests", r#""/x""#),
                ("records", r#""/x""#),
                ("state", r#""/x""#),
                ("textfile", r#""/x""#),
            ]);
            all.insert(key, value);
            let all: Vec<String> = all
                .iter()
                .map(|(key, value)| format!(r#""{key}": {value}"#))
                .collect();
            refused(&format!("{{{}}}", all.join(", ")), Config::load)
        };
        for (key, value, said) in [
            (
                "config_dirs",
                r#"["/etc", 5]"#,
                "config_dirs: 5 is not a text",
            ),
            (
                "data_conffiles",
                "[null]",
                "data_conffiles: None is not a text",
            ),
            ("apt_tools", "[true]", "apt_tools: True is not a text"),
            ("info_limit", "-1", "info_limit: -1 is below 0"),
            (
                "allowed",
                "[5]",
                "allowed: each entry needs an item pattern and a reason: 5",
            ),
        ] {
            assert_eq!(config(key, value), format!("CONFIG: {said}"));
        }
        // One this reader does not take: Python's lookahead.
        let said = config("apt_tools", r#"["x(?=y)"]"#);
        assert!(
            said.starts_with("CONFIG: apt_tools: 'x(?=y)' is no pattern: "),
            "{said}"
        );
    }
}
