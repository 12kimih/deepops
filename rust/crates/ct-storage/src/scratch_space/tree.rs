//! Entries below a root others write in, reached and removed by open directories: a directory
//! somebody swaps for a link leads nowhere.

use std::ffi::{OsStr, OsString};
use std::io;
use std::os::fd::{AsFd, BorrowedFd, OwnedFd};

use ct_site::enforcement::Mode;
use ct_sys::files::Identity;
use ct_walk::Clock;
use nix::dir::Dir;
use nix::errno::Errno;
use nix::fcntl::{AT_FDCWD, AtFlags, OFlag, openat};
use nix::sys::stat::{FileStat, Mode as Permissions, SFlag, fstat, fstatat};
use nix::unistd::{UnlinkatFlags, Whence, lseek, unlinkat};

use super::lists::escape;
use crate::fault::Error;
use crate::names;

/// The most directories below a unit's own, one in another, that are read. Each holds a
/// descriptor open while those below it are read, and a process has 1024 by default.
const DEEPEST: usize = 989;

/// What an entry is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Kind {
    Directory,
    /// A regular file or a symbolic link.
    File,
    /// A socket, a pipe, a device: not the cleanup's.
    Other,
}

/// An entry as it was looked at, never followed.
#[derive(Debug, Clone, Copy)]
pub(super) struct Entry {
    stat: FileStat,
}

impl Entry {
    pub(super) fn below(directory: impl AsFd, name: &OsStr) -> Result<Self, Errno> {
        let stat = fstatat(directory, name, AtFlags::AT_SYMLINK_NOFOLLOW)?;
        Ok(Entry { stat })
    }

    pub(super) fn at(path: &str) -> Result<Self, Error> {
        Entry::below(AT_FDCWD, &names::os(path)).map_err(|error| Error::at(path, error))
    }

    pub(super) fn kind(&self) -> Kind {
        match SFlag::from_bits_truncate(self.stat.st_mode) & SFlag::S_IFMT {
            SFlag::S_IFDIR => Kind::Directory,
            SFlag::S_IFREG | SFlag::S_IFLNK => Kind::File,
            _ => Kind::Other,
        }
    }

    pub(super) fn device(&self) -> u64 {
        self.stat.st_dev
    }

    pub(super) fn owner(&self) -> i64 {
        self.stat.st_uid.into()
    }

    pub(super) fn group(&self) -> u32 {
        self.stat.st_gid
    }

    pub(super) fn size(&self) -> i64 {
        self.stat.st_size
    }

    pub(super) fn identity(&self) -> Identity {
        Identity {
            device: self.stat.st_dev,
            inode: self.stat.st_ino,
            owner: self.stat.st_uid,
        }
    }

    /// When it was last used, by the clock: a directory never by its access time, which anyone's
    /// listing of it moves.
    pub(super) fn used(&self, clock: Clock) -> f64 {
        let at = |seconds: i64, nanoseconds: i64| {
            ct_text::number::float(seconds) + ct_text::number::float(nanoseconds) * 1e-9
        };
        let st = &self.stat;
        let changed = at(st.st_mtime, st.st_mtime_nsec).max(at(st.st_ctime, st.st_ctime_nsec));
        if clock == Clock::Access && self.kind() != Kind::Directory {
            changed.max(at(st.st_atime, st.st_atime_nsec))
        } else {
            changed
        }
    }
}

const DIRECTORY: OFlag = OFlag::O_RDONLY
    .union(OFlag::O_DIRECTORY)
    .union(OFlag::O_CLOEXEC);
const NO_LINK: OFlag = DIRECTORY.union(OFlag::O_NOFOLLOW);

/// A directory opened so that listing it leaves no trace: reading one moves its access time.
/// Only its owner and root may ask that; for anyone else it is opened without.
fn open_listed(directory: impl AsFd, name: &OsStr, flags: OFlag) -> Result<OwnedFd, Errno> {
    let directory = directory.as_fd();
    match openat(
        directory,
        name,
        flags | OFlag::O_NOATIME,
        Permissions::empty(),
    ) {
        Err(Errno::EPERM | Errno::EACCES) => openat(directory, name, flags, Permissions::empty()),
        other => other,
    }
}

