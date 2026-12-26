//! The settings of the mirror, as `roles/package_mirror` writes them.

use std::path::PathBuf;

use ct_site::config::{Error, Keys, Kind, require};
use ct_text::Json;
use ct_text::text::repr;

use crate::ended::shown;
use crate::sets::destination::tidy;

const KEYS: [(&str, Kind); 7] = [
    ("root", Kind::Text),
    ("repos", Kind::List),
    ("throttle", Kind::Text),
    ("keep", Kind::Whole),
    ("pinned", Kind::List),
    ("textfile", Kind::Text),
    ("kept", Kind::Text),
];
const OPTIONAL: [(&str, Kind); 1] = [("arches", Kind::List)];
/// The keys of a repository, in order.
const REPOSITORY: [&str; 4] = ["gpgkey", "name", "newest_only", "url"];

/// An upstream repository.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Repository {
    pub(super) name: String,
    pub(super) url: String,
    /// The key its packages are signed with, by its URL.
    pub(super) key: String,
    /// Only the newest version of each package.
    pub(super) newest_only: bool,
}

pub(super) struct Config {
    pub(super) root: PathBuf,
    /// The root as the config writes it.
    pub(super) written_root: String,
    pub(super) repositories: Vec<Repository>,
    /// The architectures fetched; every one a repository holds where there is none.
    pub(super) arches: Vec<String>,
    /// dnf's limit of a download, "" for none.
    pub(super) throttle: String,
    /// How many snapshots are kept beside the pinned ones.
    pub(super) keep: usize,
    pub(super) pinned: Vec<String>,
    pub(super) textfile: PathBuf,
    /// The metrics' copy on disk.
    pub(super) kept: Option<PathBuf>,
}

/// Whether a text is a name of letters, digits, dots, underscores and dashes.
fn is_name(text: &str) -> bool {
    let mut letters = one_line(text).chars();
    letters.next().is_some_and(|c| c.is_ascii_alphanumeric())
        && letters.all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
}

/// Whether a text is a date's name: 2026-12-26.
pub(super) fn is_day(text: &str) -> bool {
    let text = one_line(text).as_bytes();
    text.len() == 10
        && text.iter().zip(b"0000-00-00").all(|(c, shape)| {
            if *shape == b'0' {
                c.is_ascii_digit()
            } else {
                c == shape
            }
        })
}

/// BUG(port): the checks take a line's end after the text, as `$` of a pattern does.
fn one_line(text: &str) -> &str {
    text.strip_suffix('\n').unwrap_or(text)
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                retired: &[],
            },
        )?);
        let wrong = |what: String| Error::Wrong {
            path: path.to_owned(),
            what,
        };
        let root = config.get("root").text();
        if !root.starts_with('/') || root.trim_end_matches('/').is_empty() {
            return Err(wrong(format!(
                "root must be an absolute directory, not {}",
                repr(root)
            )));
        }
        let mut repositories: Vec<Repository> = Vec::new();
        for entry in config.get("repos").items() {
            let repository =
                repository(entry, &repositories).map_err(|what| wrong(format!("repos: {what}")))?;
            repositories.push(repository);
        }
        let arches = config.get("arches").items();
        if let Some(arch) = arches.iter().find(|arch| !is_name(&shown(arch))) {
            return Err(wrong(format!(
                "arches: an architecture's name, not {}",
                arch.repr()
            )));
        }
        let keep = config.get("keep").as_int().unwrap_or(i64::MAX);
        let Some(keep) = usize::try_from(keep).ok().filter(|&keep| keep > 0) else {
            return Err(wrong("keep must be 1 or more".to_owned()));
        };
        let pinned = config.get("pinned").items();
        if let Some(day) = pinned.iter().find(|day| !is_day(day.text())) {
            return Err(wrong(format!(
                "pinned: dates as YYYY-MM-DD, not {}",
                day.repr()
            )));
        }
        let text = |key: &str| config.get(key).text();
        Ok(Config {
            root: tidy(root),
            written_root: root.to_owned(),
            repositories,
            arches: arches.iter().map(shown).collect(),
            throttle: text("throttle").to_owned(),
            keep,
            pinned: pinned.iter().map(|day| day.text().to_owned()).collect(),
            textfile: PathBuf::from(text("textfile")),
            kept: Some(text("kept"))
                .filter(|kept| !kept.is_empty())
                .map(PathBuf::from),
        })
    }
}

/// A repository of the config, beside those before it, or what is wrong with it.
fn repository(entry: &Json, others: &[Repository]) -> Result<Repository, String> {
    let known = |entry: &Json| {
        let keys = entry.as_map();
        keys.is_some_and(|keys| keys.keys().all(|key| REPOSITORY.contains(&key)))
    };
    if !known(entry) {
        let keys = REPOSITORY.map(repr).join(", ");
        return Err(format!("an entry has keys [{keys}] only: {}", entry.repr()));
    }
    let text = |key: &str| entry.find(key).map(shown).unwrap_or_default();
    let name = text("name");
    if !is_name(&name) || others.iter().any(|other| other.name == name) {
        return Err(format!(
            "a unique name of letters, digits, . _ - is needed: {}",
            entry.repr()
        ));
    }
    let (url, key) = (text("url"), text("gpgkey"));
    if !["http://", "https://", "file://"]
        .iter()
        .any(|scheme| url.starts_with(scheme))
    {
        return Err(format!("{name}: url must be http(s):// or file://"));
    }
    if key.is_empty() {
        return Err(format!("{name}: gpgkey (the signing key's URL) is needed"));
    }
    let newest_only = match entry.find("newest_only") {
        None => true,
        Some(Json::Bool(on)) => *on,
        Some(_) => return Err(format!("{name}: newest_only is true or false")),
    };
    Ok(Repository {
        name,
        url,
        key,
        newest_only,
    })
}
