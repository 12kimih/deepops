//! The folders worth cleaning on a filesystem, and every person's largest ones.
//!
//! A folder is a directory one level below a base (a person's directory, a collaboration
//! folder). Its size is its files' total, its last use the newest of its files' and
//! directories', its owner whoever holds most of its bytes. It is worth cleaning when it has
//! gone unused past the stale period: a large folder long unused comes first.

use std::collections::BTreeMap;

use ct_prom::textfile::Series;
use ct_text::number::{float, truncate};

const DAY: f64 = 86400.0;
/// How many of a person's folders are sized one by one: a bound on the series a home of
/// thousands of entries makes. The rest of theirs is one figure, so the sum is whole.
pub const SIZED_TOP: usize = 50;

#[derive(Debug, Clone, Default)]
struct Folder {
    /// None for one only directories were found in.
    bytes: Option<i64>,
    files: i64,
    used: f64,
    owners: BTreeMap<String, i64>,
    /// What is no person's: root's files, a service's. None for none.
    others: Option<i64>,
}

impl Folder {
    /// Who holds most of its bytes; of equals the last by name. None where that is no person.
    fn owner(&self) -> Option<&str> {
        let people = self.owners.iter().map(|(name, &bytes)| (bytes, Some(name)));
        let others = self.others.map(|bytes| (bytes, None));
        let most = people.chain(others).max();
        most.and_then(|(_, name)| name).map(String::as_str)
    }
}

/// Changes the value of a key, made where there is none. The key is copied only then: most
/// files are in a folder, and of an owner, met before.
fn change<V: Default>(map: &mut BTreeMap<String, V>, key: &str, how: impl FnOnce(&mut V)) {
    match map.get_mut(key) {
        Some(value) => how(value),
        None => how(map.entry(key.to_owned()).or_default()),
    }
}

/// Each folder below some bases.
#[derive(Debug, Clone, Default)]
pub struct Folders {
    /// The longest first, so a base inside another wins.
    bases: Vec<String>,
    folders: BTreeMap<String, Folder>,
}

/// A folder worth cleaning.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Candidate {
    pub path: String,
    pub user: String,
    pub bytes: i64,
    pub unused_days: i64,
}

/// A person's folder with its size.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sized {
    pub path: String,
    pub user: String,
    pub bytes: i64,
    pub files: i64,
}

/// A person's folders past those sized one by one.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Rest {
    pub folders: i64,
    pub bytes: i64,
    pub files: i64,
}

impl Folders {
    pub fn new<S: AsRef<str>>(bases: &[S]) -> Self {
        let mut bases: Vec<String> = bases
            .iter()
            .map(|base| base.as_ref().trim_end_matches('/').to_owned())
            .collect();
        bases.sort_by_key(|base| std::cmp::Reverse(base.chars().count()));
        Folders {
            bases,
            folders: BTreeMap::new(),
        }
    }

    /// A path's folder: its base and the first part below it, or the base itself for a file
    /// directly in it.
    fn folder<'p>(&self, path: &'p str) -> Option<&'p str> {
        self.bases.iter().find_map(|base| {
            let rest = path.strip_prefix(base.as_str())?.strip_prefix('/')?;
            let below = rest.split_once('/').map_or(0, |(first, _)| 1 + first.len());
            path.get(..base.len() + below)
        })
    }

    /// Counts a file; its owner is None where that is no person. A sum stops at the most a number
    /// holds: a person's sparse files, of exabytes each and no disk used, may pass it.
    pub fn add(&mut self, path: &str, owner: Option<&str>, size: i64, used: f64) {
        let Some(name) = self.folder(path) else {
            return;
        };
        change(&mut self.folders, name, |folder: &mut Folder| {
            let bytes = folder.bytes.get_or_insert(0);
            *bytes = bytes.saturating_add(size);
            folder.files += 1;
            folder.used = folder.used.max(used);
            let add = |bytes: &mut i64| *bytes = bytes.saturating_add(size);
            if let Some(owner) = owner {
                change(&mut folder.owners, owner, add);
            } else {
                add(folder.others.get_or_insert(0));
            }
        });
    }

    /// Counts the use of a directory, which is no file.
    pub fn touch(&mut self, path: &str, used: f64) {
        if let Some(name) = self.folder(path) {
            change(&mut self.folders, name, |folder: &mut Folder| {
                folder.used = folder.used.max(used);
            });
        }
    }

    /// The last use of each folder directly under a parent that anything was found in.
    pub fn under(&self, parent: &str) -> BTreeMap<String, f64> {
        let mut found = BTreeMap::new();
        let parent = parent.trim_end_matches('/');
        for (path, folder) in &self.folders {
            let below = path
                .strip_prefix(parent)
                .and_then(|rest| rest.strip_prefix('/'));
            if let Some(name) = below
                .and_then(|rest| rest.split('/').next())
                .filter(|name| !name.is_empty())
            {
                let used = found.entry(name.to_owned()).or_insert(folder.used);
                *used = folder.used.max(*used);
            }
        }
        found
    }

    /// So many folders unused past the stale days, by bytes times the days past it. One that no
    /// person holds is nobody's to clean.
    pub fn ranked(&self, now: f64, stale_days: i64, top: usize) -> Vec<Candidate> {
        let mut found: Vec<Candidate> = self
            .folders
            .iter()
            .filter_map(|(path, folder)| {
                let unused_days = truncate(((now - folder.used) / DAY).floor());
                let bytes = folder.bytes.filter(|&bytes| bytes > 0)?;
                let user = folder.owner().filter(|_| unused_days > stale_days)?;
                Some(Candidate {
                    path: path.clone(),
                    user: user.to_owned(),
                    bytes,
                    unused_days,
                })
            })
            .collect();
        let weight = |c: &Candidate| i128::from(c.bytes) * i128::from(c.unused_days - stale_days);
        found.sort_by(|a, b| weight(b).cmp(&weight(a)).then_with(|| a.path.cmp(&b.path)));
        found.truncate(top);
        found
    }

    /// Every person's largest folders, each person's largest first, and the rest of theirs.
    pub fn sized(&self, top: usize) -> (Vec<Sized>, BTreeMap<String, Rest>) {
        let mut people: BTreeMap<&str, Vec<Sized>> = BTreeMap::new();
        for (path, folder) in &self.folders {
            let (Some(bytes), Some(user)) = (folder.bytes, folder.owner()) else {
                continue;
            };
            let sized = Sized {
                path: path.clone(),
                user: user.to_owned(),
                bytes,
                files: folder.files,
            };
            people.entry(user).or_default().push(sized);
        }
        let (mut listed, mut rest) = (Vec::new(), BTreeMap::new());
        for (user, mut own) in people {
            own.sort_by(|a, b| b.bytes.cmp(&a.bytes).then_with(|| a.path.cmp(&b.path)));
            let past = own.split_off(top.min(own.len()));
            listed.extend(own);
            if !past.is_empty() {
                let folders = i64::try_from(past.len()).unwrap_or(i64::MAX);
                let (bytes, files) = past.iter().fold((0_i64, 0), |(bytes, files), f| {
                    (bytes.saturating_add(f.bytes), files + f.files)
                });
                rest.insert(
                    user.to_owned(),
                    Rest {
                        folders,
                        bytes,
                        files,
                    },
                );
            }
        }
        (listed, rest)
    }
}

