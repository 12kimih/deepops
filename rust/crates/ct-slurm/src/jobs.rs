//! Jobs: their names, the tasks a record stands for, and the CPUs they hold or will hold.

use std::collections::BTreeSet;

use ct_text::number::parse_int;
use ct_text::text::all_digits;
use ct_text::{Json, number};
use indexmap::IndexMap;

use crate::gres::node_gpus;
use crate::hosts::{expand_ranges, hostnames};
use crate::read::{Reply, num};
use crate::states::{JobState, UNRUNNABLE};
use crate::tables::QUERIES;
use crate::tres::Tres;

/// A run of an array's tasks: first, last, step.
type Run = (i64, i64, i64);

/// The runs of an `ArrayTaskId` spec (1-100:2,200%10). The %N throttle limits how many run at
/// once, not which tasks exist.
fn array_runs(spec: &str) -> Vec<Run> {
    let run = |part: &str| {
        let (first, rest) = part
            .split_once('-')
            .map_or((part, None), |(first, rest)| (first, Some(rest)));
        let (last, step) = match rest {
            Some(rest) => rest
                .split_once(':')
                .map_or((rest, "1"), |(last, step)| (last, step)),
            None => (first, "1"),
        };
        let numbers = [first, last, step];
        if !numbers.iter().all(|text| all_digits(text)) {
            return None;
        }
        let [first, last, step] = numbers.map(parse_int);
        Some((first?, last?, step?.max(1)))
    };
    spec.split('%')
        .next()
        .unwrap_or_default()
        .split(',')
        .filter_map(run)
        .collect()
}

/// How many tasks a pending array record stands for: Slurm keeps an array's unstarted tasks
/// as one record, and each is a job to the scheduler and to every limit.
pub fn array_tasks(spec: &str) -> i64 {
    let count = |(first, last, step): Run| (last - first).div_euclid(step) + 1;
    array_runs(spec).into_iter().map(count).sum::<i64>().max(1)
}

/// The numbers of those tasks; none for a list Slurm cut short ("...").
pub fn array_task_ids(spec: &str) -> Vec<i64> {
    if spec.contains("...") {
        return Vec::new();
    }
    let numbers =
        |(first, last, step): Run| (first..=last).step_by(usize::try_from(step).unwrap_or(1));
    array_runs(spec).into_iter().flat_map(numbers).collect()
}

/// Whether a task is among them.
pub fn array_has(spec: &str, task: i64) -> bool {
    array_runs(spec)
        .into_iter()
        .any(|(first, last, step)| (first..=last).contains(&task) && (task - first) % step == 0)
}

/// How many jobs a record of `show jobs` stands for.
pub fn tasks(job: &Json) -> i64 {
    let spec = job.get("array_task_string").text();
    if spec.is_empty() {
        1
    } else {
        array_tasks(spec)
    }
}

fn named(job_id: &Json, array: Option<i64>, task: Option<i64>, pending: &str) -> String {
    match (array.filter(|&array| array != 0), task) {
        (Some(array), Some(task)) => format!("{array}_{task}"),
        (Some(array), None) if !pending.is_empty() => format!("{array}_[{pending}]"),
        _ => job_id.repr(),
    }
}

/// The job as squeue names it: `ARRAY_TASK`, and `ARRAY_[TASKS]` for the record of an array's
/// tasks that have not started.
pub fn label(job: &Json) -> String {
    let (array, task) = (num(job.get("array_job_id")), num(job.get("array_task_id")));
    named(
        job.get("job_id"),
        array,
        task,
        job.get("array_task_string").text(),
    )
}

/// The same name for a record of sacct. The record of an array's unstarted tasks keeps its own
/// id: sacct gives their set as a bitmap.
pub fn accounting_label(job: &Json) -> String {
    let array = job.get("array");
    named(
        job.get("job_id"),
        num(array.get("job_id")),
        num(array.get("task_id")),
        "",
    )
}

