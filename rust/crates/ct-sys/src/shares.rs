//! Whether another host's filesystem answers.
//!
//! A stat of anything below a hard NFS mount whose server is gone does not return, and a program
//! that asked one so held its timer until the unit's time ran out. A program whose work is this
//! host's own leaves a share alone ([`Table::at`] says what a path is on without asking it);
//! one whose work is on the share asks [`require`] before it touches it. A child asks, which has
//! a time of its own.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::time::Duration;

use nix::errno::Errno;

use crate::at_once;
use crate::exits::Failure;
use crate::mounts::{MOUNTINFO, Table};
use crate::proc::{Call, Error};

/// How long a share may take to answer: a busy server takes milliseconds, one that comes back
/// from a restart some seconds.
const ANSWER: Duration = Duration::from_secs(20);

fn table() -> Result<Table, Failure> {
    Table::read().map_err(|error| Failure::file(MOUNTINFO, error))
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
            Err(Error::NotFound(program)) => Err(Failure::file(program, Errno::ENOENT.into())),
            Err(Error::NotStarted { program, error }) => Err(Failure::file(program, error)),
            Err(Error::Stopped) => Err(crate::signals::check().err().unwrap_or(Failure::Closed)),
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
    let share = table()?.at(path).share();
    Ok(silent(&share.into_iter().collect(), wait)?.is_empty())
}

/// Each of these paths answers, or no answer, which says what mount does not: asked before the
/// first look at a share, since nothing after it has a time of its own.
pub fn require<P: AsRef<Path>>(paths: impl IntoIterator<Item = P>) -> Result<(), Failure> {
    let table = table()?;
    let mut shares = BTreeSet::new();
    for path in paths {
        let path = path.as_ref();
        if !path.is_absolute() {
            let shown = ct_text::text::repr(&path.to_string_lossy());
            return Err(Failure::CannotRun(format!(
                "{shown} is not an absolute path"
            )));
        }
        shares.extend(table.at(path).share());
    }
    let silent = silent(&shares, ANSWER)?;
    if silent.is_empty() {
        return Ok(());
    }
    let named: Vec<_> = silent.iter().map(|point| point.to_string_lossy()).collect();
    let (named, wait) = (named.join(", "), ANSWER.as_secs());
    Err(Failure::NoAnswer(format!(
        "{named}: no answer within {wait} s; its file server is gone or unreachable"
    )))
}
