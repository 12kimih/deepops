//! What each `QoS` is to a person: the one model of the table and of --json.

use std::collections::{BTreeSet, HashMap};

use ct_queue::quota::{ANY, GpusUsed, Quota, Row as TeamRow, Teams, gpu_limits, gpu_used};
use ct_site::Site;
use ct_site::rules::JobAccounts;
use ct_slurm::Reply;
use ct_slurm::jobs::partition_threads;
use ct_slurm::order::SiteOrder;
use ct_slurm::pools::{By, of_both, of_cluster, partitions, without_gpus};
use ct_slurm::read::num;
use ct_slurm::states::JobState;
use ct_slurm::tres::{Tres as JobTres, listed};
use ct_text::Json;
use ct_text::json::{Map, object};
use indexmap::{IndexMap, IndexSet};

use super::caps::{Account, caps};
use super::limits::{Counted, LICENSE, counted_together, held};

/// What Slurm says; None for a read that was not made or gave nothing.
pub(super) struct Replies<'a> {
    pub(super) qos: &'a Reply,
    pub(super) associations: &'a Reply,
    /// None: how much of a quota is in use is unknown.
    pub(super) jobs: Option<&'a Reply>,
    pub(super) partitions: Option<&'a Reply>,
    pub(super) nodes: Option<&'a Reply>,
}

/// Whose `QoS`, and which of them.
pub(super) struct Asks<'a> {
    pub(super) who: &'a str,
    /// Only those the person may submit against.
    pub(super) mine_only: bool,
    /// Those nobody holds too.
    pub(super) show_all: bool,
    /// The rules file: whose jobs are charged where, and what the submit policy puts on them.
    pub(super) rules: &'a Map,
    /// Whose order the partitions and GPU types have.
    pub(super) site: &'a Site,
}

/// The two kinds of job: without GPUs, with them.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub(super) enum Jobs {
    Cpu,
    Gpu,
}

impl Jobs {
    /// Its name in the rules file.
    fn key(self) -> &'static str {
        match self {
            Jobs::Cpu => "cpu",
            Jobs::Gpu => "gpu",
        }
    }

    pub(super) fn name(self) -> &'static str {
        match self {
            Jobs::Cpu => "CPU",
            Jobs::Gpu => "GPU",
        }
    }
}

/// The longest --time a job may ask on some of a `QoS`'s partitions; None for no limit.
pub(super) struct Longest {
    /// The kind of job these partitions run; None where those of one kind differ, or these run
    /// both.
    pub(super) jobs: Option<Jobs>,
    pub(super) partitions: Vec<String>,
    pub(super) seconds: Option<i64>,
    /// What a job there may push aside, and what may push it aside: of its own kind alone where
    /// the jobs without GPUs have partitions of their own.
    pub(super) preempts: Vec<String>,
    pub(super) preempted_by: Vec<String>,
}

/// Limits by TRES, as Slurm lists them.
pub(super) type Tres = IndexMap<String, Json>;

/// One `QoS` as the table shows it.
pub(super) struct Row {
    pub(super) name: String,
    /// "" for none, or one that says no more than the name.
    description: String,
    /// Those that take it; None where the partitions were not read.
    pub(super) partitions: Option<Vec<String>>,
    /// The most threads a core has where it runs: what a count of CPUs is in cores there.
    pub(super) threads: i64,
    over_partition_time: bool,
    pub(super) priority: i64,
    preempts: Vec<String>,
    preempted_by: Vec<String>,
    pub(super) mine: bool,
    /// What all its jobs hold of every GPU column of the cluster or of a limit, and its own quota.
    pub(super) gpu: Vec<(String, Quota)>,
    /// What a limit on it counts for the person now.
    pub(super) held: Use,
    max_wall_seconds: Option<i64>,
    /// The longest --time a job on it may ask, the partitions of one figure together; one at
    /// least.
    pub(super) times: Vec<Longest>,
    pub(super) exempt_seconds: Option<i64>,
    pub(super) grace_seconds: Option<i64>,
    pub(super) per_user: Tres,
    pub(super) running_jobs: Option<i64>,
    pub(super) submitted_jobs: Option<i64>,
}

