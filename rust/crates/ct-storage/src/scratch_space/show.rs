//! What a person sees of the cleanup, and what the message after a run tells them of it.

use std::collections::BTreeMap;
use std::time::Duration;

use ct_site::enforcement::Mode;
use ct_sys::proc::{Call, Error as ProcError};
use ct_sys::time;
use ct_term::measure::size;
use ct_text::Json;
use ct_text::json;
use ct_text::number::{float, general, grouped, parse_float, parse_int, truncate};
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

/// The entry of a line; None for a comment.
fn row(line: &str) -> Result<Option<Row>, Error> {
    if line.starts_with('#') {
        return Ok(None);
    }
    let parts: Vec<&str> = line.trim_end_matches('\n').splitn(4, '\t').collect();
    let &[date, bytes, files, path] = parts.as_slice() else {
        return Ok(None);
    };
    let figure = |text: &str| {
        parse_int(text).ok_or_else(|| {
            Error::Broken(format!(
                "invalid literal for int() with base 10: {}",
                repr(text)
            ))
        })
    };
    Ok(Some(Row {
        date: date.to_owned(),
        bytes: figure(bytes)?,
        files: figure(files)?,
        path: unescape(path),
    }))
}

/// A list file as read: what its header says of the cleanup, and its entries.
#[derive(Debug, Clone, Default)]
struct List {
    stale_days: Option<i64>,
    /// The header's words. The file is its owner's, who may have changed them.
    settings: BTreeMap<String, String>,
    rows: Vec<Row>,
}

fn read_list(text: &str) -> Result<List, Error> {
    let mut list = List::default();
    for line in lines(text) {
        let Some(comment) = line.strip_prefix('#') else {
            list.rows.extend(row(line)?);
            continue;
        };
        for word in words(comment) {
            let (name, value) = partition(word, "=");
            if !word.contains('=')
                || !matches!(name, "stale_days" | "mode" | "clock" | "above_fill")
            {
                continue;
            }
            list.settings.insert(name.to_owned(), value.to_owned());
            if name == "stale_days" {
                list.stale_days = Some(parse_int(value).ok_or_else(|| {
                    Error::Broken(format!(
                        "invalid literal for int() with base 10: {}",
                        repr(value)
                    ))
                })?);
            }
        }
    }
    Ok(list)
}

/// The text a person is shown, in which a name's odd bytes are kept.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Shown(String);

impl Shown {
    /// The text as it goes to a terminal or a file, each name as its own bytes.
    pub fn bytes(&self) -> Vec<u8> {
        names::bytes(&self.0)
    }
}

/// The entries of a list that is cut after so many, and the files and bytes of all of it where
/// some are not shown.
fn cut(text: &str, top: usize) -> Result<(List, Option<Amount>), Error> {
    let (mut head, mut shown, mut rest) = (String::new(), 0, text);
    // One line at least, as reading them one by one takes one before it counts.
    while !rest.is_empty() {
        let end = rest.find('\n').map_or(rest.len(), |at| at + 1);
        let (line, tail) = rest.split_at(end);
        head.push_str(line);
        rest = tail;
        shown += usize::from(!line.starts_with('#'));
        if shown >= top {
            break;
        }
    }
    let list = read_list(&head)?;
    let mut all = Amount::default();
    for line in rest.split_inclusive('\n') {
        if let Some(row) = row(line)? {
            all.add(row.files, row.bytes);
        }
    }
    if all.files == 0 {
        return Ok((list, None));
    }
    for row in &list.rows {
        all.add(row.files, row.bytes);
    }
    Ok((list, Some(all)))
}

