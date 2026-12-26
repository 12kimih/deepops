//! The weekly walk: the folders worth cleaning, everybody's largest ones, and what the walk
//! counted beside what the kernel's accounting says.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::Metadata;
use std::io;
use std::ops::ControlFlow;
use std::os::unix::fs::MetadataExt as _;
use std::path::PathBuf;

use ct_prom::textfile::Series;
use ct_sys::{output, signals};
use ct_text::text::glob_matches;
use ct_walk::{Clock, Folders, SIZED_TOP, candidate_values, last_use, project_values, walk};

use super::config::Config;
use super::report::{Row, held, login};
use super::{PROGRAM, Values};
use crate::bot_serve::joined;
use crate::fault::Error;
use crate::names;

/// Each owner's allocated bytes and inodes as a walk finds them, an inode of several names once,
/// as the quota code charges it.
#[derive(Debug, Default)]
struct Tally {
    /// Bytes and inodes by uid.
    owners: BTreeMap<u32, (i64, i64)>,
    linked: BTreeSet<(u64, u64)>,
}

impl Tally {
    fn add(&mut self, entry: &Metadata) {
        if entry.nlink() > 1 && !entry.is_dir() && !self.linked.insert((entry.dev(), entry.ino())) {
            return;
        }
        let blocks = i64::try_from(entry.blocks()).unwrap_or(i64::MAX);
        let (bytes, inodes) = self.owners.entry(entry.uid()).or_default();
        // Files that share their blocks (reflinks) are each counted with all of them.
        *bytes = bytes.saturating_add(blocks.saturating_mul(512));
        *inodes += 1;
    }
}

/// What the walk found less the nearest of the kernel's counts before and after it; 0 where it
/// lies between them.
fn drift(found: i64, before: i64, after: i64) -> i64 {
    let (low, high) = (before.min(after), before.max(after));
    if found < low {
        found - low
    } else if found > high {
        found - high
    } else {
        0
    }
}

/// The logins of the owners a walk meets, each asked for once.
#[derive(Debug, Default)]
struct Logins(BTreeMap<u32, String>);

impl Logins {
    fn of(&mut self, uid: u32) -> &str {
        self.0.entry(uid).or_insert_with(|| login(uid))
    }
}

type Rows = BTreeMap<String, Row>;

/// The kernel's counts, or None where there is nothing to compare with: its quotas are not on,
/// or nobody can be named now.
fn counts(filesystem: &str, config: &Config) -> Result<Option<Rows>, Error> {
    match held(filesystem, config) {
        Ok(accounts) => Ok(Some(
            accounts
                .into_iter()
                .map(|(login, account)| (login, account.row))
                .collect(),
        )),
        Err(Error::Command { .. } | Error::Timeout { .. } | Error::System { .. }) => Ok(None),
        Err(error @ Error::NobodyNamed(_)) => {
            output::say(&format!("{PROGRAM}: {error}"));
            Ok(None)
        }
        Err(error) => Err(error),
    }
}

/// The walk's count of each limited person beside the kernel's before and after it.
fn accounting(
    filesystem: &str,
    tally: &Tally,
    logins: &mut Logins,
    limited: impl Iterator<Item = impl AsRef<str>>,
    (before, after): (&Rows, &Rows),
) -> Values {
    let mut found: BTreeMap<&str, (i64, i64)> = BTreeMap::new();
    for &uid in tally.owners.keys() {
        logins.of(uid);
    }
    for (uid, (bytes, inodes)) in &tally.owners {
        let login = logins.0.get(uid).map_or("", String::as_str);
        let own = found.entry(login).or_default();
        *own = (own.0.saturating_add(*bytes), own.1 + inodes);
    }
    let mut values = Values::new();
    for login in limited {
        let login = login.as_ref();
        let (bytes, inodes) = found.get(login).copied().unwrap_or_default();
        // Without a record of the kernel's they hold nothing: nothing to compare.
        let (Some(first), Some(last)) = (before.get(login), after.get(login)) else {
            continue;
        };
        let blocks = drift(
            bytes,
            first.blocks.saturating_mul(1024),
            last.blocks.saturating_mul(1024),
        );
        for (name, value) in [
            ("disk_quota_scan_used_bytes", bytes),
            ("disk_quota_scan_used_inodes", inodes),
            ("disk_quota_accounting_drift_bytes", blocks),
            (
                "disk_quota_accounting_drift_inodes",
                drift(inodes, first.files, last.files),
            ),
        ] {
            let labels = [("filesystem", filesystem), ("user", login)];
            values.insert(Series::new(name, &labels), value.to_string());
        }
    }
    values
}

fn looked_at(path: &str) -> io::Result<Metadata> {
    names::path(path).symlink_metadata()
}

