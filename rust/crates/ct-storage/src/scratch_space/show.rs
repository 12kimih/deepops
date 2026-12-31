//! What a person sees of the cleanup, and what the message after a run tells them of it.

use std::collections::BTreeMap;
use std::time::Duration;

use ct_site::enforcement::Mode;
use ct_sys::proc::{Call, Error as ProcError};
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::number::{float, parse_float, parse_int, truncate};
use ct_text::text::{lines, partition, repr, strip, words};
use ct_walk::Clock;

use super::lists::{NO_DATE, escape, unescape};
use super::tree::{Entry, Kind};
use super::{DAY, REMOVED, SERVICE, read_record};
use crate::amount::Amount;
use crate::bot_serve::{client_argv, joined};
use crate::fault::Error;
use crate::names;

/// The stale days of a list whose header says none.
const STALE_DAYS: i64 = 60;
/// How long a cleanup's host may take to answer.
const TIMEOUT: u64 = 30;

/// An entry of a list file; a path ending in / is a folder of so many files.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Row {
    /// Its removal date as written, "-" for none.
    date: String,
    bytes: i64,
    files: i64,
    path: String,
}

fn whole(text: &str) -> Result<i64, Error> {
    parse_int(text).ok_or_else(|| {
        Error::Broken(format!(
            "invalid literal for int() with base 10: {}",
            repr(text)
        ))
    })
}

/// The entry of a line; None for a comment.
fn row(line: &str) -> Result<Option<Row>, Error> {
    if line.starts_with('#') {
        return Ok(None);
    }
    let parts: Vec<&str> = line.trim_end_matches('\n').splitn(4, '\t').collect();
    let &[date, bytes, files, path] = parts.as_slice() else {
        return Ok(None);
    };
    Ok(Some(Row {
        date: date.to_owned(),
        bytes: whole(bytes)?,
        files: whole(files)?,
        path: unescape(path),
    }))
}

/// A list file as read: what its header says of the cleanup, its first entries, and how many
/// entries, files and bytes all of it holds.
#[derive(Debug, Clone, Default)]
struct List {
    /// The header's words. The file is its owner's, who may have changed them.
    settings: BTreeMap<String, String>,
    rows: Vec<Row>,
    count: usize,
    all: Amount,
}

fn read_list(text: &str, top: Option<usize>) -> Result<List, Error> {
    let mut list = List::default();
    for line in text.split_inclusive('\n') {
        let Some(comment) = line.strip_prefix('#') else {
            let Some(row) = row(line)? else { continue };
            list.count += 1;
            list.all.add(row.files, row.bytes);
            if top.is_none_or(|top| list.rows.len() < top) {
                list.rows.push(row);
            }
            continue;
        };
        for word in words(comment) {
            let (name, value) = partition(word, "=");
            if word.contains('=') && matches!(name, "stale_days" | "mode" | "clock" | "above_fill")
            {
                list.settings.insert(name.to_owned(), value.to_owned());
            }
        }
    }
    Ok(list)
}

/// What an entry of a person's list is now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fate {
    /// It goes on its date.
    Goes(String),
    /// It has no date.
    Listed,
    /// It was used since the list was written, on this day.
    Spared(String),
    /// It is no longer there.
    Gone,
}

/// An entry of a person's list, its path as they read it: on one line, a byte that is no text
/// as `\xNN`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unused {
    pub path: String,
    pub bytes: i64,
    pub files: i64,
    pub state: Fate,
    /// Its removal date.
    pub date: Option<String>,
}

/// What of a person's the cleanup of a scratch space has listed.
#[derive(Debug, Clone, PartialEq)]
pub struct Listed {
    pub stale_days: i64,
    /// The fill over which dates are given.
    pub above_fill: Option<f64>,
    /// False while the cleanup only reports.
    pub removes: bool,
    /// How many entries, files and bytes all of it holds.
    pub count: usize,
    pub files: i64,
    pub bytes: i64,
    /// The first of them.
    pub entries: Vec<Unused>,
}

impl Unused {
    fn to_json(&self) -> Json {
        let mut fields = Map::new();
        fields.insert("path", self.path.as_str().into());
        fields.insert("bytes", self.bytes.into());
        fields.insert("files", self.files.into());
        let state = match &self.state {
            Fate::Goes(_) => "goes",
            Fate::Listed => "listed",
            Fate::Spared(_) => "spared",
            Fate::Gone => "gone",
        };
        fields.insert("state", state.into());
        fields.insert("date", self.date.as_deref().into());
        if let Fate::Spared(used) = &self.state {
            fields.insert("used", used.as_str().into());
        }
        Json::Map(fields)
    }
}