/// The names in an open directory as they stream, the descriptor left with the caller.
pub(super) fn listed(
    directory: BorrowedFd<'_>,
) -> io::Result<impl Iterator<Item = io::Result<OsString>> + use<>> {
    use std::os::unix::ffi::OsStrExt as _;
    // A second reading starts anew: the place in the list is the descriptor's, copies included.
    lseek(directory, 0, Whence::SeekSet)?;
    let own = Dir::from_fd(directory.try_clone_to_owned()?)?;
    let name = |entry: nix::Result<nix::dir::Entry>| {
        let entry = entry?;
        Ok(OsStr::from_bytes(entry.file_name().to_bytes()).to_owned())
    };
    let own_or_parent =
        |name: &io::Result<OsString>| name.as_ref().is_ok_and(|name| name == "." || name == "..");
    Ok(own
        .into_iter()
        .map(name)
        .filter(move |name| !own_or_parent(name)))
}

/// The directory an entry is in, held open, and the entry's name.
#[derive(Debug)]
pub(super) struct Parent {
    pub(super) directory: OwnedFd,
    pub(super) name: OsString,
}

/// Reaches a path below the root one directory at a time, following no link and leaving the
/// root's file system for none.
pub(super) fn open_parent(root: &str, path: &str) -> Result<Parent, Error> {
    let own = |words: &'static str| Error::at(path, io::Error::other(words));
    let mut parts = super::walk::relative(path, root);
    let name = parts.pop().unwrap_or_default();
    let first = parts.first().unwrap_or(&name);
    if matches!(first.as_str(), "" | "." | "..") {
        return Err(own("not under the root"));
    }
    let open = |directory: BorrowedFd<'_>, name: &str| {
        openat(
            directory,
            names::os(name).as_os_str(),
            NO_LINK,
            Permissions::empty(),
        )
        .map_err(|error| Error::at(name, error))
    };
    let mut directory = open(AT_FDCWD, root)?;
    let device = |directory: &OwnedFd| {
        let stat = fstat(directory).map_err(Error::unnamed)?;
        Ok::<u64, Error>(stat.st_dev)
    };
    let here = device(&directory)?;
    for part in &parts {
        directory = open(directory.as_fd(), part)?;
        if device(&directory)? != here {
            return Err(own("another filesystem"));
        }
    }
    Ok(Parent {
        directory,
        name: names::os(&name),
    })
}

/// Opens a directory to list it: below the root as [`open_parent`] reaches it, elsewhere by its
/// path.
pub(super) fn open_directory(root: Option<&str>, path: &str) -> Result<OwnedFd, Error> {
    let below = root.filter(|root| path.starts_with(&format!("{root}/")));
    let Some(root) = below else {
        return open_listed(AT_FDCWD, &names::os(path), DIRECTORY)
            .map_err(|error| Error::at(path, error));
    };
    let parent = open_parent(root, path)?;
    open_listed(&parent.directory, &parent.name, NO_LINK).map_err(|error| Error::at(path, error))
}

/// Says of an entry why it must stay, or None.
pub(super) trait Judge {
    fn stays(&self, entry: &Entry) -> Option<String>;
}

/// Why a unit was kept, in words for the run's log.
type Kept = String;

/// What ends the reading of a directory before its end.
enum Stop {
    /// An entry that stays: its path from the directory, and why.
    Kept(Kept),
    /// The directories go on past [`DEEPEST`]; which one said so is nothing to tell.
    TooDeep,
}

impl From<Stop> for Kept {
    fn from(stop: Stop) -> Self {
        match stop {
            Stop::Kept(why) => why,
            Stop::TooDeep => "nested too deep to read whole".to_owned(),
        }
    }
}

/// The unit a removal is asked for, as the walk saw it.
#[derive(Debug, Clone, Copy)]
pub(super) struct Seen<'a> {
    pub(super) path: &'a str,
    pub(super) identity: Identity,
    pub(super) directory: bool,
}

