//! The processes of the numbers that move: ended before a file changes, so that none writes
//! with its old number behind the walk.

use std::collections::BTreeSet;
use std::path::Path;
use std::time::{Duration, Instant};

use ct_sys::exits::Failure;
use ct_sys::{procfs, signals};
use ct_text::Json;
use ct_text::text::words;
use nix::errno::Errno;
use nix::sys::signal::{Signal, kill};
use nix::unistd::Pid;

use super::databases::number;
use super::plan::Mapper;

/// How long the processes have to end after each signal, and between two looks.
const WAIT: Duration = Duration::from_secs(10);
const LOOK: Duration = Duration::from_millis(500);
/// How many that still run a refusal names.
const NAMED: usize = 20;

/// A process and every one above it.
pub(super) fn ancestors(pid: u32) -> BTreeSet<u32> {
    let mut out = BTreeSet::new();
    let mut next = Some(pid);
    while let Some(pid) = next.filter(|pid| *pid > 1 && !out.contains(pid)) {
        out.insert(pid);
        next = parent(pid);
    }
    out
}

/// The second field after the name, which may hold anything, a bracket too.
fn parent(pid: u32) -> Option<u32> {
    let stat = procfs::read(Path::new(&format!("/proc/{pid}/stat")))?;
    let (_, after) = stat.rsplit_once(')')?;
    number(words(after).get(1)?)
}

/// The processes any of whose UIDs (real, effective, saved, of the filesystem) moves, but those
/// spared.
fn of_moved(uids: &Mapper, spared: &BTreeSet<u32>) -> Result<Vec<u32>, Failure> {
    let root = Path::new("/proc");
    let mut out = Vec::new();
    for pid in procfs::pids(root).map_err(|error| Failure::file(root, error))? {
        if spared.contains(&pid) {
            continue;
        }
        // One that ended meanwhile is what was wanted.
        let Some(status) = procfs::read(&root.join(pid.to_string()).join("status")) else {
            continue;
        };
        let own = words(procfs::field(&status, "Uid").unwrap_or_default());
        let mut own = own.into_iter().filter_map(number);
        if own.any(|uid: u32| uids.new_of(uid).is_some()) {
            out.push(pid);
        }
    }
    Ok(out)
}

/// Ends them: asked first, then by force. One that still runs refuses the whole.
pub(super) fn end(uids: &Mapper, spared: &BTreeSet<u32>) -> Result<(), Failure> {
    for signal in [Signal::SIGTERM, Signal::SIGKILL] {
        for pid in of_moved(uids, spared)? {
            let Ok(pid) = i32::try_from(pid) else {
                continue;
            };
            // BUG(port): the number may be another process's since the look: a descriptor of the
            // process (pidfd), opened before its owner is read, could not be.
            match kill(Pid::from_raw(pid), signal) {
                Ok(()) | Err(Errno::ESRCH) => {}
                Err(error) => {
                    return Err(Failure::File {
                        path: None,
                        error: error.into(),
                    });
                }
            }
        }
        let until = Instant::now() + WAIT;
        while !of_moved(uids, spared)?.is_empty() && Instant::now() < until {
            signals::sleep(LOOK)?;
        }
    }
    let left = of_moved(uids, spared)?;
    if left.is_empty() {
        return Ok(());
    }
    let left: Vec<i64> = left.into_iter().take(NAMED).map(i64::from).collect();
    Err(Failure::CannotRun(format!(
        "processes of the old UIDs still run after KILL: {}",
        Json::from(left).repr()
    )))
}
