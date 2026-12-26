//! Where sets are copied to, and how each place is reached: as its owner.

use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::proc::Call;
use ct_text::Json;
use ct_text::text::{repr, words};

use super::Error;
use crate::ended::shown;

/// The two kinds of sets a destination keeps.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Kind {
    Daily,
    Weekly,
}

impl Kind {
    pub(crate) const ALL: [Kind; 2] = [Kind::Daily, Kind::Weekly];

    pub(crate) fn word(self) -> &'static str {
        match self {
            Kind::Daily => "daily",
            Kind::Weekly => "weekly",
        }
    }

    /// How many are kept where the config does not say.
    fn default_keep(self) -> i64 {
        match self {
            Kind::Daily => 14,
            Kind::Weekly => 8,
        }
    }
}

#[derive(Debug, Clone)]
pub(crate) struct Destination {
    /// Its path as the config writes it, which its metrics have.
    pub(crate) path: String,
    /// The account it is written and read as, None for root's own.
    owner: Option<String>,
    daily: i64,
    weekly: i64,
    /// Whether it gets the MUNGE key.
    pub(crate) munge_key: bool,
}

fn keep(destination: &Json, kind: Kind) -> Option<i64> {
    match destination.find(kind.word()) {
        None => Some(kind.default_keep()),
        // 0 would delete the set just written; a destination you do not want is removed from
        // the list instead.
        Some(Json::Int(count)) if *count > 0 => Some(*count),
        Some(_) => None,
    }
}

/// What makes a list of destinations unusable; an error for one that is no object at all.
pub(crate) fn problems(destinations: &[Json]) -> Result<Vec<String>, Error> {
    let kind = |value: &Json| match value {
        Json::Map(_) => None,
        Json::Null => Some("NoneType"),
        Json::Bool(_) => Some("bool"),
        Json::Int(_) | Json::Big(_) => Some("int"),
        Json::Float(_) => Some("float"),
        Json::Str(_) => Some("str"),
        Json::List(_) => Some("list"),
    };
    if let Some(kind) = destinations.iter().find_map(kind) {
        return Err(Error::Said(format!(
            "'{kind}' object has no attribute 'get'"
        )));
    }
    let mut found = Vec::new();
    if destinations.is_empty() {
        found.push("no destinations".to_owned());
    }
    let path = |destination: &Json| destination.find("path").map(shown).unwrap_or_default();
    let mut paths: Vec<String> = destinations.iter().map(path).collect();
    for (destination, path) in destinations.iter().zip(&paths) {
        if !path.starts_with('/') {
            found.push(format!("destination {}: path must be absolute", repr(path)));
        }
        for kind in Kind::ALL {
            if keep(destination, kind).is_none() {
                found.push(format!(
                    "destination {path}: {} must be a whole number of at least 1",
                    kind.word()
                ));
            }
        }
    }
    paths.sort_unstable();
    paths.dedup();
    if paths.len() != destinations.len() {
        found.push("a destination path is listed twice".to_owned());
    }
    Ok(found)
}

impl Destination {
    /// One of a config in which [`problems`] found none.
    pub(crate) fn of(destination: &Json) -> Self {
        let owner = match destination.get("owner") {
            Json::Null => String::new(),
            owner => shown(owner),
        };
        let kept = |kind: Kind| keep(destination, kind).unwrap_or(kind.default_keep());
        Destination {
            path: destination.find("path").map(shown).unwrap_or_default(),
            owner: Some(owner).filter(|owner| !matches!(owner.as_str(), "" | "root")),
            daily: kept(Kind::Daily),
            weekly: kept(Kind::Weekly),
            munge_key: destination.get("munge_key").truthy(),
        }
    }

    pub(crate) fn root(&self) -> PathBuf {
        tidy(&self.path)
    }

    pub(crate) fn keeps(&self, kind: Kind) -> i64 {
        match kind {
            Kind::Daily => self.daily,
            Kind::Weekly => self.weekly,
        }
    }

    /// A program run as the destination's owner, within a time.
    pub(crate) fn call(&self, argv: &[&str], time: Duration) -> Call {
        let switch = self
            .owner
            .as_deref()
            .map(|owner| ["runuser", "-u", owner, "--"]);
        Call::new(
            switch.iter().flatten().copied().chain(argv.iter().copied()),
            time,
        )
    }

    /// The same, its words where this program's go.
    pub(crate) fn run(&self, argv: &[&str], time: Duration) -> Result<(), Error> {
        self.call(argv, time).inherit().check()?;
        Ok(())
    }

    /// What a program said, as text.
    pub(crate) fn said(&self, argv: &[&str], time: Duration) -> Result<String, Error> {
        Ok(self.call(argv, time).check()?.text().stdout)
    }

    /// The names in a directory, read as the owner; none where it does not exist.
    pub(crate) fn listing(&self, path: &Path, time: Duration) -> Result<Vec<String>, Error> {
        const LIST: &str = "if [ -d \"$1\" ]; then ls -1A \"$1\"; fi";
        let said = self.said(&["sh", "-c", LIST, "sh", &text(path)], time)?;
        Ok(words(&said).into_iter().map(str::to_owned).collect())
    }
}

/// A path without doubled slashes, dots alone and a slash at the end.
pub(crate) fn tidy(path: &str) -> PathBuf {
    Path::new(path).components().collect()
}

/// A path as an argument: every one here is made of a config's text and of names of ours.
pub(crate) fn text(path: &Path) -> String {
    path.to_string_lossy().into_owned()
}