/// The metrics of every file system scanned, each from one walk.
pub(super) fn scan(config: &Config, now: f64) -> Result<Values, Error> {
    let (mut values, mut logins) = (Values::new(), Logins::default());
    for (filesystem, patterns) in &config.scan {
        let device = looked_at(filesystem)
            .map_err(|error| Error::at(filesystem, error))?
            .dev();
        let bases: Vec<String> = patterns
            .iter()
            .flat_map(|pattern| directories(pattern))
            .collect();
        let mut folders = Folders::new(&bases);
        let limited = config.people(filesystem);
        let before = if limited.is_empty() {
            None
        } else {
            counts(filesystem, config)?
        };
        let (mut tally, mut budget) = (Tally::default(), config.scan_max_entries);
        for base in &bases {
            // A base inside another is walked as itself, never twice.
            let within = format!("{}/", base.trim_end_matches('/'));
            let inner: Vec<PathBuf> = bases
                .iter()
                .filter(|other| *other != base && other.starts_with(&within))
                .map(|other| names::path(other))
                .collect();
            // One that went meanwhile has nothing to count.
            let Ok(entry) = looked_at(base) else {
                continue;
            };
            tally.add(&entry);
            let mut stopped = Ok(());
            walk(
                &names::path(base),
                device,
                &inner,
                &mut budget,
                |path, entry| {
                    tally.add(entry);
                    if entry.is_dir() {
                        stopped = signals::check();
                        return if stopped.is_err() {
                            ControlFlow::Break(())
                        } else {
                            ControlFlow::Continue(())
                        };
                    }
                    let size = i64::try_from(entry.len()).unwrap_or(i64::MAX);
                    let used = last_use(entry, Clock::Access);
                    let path = names::text(path.as_os_str());
                    folders.add(&path, Some(logins.of(entry.uid())), size, used);
                    ControlFlow::Continue(())
                },
            );
            stopped?;
        }
        let complete = budget > 0;
        let ranked = folders.ranked(now, config.stale_days, config.scan_top);
        let sized = folders.sized(SIZED_TOP);
        values.extend(candidate_values(filesystem, &ranked, now, &sized));
        for parent in &config.scan_folders {
            let here = looked_at(parent).is_ok_and(|entry| entry.dev() == device);
            // A walk cut short would miss their latest use and call them unused.
            if here && complete {
                let uses = folders.under(parent);
                values.extend(project_values(filesystem, &uses, config.stale_days));
            }
        }
        values.insert(
            Series::new("disk_quota_scan_complete", &[("filesystem", filesystem)]),
            i32::from(complete).to_string(),
        );
        if let Some(before) = before.filter(|_| complete)
            && let Some(after) = counts(filesystem, config)?
        {
            let people = limited.keys();
            values.extend(accounting(
                filesystem,
                &tally,
                &mut logins,
                people,
                (&before, &after),
            ));
        }
    }
    Ok(values)
}

/// The directories a pattern names, no links, in order.
fn directories(pattern: &str) -> Vec<String> {
    let mut found = expanded(pattern);
    found.retain(|path| {
        let path = names::path(path);
        path.is_dir() && !path.is_symlink()
    });
    found.sort_unstable();
    found
}

/// `glob.glob(pattern)`: `*`, `?` and `[...]` in any part of a path; a name that starts with a dot
/// only where the pattern's part does.
fn expanded(pattern: &str) -> Vec<String> {
    let magic = |text: &str| text.contains(['*', '?', '[']);
    let (directory, name) = split(pattern);
    if !magic(pattern) {
        let there = if name.is_empty() {
            names::path(directory).is_dir()
        } else {
            looked_at(pattern).is_ok()
        };
        return if there {
            vec![pattern.to_owned()]
        } else {
            Vec::new()
        };
    }
    let parents = if directory != pattern && magic(directory) {
        expanded(directory)
    } else {
        vec![directory.to_owned()]
    };
    let mut found = Vec::new();
    for parent in parents {
        if !magic(name) {
            let path = joined(&parent, name);
            let there = if name.is_empty() {
                names::path(&parent).is_dir()
            } else {
                looked_at(&path).is_ok()
            };
            found.extend(there.then_some(path));
            continue;
        }
        let shown = if parent.is_empty() { "." } else { &parent };
        // A directory that cannot be read has no names, as for the shell.
        let Ok(entries) = std::fs::read_dir(names::path(shown)) else {
            continue;
        };
        for entry in entries.map_while(Result::ok) {
            let own = names::text(&entry.file_name());
            if (name.starts_with('.') || !own.starts_with('.')) && glob_matches(&own, name) {
                found.push(joined(&parent, &own));
            }
        }
    }
    found
}

/// `os.path.split`: what is before the last slash, without the slashes at its end unless it is
/// all slashes, and what is after it.
fn split(path: &str) -> (&str, &str) {
    let (head, name) = match path.rfind('/') {
        Some(at) => path.split_at(at + 1),
        None => ("", path),
    };
    let short = head.trim_end_matches('/');
    (if short.is_empty() { head } else { short }, name)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn drift_is_the_distance_to_the_kernels_two_counts() {
        assert_eq!(
            [(5, 4, 6), (10, 4, 6), (1, 6, 4)].map(|(f, b, a)| drift(f, b, a)),
            [0, 4, -3]
        );
    }

    #[test]
    fn a_path_is_cut_at_its_last_slash() {
        let cut = ["/a/b", "/a/b/", "a", "//x", "/a//b"].map(split);
        assert_eq!(
            cut,
            [
                ("/a", "b"),
                ("/a/b", ""),
                ("", "a"),
                ("//", "x"),
                ("/a", "b")
            ]
        );
    }
}
