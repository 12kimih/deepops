//! The live processes of each job and of each login, with what each did.

use std::fs;
use std::path::Path;

use ct_slurm::cgroup::{Place, classify, job_path, owner};
use ct_sys::exits::Failure;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, lines, strip, words};
use indexmap::IndexMap;

use super::read;

/// How many figures a process has.
pub(super) const FIGURES: usize = 6;

/// What a process did, in the order a job reports it: bytes read and written by system calls,
/// the calls each way, then the bytes fetched from storage and dirtied for it.
pub(super) type Figures = [i64; FIGURES];

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Process {
    /// "pid:start time", so that a number used again is another process.
    pub(super) key: String,
    pub(super) parent: String,
    pub(super) figures: Figures,
}

/// The number of a process' key.
pub(super) fn pid_of(key: &str) -> &str {
    key.split(':').next().unwrap_or_default()
}

/// The processes of one job or of one login.
#[derive(Debug, Clone, Default)]
pub(super) struct Group {
    pub(super) processes: Vec<Process>,
    pub(super) uid: i64,
    pub(super) is_login: bool,
    /// The job's directory under the cgroup v2 root; None on cgroup v1.
    pub(super) path: Option<String>,
}

/// One process and where it is.
struct Found {
    group: String,
    is_login: bool,
    path: Option<String>,
    uid: u32,
    process: Process,
}

/// The uid of a login's slice, "user-1000.slice".
pub(super) fn slice_uid(name: &str) -> Option<i64> {
    let uid = name.strip_prefix("user-")?.strip_suffix(".slice")?;
    parse_int(uid).filter(|_| all_digits(uid))
}

/// The slice of the login a cgroup file's text is in.
fn login_slice(text: &str) -> Option<&str> {
    text.split('\n').find_map(|line| {
        let below = line.strip_prefix("0::/user.slice/")?;
        let slice = below.split('/').next()?;
        slice_uid(slice).map(|_| slice)
    })
}

/// The value of a "name: value" line, the last of its name.
fn value<'t>(text: &'t str, name: &str) -> Option<&'t str> {
    let pairs = lines(text).into_iter().rev();
    let mut found = pairs.filter_map(|line| line.split_once(':'));
    found.find(|(own, _)| *own == name).map(|(_, value)| value)
}

/// A process in a job or a login; None for one in neither, or that went meanwhile.
fn process(directory: &Path, pid: &str) -> Result<Option<Found>, Failure> {
    let Some(cgroup) = read(&directory.join("cgroup"))? else {
        return Ok(None);
    };
    let (group, is_login) = match classify(&cgroup) {
        Place::Job(jobs) => match jobs.into_iter().next() {
            Some(job) => (job, false),
            None => return Ok(None),
        },
        Place::Outside => match login_slice(&cgroup) {
            Some(slice) => (slice.to_owned(), true),
            None => return Ok(None),
        },
        Place::Slurm | Place::Unreadable => return Ok(None),
    };
    let io = read(&directory.join("io"))?;
    let status = read(&directory.join("status"))?;
    let stat = read(&directory.join("stat"))?;
    let (Some(io), Some(status), Some(stat)) = (io, status, stat) else {
        return Ok(None);
    };
    let count = |name| value(&io, name).and_then(parse_int).unwrap_or(0);
    // A page dirtied, then truncated or deleted before it was written back, reached no disk.
    let written = (count("write_bytes") - count("cancelled_write_bytes")).max(0);
    let uid = value(&status, "Uid").and_then(|uids| words(uids).first()?.parse().ok());
    // Field 22, counted after the command's name, which may hold spaces and parentheses.
    let after = stat.rsplit(')').next().unwrap_or_default();
    let Some(start) = words(after).get(19).map(|&start| start.to_owned()) else {
        return Ok(None);
    };
    Ok(Some(Found {
        group,
        is_login,
        path: job_path(&cgroup),
        uid: uid.unwrap_or(0),
        process: Process {
            key: format!("{pid}:{start}"),
            parent: strip(value(&status, "PPid").unwrap_or("0")).to_owned(),
            figures: [
                count("rchar"),
                count("wchar"),
                count("syscr"),
                count("syscw"),
                count("read_bytes"),
                written,
            ],
        },
    }))
}

/// Every job's and every login's processes, by the job's cgroup or the login's slice, in the
/// order they are met.
pub(super) fn all(root: &Path) -> Result<IndexMap<String, Group>, Failure> {
    let failed = |error| Failure::file(root, error);
    let mut groups: IndexMap<String, (Group, Vec<u32>)> = IndexMap::new();
    for entry in fs::read_dir(root).map_err(failed)? {
        let name = entry.map_err(failed)?.file_name();
        let Some(pid) = name.to_str().filter(|name| all_digits(name)) else {
            continue;
        };
        let Some(found) = process(&root.join(pid), pid)? else {
            continue;
        };
        let (group, uids) = groups.entry(found.group).or_default();
        group.processes.push(found.process);
        group.is_login = found.is_login;
        group.path = group.path.take().or(found.path);
        uids.push(found.uid);
    }
    let each = groups.into_iter().map(|(name, (mut group, uids))| {
        // A login's processes may be root's (sudo): they are its own all the same.
        let login = slice_uid(&name).filter(|_| group.is_login);
        group.uid = login.unwrap_or_else(|| i64::from(owner(&uids)));
        (name, group)
    });
    Ok(each.collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_login_is_its_slice_and_nothing_beside_it() {
        let of = |path: &str| login_slice(&format!("0::{path}\n")).map(str::to_owned);
        assert_eq!(
            of("/user.slice/user-7.slice/x").as_deref(),
            Some("user-7.slice")
        );
        assert_eq!(
            of("/user.slice/user-7.slice").as_deref(),
            Some("user-7.slice")
        );
        assert_eq!(of("/user.slice/user-7.slicex/y"), None);
        assert_eq!(of("/system.slice/user-7.slice"), None);
    }
}
