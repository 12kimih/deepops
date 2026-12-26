//! Directories and entries held open. A root program in a tree people write in goes by these,
//! never by a path twice: whatever a person puts in the place of a name meanwhile (a link,
//! another's file) takes no rename, owner or mode of ours anywhere else.

use std::ffi::{OsStr, OsString};
use std::fs::{File, Permissions};
use std::io::{self, Read as _};
use std::os::fd::{AsFd, AsRawFd as _, OwnedFd};
use std::os::unix::ffi::OsStrExt as _;
use std::os::unix::fs::PermissionsExt as _;
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;
use ct_sys::files::{At, Identity, rename_new, rename_seen};
use nix::dir::Dir;
use nix::errno::Errno;
use nix::fcntl::{AT_FDCWD, AtFlags, OFlag, openat, readlinkat, renameat};
use nix::sys::stat::{FileStat, Mode, SFlag, fchmod, fstat, fstatat, mkdirat};
use nix::unistd::{
    Gid, Uid, UnlinkatFlags, dup, fchown, fchownat, fsync, geteuid, symlinkat, unlinkat,
};

/// A directory opened as itself: a link in its place is refused.
const DIRECTORY: OFlag = OFlag::O_RDONLY
    .union(OFlag::O_DIRECTORY)
    .union(OFlag::O_NOFOLLOW)
    .union(OFlag::O_CLOEXEC);
/// An entry of any kind named by a descriptor, never followed and never read.
const NAMED: OFlag = OFlag::O_PATH
    .union(OFlag::O_NOFOLLOW)
    .union(OFlag::O_CLOEXEC);
/// Said of a directory that is not the one just made.
pub(crate) const TAKEN: &str = "another has the name of the directory just made";
/// The bits of a mode that `chmod` sets.
const PERMISSIONS: u32 = 0o7777;

/// What Python's `sorted` goes by: a name's characters, a byte 0xNN that is no text as U+DCNN.
pub(crate) fn order(name: &OsStr) -> Vec<u32> {
    let mut out = Vec::new();
    for chunk in name.as_bytes().utf8_chunks() {
        out.extend(chunk.valid().chars().map(u32::from));
        out.extend(chunk.invalid().iter().map(|&byte| 0xdc00 + u32::from(byte)));
    }
    out
}

/// What an entry was when it was looked at.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Look {
    pub(crate) identity: Identity,
    pub(crate) gid: u32,
    mode: u32,
    /// How many names it has.
    pub(crate) links: u64,
    /// In bytes.
    pub(crate) size: i64,
}

impl From<FileStat> for Look {
    fn from(st: FileStat) -> Self {
        Look {
            identity: Identity {
                device: st.st_dev,
                inode: st.st_ino,
                owner: st.st_uid,
            },
            gid: st.st_gid,
            mode: st.st_mode,
            links: st.st_nlink,
            size: st.st_size,
        }
    }
}

impl Look {
    pub(crate) fn owner(&self) -> u32 {
        self.identity.owner
    }

    /// The bits `chmod` sets.
    pub(crate) fn permissions(&self) -> u32 {
        self.mode & PERMISSIONS
    }

    pub(crate) fn is_directory(&self) -> bool {
        self.kind() == SFlag::S_IFDIR
    }

    pub(crate) fn is_file(&self) -> bool {
        self.kind() == SFlag::S_IFREG
    }

    /// Whether the entry is no directory and has names beside the one it was looked at by.
    pub(crate) fn has_other_names(&self) -> bool {
        !self.is_directory() && self.links > 1
    }

    /// Whether it runs as its owner or its group.
    pub(crate) fn sets_id(&self) -> bool {
        self.mode & (Mode::S_ISUID | Mode::S_ISGID).bits() != 0
    }

    /// Whether both are one entry, whoever owns it now.
    pub(crate) fn is_same_entry(&self, other: &Look) -> bool {
        let of = |look: &Look| (look.identity.device, look.identity.inode);
        of(self) == of(other)
    }

    pub(crate) fn is_socket(&self) -> bool {
        self.kind() == SFlag::S_IFSOCK
    }

    pub(crate) fn is_link(&self) -> bool {
        self.kind() == SFlag::S_IFLNK
    }

