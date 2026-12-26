//! Files a reader sees whole: the old one or the new one, never half of it.

use std::fs::{self, File, Metadata, OpenOptions, Permissions, TryLockError};
use std::io::{self, Read as _, Write as _};
use std::os::fd::BorrowedFd;
use std::os::unix::fs::{MetadataExt as _, OpenOptionsExt as _, PermissionsExt as _, fchown};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

use nix::errno::Errno;
use nix::fcntl::{AT_FDCWD, AtFlags, OFlag, RenameFlags, openat, renameat2};
use nix::sys::stat::{Mode, fstatat};
use nix::unistd::geteuid;

use crate::exits::{Failure, reason};
use crate::{signals, time};

/// Replaces a file with the text: a new file beside it, synced, renamed over it, then its
/// directory synced, so the rename itself survives a power cut.
pub fn write_atomic(path: &Path, text: &str, mode: u32) -> Result<(), Failure> {
    let failed = |error| Failure::file(path, error);
    let whole = std::path::absolute(path).map_err(failed)?;
    let directory = whole.parent().unwrap_or(Path::new("/"));
    let (temporary, mut file) = create_beside(&whole, directory).map_err(failed)?;
    let written = file
        .write_all(text.as_bytes())
        .and_then(|()| file.set_permissions(Permissions::from_mode(mode)))
        .and_then(|()| file.sync_all())
        .and_then(|()| fs::rename(&temporary, &whole));
    if let Err(error) = written {
        // The write's own failure is what counts; a leftover is a dot file nothing reads.
        drop(fs::remove_file(&temporary));
        return Err(failed(error));
    }
    sync_directory(directory).map_err(failed)
}

/// What was made in a directory, renamed into it or removed from it is on its disk: a record
/// that says so may be written now.
pub fn sync_directory(path: &Path) -> io::Result<()> {
    File::open(path)?.sync_all()
}

/// A new file in the directory, made by this call and by no link planted there.
fn create_beside(whole: &Path, directory: &Path) -> io::Result<(PathBuf, File)> {
    static COUNT: AtomicU32 = AtomicU32::new(0);
    let name = whole.file_name().unwrap_or_default().to_string_lossy();
    loop {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .subsec_nanos();
        let mark = format!(
            "{:x}{:x}{nanos:x}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::Relaxed)
        );
        let temporary = directory.join(format!(".{name}-{mark}"));
        match OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&temporary)
        {
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error),
            Ok(file) => return Ok((temporary, file)),
        }
    }
}

/// Writes a `node_exporter` textfile: `path`, in its directory in memory, and `kept`, the copy
/// on disk that is put back at boot, so a reboot keeps a daily run's result.
pub fn write_textfile(path: &Path, text: &str, kept: Option<&Path>) -> Result<(), Failure> {
    for target in kept.into_iter().chain([path]) {
        let whole = std::path::absolute(target).map_err(|error| Failure::file(target, error))?;
        if let Some(directory) = whole.parent() {
            fs::create_dir_all(directory).map_err(|error| Failure::file(directory, error))?;
        }
        write_atomic(target, text, 0o644)?;
    }
    Ok(())
}

/// The metrics last written ([`write_textfile`]): the file, else its copy on disk (after a boot,
/// before it is put back), else "".
pub fn read_textfile(path: &Path, kept: Option<&Path>) -> Result<String, Failure> {
    for source in [path].into_iter().chain(kept) {
        match fs::read_to_string(source) {
            Ok(text) => return Ok(text),
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(Failure::file(source, error)),
        }
    }
    Ok(String::new())
}

/// An entry of any kind held open and never followed, so that its device and inode go on
/// naming it: a filesystem gives a removed file's inode to the next one made.
#[derive(Debug)]
pub struct Entry {
    file: File,
}

/// An entry by its name in a directory held open, or by a path from the working directory.
#[derive(Debug, Clone, Copy)]
pub struct At<'a> {
    pub directory: BorrowedFd<'a>,
    pub name: &'a Path,
}

impl<'a, P: AsRef<Path> + ?Sized> From<&'a P> for At<'a> {
    fn from(path: &'a P) -> Self {
        At {
            directory: AT_FDCWD,
            name: path.as_ref(),
        }
    }
}

/// What tells an entry from another: its device, its inode and its owner.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Identity {
    pub device: u64,
    pub inode: u64,
    pub owner: u32,
}

impl From<&Metadata> for Identity {
    fn from(entry: &Metadata) -> Self {
        Identity {
            device: entry.dev(),
            inode: entry.ino(),
            owner: entry.uid(),
        }
    }
}

