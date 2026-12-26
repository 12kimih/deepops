//! What may go: one walk of every person's directory and every collaboration folder.

use std::collections::BTreeSet;
use std::os::fd::{AsFd as _, OwnedFd};

use ct_sys::files::Identity;
use ct_sys::signals;
use ct_walk::Folders;
use indexmap::IndexMap;

use super::DAY;
use super::config::{Config, Mixed};
use super::tree::{Entry, Kind, listed, open_directory};
use crate::amount::Amount;
use crate::bot_serve::joined;
use crate::fault::Error;
use crate::names;

/// The longest path the system takes, its end counted: what is deeper is left as unknown.
const PATH_MAX: usize = 4096;

/// What goes whole: a directory whose every entry is unused and one person's, or a stale file.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Unit {
    pub(super) user: String,
    pub(super) bytes: i64,
    pub(super) files: i64,
    pub(super) used: f64,
    pub(super) identity: Identity,
    pub(super) directory: bool,
}

/// What a walk found.
#[derive(Debug, Clone, Default)]
pub(super) struct Found {
    /// The units by path, in the order they were met.
    pub(super) units: IndexMap<String, Unit>,
    /// The entries looked at.
    pub(super) scanned: i64,
    /// The entries one run may look at ran out.
    pub(super) truncated: bool,
    /// The paths the walk did not finish.
    pub(super) unseen: BTreeSet<String>,
}

/// `os.path.relpath(path, base)` in its parts; a path that is the base itself is ".".
pub(super) fn relative(path: &str, base: &str) -> Vec<String> {
    let parts = |path: &str| {
        let mut out: Vec<String> = Vec::new();
        for part in path.split('/') {
            match part {
                "" | "." => {}
                ".." => drop(out.pop()),
                part => out.push(part.to_owned()),
            }
        }
        out
    };
    let (path, base) = (parts(path), parts(base));
    let shared = path.iter().zip(&base).take_while(|(a, b)| a == b).count();
    let mut out = vec!["..".to_owned(); base.len() - shared];
    out.extend(path.into_iter().skip(shared));
    if out.is_empty() {
        out.push(".".to_owned());
    }
    out
}

/// `os.path.dirname`.
pub(super) fn parent_of(path: &str) -> &str {
    let head = path.rfind('/').and_then(|at| path.get(..=at)).unwrap_or("");
    let short = head.trim_end_matches('/');
    if short.is_empty() { head } else { short }
}

/// The names in the projects directory, in order; none where it cannot be read.
fn projects(root: Option<&str>, config: &Config) -> Vec<String> {
    let names = open_directory(root, &config.projects)
        .and_then(|directory| {
            let names = listed(directory.as_fd()).map_err(Error::unnamed)?;
            names.collect::<Result<Vec<_>, _>>().map_err(Error::unnamed)
        })
        .unwrap_or_default();
    let mut names: Vec<String> = names.iter().map(|name| names::text(name)).collect();
    names.sort_unstable();
    names
}

/// The collaboration folders' paths, looked at before the walk.
pub(super) fn project_folders(config: &Config) -> Vec<String> {
    let names = projects(None, config);
    names
        .iter()
        .map(|name| joined(&config.projects, name))
        .collect()
}

/// A directory looked at on its own: a person's, or a collaboration folder, where files count
/// to their owners.
struct Top<'c> {
    path: String,
    person: Option<&'c str>,
}

/// A directory while its entries are read: what is under it so far.
struct Directory<'c> {
    path: String,
    entry: Entry,
    /// The directories in it still to enter; None before it is read.
    left: Option<Vec<(String, Entry)>>,
    /// Where its units begin among the walk's: those after it are its own or of a directory in
    /// it, for what is beside it is met before it or once it is closed.
    begun: usize,
    newest: f64,
    owners: BTreeSet<Option<&'c str>>,
    amount: Amount,
    /// Every entry under it was seen, and all are files or directories.
    complete: bool,
    /// A marker says it is one thing: never taken apart.
    whole: bool,
}