    fn kind(&self) -> SFlag {
        SFlag::from_bits_truncate(self.mode) & SFlag::S_IFMT
    }
}

/// Looks at a path, its last part never followed; None where nothing is there.
pub(crate) fn look(path: &Path) -> io::Result<Option<Look>> {
    there(fstatat(AT_FDCWD, path, AtFlags::AT_SYMLINK_NOFOLLOW))
}

/// Whether a path is a directory itself (no link) of this owner; None when nothing is there.
pub(crate) fn owned_by(path: &Path, uid: u32) -> io::Result<Option<bool>> {
    Ok(look(path)?.map(|look| look.is_directory() && look.owner() == uid))
}

fn there(looked: nix::Result<FileStat>) -> io::Result<Option<Look>> {
    match looked {
        Ok(st) => Ok(Some(st.into())),
        Err(Errno::ENOENT) => Ok(None),
        Err(error) => Err(error.into()),
    }
}

/// An entry of any kind held open, so that its device and inode go on naming it: a filesystem
/// gives a removed file's inode to the next one made.
#[derive(Debug)]
pub(crate) struct Entry {
    held: OwnedFd,
    pub(crate) look: Look,
}

/// The path by which the kernel gives what a descriptor names, for the calls that take no
/// descriptor of an entry that is only named.
fn descriptor_path(descriptor: &OwnedFd) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", descriptor.as_raw_fd()))
}

impl Entry {
    /// Opens a file of a directory to be read, as itself; nothing is waited for (a pipe).
    pub(crate) fn open_file(directory: &Directory, name: &OsStr) -> io::Result<Self> {
        let flags = OFlag::O_RDONLY | OFlag::O_NOFOLLOW | OFlag::O_NONBLOCK | OFlag::O_CLOEXEC;
        let held = openat(&directory.0, name, flags, Mode::empty())?;
        let look = fstat(&held)?.into();
        Ok(Entry { held, look })
    }

    /// Makes an opened file another's, with this mode alone: rights an ACL gives beside it, its
    /// earlier owner's own, could keep writing.
    pub(crate) fn hand_over(&self, uid: u32, gid: u32, mode: u32) -> io::Result<()> {
        fchown(
            &self.held,
            Some(Uid::from_raw(uid)),
            Some(Gid::from_raw(gid)),
        )?;
        fchmod(&self.held, Mode::from_bits_truncate(mode))?;
        // Most have none.
        _ = rustix::fs::fremovexattr(&self.held, "system.posix_acl_access");
        Ok(())
    }

    pub(crate) fn path(&self) -> PathBuf {
        descriptor_path(&self.held)
    }

    /// Gives it an owner and a group, each where one is named.
    pub(crate) fn give(&self, uid: Option<u32>, gid: Option<u32>) -> io::Result<()> {
        let (uid, gid) = (uid.map(Uid::from_raw), gid.map(Gid::from_raw));
        Ok(fchownat(&self.held, "", uid, gid, AtFlags::AT_EMPTY_PATH)?)
    }

    /// Gives it a mode; for a link there is none to give.
    pub(crate) fn set_permissions(&self, mode: u32) -> io::Result<()> {
        std::fs::set_permissions(self.path(), Permissions::from_mode(mode))
    }
}

/// An open directory.
#[derive(Debug)]
pub(crate) struct Directory(OwnedFd);

impl Directory {
    /// The directory at a path, its last part opened as itself.
    pub(crate) fn open(path: &Path) -> io::Result<Self> {
        Ok(Directory(openat(AT_FDCWD, path, DIRECTORY, Mode::empty())?))
    }

    /// The directory at a path that is root's alone, a link followed.
    pub(crate) fn reach(path: &Path) -> io::Result<Self> {
        let flags = DIRECTORY.difference(OFlag::O_NOFOLLOW);
        Ok(Directory(openat(AT_FDCWD, path, flags, Mode::empty())?))
    }

    /// The path of a name in this directory, good while this is open.
    pub(crate) fn path_of(&self, name: &OsStr) -> PathBuf {
        descriptor_path(&self.0).join(name)
    }

