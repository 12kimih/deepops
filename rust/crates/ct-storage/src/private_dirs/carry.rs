//! A move where a rename cannot reach: into another filesystem (a /tmp in memory, whose
//! instances stand on the disk). The entry is copied by its owner's own account through the
//! directories opened here, so root never follows what a person put there, and then removed.

use std::ffi::OsStr;
use std::io::{self, ErrorKind};
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::accounts;
use ct_sys::proc::{Call, Error};
use nix::errno::Errno;

use crate::handles::{Directory, Entry, Look, unforeseen};

/// Why a socket stays: a copy is not the one its process listens on.
const SOCKET: &str = "a socket cannot move to another filesystem";
const TIMEOUT: Duration = Duration::from_hours(1);
/// What a file is called in the directory it is copied into on its way.
const ENTRY: &str = "entry";

fn apart(why: impl Into<String>) -> io::Error {
    io::Error::new(ErrorKind::CrossesDevices, why.into())
}

/// What a program writes that runs as the account an entry belongs to, with its last arguments
/// the paths; an error with what it said when it fails. A number without an account any more
/// has its entry's group and no other.
fn as_owner(
    seen: &Look,
    argv: &[&str],
    paths: impl IntoIterator<Item = PathBuf>,
) -> io::Result<String> {
    let mut whole: Vec<String> = Vec::new();
    if accounts::is_root() && seen.owner() != 0 {
        let (group, others) = accounts::by_uid(seen.owner())
            .map_or((seen.gid, "--clear-groups"), |account| {
                (account.gid.as_raw(), "--init-groups")
            });
        whole.extend([
            "setpriv".to_owned(),
            format!("--reuid={}", seen.owner()),
            format!("--regid={group}"),
            others.to_owned(),
            "--".to_owned(),
        ]);
    }
    whole.extend(argv.iter().map(|&word| word.to_owned()));
    let program = whole.first().cloned().unwrap_or_default();
    let done = Call::new(whole, TIMEOUT)
        .paths(paths)
        .directory(Path::new("/"))
        .run()
        .map_err(|error| match error {
            Error::NotFound(_) => Errno::ENOENT.into(),
            Error::NotStarted { error, .. } => error,
            Error::Timeout(_) => Errno::ETIMEDOUT.into(),
            Error::Stopped => Errno::EINTR.into(),
        })?;
    if done.status == 0 {
        return Ok(done.stdout);
    }
    let silent = || format!("{program} exited {}", done.status);
    let last = done.stderr.trim().lines().last();
    Err(apart(last.map_or_else(silent, str::to_owned)))
}

/// Removes what is in a directory, as its owner.
fn empty(seen: &Look, directory: &Directory) -> io::Result<()> {
    let lent = directory.lend()?;
    let within = lent.path(OsStr::new(""));
    let within = within.to_string_lossy();
    as_owner(seen, &["find", &within, "-mindepth", "1", "-delete"], []).map(drop)
}

/// Makes a directory of the entry's owner in another, and opens it.
fn own_directory(target: &Directory, name: &OsStr, seen: &Look) -> io::Result<Directory> {
    if !target.make(name, 0o700)? {
        return Err(Errno::EEXIST.into());
    }
    let made = target.below(name)?;
    made.give(seen.owner(), Some(seen.gid), 0o700)?;
    Ok(made)
}

/// Copies an entry into another directory under a name and removes it; whether it was the entry
/// held. On an error nothing is left at the new name; of kind `AlreadyExists` it says that
/// somebody has it. A socket stays, and so does a directory with one in it (an ssh agent's, a
/// tmux server's): its process listens on the one there is.
pub(super) fn carry(
    source: &Directory,
    name: &OsStr,
    target: &Directory,
    to: &OsStr,
    seen: &Entry,
) -> io::Result<bool> {
    let seen = &seen.look;
    if seen.is_socket() {
        return Err(apart(SOCKET));
    }
    if !seen.is_directory() {
        return carry_file(source, name, target, to, seen);
    }
    let old = source.below(name)?;
    if old.own()?.identity != seen.identity {
        return Ok(false);
    }
    let lent = old.lend()?;
    let here = lent.path(OsStr::new(""));
    let here = here.to_string_lossy();
    let look = ["find", &here, "-type", "s", "-print", "-quit"];
    if !as_owner(seen, &look, [])?.is_empty() {
        return Err(apart(SOCKET));
    }
    let new = own_directory(target, to, seen)?;
    let there = new.lend()?;
    let paths = [lent.path(OsStr::new(".")), there.path(OsStr::new(""))];
    if let Err(error) = as_owner(seen, &["cp", "-a", "--"], paths) {
        empty(seen, &new)?;
        target.remove_directory(to)?;
        return Err(error);
    }
    empty(seen, &old)?;
    source.remove_directory(name)?;
    Ok(true)
}

/// [`carry`] for what is no directory: copied into a directory of the owner's own beside its
/// new place and renamed from there, so that nobody's file or link at the new name is written
/// through and a copy that fails leaves no part of itself.
fn carry_file(
    source: &Directory,
    name: &OsStr,
    target: &Directory,
    to: &OsStr,
    seen: &Look,
) -> io::Result<bool> {
    let aside = format!(".{}.moving", unforeseen::<8>()?);
    let aside = OsStr::new(&aside);
    let new = own_directory(target, aside, seen)?;
    let carried = (|| {
        let (from, into) = (source.lend()?, new.lend()?);
        let paths = [from.path(name), into.path(OsStr::new(ENTRY))];
        as_owner(seen, &["cp", "-a", "-T", "--"], paths)?;
        let now = source.look(name)?.ok_or(Errno::ENOENT)?;
        if now.identity != seen.identity {
            return Ok(false);
        }
        new.rename_new(OsStr::new(ENTRY), target, to)?;
        source.remove_file(name)?;
        Ok(true)
    })();
    let emptied = empty(seen, &new);
    target.remove_directory(aside)?;
    emptied?;
    carried
}
