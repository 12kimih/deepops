//! The one run at a time, and the directory it works in.

use std::env;
use std::fs;
use std::hash::{BuildHasher as _, RandomState};
use std::io;
use std::os::unix::fs::DirBuilderExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::exits::{Failure, reason};
use ct_sys::files::{self, Held};
use ct_sys::output;

use super::Error;
use crate::folders;

/// How long either waits for the other: half an hour less than their units give them, or systemd
/// ended the run before it could say who has the lock.
const LOCK_WAIT: Duration = Duration::from_mins(330);

/// Holds the one lock the backup and the restore test share, until it is dropped. The directory it
/// is in is made, private.
fn locked(work: &Path) -> Result<Held, Error> {
    folders::make(work, 0o700)?;
    let lock = work.join("lock");
    Ok(files::alone_by(&lock, &lock, "backup", LOCK_WAIT)?)
}

/// What the directory of a run in the work directory begins with.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Command {
    Backup,
    Restore,
}

impl Command {
    const ALL: [Command; 2] = [Command::Backup, Command::Restore];

    fn prefix(self) -> &'static str {
        match self {
            Command::Backup => "backup-",
            Command::Restore => "restore-",
        }
    }
}

/// An empty directory for a run, gone after it, and the lock it is held under. Those of earlier
/// runs go first: under the lock no run has one, so each is of a run that was killed or cut off
/// by a reboot, with a whole dump of the database in it.
pub(crate) fn workspace(work: &Path, command: Command) -> Result<(Held, Temporary), Error> {
    let turn = locked(work)?;
    let failed = |error| Error::file(work, error);
    for entry in fs::read_dir(work).map_err(failed)? {
        let entry = entry.map_err(failed)?;
        let name = entry.file_name();
        let left = Command::ALL
            .iter()
            .any(|own| name.as_encoded_bytes().starts_with(own.prefix().as_bytes()));
        if left && entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            let path = entry.path();
            if let Err(error) = fs::remove_dir_all(&path) {
                output::say(&format!(
                    "{}: left by an earlier run and not removed: {}",
                    path.display(),
                    reason(&error)
                ));
            }
        }
    }
    Ok((turn, Temporary::make(work, command.prefix())?))
}

/// A private directory of a name nobody can guess, removed with all in it when this goes.
#[derive(Debug)]
pub(crate) struct Temporary {
    pub(crate) path: PathBuf,
}

/// The letters of the made-up part of a name, and how many of them.
const LETTERS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
const LENGTH: usize = 8;

impl Temporary {
    /// One in the first of the usual places for such, those the environment names before the
    /// others, that takes it.
    pub(crate) fn anywhere(prefix: &str) -> Result<Self, Failure> {
        let named = ["TMPDIR", "TEMP", "TMP"]
            .into_iter()
            .filter_map(env::var_os);
        let places = named
            .filter(|place| !place.is_empty())
            .map(PathBuf::from)
            .chain(["/tmp", "/var/tmp"].map(PathBuf::from));
        let mut last = Failure::CannotRun("no directory for temporary files".to_owned());
        for place in places {
            match Temporary::make(&place, prefix) {
                Ok(made) => return Ok(made),
                Err(failure) => last = failure,
            }
        }
        Err(last)
    }

    pub(crate) fn make(directory: &Path, prefix: &str) -> Result<Self, Failure> {
        loop {
            let path = directory.join(format!("{prefix}{}", made_up()));
            match fs::DirBuilder::new().mode(0o700).create(&path) {
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
                Err(error) => return Err(Failure::file(path, error)),
                Ok(()) => return Ok(Temporary { path }),
            }
        }
    }
}

/// Letters by chance: each state of the standard library's hasher is begun from the system's own
/// randomness.
fn made_up() -> String {
    let mut left = RandomState::new().hash_one(LENGTH);
    let letters = u64::try_from(LETTERS.len()).unwrap_or(1);
    (0..LENGTH)
        .filter_map(|_| {
            let at = usize::try_from(left % letters).ok()?;
            left = left.div_euclid(letters);
            LETTERS.get(at).map(|&letter| char::from(letter))
        })
        .collect()
}

impl Drop for Temporary {
    fn drop(&mut self) {
        // What stays behind is private, under a name of its own and in no other run's way.
        drop(fs::remove_dir_all(&self.path));
    }
}
