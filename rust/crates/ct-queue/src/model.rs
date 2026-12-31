//! The model of one snapshot: jobs, users, why jobs wait, the GPUs and the resource pools.

use std::collections::BTreeSet;
use std::rc::Rc;

use ct_prom::live::{Figures, Gpus};
use ct_site::Site;
use ct_slurm::Reply;
use ct_slurm::gres::Held;
use ct_slurm::order::SiteOrder;
use ct_slurm::pools::By;
use ct_slurm::states::OUTSIDE_SLURM;
use ct_text::Json;
use ct_text::json::{Map, object};
use indexmap::IndexMap;

use crate::filters::Filters;
use crate::pools::{self, Pools};
use crate::quota::{Row, Teams};

mod read;

/// A count of each type of GPU ("" for those without one), in the order Slurm names them.
pub(crate) type Types = IndexMap<String, i64>;

/// What is read of Slurm for one view. Without the accounting database's parts the view goes
/// without what they tell.
pub(crate) struct Snapshot {
    pub(crate) nodes: Reply,
    pub(crate) partitions: Reply,
    pub(crate) jobs: Reply,
    pub(crate) qos: Option<Rc<Reply>>,
    pub(crate) associations: Option<Rc<Reply>>,
    pub(crate) config: Option<Rc<Reply>>,
}

/// The monitoring stack's figures of the GPUs, or why there are none.
pub(crate) enum Live {
    /// Nobody asked, or the cluster has no monitoring stack.
    None,
    Read(Gpus),
    Failed(String),
}

/// Who reads, and what of the cluster is shown to them.
pub(crate) struct View<'a> {
    pub(crate) filters: Filters,
    pub(crate) me: String,
    /// The generic resource to count; None for the one most nodes have.
    pub(crate) gres: Option<&'a str>,
    /// The name of the cluster's row, "" for Slurm's.
    pub(crate) title: &'a str,
    /// The reader's groups: pools of partitions closed to them are left out, as sinfo does.
    /// None lists every partition.
    pub(crate) groups: Option<BTreeSet<String>>,
    pub(crate) pool_order: By,
    pub(crate) now: i64,
    pub(crate) site: &'a Site,
    pub(crate) order: &'a SiteOrder,
    pub(crate) live: Live,
}

#[derive(Debug, Clone)]
pub(crate) struct Node {
    pub(crate) name: String,
    /// Slurm's full state.
    pub(crate) state: String,
    pub(crate) class: &'static str,
    /// A new job can start here.
    pub(crate) open: bool,
    pub(crate) partitions: Vec<String>,
    pub(crate) cpu_total: i64,
    pub(crate) cpu_used: i64,
    threads: i64,
    /// The CPUs a job without GPUs may take: all but the cores kept for GPU jobs, and no more than
    /// a partition of the node leaves such jobs.
    cpu_room: i64,
    /// What such jobs hold of them.
    cpu_only_used: i64,
    pub(crate) mem_total: i64,
    pub(crate) mem_used: i64,
    /// What the jobs without GPUs hold of it.
    mem_only_used: i64,
    /// The CPUs it could still give a new job without GPUs (`count_free`).
    pub(crate) free_cpu: i64,
    /// Where what is used is from: the node's own figures, or its jobs.
    pub(crate) used_from: &'static str,
    /// The type of each GRES index, in the order Slurm numbers them.
    index_types: Vec<String>,
    index_used: BTreeSet<i64>,
    pub(crate) gres_types: Types,
    pub(crate) gres_total: i64,
    pub(crate) gres_used: i64,
}

impl Node {
    /// The GRES the node could still give a new job; none on one closed to work.
    pub(crate) fn free_gres(&self) -> i64 {
        if self.open {
            (self.gres_total - self.gres_used).max(0)
        } else {
            0
        }
    }

    /// Of its free CPUs, those outside the cores kept for GPU jobs that jobs without GPUs do not
    /// hold yet; none on one closed to work.
    fn count_free(&mut self) {
        let free = (self.cpu_total - self.cpu_used).min(self.cpu_room - self.cpu_only_used);
        self.free_cpu = if self.open { free.max(0) } else { 0 };
    }

    /// The node as the jobs without GPUs have it: the CPUs outside those kept for GPU jobs, their
    /// share of the memory (Slurm gives a job its memory by the CPU), none of the GPUs, and of a
    /// node kept in part what those jobs hold, which its own figures do not tell from the rest.
    pub(crate) fn cpu_side(&self) -> Self {
        let mut side = self.clone();
        (side.gres_total, side.gres_used) = (0, 0);
        if self.cpu_room < self.cpu_total {
            side.cpu_total = self.cpu_room;
            side.mem_total = (self.mem_total * self.cpu_room).div_euclid(self.cpu_total);
            (side.cpu_used, side.mem_used) = (self.cpu_only_used, self.mem_only_used);
            side.used_from = "jobs";
        }
        side
    }
}

/// What a job holds, or asks for.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(crate) struct Amount {
    pub(crate) cpu: i64,
    pub(crate) mem: i64,
    pub(crate) gres: i64,
}

