//! Jobs: their names, the tasks a record stands for, and the CPUs they hold or will hold.

use std::borrow::Cow;
use std::collections::HashMap;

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

/// The longest task list a label shows, about what squeue does.
const LABEL_TASKS: usize = 60;

fn short(pending: &str) -> Cow<'_, str> {
    let (tasks, most) = pending.split_at(pending.find('%').unwrap_or(pending.len()));
    match tasks.get(..LABEL_TASKS) {
        Some(start) if tasks.len() > LABEL_TASKS => {
            let whole = start.rfind(',').and_then(|end| start.get(..end));
            Cow::Owned(format!("{},...{most}", whole.unwrap_or_default()))
        }
        _ => Cow::Borrowed(pending),
    }
}

fn named(job_id: &Json, array: Option<i64>, task: Option<i64>, pending: &str) -> String {
    match (array.filter(|&array| array != 0), task) {
        (Some(array), Some(task)) => format!("{array}_{task}"),
        (Some(array), None) if !pending.is_empty() => format!("{array}_[{}]", short(pending)),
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

/// The cores of a node kept for GPU jobs: its list of them, else so many for each of its GPUs
/// (`RestrictedCoresPerGPU`), else those its own `DefCpuPerGPU` brings (`node_conf::own_sizes`).
pub fn cores_kept(node: &Json) -> i64 {
    let spec = node.get("gpu_spec").text();
    if let Some(cores) = Some(spec)
        .filter(|spec| !spec.is_empty())
        .and_then(expand_ranges)
    {
        return i64::try_from(cores.len()).unwrap_or(i64::MAX);
    }
    let some = |value: Option<i64>| value.filter(|&n| n != 0);
    let each = some(node.get("res_cores_per_gpu").as_int()).unwrap_or_else(|| {
        let threads = some(num(node.get("threads"))).unwrap_or(1);
        let cpus = node.get("def_cpu_per_gpu").as_int().unwrap_or(0);
        cpus.div_euclid(threads)
    });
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

/// The partition's CPUs for a GPU that Slurm noted on a job as it was submitted.
fn noted_default(job: &Json) -> Option<i64> {
    let by_default = job.get("cpus_per_tres").text().starts_with("gpu:");
    Some(cpus_per_gpu(job)).filter(|&noted| by_default && noted != 0)
}

/// The least and the most CPUs a pending job will hold, whose CPUs come with its GPUs, where its
/// nodes say their own for a GPU (`node_conf::own_sizes`): Slurm notes its partition's default on it
/// as gpu:N (a number of its owner's own stands as gres/gpu:N) and gives it the node's as it starts.
/// None for any other job.
pub fn waiting_cpus(job: &Json, nodes: &[Json]) -> Option<(i64, i64)> {
    let noted = noted_default(job)?;
    let each = own_cpus(job, nodes, Some(noted))?;
    let of_noted = || {
        let gpus = Tres::parse(job.get("tres_req_str").text()).count("gres/gpu");
        gpus.saturating_mul(noted)
    };
    let least = each.iter().min().copied().unwrap_or_else(of_noted);
    let most = each.iter().max().copied().unwrap_or_else(of_noted);
    Some((least, most))
}

/// The CPUs the GPUs of a pending job bring on each of its partitions' nodes with as many of its
/// type as it asks on one: the node's own for a GPU, or those noted where it has none (left out
/// without that). None where no node says its own.
fn own_cpus(job: &Json, nodes: &[Json], noted: Option<i64>) -> Option<Vec<i64>> {
    let named: Vec<&str> = job.get("partition").text().split(',').collect();
    let own = |node: &Json| node.get("def_cpu_per_gpu").as_int().filter(|&own| own != 0);
    let on: Vec<&Json> = nodes
        .iter()
        .filter(|node| {
            let mut partitions = node.get("partitions").items().iter();
            partitions.any(|partition| named.contains(&partition.text()))
        })
        .collect();
    if !on.iter().any(|node| own(node).is_some()) {
        return None;
    }
    let tres = Tres::parse(job.get("tres_req_str").text());
    let (gpus, kinds) = (tres.count("gres/gpu"), tres.typed("gpu"));
    let count = num(job.get("node_count")).unwrap_or(1).max(1);
    let on_one = gpus.saturating_add(count - 1).div_euclid(count);
    let holds = |node: &Json| {
        let here = node_gpus(node.get("gres").text());
        let fit = here
            .iter()
            .filter(|(kind, _)| kinds.is_empty() || kinds.contains_key(*kind));
        fit.map(|(_, &count)| count).fold(0, i64::saturating_add) >= on_one
    };
    let fit = on.into_iter().filter(|node| holds(node));
    let each = fit.filter_map(|node| own(node).or(noted));
    Some(each.map(|each| gpus.saturating_mul(each)).collect())
}

/// The CPUs and the memory in MiB a pending job will hold when it starts, on nodes of so many
/// threads a core. One whose CPUs come with its GPUs (`cpus_per_tres`) is counted at one CPU
/// until it starts, and again after each preemption, though every start gives it the whole;
/// memory per CPU follows those CPUs. Any other holds what it asks.
fn waiting_size(job: &Json, threads: i64, select: Select) -> (i64, i64) {
    let tres = Tres::parse(job.get("tres_req_str").text());
    let asked = crate::sizes::memory_mib(tres.get("mem"));
    if cpus_per_gpu(job) == 0 {
        return (tres.count("cpu"), asked);
    }
    let cpus = expected_cpus(job, threads, select);
    let of_cpus = cpus.saturating_mul(num(job.get("memory_per_cpu")).unwrap_or(0));
    (cpus, if of_cpus == 0 { asked } else { of_cpus })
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

/// When the last of the jobs that hold each node ends, by their time limits; None for a job with
/// no end. A node without a job is not in it.
pub fn job_ends<'a>(jobs: impl IntoIterator<Item = &'a Json>) -> IndexMap<String, Option<i64>> {
    let mut out: IndexMap<String, Option<i64>> = IndexMap::new();
    let holding = |job: &&Json| JobState::of(job.get("job_state")).holds();
    for job in jobs.into_iter().filter(holding) {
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

    /// These as they are on a node: its own in place of the same of the partition's; one the
    /// partition does not have gives a job nothing.
    fn on(self, node: Own) -> Self {
        let own = |of: Option<i64>, node: Option<i64>| match of {
            Some(of) if of != 0 => node.or(Some(of)),
            _ => of,
        };
        Defaults {
            cpu_per_gpu: own(self.cpu_per_gpu, node.cpu_per_gpu),
            mem_per_cpu: own(self.mem_per_cpu, node.mem_per_cpu),
            ..self
        }
    }
}

/// A node's own `DefCpuPerGPU` and `DefMemPerCPU` (`node_conf::own_sizes`).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
struct Own {
    cpu_per_gpu: Option<i64>,
    mem_per_cpu: Option<i64>,
}

impl Own {
    fn of(node: &Json) -> Self {
        let size = |key: &str| node.get(key).as_int().filter(|&n| n != 0);
        Own {
            cpu_per_gpu: size("def_cpu_per_gpu"),
            mem_per_cpu: size("def_mem_per_cpu"),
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
/// cores (its node with the most), else 1; and what each node has of its own.
#[derive(Debug, Clone, Default)]
pub struct Cores<'n> {
    nodes: &'n [Json],
    threads: HashMap<String, i64>,
    own: HashMap<String, Own>,
    /// Those of each partition's nodes.
    kinds: HashMap<String, Vec<Own>>,
    select: Select,
}

/// The defaults a job may go by, each for a share of its GPUs or CPUs.
type Mix = Vec<(f64, Defaults)>;

impl<'n> Cores<'n> {
    pub fn of(nodes: &'n Reply, select: Select) -> Self {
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
        let mut own = HashMap::new();
        let mut kinds: HashMap<String, Vec<Own>> = HashMap::new();
        for node in nodes.records() {
            let here = Own::of(node);
            own.insert(node.get("name").text().to_owned(), here);
            for partition in node.get("partitions").items() {
                let of = kinds.entry(partition.text().to_owned()).or_default();
                if !of.contains(&here) {
                    of.push(here);
                }
            }
        }
        Cores {
            nodes: nodes.records(),
            threads: most,
            own,
            kinds,
            select,
        }
    }

    /// The defaults a job may go by in a partition: one that holds its nodes those of these nodes,
    /// each its even share of the GPUs or the CPUs it has there; one that waits the partition's, and
    /// any of its nodes'.
    fn mixes(&self, job: &Json, holds: bool, partition: &str, defaults: Defaults) -> Vec<Mix> {
        if !holds {
            let mut alone = vec![defaults];
            for own in self.kinds.get(partition).into_iter().flatten() {
                let there = defaults.on(*own);
                if !alone.contains(&there) {
                    alone.push(there);
                }
            }
            return alone.into_iter().map(|one| vec![(1.0, one)]).collect();
        }
        let hosts = hostnames(job.get("nodes").text());
        let there = |host: &String| defaults.on(self.own.get(host).copied().unwrap_or_default());
        let each: Vec<Defaults> = hosts.iter().map(there).collect();
        let first = each.first().copied().unwrap_or(defaults);
        if each.iter().all(|one| *one == first) {
            return vec![vec![(1.0, first)]];
        }
        let gpus = Tres::parse(job.get("tres_alloc_str").text()).count("gres/gpu");
        if gpus != 0 {
            let many = i64::try_from(each.len()).unwrap_or(i64::MAX);
            if gpus.rem_euclid(many) != 0 {
                return Vec::new(); // nobody tells which node has how many
            }
            let share = 1.0 / number::float(many);
            return vec![each.into_iter().map(|one| (share, one)).collect()];
        }
        let cpus = node_cpus(job);
        let on = |host: &String| cpus.get(host).copied().unwrap_or(0);
        let total = hosts.iter().map(on).fold(0, i64::saturating_add);
        if total == 0 {
            return Vec::new();
        }
        let share = |host: &String| number::float(on(host)) / number::float(total);
        vec![hosts.iter().map(share).zip(each).collect()]
    }

    fn on(&self, partition: &str) -> i64 {
        self.threads.get(partition).copied().unwrap_or(1)
    }
}

/// What of a job is not its partition's default. Read from Slurm alone, never from what the
/// submit policy was told: only a judge apart from both sees them differ.
///
/// A GPU job's CPUs and memory follow from its GPUs by the partition it runs in. One that waits is
/// judged where the submit policy sizes it at submission, on nodes whose tasks take whole cores of
/// several CPUs, by any partition it is offered to and by what it will hold there; elsewhere Slurm
/// sizes it when it starts, unless somebody set its CPUs, which must then be those of every node it
/// may start on. A CPU job's memory follows from its CPUs from its submission on, so a waiting one is judged by any it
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
        let of = |mix: Mix| {
            let of = |(share, one): (f64, Defaults)| {
                part_of(cpus, share).saturating_mul(one.mem_per_cpu.unwrap_or(0))
            };
            mix.into_iter().map(of).fold(0, i64::saturating_add)
        };
        let wants: Vec<i64> = named
            .iter()
            .filter_map(|&part| Some(cores.mixes(job, holds, part, *defaults.get(part)?)))
            .flatten()
            .map(of)
            .filter(|&want| want != 0)
            .collect();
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
    if !holds && !cores.select.task_per_core {
        if waiting_cpus(job, cores.nodes).is_some() {
            return Off::default(); // its node sizes it as it starts
        }
        // Without Slurm's note somebody set its CPUs, and it takes them to any node it starts on.
        let each = own_cpus(job, cores.nodes, None).unwrap_or_default();
        let far = |want: &i64| (1.0 - number::float(cpus) / number::float(*want)).abs();
        let farthest = each
            .iter()
            .max_by(|one, other| far(one).total_cmp(&far(other)).then(one.cmp(other)));
        if let Some(&want) = farthest {
            return Off {
                cpu: share(cpus, &[want]),
                memory: None,
            };
        }
    }
    let tasks = num(job.get("tasks")).filter(|&n| n != 0).unwrap_or(1);
    let mut nearest: Option<Off> = None;
    for part in named {
        let core = cores.on(part);
        let default = defaults.get(part).filter(|default| {
            (holds || core > 1) && default.cpu_per_gpu.is_some_and(|each| each != 0)
        });
        // Not to be told in one is no fault.
        let Some(default) = default else {
            return Off::default();
        };
        let (cpus, memory) = if holds {
            (cpus, memory)
        } else {
            waiting_size(job, core, cores.select)
        };
        let asks = Asks {
            cpus,
            memory,
            gpus,
            tasks,
        };
        for mix in cores.mixes(job, holds, part, *default) {
            let off = asks.off(&mix, core);
            // Right in one of them is no fault.
            if off == Off::default() {
                return off;
            }
            if nearest.is_none_or(|before| off.distance() < before.distance()) {
                nearest = Some(off);
            }
        }
    }
    nearest.unwrap_or_default()
}

/// A share of a job's GPUs or CPUs.
fn part_of(count: i64, share: f64) -> i64 {
    number::round(number::float(count) * share)
}

/// What a GPU job holds or asks for.
struct Asks {
    cpus: i64,
    memory: i64,
    gpus: i64,
    tasks: i64,
}

impl Asks {
    /// What of it is not these defaults, where tasks take cores of so many CPUs.
    fn off(&self, mix: &[(f64, Defaults)], core: i64) -> Off {
        let (mut want, mut memory) = (0_i64, 0_i64);
        for (share, one) in mix {
            let gpus = part_of(self.gpus, *share);
            let of_gpu = one.cpu_per_gpu.unwrap_or(0).saturating_mul(core);
            let of_cpus = || of_gpu.saturating_mul(one.mem_per_cpu.unwrap_or(0));
            let per_gpu = one.mem_per_gpu.filter(|&each| each != 0);
            let per_gpu = per_gpu.unwrap_or_else(of_cpus);
            want = want.saturating_add(gpus.saturating_mul(of_gpu));
            memory = memory.saturating_add(gpus.saturating_mul(per_gpu));
        }
        // Sized by its tasks (cores of several CPUs), tasks that do not divide the CPUs leave the
        // rest, in whole cores each.
        let spare = if core > 1 {
            self.tasks.saturating_mul(core)
        } else {
            1
        };
        let right = want.saturating_sub(spare) < self.cpus && self.cpus <= want;
        let memory_wants = (memory != 0).then_some(memory);
        Off {
            cpu: if right {
                None
            } else {
                share(self.cpus, &[want])
            },
            memory: share(self.memory, memory_wants.as_slice()),
        }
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
