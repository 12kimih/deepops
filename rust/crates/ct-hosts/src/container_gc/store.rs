//! A user's store on the disk: finding it, when it was used, and removing what it holds.
//!
//! The parent may be a directory every user writes in, so nothing is taken by its name alone: a
//! store is held open, never followed as a link, and looked at once more before it is emptied;
//! the trash is made under a name nobody can guess.

use std::collections::HashSet;
use std::fs::{self, DirBuilder, File, Metadata};
use std::io::{self, Read as _};
use std::ops::ControlFlow;
use std::os::fd::{AsFd as _, OwnedFd};
use std::os::unix::fs::{DirBuilderExt as _, MetadataExt as _};
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_site::enforcement::Mode;
use ct_sys::exits::{Failure, numbered};
use ct_sys::files::{Entry, Identity, rename_seen};
use ct_sys::proc::{Call, Failed, How};
use ct_sys::time;
use ct_text::number::float;
use ct_text::text::repr;
use ct_walk::{Clock, directory_use, last_use, names, open_directory, walk};
use nix::dir::Dir;
use nix::errno::Errno;
use nix::fcntl::{AT_FDCWD, OFlag, open, renameat};
use nix::sys::stat::{Mode as FileMode, fstat};
use nix::sys::statvfs::statvfs;
use nix::unistd::geteuid;

use super::log;

/// How a tool writes the user's number in its settings.
const UID_TOKENS: [&str; 3] = ["$(id -u)", "${UID}", "$UID"];
const REMOVE_TIMEOUT: Duration = Duration::from_hours(1);
/// The entries [`held`] looks at in one store: past it the size is short, so report counts no
/// more than enforce would remove.
const HELD_BUDGET: u64 = 10_000_000;
const TRASH: &str = ".gc-";

/// Where a tool keeps its users' stores: a directory, and what stands around the user's number
/// in each name.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Template {
    pub(super) parent: PathBuf,
    before: String,
    after: String,
}

/// One user's store.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(super) struct Store {
    pub(super) uid: i64,
    pub(super) path: PathBuf,
}

impl Template {
    /// None for a path whose last component does not carry the user's number, or that has
    /// another variable.
    pub(super) fn read(value: &str) -> Option<Self> {
        let path = value.strip_prefix('/')?.trim_end_matches('/');
        let (parent, name) = path.rsplit_once('/').unwrap_or(("", path));
        let token = UID_TOKENS.into_iter().find(|token| name.contains(token))?;
        let (before, after) = name.split_once(token)?;
        if [parent, before, after]
            .iter()
            .any(|part| part.contains('$'))
        {
            return None;
        }
        Some(Template {
            parent: PathBuf::from(format!("/{}", parent.trim_end_matches('/'))),
            before: before.to_owned(),
            after: after.to_owned(),
        })
    }

    fn uid_of(&self, name: &str) -> Option<i64> {
        let digits = name.strip_prefix(&self.before)?.strip_suffix(&self.after)?;
        let digits = Some(digits).filter(|own| own.bytes().all(|b| b.is_ascii_digit()))?;
        digits.parse().ok()
    }

    /// The stores there are, by number: real directories owned by the user their name carries.
    pub(super) fn stores(&self, uid_min: i64) -> Vec<Store> {
        // Without the directory nobody has a store.
        let entries = fs::read_dir(&self.parent).into_iter().flatten();
        let mut found: Vec<Store> = entries
            .filter_map(Result::ok)
            .filter_map(|entry| {
                let uid = self.uid_of(entry.file_name().to_str()?)?;
                let path = entry.path();
                let own = path.symlink_metadata().ok()?;
                let theirs = uid >= uid_min && own.is_dir() && i64::from(own.uid()) == uid;
                theirs.then_some(Store { uid, path })
            })
            .collect();
        found.sort();
        found
    }
}

/// `str(error)` of an `OSError` that names one file, or the two of a move.
fn words(error: &io::Error, path: &Path, to: Option<&Path>) -> String {
    let own = |path: &Path| repr(&path.display().to_string());
    match to {
        Some(to) => format!("{}: {} -> {}", numbered(error), own(path), own(to)),
        None => format!("{}: {}", numbered(error), own(path)),
    }
}

impl Store {
    pub(super) fn holds_anything(&self) -> bool {
        open_directory(&self.path).is_ok_and(|own| names(own).next().is_some())
    }

