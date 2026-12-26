//! What the playbook asks for: the numbers of the roster, and where the record goes.

use std::path::PathBuf;

use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use ct_text::text::repr;

const KEYS: Keys<'static> = Keys {
    needed: &[
        ("people", Kind::Map),
        ("subids", Kind::Map),
        ("record", Kind::Text),
    ],
    optional: &[
        ("workers", Kind::Whole),
        ("uid_dirs", Kind::List),
        ("groups", Kind::Map),
    ],
    retired: &[],
};
/// Threads for each filesystem.
const WORKERS: usize = 16;
/// Stands for the number in a directory's name.
pub(super) const UID: &str = "{uid}";

/// The numbers the roster gives a person.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Person {
    pub(super) uid: u32,
    pub(super) gid: u32,
}

/// A person's range of subordinate IDs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Range {
    pub(super) start: u32,
    pub(super) count: u32,
}

pub(super) struct Config {
    pub(super) people: Vec<(String, Person)>,
    pub(super) subids: Vec<(String, Range)>,
    /// Other local groups moved too: one made by hand that holds a number a person gets.
    pub(super) groups: Vec<(String, u32)>,
    pub(super) record: PathBuf,
    pub(super) workers: usize,
    /// Paths with [`UID`] in the last name: enroot's and Podman's directories, one a person.
    pub(super) uid_dirs: Vec<String>,
}

/// A number an account, a group or a range can have; `true` is 1 to Python, and so here.
fn identifier(value: &Json) -> Option<u32> {
    let number = match value {
        Json::Bool(on) => i64::from(*on),
        other => other.as_int()?,
    };
    // The last one means "leave it" to chown.
    u32::try_from(number).ok().filter(|&n| n != u32::MAX)
}

/// Each entry of a map as `read` gives it, or the keys of those it cannot read.
fn each<T>(
    map: &Map,
    read: impl Fn(&str, &Json) -> Option<T>,
) -> Result<Vec<(String, T)>, Vec<String>> {
    let mut found = Vec::new();
    let mut bad = Vec::new();
    for (key, value) in map {
        match read(key, value) {
            Some(value) => found.push((key.to_owned(), value)),
            None => bad.push(key.to_owned()),
        }
    }
    if bad.is_empty() { Ok(found) } else { Err(bad) }
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let map = require(path, KEYS)?;
        let refused = |what: String| Failure::CannotRun(format!("{path}: {what}"));
        let empty = Map::new();
        let inner = |key: &str| map.get(key).and_then(Json::as_map).unwrap_or(&empty);
        let pair = |value: &Json, first: &str, second: &str| {
            let second = identifier(value.get(second));
            identifier(value.get(first)).zip(second)
        };
        let numbers = |key: &str, fields: &str, bad: Vec<String>| {
            let bad = Json::from(bad).repr();
            refused(format!("{key}: each a {{{fields}}} of numbers: {bad}"))
        };
        let people = each(inner("people"), |_, value| {
            pair(value, "uid", "gid").map(|(uid, gid)| Person { uid, gid })
        })
        .map_err(|bad| numbers("people", "uid, gid", bad))?;
        let subids = each(inner("subids"), |_, value| {
            pair(value, "start", "count").map(|(start, count)| Range { start, count })
        })
        .map_err(|bad| numbers("subids", "start, count", bad))?;
        let record = map.get("record").map_or("", Json::text);
        if !record.starts_with('/') {
            let record = repr(record);
            return Err(refused(format!("record: an absolute path: {record}")));
        }
        let groups = each(inner("groups"), |name, value| {
            identifier(value).filter(|_| !inner("people").contains_key(name))
        })
        .map_err(|mut bad| {
            bad.sort_unstable();
            let bad = Json::from(bad).repr();
            refused(format!(
                "groups: a GID each, of groups no person's own: {bad}"
            ))
        })?;
        let listed = map.get("uid_dirs").map_or(&[][..], Json::items);
        let named = |path: &&str| {
            let last = path.rsplit('/').next().unwrap_or_default();
            path.starts_with('/') && last.contains(UID)
        };
        let wrong = |item: &&Json| !item.as_str().is_some_and(|path| named(&path));
        let bad: Vec<Json> = listed.iter().filter(wrong).cloned().collect();
        if !bad.is_empty() {
            let bad = Json::List(bad).repr();
            return Err(refused(format!(
                "uid_dirs: absolute paths with {{uid}} in the last name: {bad}"
            )));
        }
        let workers = map.get("workers").and_then(Json::as_int);
        Ok(Config {
            people,
            subids,
            groups,
            record: record.into(),
            workers: workers
                .and_then(|n| usize::try_from(n).ok())
                .unwrap_or(WORKERS),
            uid_dirs: listed.iter().map(|item| item.text().to_owned()).collect(),
        })
    }
}