#[derive(Debug, Clone)]
pub(crate) struct Job {
    pub(crate) id: i64,
    pub(crate) label: String,
    /// The array it is of.
    pub(crate) array: Option<i64>,
    pub(crate) name: String,
    pub(crate) user: String,
    pub(crate) account: String,
    /// The team its account is of, or else those of its person.
    pub(crate) teams: Vec<String>,
    /// Sorted: "a,b" and "b,a" are one set, to group and to read.
    pub(crate) partitions: Vec<String>,
    pub(crate) qos: String,
    /// squeue's code.
    pub(crate) state: String,
    pub(crate) active: bool,
    /// It owns its allocation.
    pub(crate) holds: bool,
    pub(crate) nodes: String,
    pub(crate) hosts: Vec<String>,
    pub(crate) node_count: i64,
    /// Those it holds, or a pending one will: the least, where it depends on the node.
    pub(crate) cpus: i64,
    pub(crate) cpus_most: i64,
    pub(crate) gres: String,
    node_cpus: IndexMap<String, i64>,
    pub(crate) elapsed: i64,
    /// When Slurm expects a waiting job to start, 0 while it has worked none out.
    pub(crate) expected_start: i64,
    pub(crate) gres_count: i64,
    pub(crate) limit_minutes: Option<i64>,
    pub(crate) limit_unlimited: bool,
    pub(crate) priority: i64,
    pub(crate) reason: String,
    pub(crate) reason_detail: String,
    /// How many jobs the record stands for.
    pub(crate) tasks: i64,
    pub(crate) task_spec: String,
    pub(crate) held: Amount,
    held_types: Types,
    held_gpus: Vec<Held>,
    asked_nodes: i64,
    asked_gres: i64,
}

impl Job {
    /// The label of one of its tasks alone.
    pub(crate) fn task_label(&self, id: i64) -> String {
        let array = self.array.map(|array| array.to_string());
        format!("{}_{id}", array.unwrap_or_default())
    }

    pub(crate) fn pending(&self) -> bool {
        self.state == "PD"
    }

    pub(crate) fn partition(&self) -> String {
        self.partitions.join(",")
    }

    fn to_json(&self) -> Json {
        object([
            ("id", self.id.into()),
            ("label", self.label.as_str().into()),
            ("array", self.array.map_or_else(|| "".into(), Json::Int)),
            ("name", self.name.as_str().into()),
            ("user", self.user.as_str().into()),
            ("account", self.account.as_str().into()),
            ("partition", self.partition().into()),
            ("qos", self.qos.as_str().into()),
            ("state", self.state.as_str().into()),
            ("holds", self.holds.into()),
            ("nodes", self.nodes.as_str().into()),
            ("node_count", self.node_count.into()),
            ("cpus", self.cpus.into()),
            ("cpus_most", self.cpus_most.into()),
            ("gres", self.gres.as_str().into()),
            ("elapsed", self.elapsed.into()),
            ("expected_start", self.expected_start.into()),
            ("gres_count", self.gres_count.into()),
            ("limit_minutes", self.limit_minutes.into()),
            ("limit_unlimited", self.limit_unlimited.into()),
            ("priority", self.priority.into()),
            ("reason", self.reason.as_str().into()),
            ("reason_detail", self.reason_detail.as_str().into()),
            ("tasks", self.tasks.into()),
            ("task_spec", self.task_spec.as_str().into()),
            ("teams", self.teams.clone().into()),
        ])
    }
}

/// What one person has in the queue and holds.
#[derive(Debug, Clone, Default)]
pub(crate) struct User {
    pub(crate) name: String,
    pub(crate) running: i64,
    pub(crate) pending: i64,
    pub(crate) nodes: BTreeSet<String>,
    pub(crate) held: Amount,
    pub(crate) teams: Vec<String>,
    /// The GPUs held by type, under each tier of `QoS`.
    pub(crate) gpus: IndexMap<String, Types>,
}

impl User {
    fn to_json(&self) -> Json {
        let types = |types: &Types| {
            Json::Map(
                types
                    .iter()
                    .map(|(kind, &n)| (kind.clone(), n.into()))
                    .collect::<Map>(),
            )
        };
        let gpus: Map = self
            .gpus
            .iter()
            .map(|(tier, held)| (tier.clone(), types(held)))
            .collect();
        object([
            ("user", self.name.as_str().into()),
            ("running", self.running.into()),
            ("pending", self.pending.into()),
            ("nodes", count(self.nodes.len()).into()),
            ("cpu", self.held.cpu.into()),
            ("mem", self.held.mem.into()),
            ("gres", self.held.gres.into()),
            ("teams", self.teams.clone().into()),
            ("gpus", Json::Map(gpus)),
        ])
    }
}

/// What jobs that wait ask for together.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(crate) struct Asked {
    pub(crate) jobs: i64,
    pub(crate) nodes: i64,
    pub(crate) cpu: i64,
    pub(crate) gres: i64,
}

/// Jobs of one user that wait in one partition for one reason.
#[derive(Debug, Clone)]
pub(crate) struct Waiting {
    pub(crate) family: &'static str,
    pub(crate) code: String,
    pub(crate) partition: String,
    pub(crate) user: String,
    pub(crate) asked: Asked,
}

