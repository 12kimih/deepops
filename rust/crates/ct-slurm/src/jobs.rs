//! Jobs: their names, the tasks a record stands for, and the CPUs they hold or will hold.

use std::collections::HashMap;

use ct_text::json::Map;
use ct_text::number::parse_int;
use ct_text::text::all_digits;
use ct_text::{Json, number};
use indexmap::IndexMap;

use crate::gres::node_gpus;
use crate::hosts::{expand_ranges, hostnames};
use crate::read::{Kind, Reply, num};
use crate::states::JobState;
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
    let count = |(first, last, step): Run| (last - first).div_euclid(step).saturating_add(1);
    let counts = array_runs(spec).into_iter().map(count);
    counts.fold(0, i64::saturating_add).max(1)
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
        tasks.saturating_mul(Tres::parse(job.get("tres_req_str").text()).count("gres/gpu")),
    ))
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
        let flags = if value.as_str().is_some_and(|text| !text.is_empty()) {
            std::slice::from_ref(value)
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
    let gpus = node_gpus(node.get("gres").text());
    each.saturating_mul(gpus.values().copied().fold(0, i64::saturating_add))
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
            let held: &mut i64 = out.entry(name.to_owned()).or_insert(0);
            *held = held.saturating_add(count);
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
    cpus.saturating_add(threads - 1)
        .div_euclid(threads)
        .saturating_mul(threads)
}

/// The CPUs a pending job will hold when it starts, where its nodes have so many threads a
/// core: its tasks' CPUs, whole cores each, or its GPUs' cores, whichever is more.
pub fn expected_cpus(job: &Json, threads: i64, select: Select) -> i64 {
    let or_one = |field: &str| num(job.get(field)).filter(|&n| n != 0).unwrap_or(1);
    let threads = threads.max(1);
    let mut cpus = num(job.get("cpus")).unwrap_or(0);
    if threads > 1 && select.task_per_core {
        cpus = cpus.max(or_one("tasks").saturating_mul(in_cores(or_one("cpus_per_task"), threads)));
    } else if threads > 1 && select.whole_cores {
        let nodes = or_one("node_count");
        let on_each = in_cores(cpus, nodes).div_euclid(nodes);
        cpus = cpus.max(nodes.saturating_mul(in_cores(on_each, threads)));
    }
    let gpus = Tres::parse(job.get("tres_req_str").text()).count("gres/gpu");
    let each = cpus_per_gpu(job).saturating_mul(if select.task_per_core { threads } else { 1 });
    cpus.max(gpus.saturating_mul(each))
}

/// The most threads a core has on the nodes of each partition.
pub fn partition_threads(nodes: &Reply) -> HashMap<&str, i64> {
    let mut most: HashMap<&str, i64> = HashMap::new();
    for node in nodes.records() {
        let own = num(node.get("threads")).unwrap_or(0).max(1);
        for partition in node.get("partitions").items() {
            let most = most.entry(partition.text()).or_insert(1);
            *most = own.max(*most);
        }
    }
    most
}

/// The settings a waiting job lacks where the site renamed `QoS`: the new name of its own, and
/// the license the submit policy puts on a CPU-only job for each of its CPUs, without which a cap
/// on them would not count it. None for a job that lacks nothing or does not wait: Slurm changes
/// the `QoS` of no other.
pub fn onto_new_qos(
    job: &Json,
    renamed: &Map,
    policy: &Json,
    threads: i64,
    select: Select,
) -> Vec<(&'static str, String)> {
    let states = job.get("job_state").items().iter();
    let mut lacks = Vec::new();
    if !states
        .map(Json::text)
        .any(|state| state.to_uppercase() == "PENDING")
    {
        return lacks;
    }
    if let Some(new) = renamed.get(job.get("qos").text()) {
        lacks.push(("QOS", new.text().to_owned()));
    }
    let license = policy.get("cpu_job_license").text();
    let gpus = Tres::parse(job.get("tres_req_str").text()).count("gres/gpu");
    let of_cpus: Vec<&str> = policy.get("cpu_partitions").text().split(',').collect();
    let mut asked = job.get("partition").text().split(',');
    if !license.is_empty() && gpus == 0 && asked.any(|name| of_cpus.contains(&name)) {
        let held = job.get("licenses").text().split(',');
        let mut held: Vec<String> = held
            .filter(|one| !one.is_empty())
            .map(str::to_owned)
            .collect();
        if !held
            .iter()
            .any(|one| one.split([':', '=']).next() == Some(license))
        {
            held.push(format!("{license}:{}", expected_cpus(job, threads, select)));
            lacks.push(("Licenses", held.join(",")));
        }
    }
    lacks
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

/// The defaults for what a job does not ask, None for one that is not set.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Defaults {
    pub cpu_per_gpu: Option<i64>,
    pub mem_per_cpu: Option<i64>,
    pub mem_per_gpu: Option<i64>,
    pub mem_per_node: Option<i64>,
}

