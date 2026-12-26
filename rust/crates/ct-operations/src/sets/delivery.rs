//! A set written to a destination.

use std::fs::{self, File};
use std::path::Path;
use std::time::Duration;

use ct_text::text::{lines, of_file, words};

use super::days::{dated, is_day, is_partial, to_remove};
use super::destination::{Destination, Kind, text};
use super::mounts::mounted;
use super::{Error, Producer, SUMS_FILE};

/// The dates a set is written for: its own, and the day the week's set is due from.
#[derive(Debug, Clone)]
pub(crate) struct Due {
    pub(crate) day: String,
    pub(crate) since: String,
}

/// Moves a producer's sets from where every producer wrote them before each had its own folder
/// into its folder: a dated set where that folder has none of its date, else removed (a newer
/// one of that day is there), and a partial one removed. A set is the producer's when every file
/// in it but its checksums is one of the names it writes; any other is left for its own
/// producer. A folder left empty goes.
pub(super) fn adopt_earlier(
    destination: &Destination,
    producer: &Producer,
    time: Duration,
) -> Result<(), Error> {
    let root = destination.root();
    let folder = root.join(producer.folder);
    for kind in Kind::ALL {
        let (old, new) = (root.join(kind.word()), folder.join(kind.word()));
        let mut own = Vec::new();
        for name in destination.listing(&old, time)? {
            if !is_day(&name) && !is_partial(&name) {
                continue;
            }
            let mut inside = destination.listing(&old.join(&name), time)?;
            inside.retain(|file| file != SUMS_FILE);
            let ours = |file: &String| producer.files.contains(&file.as_str());
            if !inside.is_empty() && inside.iter().all(ours) {
                own.push(name);
            }
        }
        if own.is_empty() {
            continue;
        }
        let made = ["mkdir", "-p", "-m", "0700", &text(&folder), &text(&new)];
        destination.run(&made, time)?;
        let there = destination.listing(&new, time)?;
        for name in own {
            let from = text(&old.join(&name));
            if is_day(&name) && !there.contains(&name) {
                destination.run(&["mv", "-T", "--", &from, &text(&new.join(&name))], time)?;
            } else {
                destination.run(&["rm", "-rf", "--", &from], time)?;
            }
        }
        // Empty now unless another producer's sets are still in it.
        let empty = "rm -d -- \"$1\" 2>/dev/null || :";
        destination.run(&["sh", "-c", empty, "sh", &text(&old)], time)?;
    }
    Ok(())
}

/// Writes a day's set to a destination: the daily one, and the weekly one on the day it is due
/// from or when the newest is older than that: a host down on that day makes it on its next run.
/// The bytes of the set.
///
/// `wanted` are the files of the set the destination gets, in `staging` with their checksums.
pub(crate) fn deliver(
    destination: &Destination,
    producer: &Producer,
    staging: &Path,
    wanted: &[&str],
    due: &Due,
    time: Duration,
) -> Result<u64, Error> {
    let sums = wanted_sums(staging, wanted)?;
    mounted(&destination.path, time)?;
    adopt_earlier(destination, producer, time)?;
    let root = destination.root().join(producer.folder);
    let have = destination.listing(&root.join(Kind::Weekly.word()), time)?;
    let newest = dated(&have).last().copied().unwrap_or(&due.since);
    let weekly = due.day == due.since || newest < due.since.as_str();
    let set = Set {
        destination,
        staging,
        wanted,
        sums: &sums,
        time,
    };
    set.write(&root, Kind::Daily, &due.day)?;
    if weekly {
        set.write(&root, Kind::Weekly, &due.day)?;
    }
    let size = |name: &&str| {
        let path = staging.join(name);
        fs::metadata(&path)
            .map(|file| file.len())
            .map_err(|error| Error::file(&path, error))
    };
    wanted.iter().map(size).sum()
}

/// The lines of the staged checksums that are of the files wanted.
fn wanted_sums(staging: &Path, wanted: &[&str]) -> Result<String, Error> {
    let path = staging.join(SUMS_FILE);
    let sums = fs::read(&path).map_err(|error| Error::file(&path, error))?;
    let sums = of_file(sums).map_err(|error| Error::Said(error.to_string()))?;
    Ok(lines(&sums)
        .into_iter()
        .filter(|line| words(line).last().is_some_and(|name| wanted.contains(name)))
        .flat_map(|line| [line, "\n"])
        .collect())
}

/// A set on its way to one destination.
struct Set<'a> {
    destination: &'a Destination,
    staging: &'a Path,
    wanted: &'a [&'a str],
    sums: &'a str,
    time: Duration,
}

impl Set<'_> {
    fn write(&self, root: &Path, kind: Kind, day: &str) -> Result<(), Error> {
        let (destination, time) = (self.destination, self.time);
        let base = root.join(kind.word());
        let (partial, whole) = (base.join(format!(".{day}.partial")), base.join(day));
        let remove = |path: &Path| destination.run(&["rm", "-rf", "--", &text(path)], time);
        remove(&partial)?;
        let (root, listed, unfinished) = (text(root), text(&base), text(&partial));
        let made = ["mkdir", "-p", "-m", "0700", &root, &listed, &unfinished];
        destination.run(&made, time)?;
        let into = |name: &str| {
            let path = text(&partial.join(name));
            let write = ["sh", "-c", "umask 077 && cat > \"$1\"", "sh", &path];
            destination.call(&write, time).inherit()
        };
        for name in self.wanted {
            let path = self.staging.join(name);
            let file = File::open(&path).map_err(|error| Error::file(&path, error))?;
            into(name).input_file(file).check()?;
        }
        into(SUMS_FILE).input(self.sums).check()?;
        // Complete: it takes the dated name (a rerun the same day replaces that set).
        remove(&whole)?;
        destination.run(&["mv", "-T", "--", &unfinished, &text(&whole)], time)?;
        // Listed as the owner: on a root_squash export root cannot read the 0700 directory.
        let names = destination.said(&["ls", "-1A", &listed], time)?;
        for old in to_remove(&words(&names), destination.keeps(kind)) {
            remove(&base.join(old))?;
        }
        Ok(())
    }
}
