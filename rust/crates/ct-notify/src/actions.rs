//! What the cluster's rules did to each person lately, kept for that person.
//!
//! A notice is a message they may miss or never get. The ledger keeps every action a notice is of,
//! however its delivery went, for the person to see where they work. It is their own record, never
//! a delivery: no measure waits on it.
//!
//! An action is a rule and the key of the notice. A notice tried again is the same action while its
//! key comes back within the time after which a state has cleared; the same key later is a new one.
//! The ledger is root's alone; its counts, for each person and rule, go to a textfile.

use std::collections::BTreeMap;
use std::fs;
use std::os::unix::fs::DirBuilderExt as _;
use std::path::{Path, PathBuf};

use ct_prom::textfile::{self, Series};
use ct_sys::exits::Failure;
use ct_sys::files;
use ct_sys::kept::{self, Reader};
use ct_text::json::{Map, Style, dumps, object};
use ct_text::{Json, number};

use crate::notices::CLEARED;

const SCHEMA: i64 = 1;
pub const COUNT: &str = "cluster_rule_actions";
pub const LAST: &str = "cluster_rule_action_last_seconds";
pub const WINDOW: &str = "cluster_rule_actions_window_seconds";
const DAY: i64 = 86400;
/// For a config that does not say how long an action is kept.
const DAYS: i64 = 7;

/// Each person's actions, an entry of the file each: what else one holds stays in it.
type People = BTreeMap<String, Vec<Map>>;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Ledger {
    pub path: PathBuf,
    pub textfile: PathBuf,
    /// The seconds an action is kept from its first time.
    pub window: i64,
}

impl Ledger {
    pub fn new(path: impl Into<PathBuf>, textfile: impl Into<PathBuf>, days: i64) -> Self {
        Ledger {
            path: path.into(),
            textfile: textfile.into(),
            window: days * DAY,
        }
    }

    /// The ledger a config names (`actions_file`, `actions_textfile`, `actions_days`).
    pub fn of(config: &Map) -> Option<Self> {
        let named = |key: &str| {
            config
                .get(key)
                .map(Json::text)
                .filter(|path| !path.is_empty())
        };
        let days = config.get("actions_days").and_then(Json::as_int);
        Some(Ledger::new(
            named("actions_file")?,
            named("actions_textfile")?,
            days.unwrap_or(DAYS),
        ))
    }

    /// Adds the actions of one notice to a login, (rule, key) each.
    pub fn add(&self, login: &str, events: &[(String, String)], now: f64) -> Result<(), Failure> {
        let _held = self.hold()?;
        let mut people = self.load()?;
        let mine = people.entry(login.to_owned()).or_default();
        let at = Json::Int(number::truncate(now));
        for (rule, key) in events {
            let same = mine.iter_mut().rev().find(|action| {
                let is = |name: &str, value: &str| {
                    action.get(name).and_then(Json::as_str) == Some(value)
                };
                is("rule", rule) && is("key", key) && time(action, "last") >= now - CLEARED
            });
            if let Some(action) = same {
                action.insert("last", at.clone());
            } else {
                mine.push(Map::from_iter([
                    ("rule", Json::from(rule.as_str())),
                    ("key", key.as_str().into()),
                    ("t", at.clone()),
                    ("last", at.clone()),
                ]));
            }
        }
        self.save(people, now)
    }

    /// Writes the ledger without what left the window, and its counts again: they follow the
    /// window without a new action, and fill a textfile directory a boot emptied.
    pub fn publish(&self, now: f64) -> Result<(), Failure> {
        let _held = self.hold()?;
        self.save(self.load()?, now)
    }

    /// The ledger to this process alone, in a directory open to nobody else: the lock is the first
    /// file in it, and would have one made with the default mode.
    fn hold(&self) -> Result<files::Held, Failure> {
        make_private(&self.path)?;
        files::alone(&self.path, "actions", files::COUNT_WAIT)
    }

    /// The people of the file; none of a missing one, of one that is damaged (set aside) and of a
    /// damaged entry. One that cannot be read is a failure, and is not written.
    fn load(&self) -> Result<People, Failure> {
        const WHO: &str = "actions";
        const THEN: &str = "starting afresh";
        let Some(data) = kept::read(&self.path, WHO, THEN, Reader::Holding)? else {
            return Ok(People::new());
        };
        let whole = |action: &&Map| {
            let has = |key: &&str| action.contains_key(key);
            ["rule", "key", "t", "last"].iter().all(has)
        };
        let Some(Json::Map(people)) = data.get("people") else {
            let why = "people is not an object";
            kept::damaged(&self.path, WHO, why, THEN, Reader::Holding)?;
            return Ok(People::new());
        };
        Ok(people
            .iter()
            .filter_map(|(login, actions)| {
                let Json::List(actions) = actions else {
                    return None;
                };
                let actions = actions.iter().filter_map(Json::as_map).filter(whole);
                Some((login.to_owned(), actions.cloned().collect()))
            })
            .collect())
    }

    fn save(&self, mut people: People, now: f64) -> Result<(), Failure> {
        let since = now - number::float(self.window);
        for actions in people.values_mut() {
            actions.retain(|action| time(action, "t") >= since);
        }
        people.retain(|_, actions| !actions.is_empty());
        let listed = people.iter().map(|(login, actions)| {
            let actions = actions.iter().cloned().map(Json::Map).collect();
            (login.as_str(), Json::List(actions))
        });
        let whole = object([
            ("schema", SCHEMA.into()),
            ("people", Json::Map(listed.collect())),
        ]);
        files::write_atomic(&self.path, &dumps(&whole, Style::default()), 0o600)?;
        files::write_textfile(&self.textfile, &counts(&people, self.window), None)
    }
}

/// Makes the directory of the ledger, for root alone where it makes one.
fn make_private(path: &Path) -> Result<(), Failure> {
    let whole = std::path::absolute(path).map_err(|error| Failure::file(path, error))?;
    let Some(directory) = whole.parent() else {
        return Ok(());
    };
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true).mode(0o700);
    builder
        .create(directory)
        .map_err(|error| Failure::file(directory, error))
}

fn time(action: &Map, key: &str) -> f64 {
    action.get(key).and_then(Json::as_float).unwrap_or(0.0)
}

/// How many actions of each rule each person has, and when the last one was first recorded.
fn counts(people: &People, window: i64) -> String {
    let mut counts: BTreeMap<Series, (i64, Json)> = BTreeMap::new();
    for (login, actions) in people {
        for action in actions {
            let rule = action.get("rule").map(Json::text).unwrap_or_default();
            let series = Series::new("", &[("user", login), ("rule", rule)]);
            let first = action.get("t").cloned().unwrap_or_default();
            let (count, last) = counts.entry(series).or_insert((0, Json::Int(0)));
            *count += 1;
            if first.as_float() > last.as_float() {
                *last = first;
            }
        }
    }
    let mut values = BTreeMap::new();
    for (Series { labels, .. }, (count, last)) in counts {
        let named = |name: &str| Series {
            name: name.to_owned(),
            labels: labels.clone(),
        };
        values.insert(named(COUNT), count.to_string());
        values.insert(named(LAST), last.repr());
    }
    format!("{WINDOW} {window}\n{}", textfile::render(&values))
}