/// What a limit on a `QoS` counts for a person now, and the limit: jobs, CPUs and GPUs are their
/// own, but where a limit is shared what all it counts hold: the jobs on every `QoS` of it, their
/// team's GPUs, or the whole `QoS`'s where that has a quota.
pub(super) struct Use {
    pub(super) jobs: Running,
    pub(super) cpu: Quota,
    pub(super) gpu: Vec<(String, Quota)>,
}

/// The running jobs of each kind, and of either.
pub(super) struct Running {
    any: Quota,
    cpu: Quota,
    gpu: Quota,
}

impl Running {
    pub(super) fn of(&self, kind: Option<Jobs>) -> &Quota {
        match kind {
            None => &self.any,
            Some(Jobs::Cpu) => &self.cpu,
            Some(Jobs::Gpu) => &self.gpu,
        }
    }

    pub(super) fn limited(&self) -> bool {
        let mut each = [&self.any, &self.cpu, &self.gpu].into_iter();
        each.any(|jobs| jobs.limit.is_some())
    }
}

/// A partition's own `QoS`: every job there is held to it, and none is submitted against it.
pub(super) struct Own {
    pub(super) partitions: Vec<String>,
    pub(super) per_user: Tres,
}

pub(super) struct Model {
    pub(super) user: String,
    pub(super) accounts: Vec<Account>,
    default_qos: IndexMap<String, String>,
    pub(super) gpu_types: Vec<String>,
    /// The cluster's teams, with the rows of those asked for whose quota is the account's own.
    pub(super) teams: Teams,
    /// Those the person is in.
    pub(super) teams_mine: Vec<String>,
    /// The order all of this has.
    pub(super) order: SiteOrder,
    /// Whether what is in use was read.
    pub(super) usage: bool,
    pub(super) hidden: i64,
    pub(super) rows: Vec<Row>,
    /// Whether some partition takes only some `QoS`.
    pub(super) partitions_shown: bool,
    pub(super) partition_qos: IndexMap<String, Own>,
    /// The TRES that counts the CPUs of the jobs without GPUs, where the submit policy puts a
    /// license on each: a `QoS` that GPU jobs run on too caps those so.
    pub(super) cpu_key: Option<String>,
    /// The limits that count the jobs of several `QoS` together.
    pub(super) counted: Vec<Counted>,
    /// The licenses a column or a line of its own tells of.
    pub(super) licenses_told: Vec<String>,
    /// Why the use is unknown where it was asked for.
    pub(super) usage_error: Option<String>,
}

/// The partitions as far as they tell `QoS` apart; a hidden one counts only when all are shown.
#[derive(Default)]
struct Partitions {
    /// The partitions that take a `QoS`; one that takes every one stands under "*".
    allowed: IndexMap<String, Vec<String>>,
    /// Those a `QoS` is the own one of.
    assigned: IndexMap<String, Vec<String>>,
    /// The `MaxTime` of each in minutes, in the order lists have them.
    longest: IndexMap<String, Option<i64>>,
}

const EVERY: &str = "*";

/// The longest --time of a `QoS` for each kind of job on each partition, in minutes; None for no
/// limit.
type Walls = IndexMap<String, IndexMap<Jobs, Option<i64>>>;

/// The partitions of one longest --time, each with the kinds of job it holds for; none for all
/// that run there.
type Holds = IndexMap<String, BTreeSet<Jobs>>;

fn text(value: &Json) -> String {
    value.text().to_owned()
}

pub(super) fn names(value: &Json) -> impl Iterator<Item = &str> {
    value.items().iter().map(Json::text)
}

impl Partitions {
    fn of(replies: &Replies<'_>, show_all: bool, site: &Site) -> Self {
        let mut found = Partitions::default();
        let records = replies.partitions.map(Reply::records).unwrap_or_default();
        for partition in records {
            if names(partition.get("flags")).any(|flag| flag == "HIDDEN") && !show_all {
                continue;
            }
            let name = text(partition.get("name"));
            let taken = partition.dig(&["qos", "allowed"]).text().split(',');
            let mut taken: Vec<&str> = taken.filter(|qos| !qos.is_empty()).collect();
            if taken.is_empty() {
                taken.push(EVERY);
            }
            for qos in taken {
                found
                    .allowed
                    .entry(qos.to_owned())
                    .or_default()
                    .push(name.clone());
            }
            let own = partition.dig(&["qos", "assigned"]).text();
            if !own.is_empty() {
                found
                    .assigned
                    .entry(own.to_owned())
                    .or_default()
                    .push(name.clone());
            }
            let longest = num(partition.dig(&["maximums", "time"]));
            found.longest.insert(name, longest);
        }
        let by = By::of(site.get("pool_order").text());
        let nodes = replies.nodes.map(Reply::records);
        let shown = partitions(
            records,
            nodes,
            by,
            |host| site.host_key(host),
            &without_gpus(site.get("submit_policy")),
        );
        let place = |name: &String| shown.iter().position(|shown| shown == name);
        found.longest.sort_by_cached_key(|name, _| place(name));
        for own in found.assigned.values_mut() {
            own.sort_by_cached_key(place);
        }
        found
    }