/// The metrics of a filesystem's folders worth cleaning and of the sized ones.
pub fn candidate_values(
    filesystem: &str,
    ranked: &[Candidate],
    now: f64,
    sized: &(Vec<Sized>, BTreeMap<String, Rest>),
) -> BTreeMap<Series, String> {
    let mut out = BTreeMap::new();
    let mut put = |name: &str, labels: &[(&str, &str)], value: i64| {
        let labels: Vec<(&str, &str)> = [("filesystem", filesystem)]
            .iter()
            .chain(labels)
            .copied()
            .collect();
        out.insert(Series::new(name, &labels), value.to_string());
    };
    let (listed, rest) = sized;
    for folder in listed {
        let labels = [
            ("path", folder.path.as_str()),
            ("user", folder.user.as_str()),
        ];
        put("disk_folder_bytes", &labels, folder.bytes);
        put("disk_folder_files", &labels, folder.files);
    }
    for (user, rest) in rest {
        let labels = [("user", user.as_str())];
        put("disk_folder_rest_bytes", &labels, rest.bytes);
        put("disk_folder_rest_files", &labels, rest.files);
        put("disk_folder_rest_folders", &labels, rest.folders);
    }
    for candidate in ranked {
        let labels = [
            ("path", candidate.path.as_str()),
            ("user", candidate.user.as_str()),
        ];
        put("disk_cleanup_candidate_bytes", &labels, candidate.bytes);
        put(
            "disk_cleanup_candidate_unused_days",
            &labels,
            candidate.unused_days,
        );
    }
    put("disk_cleanup_scan_timestamp_seconds", &[], truncate(now));
    out
}

/// The metrics of each kept collaboration folder's last use, and the time after which one
/// counts as unused.
pub fn project_values(
    filesystem: &str,
    uses: &BTreeMap<String, f64>,
    stale_days: i64,
) -> BTreeMap<Series, String> {
    let stale = truncate(float(stale_days) * DAY).to_string();
    let mut out = BTreeMap::from([(
        Series::new(
            "project_folder_stale_seconds",
            &[("filesystem", filesystem)],
        ),
        stale,
    )]);
    for (name, used) in uses {
        let labels = [("filesystem", filesystem), ("project", name.as_str())];
        out.insert(
            Series::new("project_folder_last_used_timestamp_seconds", &labels),
            truncate(*used).to_string(),
        );
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sparse_files_past_every_disk_end_no_run() {
        let mut folders = Folders::new(&["/data/a"]);
        for (folder, owner) in [("x", Some("user1")), ("x", None), ("y", Some("user1"))] {
            for file in 0..2 {
                folders.add(&format!("/data/a/{folder}/{file}"), owner, 7 << 60, 0.0);
            }
        }
        let (listed, rest) = folders.sized(0);
        assert_eq!((listed.len(), rest["user1"].bytes), (0, i64::MAX));
        assert_eq!(folders.ranked(1e9, 1, 9).len(), 2);
    }
}