    /// Moves what the store holds (itself too when its user left) into a fresh trash directory
    /// beside it, then deletes the trash. Whether the store went: a failure is said, and the run
    /// goes on with the next. Refused unless the mode is enforce.
    pub(super) fn remove(&self, left: bool, mode: Mode) -> Result<bool, Failure> {
        let shown = self.path.display();
        mode.require(&format!("remove {shown}"))?;
        let parent = self.path.parent().unwrap_or(Path::new("/"));
        let trash = match private_directory(parent) {
            Ok(trash) => trash,
            Err((path, error)) => {
                let why = words(&error, &path, None);
                log(&format!("could not remove {shown}: {why}"));
                return Ok(false);
            }
        };
        let moved = if left {
            self.take(&trash.join("store"))
        } else {
            self.empty(&trash)
        };
        if let Err(why) = &moved {
            log(&format!("could not remove {shown}: {why}"));
        }
        Ok(remove_trash(&trash)? && moved.is_ok())
    }

    /// Moves the store itself, held open from the look at whose it is until it has moved: whoever
    /// writes beside it can put another directory in its place at any time.
    fn take(&self, to: &Path) -> Result<(), String> {
        let failed = |error: io::Error| words(&error, &self.path, None);
        let held = Entry::hold(&self.path).map_err(failed)?;
        let seen = Identity::from(&held.metadata().map_err(failed)?);
        let moved = i64::from(seen.owner) == self.uid
            && rename_seen(&self.path, to, seen)
                .map_err(|error| words(&error, &self.path, Some(to)))?;
        moved
            .then_some(())
            .ok_or_else(|| format!("no longer uid {}'s", self.uid))
    }

    /// Moves what the directory holds into the trash. It is held open and never followed as a
    /// link, so nobody can put another directory in its place meanwhile.
    fn empty(&self, trash: &Path) -> Result<(), String> {
        let failed = |error: Errno| words(&error.into(), &self.path, None);
        let flags = OFlag::O_RDONLY | OFlag::O_DIRECTORY | OFlag::O_NOFOLLOW | OFlag::O_CLOEXEC;
        let held: OwnedFd = open(&self.path, flags, FileMode::empty()).map_err(failed)?;
        if i64::from(fstat(&held).map_err(failed)?.st_uid) != self.uid {
            return Err(format!("no longer uid {}'s", self.uid));
        }
        let listed = held
            .try_clone()
            .map_err(|error| words(&error, &self.path, None))?;
        // The names first: what is moved out of a directory changes its listing.
        let listed: Vec<_> = names(Dir::from_fd(listed).map_err(failed)?).collect();
        for name in listed {
            let (from, to) = (Path::new(&name), trash.join(&name));
            let moved = renameat(held.as_fd(), from, AT_FDCWD, &to);
            moved.map_err(|error| words(&error.into(), from, Some(&to)))?;
        }
        Ok(())
    }
}

/// A new directory of ours alone, under a name nobody can guess: whoever writes to the parent too
/// can neither take it nor stand in its way.
fn private_directory(parent: &Path) -> Result<PathBuf, (PathBuf, io::Error)> {
    const LETTERS: &[u8; 32] = b"abcdefghijklmnopqrstuvwxyz012345";
    loop {
        let mut random = [0; 8];
        let source = Path::new("/dev/urandom");
        File::open(source)
            .and_then(|mut file| file.read_exact(&mut random))
            .map_err(|error| (source.to_owned(), error))?;
        let letter = |byte: u8| LETTERS.get(usize::from(byte % 32)).copied().map(char::from);
        let name: String = random.into_iter().filter_map(letter).collect();
        let path = parent.join(format!("{TRASH}{name}"));
        match DirBuilder::new().mode(0o700).create(&path) {
            Ok(()) => return Ok(path),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err((path, error)),
        }
    }
}

/// The trash directories an interrupted run left: only ours, never one a user made under the
/// same prefix.
pub(super) fn leftover_trash(parent: &Path) -> Vec<PathBuf> {
    let is_ours = |own: &Metadata| {
        own.is_dir() && own.uid() == geteuid().as_raw() && own.mode() & 0o7777 == 0o700
    };
    let entries = fs::read_dir(parent)
        .into_iter()
        .flatten()
        .filter_map(Result::ok);
    let mut found: Vec<PathBuf> = entries
        .filter(|entry| entry.file_name().to_string_lossy().starts_with(TRASH))
        .map(|entry| entry.path())
        .filter(|path| path.symlink_metadata().is_ok_and(|own| is_ours(&own)))
        .collect();
    found.sort();
    found
}