impl Entry {
    pub fn hold<'a>(entry: impl Into<At<'a>>) -> io::Result<Self> {
        let At { directory, name } = entry.into();
        let flags = OFlag::O_PATH | OFlag::O_NOFOLLOW | OFlag::O_CLOEXEC;
        let file = File::from(openat(directory, name, flags, Mode::empty())?);
        Ok(Entry { file })
    }

    pub fn metadata(&self) -> io::Result<Metadata> {
        self.file.metadata()
    }
}

/// Moves a damaged state file to `PATH.bad.TIME`, never written over, so what it holds can be
/// read back by a person; its new name. For the one that holds its lock, or a whole file another
/// process has just put there would go instead.
pub fn set_aside(path: &Path) -> Result<PathBuf, Failure> {
    let mut aside = path.as_os_str().to_owned();
    aside.push(format!(".bad.{}", time::seconds_now()));
    fs::rename(path, &aside).map_err(|error| Failure::file(path, error))?;
    Ok(aside.into())
}

/// Renames an entry to a name that must be free: an error of kind `AlreadyExists` where it is
/// not. A plain rename replaces what somebody makes there between a look that finds nothing and
/// the rename, and root's does so in a sticky directory too. Where the kernel or the filesystem
/// has no such rename the error says so: never a plain one in its place.
pub fn rename_new<'a>(from: impl Into<At<'a>>, to: impl Into<At<'a>>) -> io::Result<()> {
    let (from, to) = (from.into(), to.into());
    let new = RenameFlags::RENAME_NOREPLACE;
    match renameat2(from.directory, from.name, to.directory, to.name, new) {
        Ok(()) => Ok(()),
        Err(error @ (Errno::ENOSYS | Errno::EINVAL | Errno::ENOTSUP)) => {
            let why = reason(&error.into());
            Err(io::Error::other(format!(
                "no rename here that replaces nothing ({why})"
            )))
        }
        Err(error) => Err(error.into()),
    }
}

/// Renames an entry and keeps the move only if what arrived is the entry held open since it was
/// looked at; whether it moved. The new name must be free ([`rename_new`]).
///
/// Root that looks at an entry of a directory everyone writes in and then renames it by name
/// moves whatever has the name by then. Nothing renames by descriptor, so what arrived is
/// looked at after the rename, and one that is not the entry seen is renamed back at once.
/// Where its name is taken again by then it stays where it went, and the error says so.
pub fn rename_seen<'a>(
    from: impl Into<At<'a>>,
    to: impl Into<At<'a>>,
    seen: Identity,
) -> io::Result<bool> {
    let (from, to) = (from.into(), to.into());
    rename_new(from, to)?;
    let arrived = fstatat(to.directory, to.name, AtFlags::AT_SYMLINK_NOFOLLOW)?;
    if (arrived.st_dev, arrived.st_ino, arrived.st_uid) == (seen.device, seen.inode, seen.owner) {
        return Ok(true);
    }
    match rename_new(to, from) {
        Ok(()) => Ok(false),
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => Err(io::Error::other(
            "it changed hands while it was moved and stays where it went: its name is taken again",
        )),
        Err(error) => Err(error),
    }
}

/// A state file held by this process alone until this is dropped.
#[derive(Debug)]
#[must_use = "dropped, it lets the file go"]
pub struct Held {
    /// Its lock goes with the file, however the process ends.
    _lock: File,
}

/// What asking for a state file gives.
#[derive(Debug)]
pub enum Hold {
    Ours(Held),
    /// Another process has it: its own words on who it is.
    Theirs(String),
}

/// The longest time between two tries for a lock another process has.
const LOCK_LOOK: Duration = Duration::from_millis(200);

/// Locks a file for this process alone until it is closed, waiting so long for another holder;
/// whether it is locked. Nobody waits without an end. `path` names it in a failure.
///
/// A caught signal ends the wait: flock(2) by itself would go on with it, restarted after the
/// signal, and a program told to stop would hang on another's lock.
pub fn lock(file: &File, path: &Path, wait: Duration) -> Result<bool, Failure> {
    let until = time::deadline(wait);
    // Most holders are done at once, so the first looks come soon.
    let mut pause = Duration::from_millis(1);
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(true),
            Err(TryLockError::Error(error)) => return Err(Failure::file(path, error)),
            Err(TryLockError::WouldBlock) if Instant::now() >= until => return Ok(false),
            Err(TryLockError::WouldBlock) => {}
        }
        signals::sleep(pause)?;
        pause = (pause * 2).min(LOCK_LOOK);
    }
}