    /// Those that take a `QoS`, in their order.
    fn taking(&self, qos: &str) -> Vec<String> {
        let listed = |key: &str| self.allowed.get(key).into_iter().flatten();
        let taking: BTreeSet<&String> = listed(qos).chain(listed(EVERY)).collect();
        let all = self.longest.keys();
        all.filter(|name| taking.contains(name)).cloned().collect()
    }

    /// Whether some partition takes only some `QoS`.
    fn restrict(&self) -> bool {
        !self.allowed.contains_key(EVERY) || self.allowed.len() > 1
    }

    /// The longest --time of a job whose `QoS` allows so many minutes, on each of these: the
    /// partition's own where that is shorter, unless the `QoS` holds over it. `walls` are the
    /// `QoS`'s own for each kind of job on a partition: one whose kinds differ stands in several.
    fn times(
        &self,
        partitions: &[String],
        wall: Option<i64>,
        over: bool,
        walls: &Walls,
    ) -> IndexMap<Option<i64>, Holds> {
        let wall = wall.filter(|&minutes| minutes != 0);
        let mut found: IndexMap<Option<i64>, Holds> = IndexMap::new();
        for name in partitions {
            let own = self.longest.get(name).copied().flatten();
            let own = own.filter(|&minutes| minutes != 0 && !over);
            let mut add = |kind: Option<Jobs>, wall: Option<i64>| {
                let wall = wall.filter(|&minutes| minutes != 0);
                let on = found.entry(wall.into_iter().chain(own).min()).or_default();
                on.entry(name.clone()).or_default().extend(kind);
            };
            match walls.get(name) {
                Some(kinds) => kinds
                    .iter()
                    .for_each(|(&kind, &wall)| add(Some(kind), wall)),
                None => add(None, wall),
            }
        }
        if found.is_empty() {
            found.insert(wall, Holds::new());
        }
        found
    }
}

/// The seconds of a limit in minutes; None for none, or for more than a count holds.
fn seconds(minutes: Option<i64>) -> Option<i64> {
    minutes.filter(|&minutes| minutes != 0)?.checked_mul(60)
}

/// Which `QoS` the associations grant.
#[derive(Default)]
struct Granted {
    /// To the person.
    mine: BTreeSet<String>,
    /// To anybody but root.
    anyone: BTreeSet<String>,
    /// The person's default in each account.
    defaults: IndexMap<String, String>,
}

impl Granted {
    fn of(associations: &Reply, who: &str) -> Self {
        let mut found = Granted::default();
        for record in associations.records() {
            let user = record.get("user").text();
            let granted = || names(record.get("qos")).map(str::to_owned);
            if user == who {
                found.mine.extend(granted());
                let default = record.dig(&["default", "qos"]).text();
                if !default.is_empty() && !record.get("partition").truthy() {
                    let account = text(record.get("account"));
                    found.defaults.insert(account, default.to_owned());
                }
            }
            if !user.is_empty() && user != "root" {
                found.anyone.extend(granted());
            }
        }
        found
    }
}

fn cpu_key(rules: &Map) -> Option<String> {
    let license = rules.get("cpu_job_license")?.text();
    (!license.is_empty()).then(|| format!("{LICENSE}{license}"))
}

/// What a person's jobs hold now on each `QoS`, and their teams' quotas.
struct OwnUse {
    known: bool,
    cpu_key: Option<String>,
    cpus: HashMap<String, i64>,
    gpus: GpusUsed,
    running: HashMap<(String, Jobs), i64>,
    /// The limits that count jobs of several `QoS`, each with what the person's hold of it.
    counted: Vec<(Counted, i64)>,
    /// Their teams' quotas.
    teams: Vec<TeamRow>,
}