    /// The directory a name in this one leads to, a link followed: for names root alone gives.
    pub(crate) fn enter(&self, name: &OsStr) -> io::Result<Self> {
        let flags = DIRECTORY.difference(OFlag::O_NOFOLLOW);
        Ok(Directory(openat(&self.0, name, flags, Mode::empty())?))
    }

    /// Whether a name in this one leads to a directory.
    pub(crate) fn has_directory(&self, name: &OsStr) -> bool {
        let looked = fstatat(&self.0, name, AtFlags::empty());
        looked.is_ok_and(|st| Look::from(st).is_directory())
    }

    /// The directory of a name in this one, opened as itself.
    pub(crate) fn below(&self, name: &OsStr) -> io::Result<Self> {
        Ok(Directory(openat(&self.0, name, DIRECTORY, Mode::empty())?))
    }

    /// What this directory is.
    pub(crate) fn own(&self) -> io::Result<Look> {
        Ok(fstat(&self.0)?.into())
    }

    /// Looks at a name in it, never followed; None where there is none.
    pub(crate) fn look(&self, name: &OsStr) -> io::Result<Option<Look>> {
        there(fstatat(&self.0, name, AtFlags::AT_SYMLINK_NOFOLLOW))
    }

    /// Holds the entry of a name open while it is judged and moved.
    pub(crate) fn hold(&self, name: &OsStr) -> io::Result<Entry> {
        let held = openat(&self.0, name, NAMED, Mode::empty())?;
        let look = fstat(&held)?.into();
        Ok(Entry { held, look })
    }

    /// The names in it, `.` and `..` aside, as the disk gives them.
    pub(crate) fn names(&self) -> io::Result<Vec<OsString>> {
        // A descriptor of its own: a listing moves the place in the one it reads. Listed so
        // that it leaves no trace, where its owner or root asks that.
        let again = |flags| Dir::openat(&self.0, ".", flags, Mode::empty());
        let again = match again(DIRECTORY.union(OFlag::O_NOATIME)) {
            Err(Errno::EPERM) => again(DIRECTORY)?,
            opened => opened?,
        };
        let mut names = Vec::new();
        for entry in again {
            let name = OsStr::from_bytes(entry?.file_name().to_bytes()).to_owned();
            if name != "." && name != ".." {
                names.push(name);
            }
        }
        Ok(names)
    }

    /// The names in it in the order Python sorts them ([`order`]).
    pub(crate) fn sorted_names(&self) -> io::Result<Vec<OsString>> {
        let mut names = self.names()?;
        names.sort_by_cached_key(|name| order(name));
        Ok(names)
    }

    /// Makes a directory in it; false where the name is taken.
    pub(crate) fn make(&self, name: &OsStr, mode: u32) -> io::Result<bool> {
        match mkdirat(&self.0, name, Mode::from_bits_truncate(mode)) {
            Ok(()) => Ok(true),
            Err(Errno::EEXIST) => Ok(false),
            Err(error) => Err(error.into()),
        }
    }

    /// Gives this directory an owner, and a group where one is named, and then its mode: a
    /// change of owner clears bits of it, and the one it was made with passed the umask.
    pub(crate) fn give(&self, uid: u32, gid: Option<u32>, mode: u32) -> io::Result<()> {
        fchown(&self.0, Some(Uid::from_raw(uid)), gid.map(Gid::from_raw))?;
        fchmod(&self.0, Mode::from_bits_truncate(mode))?;
        Ok(())
    }

    /// Makes a directory in it for an account and opens it; None where the name is taken.
    ///
    /// Who writes in this directory can put another one in its place before it is open. So only
    /// what is open is given, and only while it is still this process' own account's with
    /// nothing in it, as it was made: a directory of anybody else's stays as it is, an empty one
    /// too, and the error is [`TAKEN`].
    pub(crate) fn make_for(
        &self,
        name: &OsStr,
        uid: u32,
        gid: Option<u32>,
        mode: u32,
    ) -> io::Result<Option<Directory>> {
        if !self.make(name, 0o700)? {
            return Ok(None);
        }
        let made = self.below(name)?;
        if made.own()?.owner() != geteuid().as_raw() || !made.names()?.is_empty() {
            return Err(io::Error::new(io::ErrorKind::StaleNetworkFileHandle, TAKEN));
        }
        made.give(uid, gid, mode)?;
        Ok(Some(made))
    }