/// The path of a file's lock.
fn beside(path: &Path) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    name.push(".lock");
    PathBuf::from(name)
}

/// The directory of a path by its whole name.
fn above(path: &Path) -> io::Result<PathBuf> {
    let whole = std::path::absolute(path)?;
    Ok(whole.parent().unwrap_or(Path::new("/")).to_owned())
}

/// Opens the lock file of a path, made where missing, mode 0600. Whoever can open a file can hold
/// its lock, reading being enough, so one that others may read is closed to them; and one root
/// made is given to the account whose the path is, or that account's own runs could not open
/// it: the directory's owner, and where several accounts write in it (the textfiles of the
/// producers that are not root) the owner of the path itself.
fn lock_file(lock_path: &Path, path: &Path) -> io::Result<File> {
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(OFlag::O_NOFOLLOW.bits())
        .open(lock_path)?;
    let own = lock.metadata()?;
    let mut whose = Some(fs::metadata(above(path)?)?);
    if whose
        .as_ref()
        .is_some_and(|above| above.mode() & 0o022 != 0)
    {
        whose = fs::metadata(path).ok();
    }
    let me = geteuid().as_raw();
    if let Some(whose) = whose.filter(|whose| me == 0 && own.uid() != whose.uid()) {
        fchown(&lock, Some(whose.uid()), Some(whose.gid()))?;
    }
    if (me == 0 || me == own.uid()) && own.mode() & 0o7777 != 0o600 {
        lock.set_permissions(Permissions::from_mode(0o600))?;
    }
    Ok(lock)
}

/// [`hold`] by a lock file of any name, in a directory that is there.
fn hold_by(lock_path: &Path, path: &Path, who: &str, wait: Duration) -> Result<Hold, Failure> {
    let failed = |error| Failure::file(lock_path, error);
    let mut file = lock_file(lock_path, path).map_err(failed)?;
    if !lock(&file, lock_path, wait)? {
        let mut holder = String::new();
        file.read_to_string(&mut holder).map_err(failed)?;
        let holder = ct_text::text::strip(&holder);
        let known = !holder.is_empty();
        return Ok(Hold::Theirs(
            if known { holder } else { "another process" }.to_owned(),
        ));
    }
    let since = time::minute(time::local(time::seconds_now()));
    file.set_len(0)
        .and_then(|()| write!(file, "`{who}`, PID {}, since {since}", std::process::id()))
        .map_err(failed)?;
    Ok(Hold::Ours(Held { _lock: file }))
}

/// Holds a state file by a lock beside it (PATH.lock), waiting so long for another holder. The
/// holder's words (who, its PID, since when) are written into the lock file. Every writer of a
/// state file holds it around its load, act and save.
pub fn hold(path: &Path, who: &str, wait: Duration) -> Result<Hold, Failure> {
    let lock_path = beside(path);
    // The directory by its whole name, the lock by the name given: a failure says which.
    let directory = above(&lock_path).map_err(|error| Failure::file(&lock_path, error))?;
    fs::create_dir_all(&directory).map_err(|error| Failure::file(&directory, error))?;
    hold_by(&lock_path, path, who, wait)
}

fn ours(held: Hold, path: &Path, wait: Duration) -> Result<Held, Failure> {
    match held {
        Hold::Ours(held) => Ok(held),
        Hold::Theirs(holder) => Err(still_held(path, wait, &holder)),
    }
}

/// No answer: another had a path for all of a wait.
pub fn still_held(path: &Path, wait: Duration, holder: &str) -> Failure {
    let (path, wait) = (path.display(), wait.as_secs());
    Failure::NoAnswer(format!("{path} is still held after {wait} s by {holder}"))
}

/// [`hold`] for whoever can do nothing without it: no answer where another process has it for
/// all of the wait.
pub fn alone(path: &Path, who: &str, wait: Duration) -> Result<Held, Failure> {
    ours(hold(path, who, wait)?, path, wait)
}

/// [`alone`] by a lock file of any name, in a directory that is there.
pub fn alone_by(lock_path: &Path, path: &Path, who: &str, wait: Duration) -> Result<Held, Failure> {
    ours(hold_by(lock_path, path, who, wait)?, path, wait)
}

/// How long a count waits for another run's, which is written in no time: what it counts is not
/// to wait for it.
pub const COUNT_WAIT: Duration = Duration::from_secs(10);

/// [`alone`] for a count of a textfile, whose directory is made by nobody here.
pub fn alone_to_count(path: &Path) -> Result<Held, Failure> {
    alone_by(&beside(path), path, "count", COUNT_WAIT)
}
