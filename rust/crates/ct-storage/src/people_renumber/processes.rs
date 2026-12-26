//! The processes of the numbers that move: ended before a file changes, so that none writes
//! with its old number behind the walk.

use std::collections::BTreeSet;
use std::path::Path;
use std::time::{Duration, Instant};

use ct_sys::exits::Failure;
use ct_sys::{procfs, signals};
use ct_text::Json;
use ct_text::text::words;
use rustix::process::Signal;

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

/// Whether any of the UIDs (real, effective, saved, of the filesystem) of a process moves. One
/// that ended meanwhile is what was wanted.
fn moves(uids: &Mapper, pid: u32) -> bool {
    let status = procfs::read(&Path::new("/proc").join(pid.to_string()).join("status"));
    let status = status.unwrap_or_default();
    let own = words(procfs::field(&status, "Uid").unwrap_or_default());
    let mut own = own.into_iter().filter_map(number);
    own.any(|uid: u32| uids.new_of(uid).is_some())
}

/// The processes that move ([`moves`]), but those spared.
fn of_moved(uids: &Mapper, spared: &BTreeSet<u32>) -> Result<Vec<u32>, Failure> {
    let root = Path::new("/proc");
    let mut out = Vec::new();
    for pid in procfs::pids(root).map_err(|error| Failure::file(root, error))? {
        if spared.contains(&pid) {
            continue;
        }
        if moves(uids, pid) {
            out.push(pid);
        }
    }
    Ok(out)
}

/// Ends them: asked first, then by force. One that still runs refuses the whole.
pub(super) fn end(uids: &Mapper, spared: &BTreeSet<u32>) -> Result<(), Failure> {
    for signal in [Signal::TERM, Signal::KILL] {
        for pid in of_moved(uids, spared)? {
            let still = || moves(uids, pid);
            procfs::signal_held(pid, signal, still)
                .map_err(|error| Failure::File { path: None, error })?;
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
