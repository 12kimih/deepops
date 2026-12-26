//! Whether another host's filesystem answers.
//!
//! A stat of anything below a hard NFS mount whose server is gone does not return, and a program
//! that asked one so held its timer until the unit's time ran out. A program whose work is this
//! host's own leaves a share alone ([`Table::at`] says what a path is on without asking it);
//! one whose work is on the share asks [`require`] before it touches it. A child asks, which has
//! a time of its own.

use std::collections::{BTreeSet, HashMap};
use std::fs;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_text::text::{repr, strip};
use nix::errno::Errno;
use nix::sys::stat::SFlag;

use crate::exits::Failure;
use crate::mounts::{MOUNTINFO, Table};
use crate::proc::{Call, Error};
use crate::{at_once, signals};

/// How long a share may take to answer: a busy server takes milliseconds, one that comes back
/// from a restart some seconds.
pub const ANSWER: Duration = Duration::from_secs(20);

fn table() -> Result<Table, Failure> {
    Table::read().map_err(|error| Failure::file(MOUNTINFO, error))
}

/// The mount point of the share a path leads to. A path that is not absolute has no place.
fn share_of(table: &Table, path: &Path) -> Result<Option<PathBuf>, Failure> {
    if path.is_absolute() {
        return Ok(table.at(path).share());
    }
    let shown = repr(&path.to_string_lossy());
    Err(Failure::CannotRun(format!(
        "{shown} is not an absolute path"
    )))
}

/// Why a child that was to ask did not.
fn not_run(error: Error) -> Failure {
    match error {
        Error::NotFound(program) => Failure::file(program, Errno::ENOENT.into()),
        Error::NotStarted { program, error } => Failure::file(program, error),
        Error::Timeout(_) | Error::Stopped => signals::check().err().unwrap_or(Failure::Closed),
    }
}

/// Which of these mount points give no answer in time, all asked at once, so that several dead
/// ones cost the time of one. An error is no answer: a server that knows the mount no more. A
/// child the kernel holds past its kill is left; it ends once the filesystem answers or goes.
fn silent(points: &BTreeSet<PathBuf>, wait: Duration) -> Result<Vec<PathBuf>, Failure> {
    let points: Vec<&PathBuf> = points.iter().collect();
    let asked = at_once(&points, points.len(), |&point| {
        // statfs(2) goes to the server each time; a stat may be told from the client's cache.
        let done = Call::new(["stat", "-f", "--"], wait)
            .paths([point.clone()])
            .run();
        match done {
            Ok(done) => Ok((done.status != 0).then(|| point.clone())),
            Err(Error::Timeout(_)) => Ok(Some(point.clone())),
            Err(error) => Err(not_run(error)),
        }
    });
    let mut out = Vec::new();
    for point in asked {
        out.extend(point?);
    }
    Ok(out)
}

/// Whether what a path is on answers in this time.
pub fn answers(path: &Path, wait: Duration) -> Result<bool, Failure> {
    let share = share_of(&table()?, path)?;
    Ok(silent(&share.into_iter().collect(), wait)?.is_empty())
}

/// Each of these paths answers, or no answer, which says what mount does not: asked before the
/// first look at a share, since nothing after it has a time of its own.
pub fn require<P: AsRef<Path>>(paths: impl IntoIterator<Item = P>) -> Result<(), Failure> {
    let table = table()?;
    let mut shares = BTreeSet::new();
    for path in paths {
        shares.extend(share_of(&table, path.as_ref())?);
    }
    let silent = silent(&shares, ANSWER)?;
    if silent.is_empty() {
        return Ok(());
    }
    Err(no_answer(&silent))
}

/// What a program says of the mounts that were silent.
fn no_answer(points: &[PathBuf]) -> Failure {
    let named: Vec<_> = points.iter().map(|point| point.to_string_lossy()).collect();
    let (named, wait) = (named.join(", "), ANSWER.as_secs());
    Failure::NoAnswer(format!(
        "{named}: no answer within {wait} s; its file server is gone or unreachable"
    ))
}

/// Looks at what paths lead to, every link on the way followed, at no risk of waiting for a file
/// server that is gone: a stat of a link into such a share does not return, however its own
/// directory was asked before. Where it leads is told by the mount table, the share there is
/// asked once in a Look, and what is at the path by a child, left behind if the server goes just
/// then.
#[derive(Debug)]
pub struct Look {
    table: Table,
    /// Whether each share asked so far was silent.
    asked: HashMap<PathBuf, bool>,
}

impl Look {
    pub fn new() -> Result<Self, Failure> {
        Ok(Look {
            table: table()?,
            asked: HashMap::new(),
        })
    }

    /// The share a path leads to where that gives no answer: what is there is not known then,
    /// which is not that nothing is.
    pub fn silent(&mut self, path: &Path) -> Result<Option<PathBuf>, Failure> {
        let Some(share) = share_of(&self.table, path)? else {
            return Ok(None);
        };
        let is_silent = match self.asked.get(&share) {
            Some(&told) => told,
            None => !silent(&BTreeSet::from([share.clone()]), ANSWER)?.is_empty(),
        };
        self.asked.insert(share.clone(), is_silent);
        Ok(is_silent.then_some(share))
    }

    /// The mode of what a path leads to, its type and permissions; None where nothing is, and no
    /// answer where that cannot be told.
    pub fn mode(&mut self, path: &Path) -> Result<Option<u32>, Failure> {
        if let Some(share) = self.silent(path)? {
            return Err(no_answer(&[share]));
        }
        let Some(share) = self.table.at(path).share() else {
            return Ok(fs::metadata(path).ok().map(|there| there.mode()));
        };
        let told = Call::new(["stat", "-L", "-c", "%f", "--"], ANSWER)
            .paths([path.to_owned()])
            .run();
        match told {
            Ok(done) if done.status == 0 => Ok(u32::from_str_radix(strip(&done.stdout), 16).ok()),
            Ok(_) => Ok(None),
            Err(Error::Timeout(_)) => {
                self.asked.insert(share.clone(), true);
                Err(no_answer(&[share]))
            }
            Err(error) => Err(not_run(error)),
        }
    }

    pub fn exists(&mut self, path: &Path) -> Result<bool, Failure> {
        Ok(self.mode(path)?.is_some())
    }

    pub fn is_dir(&mut self, path: &Path) -> Result<bool, Failure> {
        let kind = self.mode(path)?.map(|mode| mode & SFlag::S_IFMT.bits());
        Ok(kind == Some(SFlag::S_IFDIR.bits()))
    }
}

/// Whether anything is where a path leads, or no answer.
pub fn exists(path: &Path) -> Result<bool, Failure> {
    Look::new()?.exists(path)
}

/// Whether a path leads to a directory, or no answer.
pub fn is_dir(path: &Path) -> Result<bool, Failure> {
    Look::new()?.is_dir(path)
}