impl Waiting {
    fn to_json(&self) -> Json {
        object([
            ("family", self.family.into()),
            ("code", self.code.as_str().into()),
            ("partition", self.partition.as_str().into()),
            ("user", self.user.as_str().into()),
            ("jobs", self.asked.jobs.into()),
            ("nodes", self.asked.nodes.into()),
            ("cpu", self.asked.cpu.into()),
            ("gres", self.asked.gres.into()),
        ])
    }
}

/// Whether a GPU is in use, and by what.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Use {
    Used,
    Free,
    /// Its node is closed to work.
    Off,
    /// Free to Slurm, and a process outside any job is on it.
    Outside,
}

impl Use {
    pub(crate) fn word(self) -> &'static str {
        match self {
            Use::Used => "used",
            Use::Free => "free",
            Use::Off => "off",
            Use::Outside => OUTSIDE_SLURM,
        }
    }
}

#[derive(Debug, Clone)]
pub(crate) struct Gpu {
    /// The place of its node in [`Model::nodes`].
    pub(crate) node: usize,
    pub(crate) index: i64,
    pub(crate) kind: String,
    pub(crate) state: Use,
    /// Who holds it, "" for nobody or a job hidden from the reader.
    pub(crate) user: String,
    pub(crate) job: String,
    pub(crate) elapsed: i64,
    pub(crate) mine: bool,
    /// None where the live figures were not read.
    pub(crate) live: Option<Figures>,
}

pub(crate) struct Model {
    /// Slurm's name of the cluster.
    pub(crate) cluster: String,
    pub(crate) gres: String,
    pub(crate) gres_pinned: bool,
    pub(crate) has_gres: bool,
    pub(crate) filters: Filters,
    pub(crate) me: String,
    pub(crate) nodes: Vec<Node>,
    /// The hosts the reader's jobs are on.
    pub(crate) mine: BTreeSet<String>,
    /// As the resource table goes: by pool, in it as every list has a pool's jobs.
    pub(crate) jobs: Vec<Job>,
    pub(crate) users: Vec<User>,
    pub(crate) gpu_types: Vec<String>,
    pub(crate) qos_read: bool,
    pub(crate) teams: Teams,
    pub(crate) waiting: Vec<Waiting>,
    /// Slurm's own words for a reason, by its code.
    pub(crate) reason_details: IndexMap<String, String>,
    pub(crate) pools: Pools,
    pub(crate) gpus: Vec<Gpu>,
    /// Whether the live figures were read, or why not; None where there is no monitoring stack.
    pub(crate) live_read: Option<Result<(), String>>,
    /// What every job that holds something holds, for those the reader cannot see.
    pub(crate) held: Amount,
}

pub(crate) fn count(n: usize) -> i64 {
    i64::try_from(n).unwrap_or(i64::MAX)
}

impl Model {
    /// The model as --json prints it: the tables' figures, and the resource tree in full.
    pub(crate) fn to_json(&self) -> Map {
        let gpu = |gpu: &Gpu| {
            let node = self.nodes.get(gpu.node);
            let mut fields = Map::from_iter([
                ("node".to_owned(), node.map_or("", |node| &node.name).into()),
                ("index".to_owned(), gpu.index.into()),
                ("type".to_owned(), gpu.kind.as_str().into()),
                ("state".to_owned(), gpu.state.word().into()),
                (
                    "node_class".to_owned(),
                    node.map_or("", |node| node.class).into(),
                ),
                ("user".to_owned(), gpu.user.as_str().into()),
                ("job".to_owned(), gpu.job.as_str().into()),
                ("elapsed".to_owned(), gpu.elapsed.into()),
                ("mine".to_owned(), gpu.mine.into()),
            ]);
            fields.extend(
                gpu.live
                    .as_ref()
                    .map(|live| ("live".to_owned(), live.to_json())),
            );
            Json::Map(fields)
        };
        let live_read = match &self.live_read {
            None => Json::Null,
            Some(Ok(())) => true.into(),
            Some(Err(why)) => why.as_str().into(),
        };
        let list = |items: Vec<Json>| Json::List(items);
        Map::from_iter(
            [
                ("cluster", self.cluster.as_str().into()),
                ("gres", self.gres.as_str().into()),
                ("jobs", list(self.jobs.iter().map(Job::to_json).collect())),
                (
                    "users",
                    list(self.users.iter().map(User::to_json).collect()),
                ),
                ("gpu_types", self.gpu_types.clone().into()),
                (
                    "teams",
                    list(self.teams.rows.iter().map(Row::to_json).collect()),
                ),
                (
                    "pending",
                    list(self.waiting.iter().map(Waiting::to_json).collect()),
                ),
                ("gpus", list(self.gpus.iter().map(gpu).collect())),
                ("live_read", live_read),
                (
                    "resources",
                    list(
                        self.pools
                            .every_row(self)
                            .into_iter()
                            .map(pools::Row::into_json)
                            .collect(),
                    ),
                ),
            ]
            .map(|(key, value): (&str, Json)| (key.to_owned(), value)),
        )
    }
}