/// The (jobs, GPUs) a waiting record asks for, None for one that does not wait. A pending array
/// record is all its unstarted tasks, each asking for the record's request.
pub fn waiting(job: &Json) -> Option<(i64, i64)> {
    if !JobState::of(job.get("job_state")).has("PENDING") {
        return None;
    }
    let tasks = tasks(job);
    Some((
        tasks,
        tasks * Tres::parse(job.get("tres_req_str").text()).count("gres/gpu"),
    ))
}

/// Whether Slurm judged a job never to run as asked: it waits with reason `BadConstraints` and
/// priority 0. The same reason at another priority is one partition's passing try.
pub fn unrunnable(job: &Json) -> bool {
    JobState::of(job.get("job_state")).has("PENDING")
        && job.get("state_reason").text() == UNRUNNABLE
        && num(job.get("priority")) == Some(0)
}

/// How jobs take a node's CPUs, from slurm.conf's `SelectTypeParameters`. A CPU to Slurm is a
/// hardware thread where a core has several; where jobs are given whole cores, a job holds
/// every thread of each core it has.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Select {
    /// Jobs are given whole cores.
    pub whole_cores: bool,
    /// Every task takes a core of its own, and --cpus-per-gpu counts cores.
    pub task_per_core: bool,
}

impl Select {
    pub fn of(config: Option<&Reply>) -> Self {
        let list = QUERIES
            .iter()
            .find(|query| query.kind == "config")
            .map_or("", |query| query.list);
        let value = config.map_or(&Json::Null, |config| {
            config.data.get(list).get("SelectTypeParameters")
        });
        let one = [value.clone()];
        let flags = if value.as_str().is_some_and(|text| !text.is_empty()) {
            one.as_slice()
        } else {
            value.items()
        };
        let flags: Vec<String> = flags
            .iter()
            .map(|flag| flag.text().to_uppercase())
            .collect();
        let whole = |flag: &String| {
            (flag.starts_with("CR_CORE") || flag.starts_with("CR_SOCKET"))
                && !flag.contains("DEFAULT_DIST")
        };
        Select {
            whole_cores: flags.iter().any(whole),
            task_per_core: flags.iter().any(|flag| flag == "CR_ONE_TASK_PER_CORE"),
        }
    }
}

/// The cores of a node kept for GPU jobs (`RestrictedCoresPerGPU`): its list of them, else so
/// many for each of its GPUs.
pub fn cores_kept(node: &Json) -> i64 {
    let spec = node.get("gpu_spec").text();
    if let Some(cores) = Some(spec)
        .filter(|spec| !spec.is_empty())
        .and_then(expand_ranges)
    {
        return i64::try_from(cores.len()).unwrap_or(i64::MAX);
    }
    let each = node.get("res_cores_per_gpu").as_int().unwrap_or(0);
    each * node_gpus(node.get("gres").text()).values().sum::<i64>()
}

/// The CPUs a job holds on each of its nodes; none before it starts.
pub fn node_cpus(job: &Json) -> IndexMap<String, i64> {
    let mut out = IndexMap::new();
    for allocation in job.dig(&["job_resources", "nodes", "allocation"]).items() {
        let cpus = allocation.get("cpus");
        let count = if matches!(cpus, Json::Map(_)) {
            cpus.get("count")
        } else {
            cpus
        };
        let name = allocation.get("name").text();
        if let Some(count) = count
            .as_int()
            .filter(|&count| count != 0 && !name.is_empty())
        {
            *out.entry(name.to_owned()).or_insert(0) += count;
        }
    }
    out
}

/// The CPUs a job asks for each GPU (`cpus_per_tres` gpu:N), or 0.
pub fn cpus_per_gpu(job: &Json) -> i64 {
    let asked = |item: &str| {
        let (name, count) = item.rsplit_once(':')?;
        let gpu = name.rsplit('/').next() == Some("gpu") && all_digits(count);
        gpu.then(|| parse_int(count)).flatten()
    };
    job.get("cpus_per_tres")
        .text()
        .split(',')
        .find_map(asked)
        .unwrap_or(0)
}

/// A count in whole cores of so many threads.
fn in_cores(cpus: i64, threads: i64) -> i64 {
    cpus.saturating_add(threads - 1).div_euclid(threads) * threads
}

