//! Where a job may run: whether it can at all, and which partitions would take one that cannot.

use std::fs;
use std::os::unix::fs::MetadataExt as _;
use std::path::Path;

use ct_text::Json;
use ct_text::number::float;
use ct_text::text::{listed, strip};
use indexmap::{IndexMap, IndexSet};

use crate::read::{Reply, num};
use crate::states::{JobState, OVER_CPU_LIMIT, UNRUNNABLE};
use crate::tres::Tres;

/// A number that is not nought, else 1: Python's `num(value) or 1`.
fn at_least_one(value: Option<i64>) -> i64 {
    value.filter(|&n| n != 0).unwrap_or(1)
}

/// A twin of a partition: what it lets jobs without GPUs hold on each of its nodes.
#[derive(Debug, Clone, Copy)]
pub struct CpuTwin<'p> {
    name: &'p str,
    pub nodes: &'p str,
    total: i64,
    pub per_node: i64,
}

/// The twins of a partition that limit what jobs without GPUs hold on a node.
pub fn cpu_twins(partition: &Json) -> Vec<CpuTwin<'_>> {
    let twins = partition.dig(&["maximums", "cpu_jobs"]).items().iter();
    let limits = twins.filter_map(|twin| {
        Some(CpuTwin {
            name: twin.get("partition").text(),
            nodes: twin.get("nodes").text(),
            total: at_least_one(twin.get("total").as_int()),
            per_node: num(twin.get("per_node"))?,
        })
    });
    limits.collect()
}

/// The names of those that can hold a job without GPUs: a task on one node, and all of them on all
/// its nodes.
fn twins_for<'p>(job: &Json, partition: &'p Json) -> Vec<&'p str> {
    let cpus = Tres::parse(job.get("tres_req_str").text()).count("cpu");
    let on_one = if at_least_one(num(job.get("tasks"))) <= 1 {
        cpus
    } else {
        at_least_one(num(job.get("cpus_per_task")))
    };
    let twins = cpu_twins(partition).into_iter();
    twins
        .filter(|twin| on_one <= twin.per_node && cpus <= twin.per_node.saturating_mul(twin.total))
        .map(|twin| twin.name)
        .collect()
}

/// Whether a job without GPUs asks for more CPUs than a partition lets such jobs hold on any of
/// its nodes.
fn is_over(job: &Json, partition: &Json) -> bool {
    !cpu_twins(partition).is_empty() && twins_for(job, partition).is_empty()
}

fn by_name(partitions: &[Json]) -> IndexMap<&str, &Json> {
    let named = |partition| (Json::get(partition, "name").text(), partition);
    partitions.iter().map(named).collect()
}

/// Whether a job waits for good as it asks for more CPUs than any of its partitions lets jobs
/// without GPUs have on a node. The submit policy refuses such a request, so the limit fell after
/// it was submitted (a larger `DefCpuPerGPU`). Slurm goes on trying it and says only why.
fn over_cpu_limit(job: &Json, partitions: &[Json]) -> bool {
    if !OVER_CPU_LIMIT.contains(&job.get("state_reason").text())
        || !Tres::parse(job.get("tres_req_str").text())
            .get("gres/gpu")
            .is_empty()
    {
        return false;
    }
    let (by_name, own) = (by_name(partitions), listed(job.get("partition").text()));
    let over = |name: &&str| by_name.get(name).is_some_and(|its| is_over(job, its));
    !own.is_empty() && own.iter().all(over)
}

/// Whether a job can never run as asked: over the CPUs its partitions (the records of that query)
/// let it have, or as Slurm judged: it waits with reason `BadConstraints` and priority 0. The same
/// reason at another priority is one partition's passing try.
pub fn unrunnable(job: &Json, partitions: &[Json]) -> bool {
    let judged =
        || job.get("state_reason").text() == UNRUNNABLE && num(job.get("priority")) == Some(0);
    JobState::of(job.get("job_state")).has("PENDING")
        && (judged() || over_cpu_limit(job, partitions))
}

/// Whether any of these jobs waits for a reason that [`unrunnable`] judges by the partitions.
pub fn needs_limits(jobs: &Reply) -> bool {
    let mut jobs = jobs.records().iter();
    jobs.any(|job| OVER_CPU_LIMIT.contains(&job.get("state_reason").text()))
}

/// Where Slurm's own configuration is on a host.
pub const SLURM_DIR: &str = "/etc/slurm";