/// What of a person's is due to go, each entry looked at again: a file by the list's clock, a
/// folder by its own change (a file used deep in it shows at the next run). With `top` only so
/// many entries are looked at and listed.
pub fn show(
    root: &str,
    login: &str,
    now: f64,
    list_name: &str,
    top: Option<usize>,
) -> Result<Shown, Error> {
    let path = joined(&joined(root, login), list_name);
    let bytes = match std::fs::read(names::path(&path)) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return Ok(Shown(format!(
                "Nothing of yours on {root} is due for removal.\n"
            )));
        }
        Err(error) => return Err(Error::at(&path, error)),
    };
    let text = names::text(std::os::unix::ffi::OsStrExt::from_bytes(bytes.as_slice()));
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let (list, listed) = match top {
        None => (read_list(&text)?, None),
        Some(top) => cut(&text, top)?,
    };
    let stale = list
        .stale_days
        .filter(|&days| days != 0)
        .unwrap_or(STALE_DAYS);
    let said = |name: &str| list.settings.get(name).map(String::as_str);
    let clock = if said("clock") == Some("modification") {
        Clock::Modification
    } else {
        Clock::Access
    };
    let enforce = Mode::Enforce.to_string();
    let mode = said("mode").unwrap_or(&enforce);
    let acts = mode == enforce;
    let cutoff = now - float(stale) * DAY;
    let (mut due, mut open, mut spared) = (Amount::default(), Amount::default(), 0_usize);
    let mut table = Vec::with_capacity(list.rows.len());
    for row in &list.rows {
        let folder = row.path.ends_with('/');
        let status = match Entry::at(row.path.trim_end_matches('/')) {
            Err(_) => "gone".to_owned(),
            Ok(entry) => {
                let used = used(&entry, folder, clock);
                if used >= cutoff {
                    spared += 1;
                    let day = time::day(time::local(truncate(used.floor())));
                    format!("spared (used {day})")
                } else if row.date == NO_DATE {
                    open.add(row.files, row.bytes);
                    "listed, no date".to_owned()
                } else {
                    due.add(row.files, row.bytes);
                    let goes = if acts { "goes" } else { "would go" };
                    format!("{goes} {}", row.date)
                }
            }
        };
        table.push(format!(
            "{status:<26} {:>8} {:>9}  {}",
            size(float(row.bytes)),
            grouped(row.files),
            escape(&row.path)
        ));
    }
    let mut whole =
        " A folder (ending in /) goes whole, and using any file in it keeps it whole.".to_owned();
    // A word its owner changed is no level.
    let level = said("above_fill").and_then(parse_float);
    if let Some(level) = level.filter(|&level| level != 0.0) {
        let more = format!(
            " While {root} is over {}% full the files unused longest get a date, and you a DM; without a date nothing goes.",
            general(100.0 * level, 6)
        );
        whole.push_str(&more);
    }
    if !acts {
        let more = format!(
            " The cleanup is on {mode}: nothing is removed; each date is when it would go."
        );
        whole.push_str(&more);
    }
    let head = match listed {
        None => format!(
            "Files of yours on {root} unused for {stale} days: each with a date goes then unless you use it (read or write) before. {} due ({}), {} without a date ({}), {spared} spared since the list was written.{whole}",
            grouped(due.files),
            size(float(due.bytes)),
            grouped(open.files),
            size(float(open.bytes)),
        ),
        Some(all) => format!(
            "Files of yours on {root} unused for {stale} days: {} listed ({}), each with a date going then unless you use it (read or write) before.{whole} The first {} entries:",
            grouped(all.files),
            size(float(all.bytes)),
            list.rows.len()
        ),
    };
    let columns = format!("{:<26} {:>8} {:>9}  PATH", "STATUS", "SIZE", "FILES");
    let all = [vec![head, String::new(), columns], table].concat();
    Ok(Shown(all.join("\n") + "\n"))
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
        let list = read_list(text).unwrap();
        assert_eq!(list.stale_days, Some(30));
        assert_eq!(list.settings["mode"], "report");
        let paths: Vec<&str> = list.rows.iter().map(|row| row.path.as_str()).collect();
        assert_eq!(paths, ["/s/a\tb", "/s/d/"]);
        let (list, all) = cut(text, 1).unwrap();
        assert_eq!(
            (list.rows.len(), all),
            (
                1,
                Some(Amount {
                    files: 3,
                    bytes: 12
                })
            )
        );
        // The list is its owner's, who may write any figure into it.
        let largest = format!("-\t{0}\t{0}\t/a\n-\t{0}\t{0}\t/b\n", i64::MAX);
        let (_, all) = cut(&largest, 1).unwrap();
        assert_eq!(
            all.map(|all| (all.files, all.bytes)),
            Some((i64::MAX, i64::MAX))
        );
    }
}