impl<'c> Directory<'c> {
    fn new(path: String, entry: Entry, owner: Option<&'c str>, begun: usize) -> Self {
        Directory {
            path,
            entry,
            left: None,
            begun,
            newest: 0.0,
            owners: BTreeSet::from([owner]),
            amount: Amount::default(),
            complete: true,
            whole: false,
        }
    }
}

struct Walk<'c, 'f> {
    config: &'c Config,
    folders: &'f mut Folders,
    cutoff: f64,
    device: u64,
    budget: i64,
    unseen: BTreeSet<String>,
    /// The units of the top at hand by path, in the order they were met.
    units: Vec<(String, Unit)>,
}

/// Whose a file counts as under a top: the roster's person with its uid, else in a person's own
/// directory that person, but nobody's where the uid is root's, a system account's or a
/// service's. Such a file is never removed and keeps the folder it is in.
fn owner<'c>(config: &'c Config, person: Option<&'c str>, uid: i64) -> Option<&'c str> {
    config
        .login_of(uid)
        .or_else(|| person.filter(|_| !config.is_service(uid)))
}

/// What may go of everybody's, the folders sized by the same walk.
pub(super) fn scan(config: &Config, now: f64, folders: &mut Folders) -> Result<Found, Error> {
    let device = Entry::at(&config.root)?.device();
    config.tells_services()?;
    let mut walk = Walk {
        config,
        folders,
        cutoff: now - ct_text::number::float(config.stale_days) * DAY,
        device,
        budget: config.max_entries,
        unseen: BTreeSet::new(),
        units: Vec::new(),
    };
    let own = config.people.keys().map(|login| Top {
        path: joined(&config.root, login),
        person: Some(login),
    });
    let shared = projects(Some(&config.root), config)
        .into_iter()
        .map(|name| Top {
            path: joined(&config.projects, &name),
            person: None,
        });
    let mut units = IndexMap::new();
    for top in own.chain(shared) {
        if walk.budget <= 0 {
            walk.unseen.insert(top.path);
            continue;
        }
        // One that is not there has nothing to show.
        let Ok(entry) = Entry::at(&top.path) else {
            continue;
        };
        if entry.kind() != Kind::Directory || entry.device() != device {
            continue;
        }
        let kept = top.person.is_none() && config.projects_kept;
        let found = walk.top(top, entry)?;
        if !kept {
            units.extend(found);
        }
    }
    Ok(Found {
        units,
        scanned: config.max_entries - walk.budget,
        truncated: walk.budget <= 0,
        unseen: walk.unseen,
    })
}

