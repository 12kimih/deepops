//! The config `roles/disk_quota` writes.

use std::collections::{BTreeMap, BTreeSet};
use std::path::PathBuf;

use ct_site::config::{Keys, Kind, require};
use ct_text::json::Map;
use ct_text::{Json, number};
use indexmap::IndexMap;

use crate::disk_increase::{Held, Settings};
use crate::fault::Error;
use crate::names;

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("filesystems", Kind::Map),
        ("release", Kind::List),
        ("projects", Kind::Map),
        ("warn_fraction", Kind::Fraction),
        ("inodes_per_tib", Kind::Whole),
        ("textfile", Kind::Text),
        ("scan", Kind::Map),
        ("scan_textfile", Kind::Text),
        ("scan_top", Kind::Whole),
        ("scan_max_entries", Kind::Whole),
        ("stale_days", Kind::Whole),
    ],
    optional: &[
        ("scan_textfile_kept", Kind::Text),
        ("unreported", Kind::List),
        ("scan_folders", Kind::List),
        ("increase", Kind::Map),
    ],
    retired: &[],
};

/// A temporary larger limit: so many times as large, from one Unix time until another.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Exception {
    pub(super) factor: f64,
    pub(super) from: i64,
    pub(super) until: i64,
}

/// A limit as the config writes it. Its sizes are read where a step needs them, so what is
/// wrong with one is said of the person it is of.
#[derive(Debug, Clone, Default, PartialEq)]
pub(super) struct Limit {
    pub(super) block_hard: Option<Json>,
    pub(super) inode_hard: Option<Json>,
    /// When the kernel holds it, 0 at once.
    pub(super) from: i64,
    pub(super) exception: Option<Exception>,
    pub(super) increase: Option<Held>,
    /// Keys no limit has, in order.
    pub(super) unknown: Vec<String>,
}

pub(super) type People = IndexMap<String, Limit>;

/// A directory tree with a limit of its own. Trees of one id share it.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Project {
    pub(super) filesystem: String,
    pub(super) id: i64,
    pub(super) limit: Limit,
    /// Who answers for the tree and is told when it passes a level.
    pub(super) owners: Vec<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub(super) struct Config {
    /// Each file system's people; none counts only.
    pub(super) filesystems: IndexMap<String, People>,
    /// Who has any limit lifted where a file system does not limit them.
    pub(super) release: BTreeSet<String>,
    pub(super) projects: BTreeMap<String, Project>,
    pub(super) warn_fraction: f64,
    pub(super) inodes_per_tib: i64,
    /// "" for none.
    pub(super) textfile: String,
    /// The bases walked on each file system, as patterns.
    pub(super) scan: BTreeMap<String, Vec<String>>,
    pub(super) scan_textfile: String,
    pub(super) scan_textfile_kept: String,
    pub(super) scan_top: usize,
    pub(super) scan_max_entries: u64,
    pub(super) stale_days: i64,
    /// File systems the daily disk report leaves out.
    pub(super) unreported: BTreeSet<String>,
    /// Directories whose folders are collaboration folders the cluster keeps.
    pub(super) scan_folders: Vec<String>,
    pub(super) increase: Option<Settings>,
}

/// `int(value)` of a config's figure.
fn whole(value: &Json) -> Option<i64> {
    match value {
        Json::Int(n) => Some(*n),
        Json::Float(f) => Some(number::truncate(*f)),
        Json::Str(text) => number::parse_int(text),
        _ => None,
    }
}

/// What is wrong with a part of a config, by the words that lead to it.
struct Place<'a> {
    path: &'a str,
    part: String,
}

