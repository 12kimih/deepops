//! The newest set of a destination, read back and checked.

use std::fs::File;
use std::path::Path;
use std::time::Duration;

use ct_text::chars::is_space;
use ct_text::text::{lines, repr, strip, words};
use indexmap::IndexMap;

use super::days::dated;
use super::delivery::adopt_earlier;
use super::destination::{Destination, Kind, text};
use super::mounts::mounted;
use super::{Error, Producer, SUMS_FILE, sha256};

/// How much of a malformed line is shown.
const SHOWN: usize = 80;

/// The set that was fetched, and what is wrong with it.
#[derive(Debug)]
pub(crate) struct Fetched {
    /// Its path at the destination.
    pub(crate) from: String,
    pub(crate) problems: Vec<String>,
}

/// Copies a destination's newest daily set of a producer into a directory, read as the
/// destination's owner. `required` are the files a set must list. The producer's sets from
/// before its folder are moved into it first, so a test before the next backup finds them.
pub(crate) fn fetch_newest(
    destination: &Destination,
    producer: &Producer,
    required: &[&str],
    into: &Path,
    time: Duration,
) -> Result<Fetched, Error> {
    mounted(&destination.path, time)?;
    adopt_earlier(destination, producer, time)?;
    let daily = destination
        .root()
        .join(producer.folder)
        .join(Kind::Daily.word());
    let names = destination.said(&["ls", "-1A", &text(&daily)], time)?;
    let names = words(&names);
    let Some(newest) = dated(&names).last().map(|day| daily.join(day)) else {
        return Err(Error::Said(format!("{}: no backup to test", text(&daily))));
    };
    let sums = destination.said(&["cat", &text(&newest.join(SUMS_FILE))], time)?;
    let (listed, mut problems) = read_sums(&sums);
    let missing = required
        .iter()
        .filter(|name| !listed.contains_key(**name))
        .map(|name| format!("{name}: not in {SUMS_FILE}"));
    problems.extend(missing);
    // Only the names this program writes: the file is read from a destination another account
    // can write, and a name is a path root writes to here.
    let unexpected = listed
        .keys()
        .filter(|name| !producer.files.contains(name))
        .map(|name| format!("{SUMS_FILE}: unexpected entry {}", repr(name)));
    problems.extend(unexpected);
    let from = text(&newest);
    if !problems.is_empty() {
        return Ok(Fetched { from, problems });
    }
    for (name, digest) in listed {
        let path = into.join(name);
        let file = File::create(&path).map_err(|error| Error::file(&path, error))?;
        destination
            .call(&["cat", &text(&newest.join(name))], time)
            .output_file(file)
            .check()?;
        if sha256(&path)? != digest {
            problems.push(format!("{name}: checksum mismatch"));
        }
    }
    Ok(Fetched { from, problems })
}

/// The checksum of each name of a list, and its lines that are neither. The list is written
/// where another account can write: what is wrong with it is reported, never trusted.
fn read_sums(sums: &str) -> (IndexMap<&str, &str>, Vec<String>) {
    let (mut listed, mut problems) = (IndexMap::new(), Vec::new());
    for line in lines(sums) {
        let start = line.trim_start_matches(is_space);
        match start.split_once(is_space) {
            Some((digest, rest)) if !strip(rest).is_empty() => {
                listed.insert(rest.trim_start_matches(is_space), digest);
            }
            _ if start.is_empty() => {}
            _ => {
                let shown: String = line.chars().take(SHOWN).collect();
                problems.push(format!("{SUMS_FILE}: malformed line {}", repr(&shown)));
            }
        }
    }
    (listed, problems)
}