impl Defaults {
    /// What slurm.conf sets for every partition, which `scontrol show partition` does not show
    /// (`JobDefaults=(null)`).
    pub fn of_cluster(config: Option<&Reply>) -> Self {
        let conf = config.map_or(&Json::Null, |config| {
            config.data.get(Kind::Config.query().list)
        });
        let set = |value: &Json| num(value).filter(|&n| n != 0);
        let of_kind = |kind: &str| {
            let of = |item: &&Json| {
                item.get("type")
                    .items()
                    .iter()
                    .any(|one| one.text() == kind)
            };
            let last = conf.get("JobDefaults").items().iter().rev().find(of);
            set(last?.get("value"))
        };
        Defaults {
            cpu_per_gpu: of_kind("DefCpuPerGPU"),
            mem_per_cpu: set(conf.get("DefMemPerCPU")),
            mem_per_gpu: of_kind("DefMemPerGPU"),
            mem_per_node: None,
        }
    }

    /// What Slurm gives a job in a partition that sets these: its own over the cluster's. A memory of
    /// its own, per CPU, GPU or node, stands for every one of the cluster's.
    #[must_use]
    pub fn over(self, cluster: Defaults) -> Self {
        let memory = [self.mem_per_cpu, self.mem_per_gpu, self.mem_per_node];
        let of_cluster = |each: Option<i64>| each.filter(|_| memory.iter().all(Option::is_none));
        Defaults {
            cpu_per_gpu: self.cpu_per_gpu.or(cluster.cpu_per_gpu),
            mem_per_cpu: self.mem_per_cpu.or(of_cluster(cluster.mem_per_cpu)),
            mem_per_gpu: self.mem_per_gpu.or(of_cluster(cluster.mem_per_gpu)),
            mem_per_node: self.mem_per_node,
        }
    }
}