impl OwnUse {
    fn of(
        jobs: Option<&Reply>,
        asks: &Asks<'_>,
        (teams, mine): (&Teams, &[String]),
        counted: &[Counted],
    ) -> Self {
        let key = cpu_key(asks.rules);
        let holds = |job: &&Json| JobState::of(job.get("job_state")).holds();
        let known = jobs.is_some();
        let jobs = jobs.map(Reply::records).unwrap_or_default();
        let own = jobs.iter().filter(holds);
        let own = own.filter(|job| job.get("user_name").text() == asks.who);
        let (mut cpus, mut running) = (HashMap::new(), HashMap::new());
        for job in own.clone() {
            let tres = JobTres::parse(job.get("tres_alloc_str").text());
            let kind = if tres.count("gres/gpu") == 0 {
                Jobs::Cpu
            } else {
                Jobs::Gpu
            };
            let of_kind = (job.get("qos").text().to_owned(), kind);
            *running.entry(of_kind).or_insert(0) += 1;
            let counted = key.as_deref().map_or(0, |key| tres.count(key));
            let apart = key.is_some() && tres.count("gres/gpu") != 0;
            let n = match counted {
                0 if apart => 0,
                0 => tres.count("cpu"),
                n => n,
            };
            *cpus.entry(job.get("qos").text().to_owned()).or_insert(0) += n;
        }
        let quotas = teams.rows.iter().filter(|row| mine.contains(&row.team));
        OwnUse {
            known,
            cpu_key: key,
            cpus,
            running,
            counted: counted
                .iter()
                .map(|one| {
                    (
                        one.clone(),
                        own.clone().map(|job| held(job, &one.key)).sum(),
                    )
                })
                .collect(),
            gpus: gpu_used(own),
            teams: quotas.cloned().collect(),
        }
    }

    /// The running jobs on a `QoS`, against its own limit on all of them or, for those with GPUs,
    /// one that counts several `QoS` together.
    fn running(
        &self,
        name: &str,
        cell: impl Fn(i64, Option<i64>) -> Quota,
        most: Option<i64>,
    ) -> Running {
        let own = |kind| {
            self.running
                .get(&(name.to_owned(), kind))
                .copied()
                .unwrap_or(0)
        };
        let any = cell(own(Jobs::Cpu) + own(Jobs::Gpu), most);
        let each = |kind| most.map_or_else(|| cell(own(kind), None), |_| any);
        let shared = self
            .counted
            .iter()
            .rfind(|(one, _)| one.qos.iter().any(|qos| qos == name));
        let shared = shared.map(|(one, used)| cell(*used, Some(one.limit)));
        Running {
            any: shared.filter(|_| most.is_none()).unwrap_or(any),
            cpu: each(Jobs::Cpu),
            gpu: shared.unwrap_or_else(|| each(Jobs::Gpu)),
        }
    }

    fn on(
        &self,
        name: &str,
        whole: &[(String, Quota)],
        (per_user, most): (&Tres, Option<i64>),
    ) -> Use {
        let cell = |used: i64, limit: Option<i64>| Quota {
            used: self.known.then_some(used),
            limit,
        };
        let gpu = |(kind, whole): &(String, Quota)| {
            let quotas = self.teams.iter().filter(|row| row.qos == name);
            let quotas = quotas.flat_map(|row| &row.quotas);
            let shares: Vec<Quota> = quotas
                .filter(|(column, quota)| column == kind && quota.limit.is_some())
                .map(|(_, quota)| *quota)
                .collect();
            let quota = if !shares.is_empty() {
                Quota {
                    used: shares.iter().map(|share| share.used).sum(),
                    limit: shares.iter().map(|share| share.limit).sum(),
                }
            } else if whole.limit.is_some() {
                *whole
            } else {
                let held = self.gpus.get(&(name.to_owned(), kind.clone()));
                cell(held.copied().unwrap_or(0), None)
            };
            (kind.clone(), quota)
        };
        let limit = self.cpu_key.as_ref().and_then(|key| per_user.get(key));
        let limit = limit.or_else(|| per_user.get("cpu"));
        Use {
            jobs: self.running(name, cell, most),
            cpu: cell(
                self.cpus.get(name).copied().unwrap_or(0),
                limit.and_then(Json::as_int),
            ),
            gpu: whole.iter().map(gpu).collect(),
        }
    }
}