/// When what sizes and places jobs last changed: the later of slurm.conf's and the submit policy's
/// writing, None without either. A job from before has what held then, right or wrong, until it
/// ends.
pub fn policy_since() -> Option<f64> {
    let written = |name: &str| {
        // One that is not there says nothing of when.
        let entry = fs::metadata(Path::new(SLURM_DIR).join(name)).ok()?;
        Some(float(entry.mtime()) + float(entry.mtime_nsec()) * 1e-9)
    };
    let times = ["slurm.conf", "job_submit.lua"].into_iter();
    times.filter_map(written).reduce(f64::max)
}

/// Whether a job was submitted before what sizes and places jobs last changed. So is one that was
/// requeued: Slurm gives it a new submit time then, and what it asks for is from before.
pub fn of_before(job: &Json, since: f64) -> bool {
    let submitted = num(job.get("submit_time")).unwrap_or(0);
    float(submitted) < since || num(job.get("restart_cnt")).is_some_and(|times| times != 0)
}

/// Names a site writes as a list, or as one text with commas.
pub(crate) fn names(value: &Json) -> Vec<&str> {
    match value {
        Json::Str(text) => {
            let each = text.split(',').map(strip);
            each.filter(|name| !name.is_empty()).collect()
        }
        value => value.items().iter().map(Json::text).collect(),
    }
}

/// The partitions a submit policy (`submit_policy` of the site) sends such a job to: the CPU
/// partitions, or those of the one type of GPU it asks for.
fn sent<'p>(policy: &'p Json, tres: &Tres) -> Vec<&'p str> {
    if tres.get("gres/gpu").is_empty() {
        return names(policy.get("cpu_partitions"));
    }
    let mut kinds = tres.keys().filter_map(|key| key.strip_prefix("gres/gpu:"));
    match (kinds.next(), kinds.next()) {
        (Some(kind), None) => names(policy.dig(&["gpu_partitions", kind])),
        _ => Vec::new(),
    }
}

/// Where else a job that its partitions can never run may be offered, in turn, each a list as
/// scontrol takes it: its own partitions and those the submit policy sends such a job to, that
/// take its `QoS`. A CPU-only job goes to the twins of a partition that has any whose limit holds
/// it, and last to such partitions themselves, whose nodes have more than that.
pub fn elsewhere(job: &Json, partitions: &[Json], policy: &Json) -> Vec<String> {
    let by_name = by_name(partitions);
    let tres = Tres::parse(job.get("tres_req_str").text());
    let own = names(job.get("partition"));
    // Reached by its name alone: nobody is moved out of such a partition, or into it.
    let mut aside: IndexSet<&str> = names(policy.get("named_partitions")).into_iter().collect();
    if let Json::Map(access) = policy.get("partition_access") {
        aside.extend(access.keys());
    }
    let mut sent = sent(policy, &tres);
    if own.iter().any(|name| aside.contains(name)) {
        sent.clear();
    }
    sent.retain(|name| !aside.contains(name));
    // Any of several: Slurm tries each.
    let qos: Vec<&str> = job.get("qos").text().split(',').collect();
    let takes = |name: &&str| {
        by_name.get(name).is_some_and(|partition| {
            let takes = names(partition.dig(&["qos", "allowed"]));
            takes.is_empty() || takes.contains(&"ALL") || qos.iter().any(|qos| takes.contains(qos))
        })
    };
    let to: IndexSet<&str> = own.iter().chain(&sent).copied().filter(takes).collect();
    let is_new = to.iter().any(|name| !own.contains(name));
    let joined = |names: Vec<String>| (!names.is_empty()).then(|| names.join(","));
    if !tres.get("gres/gpu").is_empty() {
        let all = to.iter().map(|&name| name.to_owned()).collect();
        return joined(all).filter(|_| is_new).into_iter().collect();
    }
    let limited = |name: &&str| {
        by_name
            .get(name)
            .is_some_and(|its| !cpu_twins(its).is_empty())
    };
    let first = to.iter().flat_map(|name| match by_name.get(name) {
        Some(its) if limited(name) => twins_for(job, its),
        _ => vec![*name],
    });
    let last: Vec<String> = to
        .iter()
        .filter(|name| limited(name))
        .map(|&name| name.to_owned())
        .collect();
    let first = joined(first.map(str::to_owned).collect()).filter(|_| is_new || !last.is_empty());
    first.into_iter().chain(joined(last)).collect()
}
