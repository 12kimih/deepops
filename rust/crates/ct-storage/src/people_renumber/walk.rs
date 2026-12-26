//! One walk of every local filesystem, in which each file, directory and link gets its new
//! owner and group, read from its owner before the walk.
//!
//! An entry is looked at by its name in an open directory and, where it moves, held open and
//! seen to be the same before anything of it changes. What `chown` clears is put back: the
//! set-ID bits and the capabilities.

use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::ffi::OsStr;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::Duration;

use ct_sys::exits::{Failure, reason};
use ct_sys::{output, signals};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::text::words;
use ct_walk::{table, unescaped};
use rustix::fs::{XattrFlags, getxattr, setxattr};
use rustix::io::Errno;

use super::plan::Numbers;
use crate::handles::{Directory, Look};

/// Filesystems that keep owners on a disk of this host. The others (tmpfs, proc, a network
/// one) are not this host's files, or are gone at the next boot.
const LOCAL: [&str; 7] = ["ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "jfs"];
const ACL_ACCESS: &str = "system.posix_acl_access";
const ACL_DEFAULT: &str = "system.posix_acl_default";
const CAPABILITY: &str = "security.capability";
/// The tags of an ACL's entries that name an account or a group.
const ACL_USER: u16 = 0x02;
const ACL_GROUP: u16 = 0x08;
/// The first size a value is read into; an ACL of a few names fits.
const USUAL: usize = 1 << 10;
/// The largest value an attribute can have.
const LARGEST: usize = 1 << 16;
/// The errors of a filesystem kept in words.
const ERRORS_KEPT: usize = 20;
/// Between two lines on how far the walks are, and between two looks whether they are done.
const PROGRESS: Duration = Duration::from_secs(60);
const LOOK: Duration = Duration::from_millis(50);

/// A directory to walk, by its path and by what it was when it was seen.
struct Step {
    path: PathBuf,
    seen: Look,
}

/// The new numbers of an entry, and its ACLs as they become.
struct Moves {
    uid: Option<u32>,
    gid: Option<u32>,
    acls: Vec<(&'static str, Vec<u8>)>,
}

#[derive(Default)]
struct Progress {
    seen: i64,
    changed: i64,
    errors: i64,
    first_errors: Vec<String>,
    left: VecDeque<Step>,
    /// The steps taken and not finished.
    taken: usize,
    /// The inodes of files with several names, each moved by the first name met.
    links: BTreeSet<u64>,
}

impl Progress {
    fn is_done(&self) -> bool {
        self.left.is_empty() && self.taken == 0
    }
}

/// One filesystem's walk, its workers sharing what is left to do.
struct Walk<'a> {
    /// The device as the mount table has it.
    device: String,
    path: PathBuf,
    numbers: &'a Numbers,
    progress: Mutex<Progress>,
    /// A step was added, or the last one finished.
    news: Condvar,
}

/// The local filesystems, one path each by device: the mount of its root, since a bind mount
/// of a directory in it shows the same files again.
fn filesystems(table: &str) -> BTreeMap<String, String> {
    let mut found: BTreeMap<&str, (usize, &str)> = BTreeMap::new();
    for line in table.lines() {
        let (left, right) = line.split_once(" - ").unwrap_or((line, ""));
        let (fields, right) = (words(left), words(right));
        let (Some(device), Some(root), Some(path)) = (fields.get(2), fields.get(3), fields.get(4))
        else {
            continue;
        };
        if !right.first().is_some_and(|fstype| LOCAL.contains(fstype)) {
            continue;
        }
        let length = root.chars().count();
        if found
            .get(device)
            .is_none_or(|(shortest, _)| length < *shortest)
        {
            found.insert(device, (length, path));
        }
    }
    let paths = found.into_iter();
    paths
        .map(|(device, (_, path))| (device.to_owned(), unescaped(path)))
        .collect()
}

/// An ACL's attribute (version 2) with its named accounts and groups moved; None when none does.
fn renumbered(value: &[u8], numbers: &Numbers) -> Option<Vec<u8>> {
    let (head, entries) = value.split_first_chunk::<4>()?;
    let (entries, rest) = entries.as_chunks::<8>();
    if !rest.is_empty() {
        return None;
    }
    let (mut out, mut moved) = (head.to_vec(), false);
    for entry in entries {
        let [a, b, c, d, number @ ..] = *entry;
        let number = u32::from_le_bytes(number);
        let new = match u16::from_le_bytes([a, b]) {
            ACL_USER => numbers.uids.new_of(number),
            ACL_GROUP => numbers.gids.new_of(number),
            _ => None,
        };
        moved |= new.is_some();
        out.extend([a, b, c, d]);
        out.extend(new.unwrap_or(number).to_le_bytes());
    }
    moved.then_some(out)
}

/// The value of an entry's attribute; None where it has none, or its filesystem has none.
fn attribute(path: &Path, name: &str) -> io::Result<Option<Vec<u8>>> {
    let mut size = USUAL;
    loop {
        let mut value = vec![0; size];
        match getxattr(path, name, &mut value[..]) {
            Ok(length) => {
                value.truncate(length);
                return Ok(Some(value));
            }
            Err(Errno::NODATA | Errno::NOTSUP) => return Ok(None),
            Err(Errno::RANGE) if size < LARGEST => size = LARGEST,
            Err(error) => return Err(error.into()),
        }
    }
}

impl Walk<'_> {
    fn progress(&self) -> MutexGuard<'_, Progress> {
        // A thread that panicked ended the program, so nobody finds the lock poisoned.
        self.progress.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn error(&self, path: &Path, error: &io::Error) {
        if error.kind() == io::ErrorKind::NotFound {
            // Gone meanwhile: a root service's file.
            return;
        }
        let mut now = self.progress();
        now.errors += 1;
        if now.first_errors.len() < ERRORS_KEPT {
            let line = format!("{}: {}", path.display(), reason(error));
            now.first_errors.push(line);
        }
    }

    /// Gives one entry of an open directory its new numbers; whether it got any.
    fn fix(&self, directory: &Directory, name: &OsStr, seen: &Look) -> io::Result<bool> {
        // One filesystem: the inode number is the file.
        if seen.has_other_names() && !self.progress().links.insert(seen.identity.inode) {
            return Ok(false);
        }
        // Most entries keep theirs and are looked at by name. One that does not is held open and
        // looked at again, and what is changed is what is held: whoever writes in its directory
        // can put another entry in its place at any time.
        if self.moves(&directory.path_of(name), seen)?.is_none() {
            return Ok(false);
        }
        let entry = directory.hold(name)?;
        let seen = &entry.look;
        let held = entry.path();
        let Some(Moves { uid, gid, acls }) = self.moves(&held, seen)? else {
            return Ok(false);
        };
        if uid.is_some() || gid.is_some() {
            let capabilities = if seen.is_file() {
                attribute(&held, CAPABILITY)?
            } else {
                None
            };
            entry.give(uid, gid)?;
            if !seen.is_link() && seen.sets_id() {
                entry.set_permissions(seen.permissions())?;
            }
            if let Some(value) = capabilities {
                setxattr(&held, CAPABILITY, &value, XattrFlags::empty())?;
            }
        }
        for (name, value) in acls {
            setxattr(&held, name, &value, XattrFlags::empty())?;
        }
        Ok(true)
    }

    /// What of an entry moves, as its look and its ACLs say; None where nothing does.
    fn moves(&self, path: &Path, seen: &Look) -> io::Result<Option<Moves>> {
        let uid = self.numbers.uids.new_of(seen.owner());
        let gid = self.numbers.gids.new_of(seen.gid);
        let acls = if seen.is_link() {
            Vec::new()
        } else {
            self.acls(path, seen)?
        };
        let some = uid.is_some() || gid.is_some() || !acls.is_empty();
        Ok(some.then_some(Moves { uid, gid, acls }))
    }

    /// The ACLs of an entry that name a number that moves, as they become.
    fn acls(&self, path: &Path, seen: &Look) -> io::Result<Vec<(&'static str, Vec<u8>)>> {
        let kinds = [Some(ACL_ACCESS), seen.is_directory().then_some(ACL_DEFAULT)];
        let mut out = Vec::new();
        for name in kinds.into_iter().flatten() {
            let value = attribute(path, name)?.unwrap_or_default();
            out.extend(renumbered(&value, self.numbers).map(|new| (name, new)));
        }
        Ok(out)
    }

    /// Everything directly in one directory; the directories in it are steps of their own.
    fn walk(&self, step: &Step) {
        let opened = Directory::open(&step.path).and_then(|directory| {
            // Its owner is new by now; the device and the inode say which it is.
            if directory.own()?.is_same_entry(&step.seen) {
                let names = directory.names()?;
                return Ok((directory, names));
            }
            // Another directory has the path by now.
            Err(io::ErrorKind::NotFound.into())
        });
        let (directory, names) = match opened {
            Ok(opened) => opened,
            Err(error) => return self.error(&step.path, &error),
        };
        let device = step.seen.identity.device;
        let (mut seen, mut changed) = (0, 0);
        for name in names {
            let path = step.path.join(&name);
            let look = match directory.look(&name) {
                Ok(Some(look)) => look,
                Ok(None) => continue,
                Err(error) => {
                    self.error(&path, &error);
                    continue;
                }
            };
            if look.identity.device != device {
                // Another filesystem's mount point: its own walk.
                continue;
            }
            seen += 1;
            match self.fix(&directory, &name, &look) {
                Ok(fixed) => changed += i64::from(fixed),
                Err(error) => self.error(&path, &error),
            }
            if look.is_directory() {
                self.progress().left.push_back(Step { path, seen: look });
                self.news.notify_one();
            }
        }
        let mut now = self.progress();
        now.seen += seen;
        now.changed += changed;
    }

    /// Takes steps until none is left, or the program is asked to stop.
    fn work(&self) {
        let mut now = self.progress();
        while !now.is_done() && signals::check().is_ok() {
            let Some(step) = now.left.pop_front() else {
                now = self.news.wait(now).unwrap_or_else(PoisonError::into_inner);
                continue;
            };
            now.taken += 1;
            drop(now);
            self.walk(&step);
            now = self.progress();
            now.taken -= 1;
        }
        self.news.notify_all();
    }

    /// The top directory itself, which is no entry of the walk.
    fn begin(&self) -> io::Result<()> {
        let top = Directory::reach(&self.path)?;
        let own = top.own()?;
        // By the one name a directory has in itself.
        let changed = self.fix(&top, OsStr::new("."), &own)?;
        let mut now = self.progress();
        now.seen += 1;
        now.changed += i64::from(changed);
        let path = self.path.clone();
        now.left.push_back(Step { path, seen: own });
        Ok(())
    }

    fn to_json(&self) -> Json {
        let now = self.progress();
        object([
            ("device", self.device.as_str().into()),
            ("path", self.path.to_string_lossy().into_owned().into()),
            ("seen", now.seen.into()),
            ("changed", now.changed.into()),
            ("errors", now.errors.into()),
            ("first_errors", now.first_errors.clone().into()),
        ])
    }
}