/// What stands around a `QoS` that its row tells of.
struct Beside<'a> {
    partitions: Partitions,
    threads: HashMap<&'a str, i64>,
    order: &'a SiteOrder,
    preempted_by: IndexMap<&'a str, Vec<&'a str>>,
    /// The `QoS` the person may submit against, and those anybody may.
    granted: &'a Granted,
    show_all: bool,
    /// None where the jobs were not read.
    used: Option<GpusUsed>,
    /// What kinds of job each `QoS` takes and how long each may run (the rules file's
    /// `job_rules`), the partitions of the jobs without GPUs, and those of either kind.
    rules: &'a Json,
    without: BTreeSet<String>,
    both: BTreeSet<String>,
}

impl Beside<'_> {
    /// Whether it is a partition's own, against which nobody submits.
    fn own(&self, name: &str) -> bool {
        self.partitions.assigned.contains_key(name) && !self.granted.mine.contains(name)
    }

    /// Those people submit against, in their order. One nobody may (a retired one, say) is told of
    /// only beside its row.
    fn ranked<'b>(&self, names: impl Iterator<Item = &'b str>) -> Vec<String> {
        let told = |name: &&str| {
            let granted = self.show_all || self.granted.anyone.contains(*name);
            self.granted.mine.contains(*name) || (!self.own(name) && granted)
        };
        let mut names: Vec<&str> = names.filter(told).collect();
        names.sort_by_cached_key(|name| self.order.qos(name));
        names.into_iter().map(str::to_owned).collect()
    }

    /// The partitions a `QoS` takes jobs in and its own longest --time on each, in minutes, by
    /// its rules for each kind of job. Every partition and no time where it has no such rules.
    fn of_kinds(&self, name: &str) -> (Vec<String>, Walls) {
        let partitions = self.partitions.taking(name);
        let rules = self.rules.get(name);
        if !rules.truthy() {
            return (partitions, Walls::new());
        }
        let wall = |kind: Jobs| {
            let rule = rules.as_map()?.get(kind.key())?;
            (!matches!(rule, Json::Null)).then(|| (kind, rule.get("max_wall").as_int()))
        };
        let of = |partition: String| {
            let kinds = self.sides(&partition).into_iter().filter_map(wall);
            let kinds: IndexMap<Jobs, Option<i64>> = kinds.collect();
            (!kinds.is_empty()).then_some((partition, kinds))
        };
        let walls: Walls = partitions.into_iter().filter_map(of).collect();
        (walls.keys().cloned().collect(), walls)
    }

    /// The kinds of job that run on a partition: those without GPUs have partitions of their own,
    /// on GPU nodes too, where neither kind takes what the other holds.
    fn sides(&self, partition: &str) -> BTreeSet<Jobs> {
        if self.both.contains(partition) {
            BTreeSet::from([Jobs::Cpu, Jobs::Gpu])
        } else if self.without.contains(partition) {
            BTreeSet::from([Jobs::Cpu])
        } else {
            BTreeSet::from([Jobs::Gpu])
        }
    }

    /// Whether a `QoS` runs jobs of these kinds; one that runs nowhere known is not left out.
    fn beside(&self, name: &str, here: &BTreeSet<Jobs>) -> bool {
        let (partitions, walls) = self.of_kinds(name);
        let runs: BTreeSet<Jobs> = if walls.is_empty() {
            let kinds = partitions
                .iter()
                .flat_map(|partition| self.sides(partition));
            kinds.collect()
        } else {
            walls.values().flat_map(IndexMap::keys).copied().collect()
        };
        runs.is_empty() || !runs.is_disjoint(here)
    }

    /// The times with what a job preempts and what preempts it on each one's partitions, those
    /// that differ in it apart. The whole lists where no partition is known.
    fn by_kind(
        &self,
        times: IndexMap<Option<i64>, Holds>,
        preempts: &[String],
        preempted_by: &[String],
    ) -> Vec<Longest> {
        type Lists = (Option<i64>, Vec<String>, Vec<String>);
        let mut found: IndexMap<Lists, (Vec<String>, BTreeSet<Jobs>)> = IndexMap::new();
        for (minutes, holds) in times {
            let seconds = seconds(minutes);
            if holds.is_empty() {
                let whole = (seconds, preempts.to_vec(), preempted_by.to_vec());
                found.entry(whole).or_default();
            }
            for (partition, kinds) in holds {
                let here = if kinds.is_empty() {
                    self.sides(&partition)
                } else {
                    kinds
                };
                let beside = |names: &[String]| -> Vec<String> {
                    let beside = names.iter().filter(|name| self.beside(name, &here));
                    beside.cloned().collect()
                };
                let lists = (seconds, beside(preempts), beside(preempted_by));
                let (partitions, kinds) = found.entry(lists).or_default();
                partitions.push(partition);
                kinds.extend(here);
            }
        }
        // Where each line is one kind of job and each kind one line, its name says it all.
        let every: BTreeSet<Jobs> = found
            .values()
            .flat_map(|(_, kinds)| kinds)
            .copied()
            .collect();
        let named = !(self.without.is_empty() && self.both.is_empty())
            && found.len() == every.len()
            && found.values().all(|(_, kinds)| kinds.len() == 1);
        let line = |((seconds, preempts, preempted_by), (partitions, kinds)): (
            Lists,
            (Vec<String>, BTreeSet<Jobs>),
        )| {
            Longest {
                jobs: kinds.first().copied().filter(|_| named),
                partitions,
                seconds,
                preempts,
                preempted_by,
            }
        };
        found.into_iter().map(line).collect()
    }

    fn row(&self, qos: &Json, mine: bool, types: &[String], own: &OwnUse) -> Row {
        let name = qos.get("name").text();
        let limits = qos.get("limits");
        let quotas = gpu_limits(qos);
        let quota = |kind: &String| {
            let used = self.used.as_ref().map(|used| {
                let key = (name.to_owned(), kind.clone());
                used.get(&key).copied().unwrap_or(0)
            });
            let limit = quotas.get(kind).copied();
            (kind.clone(), Quota { used, limit })
        };
        let wall = num(limits.dig(&["max", "wall_clock", "per", "job"]));
        let (partitions, walls) = self.of_kinds(name);
        let over =
            names(qos.get("flags")).any(|flag| flag.to_uppercase() == "PARTITION_TIME_LIMIT");
        let times = self.partitions.times(&partitions, wall, over, &walls);
        let set = |value: &Json| num(value).filter(|&seconds| seconds != 0);
        let threads = partitions
            .iter()
            .filter_map(|name| self.threads.get(name.as_str()));
        let description = qos.get("description").text();
        let above = self.preempted_by.get(name).into_iter().flatten().copied();
        let below = self.ranked(names(qos.dig(&["preempt", "list"])));
        let times = self.by_kind(times, &below, &self.ranked(above));
        let any = |list: fn(&Longest) -> &Vec<String>| {
            let names: BTreeSet<&str> = times.iter().flat_map(list).map(String::as_str).collect();
            self.ranked(names.into_iter())
        };
        let gpu: Vec<(String, Quota)> = types.iter().map(quota).collect();
        let per_user = listed(limits.dig(&["max", "tres", "per", "user"]));
        let running_jobs = num(limits.dig(&["max", "jobs", "active_jobs", "per", "user"]));
        Row {
            held: own.on(name, &gpu, (&per_user, running_jobs)),
            name: name.to_owned(),
            description: if description == name { "" } else { description }.to_owned(),
            threads: threads.copied().max().unwrap_or(1),
            partitions: Some(partitions),
            over_partition_time: over,
            priority: num(qos.get("priority")).unwrap_or(0),
            preempts: any(|time| &time.preempts),
            preempted_by: any(|time| &time.preempted_by),
            mine,
            gpu: types.iter().map(quota).collect(),
            max_wall_seconds: seconds(wall),
            times,
            exempt_seconds: set(qos.dig(&["preempt", "exempt_time"])),
            grace_seconds: set(limits.get("grace_time")),
            per_user,
            running_jobs,
            submitted_jobs: num(limits.dig(&["max", "jobs", "per", "user"])),
        }
    }
}

