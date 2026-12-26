//! The login processes of this host, for the rule.

use std::collections::BTreeMap;
use std::path::Path;
use std::time::Duration;

use ct_hosts::login_procs::{self, describe, device_of, has_file_on};
use ct_sys::{accounts, procfs, signals};
use ct_text::number::parse_int;

use super::{Logins, Measure, Process};

/// The time between the two samples of a person's login processes.
const SAMPLE: Duration = Duration::from_secs(5);

/// What a process did so far.
struct Counts {
    comm: String,
    pid: u32,
    /// Its bytes read and written, and its calls that read and write.
    bytes: i64,
    calls: i64,
}

/// None where the kernel does not say.
fn counts(proc_root: &Path, pid: u32, comm: String) -> Option<Counts> {
    let io = procfs::read(&proc_root.join(pid.to_string()).join("io"))?;
    let of = |name| procfs::field(&io, name).and_then(parse_int);
    Some(Counts {
        comm,
        pid,
        bytes: of("rchar")?.checked_add(of("wchar")?)?,
        calls: of("syscr")?.checked_add(of("syscw")?)?,
    })
}

/// A person's login processes with a file on a device that may be ended, by their keys.
fn sample(uid: i64, device: u64, proc_root: &Path) -> BTreeMap<String, Counts> {
    let of = |pid| {
        let process = describe(proc_root, pid)?;
        let theirs = process.uid == uid && process.slice_uid == uid;
        let counts = (theirs && !process.ended && !process.keep)
            .then(|| has_file_on(proc_root, pid, device))
            .filter(|on| *on)
            .and_then(|_| counts(proc_root, pid, process.comm))?;
        Some((process.key, counts))
    };
    let pids = procfs::pids(proc_root).unwrap_or_default();
    pids.into_iter().filter_map(of).collect()
}

/// This host, by its `/proc`.
#[derive(Debug, Clone, Copy)]
pub struct Host<'a> {
    pub proc_root: &'a Path,
}

impl Logins for Host<'_> {
    fn uid(&self, user: &str) -> Option<i64> {
        accounts::by_name(user).map(|user| i64::from(user.uid.as_raw()))
    }

    /// None where none did any within the sample, or the program is to stop.
    fn busiest(&mut self, uid: i64, mount: &str, measure: Measure) -> Option<Process> {
        let device = device_of(Path::new(mount))?;
        let before = sample(uid, device, self.proc_root);
        signals::sleep(SAMPLE).ok()?;
        let moved = |(key, now): (String, Counts)| {
            let then = before.get(&key)?;
            let moved = match measure {
                Measure::Bytes => now.bytes.checked_sub(then.bytes)?,
                Measure::Metadata => now.calls.checked_sub(then.calls)?,
            };
            let process = Process {
                key,
                pid: i64::from(now.pid),
                comm: now.comm,
            };
            (moved > 0).then_some((moved, process))
        };
        let after = sample(uid, device, self.proc_root).into_iter();
        // Of two alike the one with the lower number.
        let most = after
            .filter_map(moved)
            .min_by_key(|(moved, process)| (-moved, process.pid));
        most.map(|(_, process)| process)
    }

    fn end(&mut self, key: &str, uid: i64) -> Result<bool, String> {
        login_procs::end(key, uid, self.proc_root).map_err(|why| why.to_string())
    }
}