/// Deletes a trash directory without crossing a mount; whether all of it went.
pub(super) fn remove_trash(trash: &Path) -> Result<bool, Failure> {
    let shown = trash.display().to_string();
    let argv = ["rm", "-rf", "--one-file-system", "--", &shown];
    match Call::new(argv, REMOVE_TIMEOUT).inherit().check() {
        Ok(_) => Ok(true),
        Err(Failed {
            how: How::NotStarted(error),
            ..
        }) => Err(Failure::file("rm", error)),
        Err(failed) => {
            log(&format!("could not remove all of {shown}: {failed}"));
            Ok(false)
        }
    }
}

/// The newest use of a store, its entries and theirs, no deeper: its lock files and databases
/// sit there and change with every write. A file counts when it was written or, by the access
/// clock, read; a directory only when written, since anyone's listing of it sets its access
/// time.
pub(super) fn last_used(path: &Path, clock: Clock) -> f64 {
    const LEVELS: usize = 3;
    let mut newest = 0.0_f64;
    let mut level = vec![path.to_owned()];
    for _ in 0..LEVELS {
        let mut next = Vec::new();
        for path in &level {
            let Ok(own) = path.symlink_metadata() else {
                continue;
            };
            if !own.is_dir() {
                newest = newest.max(last_use(&own, clock));
                continue;
            }
            newest = newest.max(directory_use(&own));
            match open_directory(path) {
                Ok(directory) => next.extend(names(directory).map(|name| path.join(name))),
                Err(error) if error.kind() == io::ErrorKind::NotFound => {} // gone meanwhile
                // Not known, so in use: what it holds may be newer.
                Err(_) => return time::now(),
            }
        }
        level = next;
    }
    newest
}

/// The share of a filesystem in use, as df counts it, less the bytes that removals on report
/// would have freed.
pub(super) fn used_ratio(path: &Path, freed: u64) -> Result<f64, Failure> {
    let own = statvfs(path).map_err(|error| Failure::file(path, error.into()))?;
    let used = own.blocks().saturating_sub(own.blocks_free());
    let total = used.saturating_add(own.blocks_available());
    if total == 0 {
        return Ok(0.0);
    }
    let bytes = |blocks: u64| i128::from(blocks) * i128::from(own.fragment_size());
    let whole = |bytes: i128| float(i64::try_from(bytes).unwrap_or(i64::MAX));
    let left = bytes(used) - i128::from(freed);
    Ok((whole(left) / whole(bytes(total))).max(0.0))
}

/// The bytes a store holds on its filesystem (allocated blocks, each inode once): what removing
/// it frees.
pub(super) fn held(path: &Path) -> u64 {
    const BLOCK: u64 = 512; // the unit st_blocks counts in
    let Ok(top) = path.symlink_metadata() else {
        return 0;
    };
    let mut seen = HashSet::new();
    let mut blocks = top.blocks();
    let mut budget = HELD_BUDGET;
    walk(path, top.dev(), &[], &mut budget, |_, own| {
        if own.nlink() <= 1 || seen.insert(own.ino()) {
            blocks = blocks.saturating_add(own.blocks());
        }
        ControlFlow::Continue(())
    });
    blocks.saturating_mul(BLOCK)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_users_number_in_the_last_component_is_a_store() {
        let read = |value| Template::read(value);
        let own = read("/var/lib/cache/user-$(id -u)/").unwrap();
        assert_eq!(own.parent, Path::new("/var/lib/cache"));
        assert_eq!(own.uid_of("user-1001"), Some(1001));
        for name in ["user-1001x", "user-", "user-x", "1001", "user--1"] {
            assert_eq!(own.uid_of(name), None, "{name}");
        }
        assert_eq!(read("/$UID").unwrap().parent, Path::new("/"));
        for value in [
            "/home/$USER/cache/$UID",
            "${HOME}/.cache/enroot",
            "/var/lib/$UID/storage",
            "/x/$UID-$USER",
            "x/$UID",
            "",
            "/",
        ] {
            assert_eq!(read(value), None, "{value}");
        }
    }
}