impl Model {
    pub(super) fn build(replies: &Replies<'_>, asks: &Asks<'_>) -> Self {
        let granted = Granted::of(replies.associations, asks.who);
        // With nothing read of them, a filter by them would hide every one.
        let show_all = asks.show_all || granted.anyone.is_empty();
        let order = SiteOrder::of(asks.site);
        let mut list: Vec<&Json> = replies.qos.records().iter().collect();
        list.sort_by_cached_key(|qos| order.qos(qos.get("name").text()));
        let mut preempted_by: IndexMap<&str, Vec<&str>> = IndexMap::new();
        for qos in &list {
            for victim in names(qos.dig(&["preempt", "list"])) {
                let above = preempted_by.entry(victim).or_default();
                above.push(qos.get("name").text());
            }
        }
        let beside = Beside {
            partitions: Partitions::of(replies, show_all, asks.site),
            threads: replies.nodes.map(partition_threads).unwrap_or_default(),
            order: &order,
            preempted_by,
            granted: &granted,
            show_all,
            used: replies.jobs.map(|jobs| gpu_used(jobs.records())),
            rules: asks.rules.get("job_rules").unwrap_or(&Json::Null),
            without: without_gpus(asks.site.get("submit_policy")),
            both: of_both(asks.site.get("submit_policy")),
        };
        let mut partition_qos = IndexMap::new();
        let (mut shown, mut hidden) = (Vec::new(), 0);
        for qos in &list {
            let name = qos.get("name").text();
            let mine = granted.mine.contains(name);
            if let Some(partitions) = beside.partitions.assigned.get(name).filter(|_| !mine) {
                let per_user = listed(qos.dig(&["limits", "max", "tres", "per", "user"]));
                let own = Own {
                    partitions: partitions.clone(),
                    per_user,
                };
                partition_qos.insert(name.to_owned(), own);
            } else if asks.mine_only && !mine {
            } else if !show_all && !granted.anyone.contains(name) {
                hidden += 1;
            } else {
                shown.push((qos, mine));
            }
        }
        let mut teams = Teams::of(
            Some(replies.associations),
            Some(replies.qos),
            replies.jobs.map(Reply::records),
            &order,
        );
        let teams_mine = teams.of_person(asks.who);
        // Every GPU type of the cluster or of a limit, so that each row has the same cells.
        let limited = shown
            .iter()
            .flat_map(|(qos, _)| gpu_limits(qos).into_keys());
        let has = replies.nodes.map(of_cluster).unwrap_or_default();
        let has = has.into_iter().map(|kind| match kind.as_str() {
            "" => ANY.to_owned(),
            _ => kind,
        });
        let types: IndexSet<String> = limited
            .chain(teams.columns.iter().cloned())
            .chain(has)
            .collect();
        let mut types: Vec<String> = types.into_iter().collect();
        types.sort_by_cached_key(|kind| order.gpu_type(kind));
        let names = shown.iter().map(|(qos, _)| qos.get("name").text());
        let together = counted_together(asks.rules, &names.collect::<Vec<_>>());
        let of_rows = shown
            .iter()
            .map(|(qos, _)| listed(qos.dig(&["limits", "max", "tres", "per", "user"])));
        let of_partitions = partition_qos.values().map(|own: &Own| own.per_user.clone());
        let counted = Counted::least(&together, of_partitions.chain(of_rows), &order);
        let own = OwnUse::of(replies.jobs, asks, (&teams, &teams_mine), &counted);
        let told: BTreeSet<String> = together.into_keys().chain(own.cpu_key.clone()).collect();
        let row = |(qos, mine): (&&Json, bool)| {
            let row = beside.row(qos, mine, &types, &own);
            Row {
                partitions: row.partitions.filter(|_| replies.partitions.is_some()),
                ..row
            }
        };
        let rows = shown.into_iter().map(row).collect();
        let shown = |row: &TeamRow| !asks.mine_only || teams_mine.contains(&row.team);
        teams.rows.retain(shown);
        Model {
            user: asks.who.to_owned(),
            accounts: caps(
                replies.associations,
                replies.jobs,
                asks.who,
                (&JobAccounts::of(asks.rules), &order),
            ),
            default_qos: granted.defaults.clone(),
            gpu_types: types,
            teams,
            teams_mine,
            order: order.clone(),
            usage: replies.jobs.is_some(),
            hidden,
            rows,
            partitions_shown: replies.partitions.is_some()
                && (beside.partitions.restrict() || beside.rules.truthy()),
            partition_qos,
            cpu_key: own.cpu_key,
            counted,
            licenses_told: told.into_iter().collect(),
            usage_error: None,
        }
    }