/// The defaults each partition sets itself, from `scontrol show partition -o`: Slurm 26.05's JSON
/// leaves `JobDefaults` empty.
pub fn partition_defaults(text: &str) -> IndexMap<String, Defaults> {
    let mut out = IndexMap::new();
    for line in ct_text::text::lines(text) {
        // Slurm writes the name right after its key; without one it is no partition.
        let mut named = line.match_indices("PartitionName=");
        let name = |(at, key): (usize, &str)| {
            let rest = line.get(at + key.len()..)?;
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
            line.match_indices(key).filter_map(word).last()
        };
        let defaults = Defaults {
            cpu_per_gpu: figure("DefCpuPerGPU"),
            mem_per_cpu: figure("DefMemPerCPU"),
            mem_per_gpu: figure("DefMemPerGPU"),
            mem_per_node: figure("DefMemPerNode"),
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

impl Off {
    /// How far from the default it is altogether.
    fn distance(self) -> f64 {
        let each = [self.cpu, self.memory].into_iter().flatten();
        each.map(|share| (1.0 - share).abs()).sum()
    }
}

/// Which jobs [`off_default`] judges.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Judged {
    /// A GPU job's CPUs and memory follow from its GPUs.
    pub gpu_jobs: bool,
    /// A CPU job's memory follows from its CPUs.
    pub cpu_jobs: bool,
}

/// The CPUs --cpus-per-gpu counts as one on each partition: the threads of a core where it counts
/// cores (its node with the most), else 1.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Cores(HashMap<String, i64>);

impl Cores {
    pub fn of(nodes: &Reply, select: Select) -> Self {
        let mut most: HashMap<String, i64> = HashMap::new();
        for node in nodes.records().iter().filter(|_| select.task_per_core) {
            let threads = node.get("threads").as_int().filter(|&n| n != 0);
            let threads = threads.unwrap_or(1);
            for partition in node.get("partitions").items() {
                most.entry(partition.text().to_owned())
                    .and_modify(|most| *most = threads.max(*most))
                    .or_insert(threads);
            }
        }
        Cores(most)
    }

    fn on(&self, partition: &str) -> i64 {
        self.0.get(partition).copied().unwrap_or(1)
    }
}

/// What of a job is not its partition's default. Read from Slurm alone, never from what the
/// submit policy was told: only a judge apart from both sees them differ.
///
/// A GPU job's CPUs and memory follow from its GPUs by the partition it runs in. One that waits is
/// judged where the submit policy sizes it at submission, on nodes whose tasks take whole cores of
/// several CPUs, by any partition it is offered to; elsewhere Slurm sizes it when it starts. A CPU
/// job's memory follows from its CPUs from its submission on, so a waiting one is judged by any it
/// is offered to. A job of two GPU types is root's alone, a diagnosis of a node of two models, which
/// takes the node whole and is sized by no default. `defaults` are each partition's over the
/// cluster's ([`Defaults::over`]).
pub fn off_default(
    job: &Json,
    defaults: &IndexMap<String, Defaults>,
    cores: &Cores,
    judged: Judged,
) -> Off {
    let state = JobState::of(job.get("job_state"));
    let holds = state.holds();
    if !holds && !state.has("PENDING") {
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
    let typed = tres.keys().filter(|key| key.starts_with("gres/gpu:"));
    if cpus == 0 || memory == 0 || typed.count() > 1 {
        return Off::default();
    }
    let named = ct_text::text::listed(job.get("partition").text());
    if gpus == 0 {
        let of = |part: &&str| {
            let each = defaults.get(*part)?.mem_per_cpu;
            each.filter(|&each| each != 0)
                .map(|each| cpus.saturating_mul(each))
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
    if !judged.gpu_jobs || (holds && named.len() > 1) {
        return Off::default();
    }
    let asks = Asks {
        cpus,
        memory,
        gpus,
        tasks: num(job.get("tasks")).filter(|&n| n != 0).unwrap_or(1),
    };
    let mut nearest: Option<Off> = None;
    for part in named {
        let core = cores.on(part);
        let default = defaults.get(part).filter(|_| holds || core > 1);
        let off = default.and_then(|default| asks.off(default, core));
        // Right in one of them, or not to be told in one, is no fault.
        let Some(off) = off.filter(|off| *off != Off::default()) else {
            return Off::default();
        };
        if nearest.is_none_or(|before| off.distance() < before.distance()) {
            nearest = Some(off);
        }
    }
    nearest.unwrap_or_default()
}

/// What a GPU job holds or asks for.
struct Asks {
    cpus: i64,
    memory: i64,
    gpus: i64,
    tasks: i64,
}

impl Asks {
    /// What of it is not a partition's default, whose tasks take cores of so many CPUs; None where
    /// the partition has no default for a GPU's CPUs.
    fn off(&self, default: &Defaults, core: i64) -> Option<Off> {
        let cpu_per_gpu = default.cpu_per_gpu.filter(|&each| each != 0)?;
        let of_gpu = cpu_per_gpu.saturating_mul(core);
        let want = of_gpu.saturating_mul(self.gpus);
        // Sized by its tasks (cores of several CPUs), tasks that do not divide the CPUs leave the
        // rest, in whole cores each.
        let spare = if core > 1 {
            self.tasks.saturating_mul(core)
        } else {
            1
        };
        let right = want.saturating_sub(spare) < self.cpus && self.cpus <= want;
        let of_cpus = || of_gpu.saturating_mul(default.mem_per_cpu.unwrap_or(0));
        let per_gpu = default.mem_per_gpu.filter(|&each| each != 0);
        let per_gpu = per_gpu.unwrap_or_else(of_cpus);
        let memory_wants = (per_gpu != 0).then_some(per_gpu.saturating_mul(self.gpus));
        Some(Off {
            cpu: if right {
                None
            } else {
                share(self.cpus, &[want])
            },
            memory: share(self.memory, memory_wants.as_slice()),
        })
    }
}

/// The share of the nearest of what was wanted, None where it is one of them to 1 % (Slurm
/// prints memory rounded).
fn share(got: i64, wants: &[i64]) -> Option<f64> {
    let near = *wants
        .iter()
        .min_by_key(|&&want| (got.abs_diff(want), want))?;
    let (got, near) = (number::float(got), number::float(near));
    ((got - near).abs() > near * 0.01).then(|| number::round_to(got / near, 3))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_partitions_own_memory_stands_for_all_of_the_clusters() {
        let cluster = Defaults {
            cpu_per_gpu: Some(12),
            mem_per_cpu: Some(1000),
            mem_per_gpu: Some(9000),
            mem_per_node: None,
        };
        assert_eq!(Defaults::default().over(cluster), cluster);
        for said in ["DefMemPerNode=5000", "DefMemPerCPU=0"] {
            let of = partition_defaults(&format!("PartitionName=a {said}"));
            let own = of.get("a").copied().unwrap_or_default();
            let expected = Defaults {
                cpu_per_gpu: Some(12),
                ..own
            };
            assert_ne!(own, Defaults::default(), "{said}");
            assert_eq!(own.over(cluster), expected, "{said}");
        }
    }
}