impl Listed {
    /// The list as the keys of --json.
    pub fn figures(&self) -> Map {
        let mut fields = Map::new();
        fields.insert("stale_days", self.stale_days.into());
        fields.insert("above_fill", self.above_fill.into());
        fields.insert("removes", self.removes.into());
        fields.insert("count", number(self.count).into());
        fields.insert("files", self.files.into());
        fields.insert("bytes", self.bytes.into());
        let entries = self.entries.iter().map(Unused::to_json);
        fields.insert("entries", Json::List(entries.collect()));
        fields
    }
}

fn number(count: usize) -> i64 {
    i64::try_from(count).unwrap_or(i64::MAX)
}

/// What of a person's the cleanup has listed, each entry looked at again: a file by the list's
/// clock, a folder by its own change (a file used deep in it shows at the next run). With `top`
/// only so many entries are looked at. None where nothing is listed.
pub fn listed(
    root: &str,
    login: &str,
    now: f64,
    list_name: &str,
    top: Option<usize>,
) -> Result<Option<Listed>, Error> {
    let path = joined(&joined(root, login), list_name);
    let bytes = match std::fs::read(names::path(&path)) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(Error::at(&path, error)),
    };
    let text = names::text(std::os::unix::ffi::OsStrExt::from_bytes(bytes.as_slice()));
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let list = read_list(&text, top)?;
    let said = |name: &str| list.settings.get(name).map(String::as_str);
    let stale_days = said("stale_days")
        .map_or(Ok(0), whole)
        .map(|days| if days == 0 { STALE_DAYS } else { days })?;
    let clock = if said("clock") == Some("modification") {
        Clock::Modification
    } else {
        Clock::Access
    };
    let cutoff = now - float(stale_days) * DAY;
    let entries = list.rows.iter().map(|row| {
        let folder = row.path.ends_with('/');
        let date = (row.date != NO_DATE).then(|| row.date.clone());
        let state = match Entry::at(row.path.trim_end_matches('/')) {
            Err(_) => Fate::Gone,
            Ok(entry) => {
                let used = used(&entry, folder, clock);
                if used >= cutoff {
                    Fate::Spared(time::day(time::local(truncate(used.floor()))))
                } else {
                    date.clone().map_or(Fate::Listed, Fate::Goes)
                }
            }
        };
        Unused {
            path: names::shown(&escape(&row.path)),
            bytes: row.bytes,
            files: row.files,
            state,
            date,
        }
    });
    Ok(Some(Listed {
        stale_days,
        // A word its owner changed is no level.
        above_fill: said("above_fill")
            .and_then(parse_float)
            .filter(|level| *level != 0.0),
        removes: said("mode").is_none_or(|mode| mode == Mode::Enforce.to_string()),
        count: list.count,
        files: list.all.files,
        bytes: list.all.bytes,
        entries: entries.collect(),
    }))
}

/// When an entry of a list was last used: a folder by its own change, whatever stands there now.
fn used(entry: &Entry, folder: bool, clock: Clock) -> f64 {
    if folder || entry.kind() == Kind::Directory && clock == Clock::Modification {
        entry.used(Clock::Modification)
    } else {
        entry.used(clock)
    }
}

/// A unit a run removed of a person.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unit {
    pub part: String,
    pub bytes: i64,
    pub files: i64,
}

/// A person's units in the record of the run at a time, the largest first; None when it is of
/// another run, or no record.
pub fn removed_units(record: &Json, user: &str, at: f64) -> Option<Vec<Unit>> {
    let run = record.get("at").as_float()?;
    if run < float(truncate(at)) || run > float(truncate(at)) {
        return None;
    }
    let mut units = Vec::new();
    for row in record.dig(&["people", user]).items() {
        let [part, bytes, files] = row.items() else {
            return None;
        };
        let figure = |value: &Json| match value {
            Json::Int(n) => Some(*n),
            Json::Float(f) => Some(truncate(*f)),
            Json::Str(text) => parse_int(text),
            _ => None,
        };
        units.push(Unit {
            part: part.as_str().map_or_else(|| part.repr(), str::to_owned),
            bytes: figure(bytes)?,
            files: figure(files)?,
        });
    }
    units.sort_by(|a, b| b.bytes.cmp(&a.bytes).then_with(|| a.part.cmp(&b.part)));
    Some(units)
}