/// The CPUs a pending job will hold when it starts, where its nodes have so many threads a
/// core: its tasks' CPUs, whole cores each, or its GPUs' cores, whichever is more.
pub fn expected_cpus(job: &Json, threads: i64, select: Select) -> i64 {
    let or_one = |field: &str| num(job.get(field)).filter(|&n| n != 0).unwrap_or(1);
    let threads = threads.max(1);
    let mut cpus = num(job.get("cpus")).unwrap_or(0);
    if threads > 1 && select.task_per_core {
        cpus = cpus.max(or_one("tasks") * in_cores(or_one("cpus_per_task"), threads));
    } else if threads > 1 && select.whole_cores {
        let nodes = or_one("node_count");
        let on_each = in_cores(cpus, nodes).div_euclid(nodes);
        cpus = cpus.max(nodes * in_cores(on_each, threads));
    }
    let gpus = Tres::parse(job.get("tres_req_str").text()).count("gres/gpu");
    let each = cpus_per_gpu(job) * if select.task_per_core { threads } else { 1 };
    cpus.max(gpus * each)
}

/// When the last of the jobs that hold each node ends, by their time limits; None for a job with
/// no end. A node without a job is not in it.
pub fn job_ends(jobs: &[Json]) -> IndexMap<String, Option<i64>> {
    let mut out: IndexMap<String, Option<i64>> = IndexMap::new();
    let holding = |job: &&Json| JobState::of(job.get("job_state")).holds();
    for job in jobs.iter().filter(holding) {
        let end = num(job.get("end_time")).filter(|&end| end != 0);
        for node in hostnames(job.get("nodes").text()) {
            let last = out.entry(node).or_insert(Some(0));
            *last = last.zip(end).map(|(last, end)| last.max(end));
        }
    }
    out
}

/// A partition's defaults for what a job does not ask, 0 for one it has not.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Defaults {
    pub cpu_per_gpu: i64,
    pub mem_per_cpu: i64,
    pub mem_per_gpu: i64,
}

/// The defaults of each partition from `scontrol show partition -o`: Slurm 26.05's JSON leaves
/// `JobDefaults` empty.
pub fn partition_defaults(text: &str) -> IndexMap<String, Defaults> {
    let mut out = IndexMap::new();
    for line in ct_text::text::lines(text) {
        // Slurm writes the name right after its key; without one it is no partition.
        let mut named = line.split("PartitionName=").skip(1);
        let name = |rest: &str| {
            let end = rest.find(ct_text::chars::is_space).unwrap_or(rest.len());
            rest.get(..end)
                .filter(|name| !name.is_empty())
                .map(str::to_owned)
        };
        let Some(name) = named.find_map(name) else {
            continue;
        };
        let figure = |key: &str| {
            let word = |(at, _): (usize, &str)| {
                let before = line.get(..at).and_then(|head| head.chars().next_back());
                let digits = line.get(at + key.len()..)?.strip_prefix('=')?;
                let end = digits
                    .find(|c| ct_text::chars::decimal(c).is_none())
                    .unwrap_or(digits.len());
                let starts = before.is_none_or(|c| !c.is_alphanumeric() && c != '_');
                digits.get(..end).filter(|_| starts).and_then(parse_int)
            };
            line.match_indices(key).filter_map(word).last().unwrap_or(0)
        };
        let defaults = Defaults {
            cpu_per_gpu: figure("DefCpuPerGPU"),
            mem_per_cpu: figure("DefMemPerCPU"),
            mem_per_gpu: figure("DefMemPerGPU"),
        };
        out.insert(name, defaults);
    }
    out
}

/// The share a job holds of its partition's default, of what is not the default; None for what
/// is right or cannot be told.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Off {
    pub cpu: Option<f64>,
    pub memory: Option<f64>,
}

/// Which jobs [`off_default`] judges.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Judged {
    /// A GPU job's CPUs and memory follow from its GPUs.
    pub gpu_jobs: bool,
    /// A CPU job's memory follows from its CPUs.
    pub cpu_jobs: bool,
}