/// Removes a unit if it is still the one the walk saw and the judge finds nothing of it used or
/// another's: None when it went, else why not. A directory is read whole first and removed only
/// when all of it passes, then from its deepest entries up, each judged again: one used between
/// the two readings stops it there, the rest kept. Refused unless the rule is on enforce.
pub(super) fn remove_unit(
    root: &str,
    unit: Seen<'_>,
    judge: &impl Judge,
    mode: Mode,
) -> Result<Option<Kept>, Error> {
    mode.require(&format!("remove {}", escape(unit.path)))?;
    let parent = open_parent(root, unit.path)?;
    let failed = |error: Errno| Error::at(unit.path, error);
    let entry = Entry::below(&parent.directory, &parent.name).map_err(failed)?;
    let (kind, listed) = if unit.directory {
        (Kind::Directory, "folder")
    } else {
        (Kind::File, "file")
    };
    if entry.identity() != unit.identity || entry.kind() != kind {
        return Ok(Some(format!(
            "it is no longer the {listed} that was listed"
        )));
    }
    if let Some(why) = judge.stays(&entry) {
        return Ok(Some(why));
    }
    if !unit.directory {
        unlinkat(
            &parent.directory,
            parent.name.as_os_str(),
            UnlinkatFlags::NoRemoveDir,
        )
        .map_err(failed)?;
        return Ok(None);
    }
    let directory = open_listed(&parent.directory, &parent.name, NO_LINK).map_err(failed)?;
    let mut tree = Tree {
        device: entry.device(),
        judge,
        removes: false,
    };
    if let Some(stop) = tree.whole(directory.as_fd(), 0)? {
        return Ok(Some(stop.into()));
    }
    tree.removes = true;
    if let Some(stop) = tree.whole(directory.as_fd(), 0)? {
        let why = Kept::from(stop);
        return Ok(Some(format!(
            "{why} (found while removing: the rest of it is kept)"
        )));
    }
    drop(directory);
    unlinkat(
        &parent.directory,
        parent.name.as_os_str(),
        UnlinkatFlags::RemoveDir,
    )
    .map_err(failed)?;
    Ok(None)
}

struct Tree<'j, J> {
    device: u64,
    judge: &'j J,
    /// Each entry is removed once it is judged, its contents first.
    removes: bool,
}

impl<J: Judge> Tree<'_, J> {
    /// Judges every entry under an open directory, deepest first: None when all of it passed
    /// (and went), else why not, at the first that did not.
    fn whole(&self, directory: BorrowedFd<'_>, depth: usize) -> Result<Option<Stop>, Error> {
        if depth > DEEPEST {
            return Ok(Some(Stop::TooDeep));
        }
        let names: Vec<OsString> = listed(directory)
            .and_then(Iterator::collect)
            .map_err(Error::unnamed)?;
        for name in names {
            let entry = Entry::below(directory, &name).map_err(Error::unnamed)?;
            let kept = |after: &str| {
                let shown = escape(&names::text(&name));
                Ok(Some(Stop::Kept(format!("{shown}{after}"))))
            };
            if entry.device() != self.device {
                return kept(": another filesystem");
            }
            let kind = entry.kind();
            if kind == Kind::Other {
                return kept(": neither a file nor a directory");
            }
            if let Some(why) = self.judge.stays(&entry) {
                return kept(&format!(": {why}"));
            }
            let mut flag = UnlinkatFlags::NoRemoveDir;
            if kind == Kind::Directory {
                let below = open_listed(directory, &name, NO_LINK).map_err(Error::unnamed)?;
                match self.whole(below.as_fd(), depth + 1)? {
                    Some(Stop::Kept(why)) => return kept(&format!("/{why}")),
                    Some(Stop::TooDeep) => return Ok(Some(Stop::TooDeep)),
                    None => flag = UnlinkatFlags::RemoveDir,
                }
            }
            if self.removes {
                unlinkat(directory, name.as_os_str(), flag).map_err(Error::unnamed)?;
            }
        }
        Ok(None)
    }
}

/// Removes an empty directory below the root.
pub(super) fn remove_directory(root: &str, path: &str) -> Result<(), Error> {
    let parent = open_parent(root, path)?;
    unlinkat(
        &parent.directory,
        parent.name.as_os_str(),
        UnlinkatFlags::RemoveDir,
    )
    .map_err(|error| Error::at(path, error))
}

