//! The runs of apt and dnf a person typed, by the package managers' own histories.

use std::collections::BTreeSet;
use std::fs::File;
use std::io::{self, Read as _};
use std::path::{Path, PathBuf};

use ct_sys::time;
use ct_text::text::{lines, partition, strip, words};
use flate2::read::MultiGzDecoder;
use regex::Regex;
use rusqlite::{Connection, OpenFlags};

use super::ends_with;
use crate::host::name_of;

/// How a tool's run is told from a person's.
#[derive(Debug, Clone, Default)]
pub(crate) struct Tools {
    /// What a tool's command line matches.
    pub(crate) patterns: Vec<Regex>,
    /// What the comment of deepops' own runs starts with; "" where no run is told by it.
    pub(crate) mark: String,
}

impl Tools {
    fn ran(&self, command: &str) -> bool {
        self.patterns
            .iter()
            .any(|pattern| pattern.is_match(command))
    }
}

fn read(path: &Path) -> io::Result<String> {
    let mut bytes = Vec::new();
    let file = File::open(path)?;
    if ends_with(path, ".gz") {
        MultiGzDecoder::new(file).read_to_end(&mut bytes)?;
    } else {
        io::BufReader::new(file).read_to_end(&mut bytes)?;
    }
    Ok(String::from_utf8_lossy(&bytes)
        .replace("\r\n", "\n")
        .replace('\r', "\n"))
}

/// The apt runs in the history files since a day ("YYYY-MM-DD") that no tool ran, as "DATE TIME
/// BY: COMMAND".
pub(crate) fn hand_apt(paths: &[PathBuf], since: &str, tools: &Tools) -> Vec<String> {
    let mut found = BTreeSet::new();
    // A log rotated away meanwhile, or cut short, has nothing to say.
    for text in paths.iter().filter_map(|path| read(path).ok()) {
        let mut run: Vec<(&str, &str)> = Vec::new();
        for line in lines(&text).into_iter().chain([""]) {
            if !strip(line).is_empty() {
                let (key, value) = partition(line, ": ");
                run.push((key, strip(value)));
                continue;
            }
            found.extend(by_hand(&std::mem::take(&mut run), since, tools));
        }
    }
    found.into_iter().collect()
}

fn by_hand(run: &[(&str, &str)], since: &str, tools: &Tools) -> Option<String> {
    let of = |name: &str| {
        run.iter()
            .rfind(|(key, _)| *key == name)
            .map(|(_, value)| *value)
    };
    let (when, command) = (of("Start-Date").unwrap_or_default(), of("Commandline")?);
    let day: String = when.chars().take(10).collect();
    if command.is_empty() || day.as_str() < since || tools.ran(command) {
        return None;
    }
    let (by, _) = partition(of("Requested-By").unwrap_or("root"), " (");
    Some(format!("{} {by}: {command}", words(when).join(" ")))
}

/// A run in dnf's history: when it began, who was logged in, and what was typed.
type Run = (Option<i64>, Option<i64>, Option<String>, Option<String>);

fn runs(path: &str) -> rusqlite::Result<Vec<Run>> {
    // Read-only: a run of dnf meanwhile goes on, and nothing is written beside the database.
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI;
    let database = Connection::open_with_flags(format!("file:{path}?mode=ro"), flags)?;
    let mut query = database.prepare("SELECT dt_begin, user_id, cmdline, comment FROM trans")?;
    let rows = query.query_map([], |row| {
        Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
    })?;
    rows.collect()
}

/// The login of a run, its number when no account has it; "(no login)" for the audit login uid
/// of a process outside any login session (-1, which is also written unsigned).
fn login(uid: Option<i64>) -> String {
    match uid {
        Some(uid) if uid >= 0 && uid != 0xFFFF_FFFF => name_of(uid),
        _ => "(no login)".to_owned(),
    }
}

/// The dnf runs of the history database since a day of the host's calendar that a person typed,
/// as "DATE TIME BY: COMMAND". dnf's command line keeps each run's arguments; its API (Ansible's
/// module, dnf-automatic) keeps none, so a run without one is a tool's.
pub(crate) fn hand_dnf(path: &str, since: &str, tools: &Tools) -> Vec<String> {
    if !Path::new(path).is_file() {
        return Vec::new();
    }
    let marked = format!("{}=", tools.mark);
    let typed = |(begin, uid, command, comment): Run| {
        let when = time::second(time::local(begin.unwrap_or(0)));
        let command = strip(command.as_deref().unwrap_or_default()).to_owned();
        let ours = !tools.mark.is_empty() && comment.is_some_and(|own| own.starts_with(&marked));
        let old = when.get(..10).unwrap_or_default() < since;
        let person = !command.is_empty() && !old && !ours && !tools.ran(&command);
        person.then(|| format!("{when} {}: dnf {command}", login(uid)))
    };
    // A database that cannot be read, or is no history, has no run to tell.
    let found: BTreeSet<String> = runs(path)
        .unwrap_or_default()
        .into_iter()
        .filter_map(typed)
        .collect();
    found.into_iter().collect()
}
