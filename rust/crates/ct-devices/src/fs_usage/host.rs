//! What the host says of the program's keys: cgroups by their ids, the processes in them, the
//! watched mounts, and Slurm's word on its jobs.

use std::collections::{BTreeSet, HashMap};
use std::fs;
use std::os::unix::fs::DirEntryExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_slurm::cgroup::scopes;
use ct_sys::exits::Failure;
use ct_sys::proc::{Call, outcome};
use ct_sys::{output, signals};
use ct_text::text::{lines, of_file, strip, words};
use indexmap::IndexMap;

use super::NAME;
use crate::probe::device;

const SQUEUE: Duration = Duration::from_secs(15);

/// The level of a Slurm job's directory where no slurmstepd scope is found to say: a child of
/// the scope under system.slice.
const LEVEL: usize = 3;

pub(super) struct Host {
    pub(super) cgroup_root: String,
    pub(super) proc_root: String,
    pub(super) scontrol: String,
    pub(super) squeue: String,
}

/// The path of each cgroup below the root, by its id: a directory's inode number is the kernfs
/// node's id, which the program keys by.
pub(super) type Cgroups = HashMap<i64, String>;

/// What squeue says of a job.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Billed {
    pub(super) account: String,
    pub(super) partition: String,
}

impl Host {
    /// The level of a job's directory in the cgroup tree, as the program takes it.
    pub(super) fn job_level(&self) -> String {
        let found = scopes(Path::new(&self.cgroup_root));
        let level = found
            .first()
            .map_or(LEVEL, |scope| scope.matches('/').count() + 1);
        level.to_string()
    }

    pub(super) fn cgroups(&self) -> Cgroups {
        let root = Path::new(&self.cgroup_root);
        let mut found = Cgroups::new();
        let mut left = vec![String::new()];
        while let Some(below) = left.pop() {
            // A cgroup that went meanwhile has nothing below it.
            for entry in fs::read_dir(root.join(&below))
                .into_iter()
                .flatten()
                .flatten()
            {
                if !entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                    continue;
                }
                let name = entry.file_name().to_string_lossy().into_owned();
                let path = if below.is_empty() {
                    name
                } else {
                    format!("{below}/{name}")
                };
                if let Ok(id) = i64::try_from(entry.ino()) {
                    found.insert(id, path.clone());
                }
                left.push(path);
            }
        }
        found
    }

    /// The processes in a cgroup and every one below it.
    pub(super) fn processes(&self, cgroup: &str) -> Vec<String> {
        let mut found = Vec::new();
        processes_below(&Path::new(&self.cgroup_root).join(cgroup), &mut found);
        found
    }

    /// Whose a process is; None for one that went.
    pub(super) fn owner(&self, pid: &str) -> Option<u32> {
        let bytes = fs::read(Path::new(&self.proc_root).join(pid).join("status")).ok()?;
        let text = of_file(bytes).ok()?;
        let line = text.split('\n').find(|line| line.starts_with("Uid:"))?;
        words(line).get(1)?.parse().ok()
    }

    /// The account and the partition of each of the jobs squeue knows; its failure is said.
    pub(super) fn billed(
        &self,
        jobs: &BTreeSet<String>,
    ) -> Result<HashMap<String, Billed>, Failure> {
        if jobs.is_empty() {
            return Ok(HashMap::new());
        }
        let jobs: Vec<&str> = jobs.iter().map(String::as_str).collect();
        let jobs = format!("--jobs={}", jobs.join(","));
        let argv = [&self.squeue, "--noheader", &jobs, "--format=%A|%a|%P"];
        let done = outcome(Call::new(argv, SQUEUE));
        signals::check()?;
        if done.status != 0 {
            let why = lines(&done.stderr).last().map(|&line| line.to_owned());
            let why = why.unwrap_or_else(|| format!("exit {}", done.status));
            output::say(&format!("{NAME}: {}: {why}; accounts unknown", self.squeue));
        }
        let row = |line: &str| {
            let parts: Vec<&str> = strip(line).split('|').collect();
            let [job, account, partition] = parts.try_into().ok()?;
            let [job, account, partition]: [&str; 3] = [job, account, partition];
            Some((
                job.to_owned(),
                Billed {
                    account: account.to_owned(),
                    partition: partition.to_owned(),
                },
            ))
        };
        Ok(lines(&done.stdout).into_iter().filter_map(row).collect())
    }
}

/// Reads the processes of a cgroup, then those of each below it. One that went has none.
fn processes_below(directory: &Path, found: &mut Vec<String>) {
    let entries = fs::read_dir(directory).into_iter().flatten().flatten();
    let below: Vec<PathBuf> = entries
        .filter(|entry| entry.file_type().is_ok_and(|kind| kind.is_dir()))
        .map(|entry| entry.path())
        .collect();
    let text = fs::read_to_string(directory.join("cgroup.procs")).unwrap_or_default();
    found.extend(words(&text).into_iter().map(str::to_owned));
    for directory in below {
        processes_below(&directory, found);
    }
}

/// Where a watched filesystem is mounted, and its type.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub(super) struct Mount {
    pub(super) point: String,
    pub(super) fstype: String,
}

/// The watched filesystems mounted here, by their device numbers.
#[derive(Debug, Clone, Default)]
pub(super) struct Mounts(HashMap<String, Mount>);

impl Mounts {
    /// Of a filesystem mounted in several places (bind mounts) the mount of its root counts,
    /// else the first.
    pub(super) fn read(table: &Path, watched: &[String]) -> Self {
        // Without a mount table every filesystem is one no longer mounted.
        let text = fs::read_to_string(table).unwrap_or_default();
        let mut found: IndexMap<String, (Mount, bool)> = IndexMap::new();
        for line in text.split('\n') {
            let (head, tail) = line.split_once(" - ").unwrap_or((line, ""));
            let Some(fstype) = words(tail).first().copied() else {
                continue;
            };
            let [_, _, number, root, point, ..] = words(head)[..] else {
                continue;
            };
            if !watched.iter().any(|kind| kind == fstype) {
                continue;
            }
            let whole = root == "/";
            let kept = found.get(number);
            if kept.is_none_or(|(_, kept_whole)| whole && !kept_whole) {
                let mount = Mount {
                    // BUG(port): of the escapes of a mount table only the space is undone.
                    point: point.replace("\\040", " "),
                    fstype: fstype.to_owned(),
                };
                found.insert(number.to_owned(), (mount, whole));
            }
        }
        let each = found.into_iter();
        Mounts(each.map(|(number, (mount, _))| (number, mount)).collect())
    }

    /// The mount of a kernel's device number; "" for one no longer mounted.
    pub(super) fn of(&self, number: i64) -> Mount {
        self.0.get(&device(number)).cloned().unwrap_or_default()
    }
}