/// Opens the directory a list is put in, itself no link.
pub(super) fn open_for_list(path: &str) -> Result<OwnedFd, Error> {
    openat(
        AT_FDCWD,
        names::os(path).as_os_str(),
        NO_LINK,
        Permissions::empty(),
    )
    .map_err(|error| Error::at(path, error))
}

#[cfg(test)]
mod tests {
    use std::fs::{self, File};
    use std::os::unix::fs::{MetadataExt as _, symlink};
    use std::path::PathBuf;

    use super::*;

    /// A root of its own with alice's folder and bob's, gone with the test.
    struct Scratch(PathBuf);

    impl Scratch {
        fn new(name: &str) -> Self {
            let own = format!("ct-storage-{name}-{}", std::process::id());
            let top = std::env::temp_dir().join(own);
            for (folder, file) in [("alice/sub", "x"), ("bob/data", "x")] {
                fs::create_dir_all(top.join(folder)).unwrap();
                File::create(top.join(folder).join(file)).unwrap();
            }
            Scratch(top)
        }

        fn path(&self, below: &str) -> String {
            names::text(self.0.join(below).as_os_str())
        }

        /// Alice puts a link to bob's folder where hers was.
        fn swap(&self) {
            fs::rename(self.0.join("alice/sub"), self.0.join("alice/real")).unwrap();
            symlink("../bob/data", self.0.join("alice/sub")).unwrap();
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            _ = fs::remove_dir_all(&self.0);
        }
    }

    /// Lets everything go.
    struct Anything;

    impl Judge for Anything {
        fn stays(&self, _: &Entry) -> Option<String> {
            None
        }
    }

    #[test]
    fn a_directory_swapped_for_a_link_leads_nowhere() {
        let scratch = Scratch::new("swapped");
        let (root, path) = (scratch.path(""), scratch.path("alice/sub"));
        let root = root.trim_end_matches('/');
        let unit = Seen {
            path: &path,
            identity: Entry::at(&path).unwrap().identity(),
            directory: true,
        };
        scratch.swap();
        assert!(open_directory(Some(root), &path).is_err());
        assert!(open_parent(root, &format!("{path}/x")).is_err());
        let kept = remove_unit(root, unit, &Anything, Mode::Enforce).unwrap();
        assert_eq!(kept.unwrap(), "it is no longer the folder that was listed");
        assert!(scratch.0.join("bob/data/x").exists() && scratch.0.join("alice/real/x").exists());
    }

    #[test]
    fn an_open_directory_is_the_one_that_was_opened_whatever_has_its_name() {
        let scratch = Scratch::new("handle");
        let root = scratch.path("");
        let root = root.trim_end_matches('/');
        let directory = open_directory(Some(root), &scratch.path("alice/sub")).unwrap();
        scratch.swap();
        let names: Vec<OsString> = listed(directory.as_fd())
            .unwrap()
            .collect::<Result<_, _>>()
            .unwrap();
        assert_eq!(names, ["x"]);
        let seen = Entry::below(&directory, &names[0]).unwrap().identity();
        let own = fs::symlink_metadata(scratch.0.join("alice/real/x")).unwrap();
        assert_eq!((seen.device, seen.inode), (own.dev(), own.ino()));
    }

    #[test]
    fn nothing_is_removed_but_on_enforce_or_outside_the_root() {
        let scratch = Scratch::new("enforce");
        let (root, path) = (scratch.path("alice"), scratch.path("bob/data"));
        let unit = Seen {
            path: &path,
            identity: Entry::at(&path).unwrap().identity(),
            directory: true,
        };
        assert!(remove_unit(&root, unit, &Anything, Mode::Enforce).is_err());
        let whole = scratch.path("");
        let whole = whole.trim_end_matches('/');
        assert!(remove_unit(whole, unit, &Anything, Mode::Report).is_err());
        assert!(scratch.0.join("bob/data/x").exists());
        assert_eq!(
            remove_unit(whole, unit, &Anything, Mode::Enforce).unwrap(),
            None
        );
        assert!(!scratch.0.join("bob/data").exists());
    }
}
