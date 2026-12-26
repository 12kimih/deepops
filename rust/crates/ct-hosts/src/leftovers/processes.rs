//! Every process of the host at one look, and the trees they form.

use std::collections::HashSet;
use std::path::Path;
use std::sync::LazyLock;

use ct_slurm::cgroup::{self, Place};
use ct_sys::procfs;
use ct_text::number;
use indexmap::IndexMap;
use regex::Regex;

use crate::forbidden::{Judged, Stat, TICKS};
use crate::{fixed, host};

/// The person's systemd manager and what it runs.
static MANAGER: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"/user\.slice/user-\d+\.slice/user@\d+\.service(?:/|$)"));

/// How many of a process's arguments are kept: enough to know a notebook's server by.
const ARGUMENTS: usize = 4;

/// A process at the moment it was read.
#[derive(Debug, Clone, Default)]
pub(crate) struct Process {
    pub(crate) pid: u32,
    pub(crate) parent: u32,
    pub(crate) uid: i64,
    pub(crate) state: String,
    /// The number of its terminal, 0 for none.
    pub(crate) terminal: i64,
    /// When it started, in ticks since the boot.
    pub(crate) start: String,
    /// The CPU seconds it used, and the children it has reaped.
    pub(crate) cpu: f64,
    pub(crate) comm: String,
    pub(crate) cgroup: String,
    /// The path of its program, "" where it has none (a zombie) or is gone.
    pub(crate) exe: String,
    pub(crate) argv: Vec<String>,
    pub(crate) children: Vec<u32>,
}

/// The processes by number, in the order the kernel lists them.
pub(crate) type Processes = IndexMap<u32, Process>;

impl Process {
    /// Which process it is: its number with its start, as a number is used again.
    pub(crate) fn key(&self) -> String {
        format!("{}:{}", self.pid, self.start)
    }

    pub(crate) fn judged(&self) -> Judged<'_> {
        Judged {
            pid: self.pid,
            start: &self.start,
        }
    }

    /// The name of its program, which a process cannot change as it can its own.
    pub(crate) fn program(&self) -> &str {
        host::base(&self.exe)
    }

    /// Whether it is a login process of somebody: in a user's slice and in no Slurm job.
    pub(crate) fn is_login(&self) -> bool {
        is_login(&self.cgroup)
    }

    /// Whether the person's systemd manager runs it.
    pub(crate) fn is_managed(&self) -> bool {
        MANAGER.is_match(&self.cgroup)
    }

    fn read(proc_root: &Path, pid: u32) -> Option<Self> {
        let read = |file| host::of(proc_root, pid, file);
        let (stat, status, cgroup) = (read("stat")?, read("status"), read("cgroup"));
        let stat = Stat::new(&stat)?;
        let uid = procfs::uid(&status?)?;
        // Most processes of a host are the kernel's: these two would be asked for nothing.
        let program = (!stat.is_kernel()).then(|| {
            let exe = procfs::link(&proc_root.join(pid.to_string()).join("exe"));
            (exe.unwrap_or_default(), read("cmdline").unwrap_or_default())
        });
        let (exe, argv) = program.unwrap_or_default();
        let ticks: i64 = (Stat::CPU..Stat::CPU + 4)
            .map(|place| stat.number(place))
            .sum();
        Some(Process {
            pid,
            parent: u32::try_from(stat.number(Stat::PARENT)).unwrap_or_default(),
            uid,
            state: stat.state().to_owned(),
            terminal: stat.number(Stat::TERMINAL),
            start: stat.start().to_owned(),
            cpu: number::float(ticks) / TICKS,
            comm: stat.comm.to_owned(),
            cgroup: ct_text::text::strip(&cgroup.unwrap_or_default()).to_owned(),
            exe: exe.strip_suffix(" (deleted)").unwrap_or(&exe).to_owned(),
            argv: argv
                .split('\0')
                .filter(|word| !word.is_empty())
                .take(ARGUMENTS)
                .map(str::to_owned)
                .collect(),
            children: Vec::new(),
        })
    }
}

/// Whether a cgroup file is of a login process.
pub(crate) fn is_login(text: &str) -> bool {
    host::slice_of(text).is_some() && cgroup::classify(text) == Place::Outside
}

/// Every process now; root's to read in full (exe).
pub(crate) fn read(proc_root: &Path) -> Processes {
    let mut all: Processes = host::pids(proc_root)
        .into_iter()
        .filter_map(|pid| Some((pid, Process::read(proc_root, pid)?)))
        .collect();
    let parents: Vec<(u32, u32)> = all
        .values()
        .map(|process| (process.pid, process.parent))
        .collect();
    for (pid, parent) in parents {
        if let Some(parent) = all.get_mut(&parent) {
            parent.children.push(pid);
        }
    }
    all
}

/// A process and every descendant, each once: /proc is read one process at a time, so a number
/// used again meanwhile could make parents that form a circle.
pub(crate) fn tree<'p>(all: &'p Processes, top: &'p Process) -> Vec<&'p Process> {
    let (mut found, mut left, mut seen) = (Vec::new(), vec![top], HashSet::new());
    while let Some(process) = left.pop() {
        if seen.insert(process.pid) {
            found.push(process);
            left.extend(process.children.iter().filter_map(|child| all.get(child)));
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parents_in_a_circle_end() {
        let one = |pid, parent, child| Process {
            pid,
            parent,
            children: vec![child],
            ..Process::default()
        };
        let all: Processes = [(1, one(1, 2, 2)), (2, one(2, 1, 1))].into_iter().collect();
        let found: Vec<u32> = tree(&all, all.get(&1).unwrap())
            .iter()
            .map(|process| process.pid)
            .collect();
        assert_eq!(found, [1, 2]);
    }
}