    pub(super) fn to_json(&self) -> Json {
        let defaults = self.default_qos.iter();
        let own = self.partition_qos.iter();
        object([
            ("user", self.user.as_str().into()),
            (
                "accounts",
                Json::List(self.accounts.iter().map(Account::to_json).collect()),
            ),
            (
                "default_qos",
                Json::Map(
                    defaults
                        .map(|(account, qos)| (account.as_str(), qos.as_str().into()))
                        .collect(),
                ),
            ),
            ("gpu_types", self.gpu_types.clone().into()),
            ("team_names", self.teams.names.clone().into()),
            ("team_gpu_types", self.teams.columns.clone().into()),
            ("teams_mine", self.teams_mine.clone().into()),
            (
                "teams",
                Json::List(self.teams.rows.iter().map(TeamRow::to_json).collect()),
            ),
            ("usage", self.usage.into()),
            ("hidden", self.hidden.into()),
            (
                "qos",
                Json::List(self.rows.iter().map(Row::to_json).collect()),
            ),
            ("partitions_shown", self.partitions_shown.into()),
            (
                "partition_qos",
                Json::Map(
                    own.map(|(name, own)| (name.as_str(), own.to_json()))
                        .collect(),
                ),
            ),
            ("cpu_key", self.cpu_key.clone().into()),
            (
                "counted",
                Json::List(self.counted.iter().map(Counted::to_json).collect()),
            ),
            ("licenses_told", self.licenses_told.clone().into()),
            (
                "usage_error",
                self.usage_error.as_deref().unwrap_or_default().into(),
            ),
        ])
    }
}

