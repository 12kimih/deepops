//! What the kernel accounts to cgroups: each login's, service's and job's block I/O on the local
//! disks, and how long the tasks of a slice waited for I/O.

use std::fs;
use std::path::Path;

use ct_sys::blockdev::{device_name, whole_disk_of};
use ct_sys::exits::Failure;
use ct_text::text::{lines, words};
use indexmap::IndexMap;

use super::carry::Counted;
use super::processes::slice_uid;
use super::read;

/// The figures of an io.stat line that are kept: bytes and I/Os each way, and the disk time
/// iocost charged, in microseconds, which is there only while it is on for the disk.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub(super) struct DiskIo {
    pub(super) device: String,
    pub(super) read_bytes: Option<u64>,
    pub(super) written_bytes: Option<u64>,
    pub(super) read_ios: Option<u64>,
    pub(super) written_ios: Option<u64>,
    pub(super) cost: Option<u64>,
}

/// The value of a key among "key=value" words, the last of its name.
fn figure(pairs: &[&str], key: &str) -> Option<u64> {
    let named = pairs.iter().rev().filter_map(|pair| pair.split_once('='));
    let (_, value) = named.into_iter().find(|(own, _)| *own == key)?;
    // A sign would be read too.
    value.parse().ok().filter(|_| !value.starts_with('+'))
}

/// The lines of an io.stat, each disk by the kernel's name of it.
fn io_stat(text: &str, sys: &Path) -> Vec<DiskIo> {
    let line = |line: &str| {
        let words = words(line);
        let (device, pairs) = words.split_first()?;
        Some(DiskIo {
            device: device_name(sys, device),
            read_bytes: figure(pairs, "rbytes"),
            written_bytes: figure(pairs, "wbytes"),
            read_ios: figure(pairs, "rios"),
            written_ios: figure(pairs, "wios"),
            cost: figure(pairs, "cost.usage"),
        })
    };
    lines(text).into_iter().filter_map(line).collect()
}

/// The names in a directory, in order; none for one that is not there.
fn names(directory: &Path) -> Vec<String> {
    let entries = fs::read_dir(directory).into_iter().flatten();
    let mut found: Vec<String> = entries
        .map_while(Result::ok)
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .collect();
    found.sort();
    found
}

/// Each login's disks, by its uid: what people do on the node itself, outside jobs.
pub(super) fn logins(root: &Path, sys: &Path) -> Result<Vec<(i64, DiskIo)>, Failure> {
    let base = root.join("user.slice");
    let mut found = Vec::new();
    for name in names(&base) {
        let Some(uid) = slice_uid(&name) else {
            continue;
        };
        if let Some(text) = read(&base.join(name).join("io.stat"))? {
            found.extend(io_stat(&text, sys).into_iter().map(|disk| (uid, disk)));
        }
    }
    Ok(found)
}

/// Which local disk holds a mount.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Held {
    pub(super) device: String,
    pub(super) mount: String,
}

/// The whole disk under each of the mounts that has one here: an NFS client's has none.
pub(super) fn device_mounts(mounts: &[String], sys: &Path) -> Vec<Held> {
    let held = |mount: &String| {
        let disk = whole_disk_of(Path::new(mount), sys)?;
        Some(Held {
            device: device_name(sys, &disk),
            mount: mount.clone(),
        })
    };
    mounts.iter().filter_map(held).collect()
}

/// Each system service on the measured disks: the host's own work there, a scan or a backup,
/// which no person's count holds.
pub(super) fn services(
    root: &Path,
    sys: &Path,
    disks: &[Held],
) -> Result<Vec<(String, DiskIo)>, Failure> {
    let base = root.join("system.slice");
    let mut found = Vec::new();
    if disks.is_empty() {
        return Ok(found);
    }
    for name in names(&base) {
        if name.strip_suffix(".service").is_none() {
            continue;
        }
        if let Some(text) = read(&base.join(&name).join("io.stat"))? {
            let measured = |disk: &DiskIo| disks.iter().any(|held| held.device == disk.device);
            let own = io_stat(&text, sys).into_iter().filter(measured);
            found.extend(own.map(|disk| (name.clone(), disk)));
        }
    }
    Ok(found)
}

/// Each job's local disks, its steps' included; None for a job without an io.stat, where Slurm
/// left the io controller off for jobs: what of its storage I/O was local is then not known.
pub(super) fn jobs(
    root: &Path,
    sys: &Path,
    counted: &IndexMap<String, Counted>,
) -> Result<IndexMap<String, Option<Vec<DiskIo>>>, Failure> {
    let mut found = IndexMap::new();
    for (name, job) in counted.iter().filter(|(_, job)| !job.is_login) {
        let text = match &job.path {
            Some(path) => read(&root.join(path.trim_start_matches('/')).join("io.stat"))?,
            None => None,
        };
        let disks = text.map(|text| {
            let whole = |disk: &DiskIo| disk.read_bytes.is_some() && disk.written_bytes.is_some();
            io_stat(&text, sys).into_iter().filter(whole).collect()
        });
        found.insert(name.clone(), disks);
    }
    Ok(found)
}

/// How long the tasks of a slice waited, in microseconds: some of them, or all at once.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Waited {
    pub(super) slice: String,
    pub(super) kind: String,
    pub(super) total: u64,
}

pub(super) fn pressure(root: &Path, slices: &[String]) -> Result<Vec<Waited>, Failure> {
    let mut found = Vec::new();
    for slice in slices {
        let text = read(&root.join(slice).join("io.pressure"))?.unwrap_or_default();
        for line in lines(&text) {
            let words = words(line);
            if let Some((kind, pairs)) = words.split_first()
                && let Some(total) = figure(pairs, "total")
            {
                found.push(Waited {
                    slice: slice.clone(),
                    kind: (*kind).to_owned(),
                    total,
                });
            }
        }
    }
    Ok(found)
}