impl<'c> Walk<'c, '_> {
    /// The units of one top, which is never one itself.
    fn top(&mut self, top: Top<'c>, entry: Entry) -> Result<Vec<(String, Unit)>, Error> {
        let person = top.person;
        let list = person.map(|_| joined(&top.path, &self.config.list_name));
        let who = owner(self.config, person, entry.owner());
        let mut above: Vec<Directory<'c>> = Vec::new();
        let mut here = Directory::new(top.path, entry, who, 0);
        loop {
            if here.left.is_none() {
                signals::check()?;
                self.read(&mut here, person, list.as_deref())?;
            }
            let left = here.left.get_or_insert_default();
            if !left.is_empty() && self.budget <= 0 {
                self.unseen.extend(left.drain(..).map(|(path, _)| path));
                here.complete = false;
            }
            if let Some((path, entry)) = left.pop() {
                let who = owner(self.config, person, entry.owner());
                let below = Directory::new(path, entry, who, self.units.len());
                above.push(std::mem::replace(&mut here, below));
                continue;
            }
            let Some(parent) = above.pop() else {
                return Ok(std::mem::take(&mut self.units));
            };
            let closed = std::mem::replace(&mut here, parent);
            self.close(closed, &mut here);
        }
    }

    /// Reads a directory's entries: its files counted, each stale one of a known person a unit of
    /// its own for now, its directories queued. Each entry is one of those a run may look at.
    fn read(
        &mut self,
        here: &mut Directory<'c>,
        person: Option<&'c str>,
        list: Option<&str>,
    ) -> Result<(), Error> {
        let config = self.config;
        let mut queued = Vec::new();
        let opened = open_directory(Some(&config.root), &here.path).and_then(|directory| {
            let names = listed(directory.as_fd()).map_err(Error::unnamed)?;
            Ok((directory, names))
        });
        let Ok((directory, names)): Result<(OwnedFd, _), Error> = opened else {
            here.complete = false;
            here.left = Some(queued);
            return Ok(());
        };
        // Of a path in it, up to its name.
        let above = names::bytes(&here.path).len() + 1;
        for name in names {
            let name = name.map_err(Error::unnamed)?;
            if self.budget <= 0 {
                here.complete = false;
                self.unseen.insert(here.path.clone());
                break;
            }
            self.budget -= 1;
            let text = names::text(&name);
            let child = joined(&here.path, &text);
            if list == Some(child.as_str()) {
                continue;
            }
            if config.markers.contains(&text) {
                here.whole = true;
            }
            if !config.keep_marker.is_empty() && text == config.keep_marker {
                // Kept whole, and never stale.
                (here.whole, here.complete) = (true, false);
            }
            // One that went, one no path reaches, and another file system's, which is never
            // entered nor removed through.
            let entry = Entry::below(&directory, &name)
                .ok()
                .filter(|entry| above + name.len() < PATH_MAX && entry.device() == self.device);
            let Some(entry) = entry else {
                here.complete = false;
                continue;
            };
            match entry.kind() {
                Kind::Directory => queued.push((child, entry)),
                Kind::Other => here.complete = false,
                Kind::File => self.count(here, child, &entry, person),
            }
        }
        here.left = Some(queued);
        Ok(())
    }

    fn count(
        &mut self,
        here: &mut Directory<'c>,
        path: String,
        entry: &Entry,
        person: Option<&'c str>,
    ) {
        let who = owner(self.config, person, entry.owner());
        let used = entry.used(self.config.clock);
        self.folders.add(&path, who, entry.size(), used);
        here.newest = here.newest.max(used);
        here.owners.insert(who);
        here.amount.add(1, entry.size());
        if let Some(who) = who.filter(|_| used < self.cutoff) {
            let unit = Unit {
                user: who.to_owned(),
                bytes: entry.size(),
                files: 1,
                used,
                identity: entry.identity(),
                directory: false,
            };
            self.units.push((path, unit));
        }
    }

    /// A directory read whole: what of it goes to the one it is in. All of it unused and one
    /// person's, it is one unit. Else nothing of it where it is whole or a mixed one is kept;
    /// else its units, each its own.
    fn close(&mut self, here: Directory<'c>, parent: &mut Directory<'c>) {
        let own = here.entry.used(self.config.clock);
        self.folders.touch(&here.path, own);
        let newest = here.newest.max(own);
        let stale = here.complete && newest < self.cutoff;
        let mut owners = here.owners.iter();
        let person = match (owners.next(), owners.next()) {
            (Some(&Some(person)), None) if stale => Some(person),
            _ => None,
        };
        if let Some(person) = person {
            let unit = Unit {
                user: person.to_owned(),
                bytes: here.amount.bytes,
                files: here.amount.files,
                used: newest,
                identity: here.entry.identity(),
                directory: true,
            };
            self.units.truncate(here.begun);
            self.units.push((here.path, unit));
        } else if here.whole || (!stale && self.config.mixed == Mixed::Keep) {
            self.units.truncate(here.begun);
        }
        parent.newest = parent.newest.max(newest);
        parent.owners.extend(here.owners);
        parent.amount.add(here.amount.files, here.amount.bytes);
        parent.complete &= here.complete;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_in_parts_from_a_base() {
        let parts = |path, base| relative(path, base).join("/");
        assert_eq!(parts("/s/alice/x", "/s"), "alice/x");
        assert_eq!(parts("/s/alice", "/s/"), "alice");
        assert_eq!(parts("/s", "/s"), ".");
        assert_eq!(parts("/t/x", "/s/a"), "../../t/x");
        assert_eq!(
            ["/a/b", "/a", "a", "/a/b/"].map(parent_of),
            ["/a", "/", "", "/a/b"]
        );
    }
}