/// How far each walk is, on one line.
fn say(walks: &[Walk<'_>]) -> Result<(), Failure> {
    let one = |walk: &Walk<'_>| {
        let now = walk.progress();
        let path = walk.path.to_string_lossy().into_owned();
        (path, Json::from(vec![now.seen, now.changed]))
    };
    let line: Map = walks.iter().map(one).collect();
    output::write(&(dumps(&Json::Map(line), Style::default()) + "\n"))
}

/// Says how far the walks are, every minute and at their end.
fn watch(walks: &[Walk<'_>]) -> Result<(), Failure> {
    if walks.is_empty() {
        return Ok(());
    }
    let done = || walks.iter().all(|walk| walk.progress().is_done());
    loop {
        let mut left = PROGRESS;
        while !left.is_zero() && !done() {
            signals::sleep(LOOK)?;
            left = left.saturating_sub(LOOK);
        }
        let ended = done();
        say(walks)?;
        if ended {
            return Ok(());
        }
    }
}

/// Every local filesystem at once, each with threads of its own: they wait for the disks, not
/// for a processor. The counts of each.
pub(super) fn all(numbers: &Numbers, workers: usize) -> Result<Vec<Json>, Failure> {
    let table = table().map_err(|error| Failure::file(ct_walk::MOUNTINFO, error))?;
    let walks: Vec<Walk<'_>> = filesystems(&table)
        .into_iter()
        .map(|(device, path)| Walk {
            device,
            path: path.into(),
            numbers,
            progress: Mutex::default(),
            news: Condvar::new(),
        })
        .collect();
    for walk in &walks {
        walk.begin()
            .map_err(|error| Failure::file(&walk.path, error))?;
    }
    thread::scope(|threads| {
        for walk in &walks {
            for _ in 0..workers.max(1) {
                threads.spawn(|| walk.work());
            }
        }
        watch(&walks)
    })?;
    Ok(walks.iter().map(Walk::to_json).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_filesystem_is_walked_by_the_mount_of_its_root() {
        let table = "22 1 259:4 / / rw - ext4 /dev/a rw\n\
                     31 22 259:1 /sw /sw rw - xfs /dev/b rw\n\
                     30 22 259:1 / /media/ssd\\040one rw - xfs /dev/b rw\n\
                     32 22 0:5 / /run rw - tmpfs tmpfs rw\n\
                     33 22 0:50 / /mnt/nfs rw - nfs4 h:/x rw\n";
        let found: Vec<_> = filesystems(table).into_iter().collect();
        let of = |device: &str, path: &str| (device.to_owned(), path.to_owned());
        assert_eq!(found, [of("259:1", "/media/ssd one"), of("259:4", "/")]);
    }
}