    /// Makes a link of a name in it for an account. As for [`Directory::make_for`] only what is
    /// held open is given, and only when it is the link as it was made: where somebody put
    /// something else in its place by then, that stays as it is.
    pub(crate) fn link_for(&self, name: &OsStr, to: &Path, uid: u32, gid: u32) -> io::Result<()> {
        symlinkat(to, &self.0, name)?;
        let held = match self.hold(name) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
            held => held?,
        };
        let ours = held.look.is_link() && held.look.owner() == geteuid().as_raw();
        if ours && readlinkat(&held.held, "")? == to.as_os_str() {
            held.give(Some(uid), Some(gid))?;
        }
        Ok(())
    }

    /// What was renamed into it is on its disk: a record that says so may be written now.
    pub(crate) fn sync(&self) -> io::Result<()> {
        Ok(fsync(&self.0)?)
    }

    /// Renames a name of this directory into another.
    pub(crate) fn rename(&self, name: &OsStr, into: &Directory, to: &OsStr) -> io::Result<()> {
        Ok(renameat(&self.0, name, &into.0, to)?)
    }

    /// Renames a name of this directory into another, where the new one must be free.
    pub(crate) fn rename_new(&self, name: &OsStr, into: &Directory, to: &OsStr) -> io::Result<()> {
        rename_new(self.at(name), into.at(to))
    }

    /// This directory for a program started while the result lives, which has it open too.
    pub(crate) fn lend(&self) -> io::Result<Lent> {
        // Without O_CLOEXEC, as every descriptor dup(2) makes.
        Ok(Lent(dup(&self.0)?))
    }

    /// A name in this directory, for the shared functions that take one.
    fn at<'a>(&'a self, name: &'a OsStr) -> At<'a> {
        At {
            directory: self.0.as_fd(),
            name: Path::new(name),
        }
    }

    /// Renames a name of this directory into another and keeps the move only if what arrived is
    /// the entry held since it was looked at; whether it moved.
    ///
    /// Nothing renames by descriptor, so a name that changed hands since the look is seen after
    /// the rename, and goes back at once.
    pub(crate) fn rename_seen(
        &self,
        name: &OsStr,
        into: &Directory,
        to: &OsStr,
        seen: &Entry,
    ) -> io::Result<bool> {
        rename_seen(self.at(name), into.at(to), seen.look.identity)
    }

    /// Removes an entry of a name in it that is no directory.
    pub(crate) fn remove_file(&self, name: &OsStr) -> io::Result<()> {
        Ok(unlinkat(&self.0, name, UnlinkatFlags::NoRemoveDir)?)
    }

    /// Removes an empty directory of a name in it.
    pub(crate) fn remove_directory(&self, name: &OsStr) -> io::Result<()> {
        Ok(unlinkat(&self.0, name, UnlinkatFlags::RemoveDir)?)
    }
}

/// An open directory that the programs started meanwhile have open too.
#[derive(Debug)]
pub(crate) struct Lent(OwnedFd);

impl Lent {
    /// The path of a name in it, for such a program; of the directory itself without one.
    pub(crate) fn path(&self, name: &OsStr) -> PathBuf {
        descriptor_path(&self.0).join(name)
    }
}

/// Where digits nobody can tell before come from.
pub(crate) const RANDOM: &str = "/dev/urandom";

/// Digits nobody can tell before, two for each of so many bytes: part of a name that cannot be
/// taken already.
pub(crate) fn unforeseen<const BYTES: usize>() -> io::Result<String> {
    let mut bytes = [0; BYTES];
    File::open(RANDOM)?.read_exact(&mut bytes)?;
    let halves = bytes.iter().flat_map(|byte| [byte >> 4, byte & 15]);
    Ok(halves
        .filter_map(|half| char::from_digit(half.into(), 16))
        .collect())
}

/// Makes a directory with this mode as the umask leaves it.
pub(crate) fn make_directory(path: &Path, mode: u32) -> io::Result<()> {
    Ok(mkdirat(AT_FDCWD, path, Mode::from_bits_truncate(mode))?)
}

