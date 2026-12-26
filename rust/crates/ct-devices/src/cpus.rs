//! cpus: how many CPUs a process may use, for sizing its parallelism.
//!
//! The CPUs a process may run on say nothing of a CPU quota: on a login node every person's
//! slice has one, and a program that starts one worker per CPU there is throttled with all else
//! in the slice, the person's own shell included. So the count is the process' CPU set, capped
//! by every quota from its own cgroup up to the root.

use std::env;
use std::fs;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::OK;
use ct_sys::output;
use ct_text::number::{ceil, float, parse_int};
use ct_text::text::{all_digits, lines, partition, words};
use nix::sched::sched_getaffinity;
use nix::unistd::Pid;

const ROOT: &str = "/sys/fs/cgroup";

pub(crate) fn main(names: &[String]) -> ExitCode {
    run_main("cpus", || {
        if names == ["--job"] {
            output::write(&format!("{} {}\n", per_worker(), per_node()))?;
        } else {
            output::write(&format!("{}\n", usable(names)))?;
        }
        Ok(OK)
    })
}

fn variable(name: &str) -> String {
    env::var(name).unwrap_or_default()
}

/// A count of a text, 0 for one that is none.
fn count(text: &str) -> i64 {
    parse_int(text).filter(|_| all_digits(text)).unwrap_or(0)
}

/// What this process may use: a positive number in one of the variables, so a person's own
/// choice wins, else its CPU set under every quota; at least 1.
fn usable(names: &[String]) -> i64 {
    let chosen = names.iter().map(|name| count(&variable(name)));
    if let Some(chosen) = chosen.into_iter().find(|&count| count > 0) {
        return chosen;
    }
    let quotas = own_cgroup().map(|path| quotas(&path)).unwrap_or_default();
    quotas
        .into_iter()
        .chain([affinity()])
        .min()
        .unwrap_or(1)
        .max(1)
}

/// The CPUs this process may run on.
fn affinity() -> i64 {
    let own = sched_getaffinity(Pid::from_raw(0)).map(|set| {
        let numbers = 0..nix::sched::CpuSet::count();
        numbers
            .filter(|&cpu| set.is_set(cpu).unwrap_or(false))
            .count()
    });
    // A host of more CPUs than the set holds.
    let count = own.or_else(|_| std::thread::available_parallelism().map(usize::from));
    count
        .ok()
        .and_then(|count| i64::try_from(count).ok())
        .unwrap_or(1)
}

/// This process' cgroup v2 path; None on cgroup v1.
fn own_cgroup() -> Option<String> {
    let text = fs::read_to_string("/proc/self/cgroup").ok()?;
    lines(&text).into_iter().find_map(|line| {
        let (hierarchy, path) = partition(line, "::");
        (hierarchy == "0").then(|| path.to_owned())
    })
}

/// The quota, in CPUs rounded up, of every cgroup from a path up to the root that has one.
fn quotas(path: &str) -> Vec<i64> {
    let root = Path::new(ROOT);
    let own = root.join(path.trim_matches('/'));
    let above = own.ancestors().take_while(|path| path.starts_with(root));
    above
        .filter_map(|cgroup| {
            let text = fs::read_to_string(cgroup.join("cpu.max")).ok()?;
            let [limit, period] = words(&text).try_into().ok()?;
            let (limit, period) = (parse_int(limit)?, parse_int(period).filter(|&n| n != 0)?);
            Some(ceil(float(limit) / float(period)).max(1))
        })
        .collect()
}

/// The tasks of this step on this node: the step's list at the node's index; "2(x3),1" is 2, 2,
/// 2, 1.
fn tasks_on_node() -> i64 {
    let step = variable("SLURM_STEP_TASKS_PER_NODE");
    let list = if step.is_empty() {
        variable("SLURM_TASKS_PER_NODE")
    } else {
        step
    };
    let mut node = count(&variable("SLURM_NODEID"));
    for part in list.split(',') {
        let (tasks, times) = partition(part, "(x");
        let times = count(times.trim_end_matches(')')).max(1);
        if node < times {
            return count(tasks);
        }
        node -= times;
    }
    0
}

/// What each worker of a Slurm task may use: what the task was given, else the job's CPUs here
/// shared by its workers, one a task or one a GPU (torchrun starts one a GPU), whichever is more.
fn per_worker() -> i64 {
    let most = usable(&[]);
    let task = count(&variable("SLURM_CPUS_PER_TASK"));
    if task > 0 {
        return task.min(most);
    }
    let here = match count(&variable("SLURM_CPUS_ON_NODE")) {
        0 => most,
        cpus => cpus,
    };
    let workers = tasks_on_node()
        .max(count(&variable("SLURM_GPUS_ON_NODE")))
        .max(1);
    here.div_euclid(workers).min(most).max(1)
}

/// What the job may use on this node, for a build's compilers.
fn per_node() -> i64 {
    let most = usable(&[]);
    match count(&variable("SLURM_CPUS_ON_NODE")) {
        0 => most,
        cpus => cpus.min(most),
    }
}