fn tres_json(tres: &Tres) -> Json {
    let pairs = tres
        .iter()
        .map(|(key, count)| (key.as_str(), count.clone()));
    Json::Map(pairs.collect::<Map>())
}

impl Longest {
    fn to_json(&self) -> Json {
        object([
            (
                "jobs",
                self.jobs.map(|jobs| jobs.name().to_lowercase()).into(),
            ),
            ("partitions", self.partitions.clone().into()),
            ("seconds", self.seconds.into()),
            ("preempts", self.preempts.clone().into()),
            ("preempted_by", self.preempted_by.clone().into()),
        ])
    }
}

impl Own {
    fn to_json(&self) -> Json {
        object([
            ("partitions", self.partitions.clone().into()),
            ("per_user", tres_json(&self.per_user)),
        ])
    }
}

impl Row {
    fn to_json(&self) -> Json {
        let json =
            |quota: &Quota| object([("used", quota.used.into()), ("limit", quota.limit.into())]);
        let quota = |(kind, quota): &(String, Quota)| (kind.as_str().to_owned(), json(quota));
        object([
            ("name", self.name.as_str().into()),
            ("description", self.description.as_str().into()),
            ("partitions", self.partitions.clone().into()),
            ("threads", self.threads.into()),
            ("over_partition_time", self.over_partition_time.into()),
            ("priority", self.priority.into()),
            ("preempts", self.preempts.clone().into()),
            ("preempted_by", self.preempted_by.clone().into()),
            ("mine", self.mine.into()),
            ("gpu", Json::Map(self.gpu.iter().map(quota).collect())),
            ("max_wall_seconds", self.max_wall_seconds.into()),
            (
                "times",
                Json::List(self.times.iter().map(Longest::to_json).collect()),
            ),
            ("exempt_seconds", self.exempt_seconds.into()),
            ("grace_seconds", self.grace_seconds.into()),
            (
                "per_user",
                object([
                    ("tres", tres_json(&self.per_user)),
                    ("running_jobs", self.running_jobs.into()),
                    ("submitted_jobs", self.submitted_jobs.into()),
                ]),
            ),
            (
                "use",
                object([
                    (
                        "jobs",
                        object([
                            ("any", json(&self.held.jobs.any)),
                            ("cpu", json(&self.held.jobs.cpu)),
                            ("gpu", json(&self.held.jobs.gpu)),
                        ]),
                    ),
                    ("cpu", json(&self.held.cpu)),
                    ("gpu", Json::Map(self.held.gpu.iter().map(quota).collect())),
                ]),
            ),
        ])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_limit_past_every_count_is_none_and_ends_nothing() {
        assert_eq!(seconds(Some(90)), Some(5400));
        for none in [None, Some(0), Some(i64::MAX)] {
            assert_eq!(seconds(none), None, "{none:?}");
        }
    }
}