/// What to do about an entry that cannot be removed.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Unremoved {
    Refuse,
    PassOver,
}

/// Removes everything in an open directory: what is below is unlinked, never followed. An entry
/// that stays is named by its last name.
fn empty(directory: &Directory, path: &Path, unremoved: Unremoved) -> Result<(), Failure> {
    let handled = |path: &OsStr, done: io::Result<()>| match done {
        Err(error) if unremoved == Unremoved::Refuse => Err(Failure::file(path, error)),
        _ => Ok(()),
    };
    let names = match directory.names() {
        Ok(names) => names,
        Err(error) => return handled(path.as_os_str(), Err(error)),
    };
    for name in names {
        let is_directory = matches!(directory.look(&name), Ok(Some(look)) if look.is_directory());
        let flag = if is_directory {
            match directory.below(&name) {
                Ok(below) => empty(&below, &path.join(&name), unremoved)?,
                Err(error) => {
                    handled(&name, Err(error))?;
                    continue;
                }
            }
            UnlinkatFlags::RemoveDir
        } else {
            UnlinkatFlags::NoRemoveDir
        };
        let removed = unlinkat(&directory.0, name.as_os_str(), flag);
        handled(&name, removed.map_err(Into::into))?;
    }
    Ok(())
}

/// Removes what is at a path, a directory with everything in it; nothing there is no failure.
pub(crate) fn remove_tree(path: &Path) -> Result<(), Failure> {
    let failed = |error: Errno| Failure::file(path, error.into());
    let Some(look) = look(path).unwrap_or_default() else {
        return Ok(());
    };
    if !look.is_directory() {
        return unlinkat(AT_FDCWD, path, UnlinkatFlags::NoRemoveDir).map_err(failed);
    }
    let directory = Directory::open(path).map_err(|error| Failure::file(path, error))?;
    empty(&directory, path, Unremoved::Refuse)?;
    unlinkat(AT_FDCWD, path, UnlinkatFlags::RemoveDir).map_err(failed)
}

/// Removes a directory with as much of what is in it as can be: what a try left, which the
/// next one meets again where it stays.
pub(crate) fn remove_quietly(path: &Path) {
    if let Ok(directory) = Directory::open(path) {
        _ = empty(&directory, path, Unremoved::PassOver);
        _ = unlinkat(AT_FDCWD, path, UnlinkatFlags::RemoveDir);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A directory of its own that goes with the test.
    struct Scratch(PathBuf);

    impl Scratch {
        fn new(name: &str) -> Self {
            let own = format!("ct-storage-{name}-{}", unforeseen::<8>().unwrap());
            let top = std::env::temp_dir().join(own);
            make_directory(&top, 0o700).unwrap();
            Scratch(top)
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            remove_quietly(&self.0);
        }
    }

    #[test]
    fn what_is_made_for_an_account_is_what_is_open() {
        let scratch = Scratch::new("made");
        let directory = Directory::open(&scratch.0).unwrap();
        let (uid, gid) = (geteuid().as_raw(), nix::unistd::getegid().as_raw());
        let name = OsStr::new("a");
        let made = directory.make_for(name, uid, Some(gid), 0o751).unwrap();
        let own = made.unwrap().own().unwrap();
        assert_eq!((own.owner(), own.permissions()), (uid, 0o751));
        let again = directory.make_for(name, uid, None, 0o700).unwrap();
        assert!(again.is_none(), "the name is taken");
        let (link, to) = (OsStr::new("b"), Path::new("/x/y"));
        directory.link_for(link, to, uid, gid).unwrap();
        assert_eq!(std::fs::read_link(scratch.0.join(link)).unwrap(), to);
    }

    #[test]
    fn an_odd_byte_sorts_after_korean_and_before_an_emoji() {
        let emoji = "\u{1f600}".as_bytes();
        let mut names = [&b"\xff"[..], emoji, "\u{d7a3}".as_bytes(), b"a"];
        names.sort_by_key(|name| order(OsStr::from_bytes(name)));
        assert_eq!(names, [&b"a"[..], "\u{d7a3}".as_bytes(), b"\xff", emoji]);
    }
}