/// The record of the last run on a host, as the report's config says it is reached: read here
/// where the host has no address, else asked of its dispatcher over the key.
pub fn removed_record(reached: &Json, host: &str) -> Result<Json, Error> {
    let Some(address) = reached.get("hosts").find(host) else {
        return Err(Error::Broken(format!(
            "{host} is no scratch host the report knows"
        )));
    };
    let setting = |name: &str| reached.get(name).text();
    let address = address.text();
    if address.is_empty() {
        let path = setting("record");
        let record = read_record(&names::path(path), path)?;
        return match record {
            None => Ok(json::object([])),
            Some(record @ Json::Map(_)) => Ok(record),
            Some(_) => Err(Error::Broken(format!("{path} holds no record"))),
        };
    }
    let argv = client_argv(
        address,
        setting("key"),
        setting("user"),
        setting("known_hosts"),
        &format!("{SERVICE} {REMOVED}"),
    );
    let failed = |why: String| Error::unnamed(std::io::Error::other(why));
    let done = match Call::new(argv, Duration::from_secs(TIMEOUT)).run() {
        Ok(done) => done,
        Err(ProcError::Timeout(_)) => {
            return Err(failed(format!("{host} did not answer within {TIMEOUT} s")));
        }
        Err(error) => return Err(failed(error.to_string())),
    };
    if done.status != 0 {
        let said = lines(&done.stderr)
            .into_iter()
            .rfind(|line| !strip(line).is_empty());
        let why = said.map_or_else(
            || format!("exit {}", done.status),
            |line| strip(line).chars().take(200).collect(),
        );
        return Err(failed(format!("{host}: {why}")));
    }
    let record = json::parse(&done.stdout).map_err(|error| Error::Broken(error.to_string()))?;
    if record.as_map().is_some() {
        return Ok(record);
    }
    let said: String = strip(&done.stdout).chars().take(80).collect();
    Err(Error::Broken(format!(
        "{host} answered no record: {}",
        repr(&said)
    )))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_units_are_those_of_the_metrics_run_or_none() {
        let record = json::parse(
            r#"{"at": 5, "people": {"alice": [["/s/alice/b/", 5, 1], ["/s/alice/a/", 9, 2]], "bob": [["x"]]}}"#,
        )
        .unwrap();
        let parts = |user, at| {
            let units = removed_units(&record, user, at)?;
            Some(
                units
                    .into_iter()
                    .map(|u| (u.part, u.bytes))
                    .collect::<Vec<_>>(),
            )
        };
        let expected = vec![("/s/alice/a/".to_owned(), 9), ("/s/alice/b/".to_owned(), 5)];
        assert_eq!(parts("alice", 5.0), Some(expected));
        assert_eq!(parts("carol", 5.0), Some(Vec::new()));
        assert_eq!(parts("alice", 6.0), None);
        assert_eq!(parts("bob", 5.0), None);
        assert_eq!(removed_units(&Json::Null, "alice", 5.0), None);
    }

    #[test]
    fn a_list_reads_back_its_header_and_entries() {
        let text = "# x\n# stale_days=30 grace_days=2 mode=report other=1\n2026-01-02\t5\t1\t/s/a\\tb\n-\t7\t2\t/s/d/\nshort\n";
        let list = read_list(text, None).unwrap();
        assert_eq!(list.settings["stale_days"], "30");
        assert_eq!(list.settings["mode"], "report");
        let paths: Vec<&str> = list.rows.iter().map(|row| row.path.as_str()).collect();
        assert_eq!(paths, ["/s/a\tb", "/s/d/"]);
        let list = read_list(text, Some(1)).unwrap();
        assert_eq!((list.rows.len(), list.count), (1, 2));
        assert_eq!((list.all.files, list.all.bytes), (3, 12));
        // The list is its owner's, who may write any figure into it.
        let largest = format!("-\t{0}\t{0}\t/a\n-\t{0}\t{0}\t/b\n", i64::MAX);
        let all = read_list(&largest, Some(1)).unwrap().all;
        assert_eq!((all.files, all.bytes), (i64::MAX, i64::MAX));
    }
}