impl Place<'_> {
    fn wrong(&self, what: &str) -> Error {
        Error::Refused(format!("{}: {}: {what}", self.path, self.part))
    }

    fn below(&self, name: &str) -> Self {
        Place {
            path: self.path,
            part: format!("{} {name}", self.part),
        }
    }

    fn texts(&self, value: &Json) -> Result<Vec<String>, Error> {
        let text = |item: &Json| item.as_str().map(str::to_owned);
        match value {
            Json::Null => Ok(Vec::new()),
            Json::List(items) => items
                .iter()
                .map(text)
                .collect::<Option<_>>()
                .ok_or_else(|| self.wrong("not a list of names")),
            _ => Err(self.wrong("not a list of names")),
        }
    }

    fn limit(&self, map: &Map) -> Result<Limit, Error> {
        let mut limit = Limit::default();
        for (key, value) in map {
            match key {
                "block_hard" => limit.block_hard = Some(value.clone()),
                "inode_hard" => limit.inode_hard = Some(value.clone()),
                "from" if value.truthy() => {
                    limit.from = whole(value).ok_or_else(|| self.wrong("from is no time"))?;
                }
                "from" => {}
                "exception" if value.truthy() => limit.exception = Some(self.exception(value)?),
                "exception" => {}
                "increase" if value.truthy() => {
                    let figure = |key| {
                        whole(value.get(key)).ok_or_else(|| self.wrong("increase is no increase"))
                    };
                    limit.increase = Some(Held {
                        bytes: figure("bytes")?,
                        ends: figure("ends")?,
                    });
                }
                "increase" => {}
                other => limit.unknown.push(other.to_owned()),
            }
        }
        limit.unknown.sort_unstable();
        Ok(limit)
    }

    fn exception(&self, value: &Json) -> Result<Exception, Error> {
        let wrong = || self.wrong("an exception is a factor, from and until");
        let factor = match value.get("factor") {
            Json::Str(text) => number::parse_float(text),
            other => other.as_float(),
        };
        Ok(Exception {
            factor: factor.ok_or_else(wrong)?,
            from: whole(value.get("from")).ok_or_else(wrong)?,
            until: whole(value.get("until")).ok_or_else(wrong)?,
        })
    }

    fn people(&self, value: &Json) -> Result<People, Error> {
        let map = match value {
            Json::Null => return Ok(People::new()),
            Json::Map(map) => map,
            _ => return Err(self.wrong("not limits by person")),
        };
        map.iter()
            .map(|(user, limit)| {
                let place = self.below(user);
                let limit = limit
                    .as_map()
                    .ok_or_else(|| place.wrong("not a limit"))
                    .and_then(|limit| place.limit(limit))?;
                Ok((user.to_owned(), limit))
            })
            .collect()
    }

    fn project(&self, value: &Json) -> Result<Project, Error> {
        let mut limit = value
            .as_map()
            .cloned()
            .ok_or_else(|| self.wrong("not a project"))?;
        let filesystem = limit.remove("filesystem").unwrap_or_default();
        let id = limit.remove("id").unwrap_or_default();
        let owners = limit.remove("owners").unwrap_or_default();
        Ok(Project {
            filesystem: filesystem
                .as_str()
                .ok_or_else(|| self.wrong("filesystem is missing"))?
                .to_owned(),
            id: whole(&id).ok_or_else(|| self.wrong("id is no number"))?,
            limit: self.limit(&limit)?,
            owners: self.texts(&owners)?,
        })
    }
}

impl Config {
    /// The config in a file; "-" reads it from standard input.
    /// Every file system it names, each of which is asked something.
    pub(super) fn mounts(&self) -> impl Iterator<Item = PathBuf> {
        let projects = self.projects.values().map(|project| &project.filesystem);
        let named = self.filesystems.keys().chain(projects);
        named
            .chain(self.scan.keys())
            .map(|mount| names::path(mount))
    }

    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let map = require(path, KEYS)?;
        let value = |key: &str| map.get(key).unwrap_or(&Json::Null);
        let entries = |key: &str| value(key).as_map().into_iter().flatten();
        let place = |part: &str| Place {
            path,
            part: part.to_owned(),
        };
        let filesystems: IndexMap<String, People> = entries("filesystems")
            .map(|(mount, people)| {
                let people = place("filesystems").below(mount).people(people)?;
                Ok((mount.to_owned(), people))
            })
            .collect::<Result<_, Error>>()?;
        let increase = match value("increase").as_map() {
            Some(settings) if !settings.is_empty() => {
                Some(Settings::read(settings, filesystems.keys(), path)?)
            }
            _ => None,
        };
        let projects = entries("projects").map(|(tree, project)| {
            let project = place("projects").below(tree).project(project)?;
            Ok((tree.to_owned(), project))
        });
        let scan = entries("scan").map(|(filesystem, patterns)| {
            let patterns = place("scan").below(filesystem).texts(patterns)?;
            Ok((filesystem.to_owned(), patterns))
        });
        let texts = |key: &str| place(key).texts(value(key));
        let text = |key: &str| value(key).text().to_owned();
        let int = |key: &str| value(key).as_int().unwrap_or(0);
        Ok(Config {
            filesystems,
            release: texts("release")?.into_iter().collect(),
            projects: projects.collect::<Result<_, Error>>()?,
            warn_fraction: value("warn_fraction").as_float().unwrap_or(0.0),
            inodes_per_tib: int("inodes_per_tib"),
            textfile: text("textfile"),
            scan: scan.collect::<Result<_, Error>>()?,
            scan_textfile: text("scan_textfile"),
            scan_textfile_kept: text("scan_textfile_kept"),
            scan_top: usize::try_from(int("scan_top")).unwrap_or(0),
            scan_max_entries: u64::try_from(int("scan_max_entries")).unwrap_or(0),
            stale_days: int("stale_days"),
            unreported: texts("unreported")?.into_iter().collect(),
            scan_folders: texts("scan_folders")?,
            increase,
        })
    }

    /// The limits on a file system; none where it has no people.
    pub(super) fn people(&self, filesystem: &str) -> &People {
        static NOBODY: std::sync::LazyLock<People> = std::sync::LazyLock::new(People::new);
        self.filesystems.get(filesystem).unwrap_or(&NOBODY)
    }

    /// The people limited anywhere or named as a project's owner: they have an account, so a
    /// lookup of one tells whether the account database answers at all.
    pub(super) fn known_logins(&self) -> BTreeSet<&str> {
        let limited = self.filesystems.values().flat_map(IndexMap::keys);
        let owners = self.projects.values().flat_map(|project| &project.owners);
        limited.chain(owners).map(String::as_str).collect()
    }
}