/// What of a job is not its partition's default. Read from Slurm alone, never from what the
/// submit policy was told: only a judge apart from both sees them differ. A job waiting for
/// several partitions is sized for the least of them, so any partition's default is right.
pub fn off_default(
    job: &Json,
    defaults: &IndexMap<String, Defaults>,
    nodes: &Reply,
    select: Select,
    judged: Judged,
) -> Off {
    let state = JobState::of(job.get("job_state"));
    let holds = state.holds();
    // A waiting job Slurm itself will size has nothing to judge yet.
    if !holds && (!state.has("PENDING") || cpus_per_gpu(job) != 0) {
        return Off::default();
    }
    let tres = Tres::parse(
        job.get(if holds {
            "tres_alloc_str"
        } else {
            "tres_req_str"
        })
        .text(),
    );
    let (cpus, memory, gpus) = (
        tres.count("cpu"),
        crate::sizes::memory_mib(tres.get("mem")),
        tres.count("gres/gpu"),
    );
    if cpus == 0 || memory == 0 {
        return Off::default();
    }
    let named: BTreeSet<&str> = ct_text::text::listed(job.get("partition").text())
        .into_iter()
        .collect();
    if gpus == 0 {
        let of = |part: &&str| {
            defaults
                .get(*part)
                .filter(|d| d.mem_per_cpu != 0)
                .map(|d| cpus * d.mem_per_cpu)
        };
        let wants: Vec<i64> = named.iter().filter_map(of).collect();
        return Off {
            cpu: None,
            memory: if judged.cpu_jobs {
                share(memory, &wants)
            } else {
                None
            },
        };
    }
    if !judged.gpu_jobs {
        return Off::default();
    }
    let mut kinds: IndexMap<&str, BTreeSet<String>> = IndexMap::new();
    let mut most: IndexMap<&str, i64> = IndexMap::new();
    for node in nodes.records() {
        for part in node.get("partitions").items().iter().map(Json::text) {
            kinds
                .entry(part)
                .or_default()
                .extend(node_gpus(node.get("gres").text()).into_keys());
            let threads = most.entry(part).or_insert(1);
            *threads = (*threads).max(
                node.get("threads")
                    .as_int()
                    .filter(|&n| n != 0)
                    .unwrap_or(1),
            );
        }
    }
    let mut types: BTreeSet<String> = tres
        .keys()
        .filter_map(|key| key.strip_prefix("gres/gpu:"))
        .map(str::to_owned)
        .collect();
    if types.is_empty() {
        types = named
            .iter()
            .filter_map(|part| kinds.get(part))
            .flatten()
            .cloned()
            .collect();
    }
    let (mut all_cpus, mut all_memory, mut threads) = (Vec::new(), Vec::new(), 1);
    for (part, default) in defaults {
        let shares_type = kinds
            .get(part.as_str())
            .is_some_and(|own| !own.is_disjoint(&types));
        if default.cpu_per_gpu == 0 || !(named.contains(part.as_str()) || shares_type) {
            continue;
        }
        let core = if select.task_per_core {
            most.get(part.as_str()).copied().unwrap_or(1)
        } else {
            1
        };
        threads = threads.max(core);
        let want = default.cpu_per_gpu * core * gpus;
        all_cpus.push(want);
        if default.mem_per_gpu != 0 {
            all_memory.push(default.mem_per_gpu * gpus);
        } else if default.mem_per_cpu != 0 {
            all_memory.push(want * default.mem_per_cpu);
        }
    }
    // Tasks that do not divide the CPUs leave the rest, in whole cores each.
    let spare = num(job.get("tasks")).filter(|&n| n != 0).unwrap_or(1) * threads;
    let right = all_cpus
        .iter()
        .any(|&want| want - spare < cpus && cpus <= want);
    Off {
        cpu: if right { None } else { share(cpus, &all_cpus) },
        memory: share(memory, &all_memory),
    }
}

/// The share of the nearest of what was wanted, None where it is one of them to 1 % (Slurm
/// prints memory rounded).
fn share(got: i64, wants: &[i64]) -> Option<f64> {
    let near = *wants
        .iter()
        .min_by_key(|&&want| ((got - want).abs(), want))?;
    let (got, near) = (number::float(got), number::float(near));
    ((got - near).abs() > near * 0.01).then(|| number::round_to(got / near, 3))
}
