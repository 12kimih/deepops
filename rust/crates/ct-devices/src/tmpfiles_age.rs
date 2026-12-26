//! How far back each age rule of a tmpfiles.d file lets its directory reach.
//!
//! A rule that silently removes nothing is seen only when the disk fills. This measures each the
//! way systemd-tmpfiles judges it (`dir_cleanup` of src/tmpfiles/tmpfiles.c, 255): entries on
//! the rule directory's own filesystem, an entry kept while any of its age-by times is newer
//! than the cutoff, a directory removed once empty, "~" keeping the first level, sticky files,
//! sockets and devices passed over. The time of birth is not read: it is never later than that
//! of the change, so it counts only where a rule names it without the change.

use std::collections::HashSet;
use std::env;
use std::ffi::OsString;
use std::fs::{self, Metadata};
use std::io;
use std::os::unix::fs::{FileTypeExt as _, MetadataExt as _};
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;
use ct_sys::mounts::{MOUNTINFO, Table};
use ct_sys::shares;
use ct_text::number::{float, truncate};
use ct_text::text::{lines, of_file, repr, words};
use ct_walk::{matching, names, open_directory};

use crate::said::died;
use crate::values::Values;

/// The lines whose age cleans (tmpfiles.d(5)); x and X keep paths from being cleaned.
const CLEANING: [&str; 7] = ["d", "D", "e", "v", "q", "Q", "C"];
/// A tree past so many entries is measured over the first of them.
const BUDGET: usize = 100_000;
/// The sticky bit of a mode.
const STICKY: u32 = 0o1000;

/// Which of an entry's times count for its age.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Times {
    access: bool,
    change: bool,
    modification: bool,
}

impl Times {
    fn named(letters: &str) -> Self {
        Times {
            access: letters.contains('a'),
            change: letters.contains('c'),
            modification: letters.contains('m'),
        }
    }

    /// The newest of the times that count; None where none does.
    fn newest(self, entry: &Metadata) -> Option<f64> {
        let at = |seconds, nanoseconds| float(seconds) + float(nanoseconds) * 1e-9;
        let times = [
            (self.access, at(entry.atime(), entry.atime_nsec())),
            (self.change, at(entry.ctime(), entry.ctime_nsec())),
            (self.modification, at(entry.mtime(), entry.mtime_nsec())),
        ];
        let counted = times.into_iter().filter(|(counts, _)| *counts);
        counted.map(|(_, time)| time).reduce(f64::max)
    }
}

/// A line of a tmpfiles.d file that cleans by age.
#[derive(Debug, Clone, PartialEq)]
struct Rule {
    path: String,
    /// In seconds.
    age: f64,
    keep_first: bool,
    files: Times,
    directories: Times,
}

/// The series of every age rule in the files, by its path; an error in words for an age that is
/// none.
pub(crate) fn measure(name: &str, paths: Vec<PathBuf>, values: &mut Values) -> Result<(), Failure> {
    let mut paths = paths;
    paths.sort();
    for path in paths {
        // A file that went, or may not be read, has no rule to measure.
        let Ok(bytes) = fs::read(&path) else {
            continue;
        };
        let text = of_file(bytes).map_err(|error| died(name, &error.to_string()))?;
        for rule in rules(&text).map_err(|why| died(name, &why))? {
            let own = [("path", rule.path.as_str())];
            values.put("deepops_tmpfiles_age_seconds", &own, truncate(rule.age));
            if let Some(oldest) = oldest(&rule, BUDGET)? {
                values.put("tmpfiles_entries_since_seconds", &own, truncate(oldest));
            }
        }
    }
    Ok(())
}

/// The paths of the cleaning rules with an age in a file's text, in their order.
pub(crate) fn paths(text: &str) -> Result<Vec<String>, String> {
    Ok(rules(text)?.into_iter().map(|rule| rule.path).collect())
}

/// The cleaning rules with an age; an age of 0 or "-" cleans nothing.
fn rules(text: &str) -> Result<Vec<Rule>, String> {
    let mut found = Vec::new();
    for line in lines(text) {
        let fields = words(line);
        let [kind, path, _, _, _, age, ..] = fields.as_slice() else {
            continue;
        };
        if !CLEANING.contains(&kind.trim_end_matches(['!', '-', '=', '~', '^', '+'])) {
            continue;
        }
        let keep_first = age.starts_with('~');
        let age = age.trim_start_matches('~');
        let (by, age) = age.split_once(':').unwrap_or(("", age));
        if age.is_empty() || age == "-" {
            continue;
        }
        let age = duration(age)?;
        if age == 0.0 {
            continue;
        }
        let small: String = by.chars().filter(char::is_ascii_lowercase).collect();
        let capital: String = by.chars().filter(char::is_ascii_uppercase).collect();
        let (files, directories) = if by.is_empty() {
            ("abcm".to_owned(), "abm".to_owned())
        } else {
            (small, capital.to_ascii_lowercase())
        };
        found.push(Rule {
            path: (*path).to_owned(),
            age,
            keep_first,
            files: Times::named(&files),
            directories: Times::named(&directories),
        });
    }
    Ok(found)
}

