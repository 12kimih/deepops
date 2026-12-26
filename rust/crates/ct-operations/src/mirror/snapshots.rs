//! The dated snapshots, and the link that names the newest.

use std::ffi::OsStr;
use std::fs::{self, File, FileTimes};
use std::io;
use std::os::unix::ffi::OsStrExt as _;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;

use super::config::is_day;
use super::fetch::METADATA;
use crate::folders;

pub(super) struct Snapshots<'a> {
    root: &'a Path,
    /// The directory of the snapshots.
    base: PathBuf,
}

impl<'a> Snapshots<'a> {
    pub(super) fn of(root: &'a Path) -> Self {
        Snapshots {
            root,
            base: root.join("snapshots"),
        }
    }

    pub(super) fn path(&self, day: &str) -> PathBuf {
        self.base.join(day)
    }

    /// The dates there are, the oldest first.
    pub(super) fn days(&self) -> Result<Vec<String>, Failure> {
        if !self.base.is_dir() {
            return Ok(Vec::new());
        }
        let mut days = Vec::new();
        for entry in listed(&self.base)? {
            // A name that is no text is no date's.
            let name = entry.file_name().into_string().ok();
            days.extend(name.filter(|name| is_day(name) && entry.path().is_dir()));
        }
        days.sort_unstable();
        Ok(days)
    }

    /// The date the link names; None without a link.
    pub(super) fn latest(&self) -> Option<String> {
        let target = fs::read_link(self.root.join("latest")).ok()?;
        target
            .file_name()
            .map(|name| name.to_string_lossy().into_owned())
    }

    /// Makes good what a run that was stopped left of a snapshot: one moved aside with none in
    /// its place goes back (latest may name it, and with it gone every host's mirror was empty
    /// until the next whole sync), and what was built beside goes.
    pub(super) fn recover(&self) -> Result<(), Failure> {
        if !self.base.is_dir() {
            return Ok(());
        }
        let entries = listed(&self.base)?;
        let mut names: Vec<_> = entries.iter().map(fs::DirEntry::file_name).collect();
        names.sort_unstable();
        for name in &names {
            let path = self.base.join(name);
            let name = name.as_bytes();
            let day = name.strip_prefix(b".old-").map(OsStr::from_bytes);
            match day.map(|day| self.base.join(day)) {
                Some(whole) if !whole.exists() => renamed(&path, &whole)?,
                Some(_) => folders::clear(&path),
                None if name.starts_with(b".new-") => folders::clear(&path),
                None => {}
            }
        }
        Ok(())
    }

    /// Makes a day's snapshot of the repositories, then points latest at it: built beside, moved
    /// into place whole, so a reader sees the old snapshot or the new one.
    pub(super) fn publish<'n>(
        &self,
        names: impl Iterator<Item = &'n str>,
        fetched: &Path,
        day: &str,
    ) -> Result<(), Failure> {
        folders::make(&self.base, 0o755)?;
        self.recover()?;
        let new = self.base.join(format!(".new-{day}"));
        let old = self.base.join(format!(".old-{day}"));
        for name in names {
            link_tree(&fetched.join(name), &new.join(name), Entries::Top)?;
        }
        let whole = self.path(day);
        if whole.exists() {
            renamed(&whole, &old)?;
        }
        renamed(&new, &whole)?;
        folders::clear(&old);
        let link = self.root.join(".latest");
        match fs::remove_file(&link) {
            Err(error) if error.kind() != io::ErrorKind::NotFound => {
                return Err(Failure::file(link, error));
            }
            _ => {}
        }
        let target = format!("snapshots/{day}");
        symlink(&target, &link).map_err(|error| Failure::file(target, error))?;
        renamed(&link, &self.root.join("latest"))
    }

    /// Removes the snapshots past the newest so many, never a pinned one or latest's; the dates
    /// removed.
    pub(super) fn prune(&self, keep: usize, pinned: &[String]) -> Result<Vec<String>, Failure> {
        let mut gone = self.days()?;
        gone.truncate(gone.len().saturating_sub(keep));
        let latest = self.latest();
        gone.retain(|day| !pinned.contains(day) && latest.as_ref() != Some(day));
        for day in &gone {
            let path = self.path(day);
            fs::remove_dir_all(&path).map_err(|error| Failure::file(&path, error))?;
        }
        Ok(gone)
    }
}

fn listed(directory: &Path) -> Result<Vec<fs::DirEntry>, Failure> {
    fs::read_dir(directory)
        .and_then(Iterator::collect)
        .map_err(|error| Failure::file(directory, error))
}

fn renamed(from: &Path, to: &Path) -> Result<(), Failure> {
    fs::rename(from, to).map_err(|error| Failure::file(from, error))
}

/// How the files of a directory get into its copy.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Entries {
    /// By a hard link: the same file, no second space.
    Linked,
    /// The same, of the repository's own top directory: the metadata in it is copied.
    Top,
    /// Written anew: reposync may write the metadata again in place.
    Copied,
}

/// Makes a copy of a repository's directory: each package linked, the metadata copied, a link to
/// a directory made anew. A directory that cannot be read ends it: a snapshot that lacks part of
/// its repository is never published.
fn link_tree(from: &Path, to: &Path, entries: Entries) -> Result<(), Failure> {
    let listing = listed(from)?;
    folders::make(to, 0o755)?;
    for entry in listing {
        let (source, copy) = (entry.path(), to.join(entry.file_name()));
        if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            let below = match entries {
                Entries::Top if entry.file_name() == METADATA => Entries::Copied,
                Entries::Top => Entries::Linked,
                same => same,
            };
            link_tree(&source, &copy, below)?;
            continue;
        }
        if source.is_dir() {
            let target = fs::read_link(&source).map_err(|error| Failure::file(&source, error))?;
            symlink(&target, &copy).map_err(|error| Failure::file(&target, error))?;
            continue;
        }
        let made = match entries {
            Entries::Top | Entries::Linked => fs::hard_link(&source, &copy),
            Entries::Copied => copied(&source, &copy),
        };
        made.map_err(|error| Failure::file(&source, error))?;
    }
    Ok(())
}

/// Copies a file with its mode and its times.
fn copied(from: &Path, to: &Path) -> io::Result<()> {
    fs::copy(from, to)?;
    let source = fs::metadata(from)?;
    let times = FileTimes::new()
        .set_accessed(source.accessed()?)
        .set_modified(source.modified()?);
    File::options().read(true).open(to)?.set_times(times)
}