/// The seconds of an age: "90d", "2w", "1h30min"; a number alone is seconds.
fn duration(text: &str) -> Result<f64, String> {
    let none = || format!("not an age: {}", repr(text));
    let mut parts = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        let digits = |text: &str| {
            text.find(|c: char| !c.is_ascii_digit())
                .unwrap_or(text.len())
        };
        let whole = digits(rest);
        if whole == 0 {
            return Err(none());
        }
        let fraction = rest
            .get(whole..)
            .and_then(|tail| tail.strip_prefix('.'))
            .map_or(0, digits);
        let figure = whole + if fraction > 0 { fraction + 1 } else { 0 };
        let (number, tail) = rest.split_at(figure);
        let end = tail
            .find(|c: char| !c.is_ascii_lowercase())
            .unwrap_or(tail.len());
        let (unit, tail) = tail.split_at(end);
        let number: f64 = number.parse().map_err(|_no_number| none())?;
        parts.push((number, unit));
        rest = tail;
    }
    if parts.is_empty() {
        return Err(none());
    }
    let mut seconds = 0.0;
    for (number, unit) in parts {
        seconds += number * unit_seconds(unit).ok_or_else(none)?;
    }
    Ok(seconds)
}

fn unit_seconds(unit: &str) -> Option<f64> {
    Some(match unit {
        "us" | "usec" => 1e-6,
        "ms" | "msec" => 1e-3,
        "" | "s" | "sec" | "second" | "seconds" => 1.0,
        "m" | "min" | "minute" | "minutes" => 60.0,
        "h" | "hr" | "hour" | "hours" => 3600.0,
        "d" | "day" | "days" => 86_400.0,
        "w" | "week" | "weeks" => 604_800.0,
        _ => return None,
    })
}

/// The oldest entry a rule keeps, by its newest age-by time: what the next cleanup would remove
/// first. The rule's path may be a pattern. That there is none is not told of a share that gives
/// no answer.
fn oldest(rule: &Rule, budget: usize) -> Result<Option<f64>, Failure> {
    let mut asked = shares::Look::new()?;
    // Whole, as a place has to be; an absolute one stays as it is.
    let here = env::current_dir().map_err(|error| Failure::file(".", error))?;
    // As far as the path is written out: a pattern's directories are listed to find the rest.
    let written = rule.path.split(['*', '?', '[']).next();
    shares::require([here.join(written.unwrap_or_default())])?;
    let tops = matching(&rule.path)?;
    let table = Table::read().map_err(|error| Failure::file(MOUNTINFO, error))?;
    let mut look = Look {
        rule,
        shares: HashSet::new(),
        left: budget,
        oldest: None,
    };
    for top in tops {
        if asked.is_dir(&here.join(&top))?
            && let Ok(entry) = fs::symlink_metadata(&top)
        {
            look.shares = table.below(&top);
            look.walk(&top, entry.dev(), true);
        }
    }
    Ok(look.oldest)
}

/// One look at the trees of a rule.
struct Look<'r> {
    rule: &'r Rule,
    /// The shares mounted below the directory looked at.
    shares: HashSet<PathBuf>,
    /// How many entries are still to be looked at.
    left: usize,
    oldest: Option<f64>,
}

impl Look<'_> {
    /// Looks at everything below a directory; whether it stopped there, all it may look at seen.
    fn walk(&mut self, directory: &Path, device: u64, first: bool) -> bool {
        // No more names than may still be looked at, and one to stop at: a directory of millions
        // is not held whole.
        let most = self.left.saturating_add(1);
        let listed = open_directory(directory).map(|open| names(open).take(most).collect());
        let Ok(entries): io::Result<Vec<OsString>> = listed else {
            return false;
        };
        for name in entries {
            if self.left == 0 {
                return true;
            }
            self.left -= 1;
            let path = directory.join(name);
            // A share is asked nothing: its file server may be gone.
            if self.shares.contains(&path) {
                continue;
            }
            // One that went meanwhile, or on another filesystem, is not the cleanup's.
            let Ok(entry) = fs::symlink_metadata(&path) else {
                continue;
            };
            if entry.dev() != device {
                continue;
            }
            let kept = self.rule.keep_first && first;
            let kind = entry.file_type();
            if kind.is_dir() {
                let stopped = self.walk(&path, device, false);
                if !stopped && !kept && !has_entries(&path) {
                    self.count(self.rule.directories.newest(&entry));
                }
            } else {
                let special = kind.is_socket() || kind.is_char_device() || kind.is_block_device();
                if entry.mode() & STICKY == 0 && !special && !kept {
                    self.count(self.rule.files.newest(&entry));
                }
            }
        }
        false
    }

    fn count(&mut self, time: Option<f64>) {
        self.oldest = [self.oldest, time].into_iter().flatten().reduce(f64::min);
    }
}

/// Whether a directory holds anything, as far as can be told.
fn has_entries(directory: &Path) -> bool {
    open_directory(directory).map_or(true, |open| names(open).next().is_some())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_age_is_read_whole() {
        assert_eq!(duration("1h30min"), Ok(5400.0));
        assert_eq!(duration("1.5d"), Ok(129_600.0));
        assert_eq!(duration("45"), Ok(45.0));
        for wrong in ["soon", "1d!", "-3d", "1.", ".5d"] {
            assert!(duration(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn the_letters_of_a_rule_say_which_times_count() {
        let found = rules("e /x - - - ~aM:90d\ne /y - - - -\nD! /z 0 a a 1w\n").unwrap();
        let [first, second] = found.as_slice() else {
            panic!("{found:?}");
        };
        assert!(first.keep_first && first.files.access && !first.files.modification);
        assert!(first.directories.modification && !first.directories.access);
        assert!(second.files.change && !second.directories.change);
    }
}
