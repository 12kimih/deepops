//! The model of a snapshot, read from Slurm's records.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet};

use ct_prom::live::Gpus;
use ct_site::Site;
use ct_site::facts::Place;
use ct_slurm::Reply;
use ct_slurm::gres::{indexes, items, of_job};
use ct_slurm::hosts::hostnames;
use ct_slurm::jobs::{Select, cores_kept, expected_cpus, label, node_cpus, tasks};
use ct_slurm::order::{GpuOrder, qos_tier, qos_tiers};
use ct_slurm::read::num;
use ct_slurm::sizes::memory_mib;
use ct_slurm::states::{JobState, NodeState, reason_family};
use ct_slurm::tres::Tres;
use ct_text::Json;
use ct_text::text::{listed, natural};
use indexmap::IndexMap;

use super::{
    Amount, Asked, Gpu, Job, Live, Model, Node, Snapshot, Types, Use, User, View, Waiting, count,
};
use crate::pools::{self, Pools};
use crate::quota;

fn nonzero(n: Option<i64>) -> Option<i64> {
    n.filter(|&n| n != 0)
}

/// The nodes in the site's order, and the GRES counted.
fn read_nodes(reply: &Reply, asked: Option<&str>, site: &Site) -> (Vec<Node>, String) {
    let records = reply.records();
    let gres = asked
        .filter(|gres| !gres.is_empty())
        .map_or_else(|| most_common_gres(records), str::to_owned);
    let mut nodes: Vec<Node> = records
        .iter()
        .map(|record| read_node(record, &gres))
        .collect();
    nodes.sort_by_cached_key(|node| site.host_key(&node.name));
    (nodes, gres)
}

/// The generic resource configured on the most nodes, ties by name.
fn most_common_gres(records: &[Json]) -> String {
    let mut counts: BTreeMap<String, i64> = BTreeMap::new();
    for record in records {
        for key in Tres::parse(record.get("tres").text()).keys() {
            if let Some(name) = key.strip_prefix("gres/").filter(|_| !key.contains(':')) {
                *counts.entry(name.to_owned()).or_insert(0) += 1;
            }
        }
    }
    let first = counts.iter().min_by_key(|&(name, &nodes)| (-nodes, name));
    first.map_or_else(|| "gpu".to_owned(), |(name, _)| name.clone())
}

fn read_node(record: &Json, gres: &str) -> Node {
    let (tres, used) = (
        Tres::parse(record.get("tres").text()),
        Tres::parse(record.get("tres_used").text()),
    );
    let state = NodeState::of(record.get("state"));
    let figure = |field: &str| num(record.get(field)).unwrap_or(0);
    let cpu_total = nonzero(num(record.get("effective_cpus"))).unwrap_or_else(|| figure("cpus"));
    let threads = nonzero(num(record.get("threads"))).unwrap_or(1);
    let configured = items(record.get("gres").text())
        .into_iter()
        .filter(|item| item.name == gres);
    let each = |item: ct_slurm::gres::Item| {
        let count = usize::try_from(item.count.unwrap_or(0)).unwrap_or(0);
        std::iter::repeat_n(item.kind, count)
    };
    Node {
        name: record.get("name").text().to_owned(),
        state: state.full(),
        class: state.class(),
        open: state.open(),
        partitions: record
            .get("partitions")
            .items()
            .iter()
            .map(|p| p.text().to_owned())
            .collect(),
        cpu_total,
        cpu_used: figure("alloc_cpus"),
        threads,
        cpu_room: (cpu_total - cores_kept(record) * threads).max(0),
        cpu_only_used: 0,
        mem_total: figure("real_memory") - figure("specialized_memory"),
        mem_used: figure("alloc_memory"),
        index_types: configured.flat_map(each).collect(),
        index_used: indexes(record.get("gres_used").text(), gres),
        gres_types: tres.typed(gres),
        gres_total: tres.count(&format!("gres/{gres}")),
        gres_used: used.count(&format!("gres/{gres}")),
    }
}

/// A job's GRES as Slurm spells a request: gpu:TYPE:COUNT, the count the untyped total (a typed
/// request counts there too, never twice); "" for none.
fn gres_label(tres: &Tres, gres: &str, gpus: &GpuOrder) -> String {
    let total = tres.count(&format!("gres/{gres}"));
    if total == 0 {
        return String::new();
    }
    let mut kinds: Vec<String> = tres.typed(gres).into_keys().collect();
    kinds.sort_by_cached_key(|kind| gpus.place(kind));
    if kinds.is_empty() {
        format!("{gres}:{total}")
    } else {
        format!("{gres}:{}:{total}", kinds.join(","))
    }
}

fn read_job(
    record: &Json,
    gres: &str,
    now: i64,
    threads: &BTreeMap<String, i64>,
    select: Select,
    gpus: &GpuOrder,
) -> Job {
    let text = |field: &str| record.get(field).text().to_owned();
    let state = JobState::of(record.get("job_state"));
    let (holds, code) = (state.holds(), state.code());
    let held = Tres::parse(if holds {
        record.get("tres_alloc_str").text()
    } else {
        ""
    });
    let asked = Tres::parse(record.get("tres_req_str").text());
    let shown = if holds { &held } else { &asked };
    let start = nonzero(num(record.get("start_time")));
    let key = format!("gres/{gres}");
    let named: BTreeSet<&str> = listed(record.get("partition").text()).into_iter().collect();
    let mut partitions: Vec<String> = named.into_iter().map(str::to_owned).collect();
    partitions.sort_by_cached_key(|partition| natural(partition));
    let cpus = if holds {
        num(record.get("cpus")).unwrap_or(0)
    } else {
        let most = partitions
            .iter()
            .map(|partition| threads.get(partition).copied().unwrap_or(1))
            .max();
        expected_cpus(record, most.unwrap_or(1), select)
    };
    let node_count = num(record.get("node_count")).unwrap_or(0);
    let reason = text("state_reason");
    Job {
        id: record.get("job_id").as_int().unwrap_or(0),
        label: label(record),
        array: nonzero(num(record.get("array_job_id"))),
        name: text("name"),
        user: text("user_name"),
        account: text("account"),
        partitions,
        qos: text("qos"),
        active: state.active(),
        holds,
        nodes: text("nodes"),
        hosts: hostnames(record.get("nodes").text()),
        node_count,
        cpus,
        gres: gres_label(shown, gres, gpus),
        node_cpus: if holds {
            node_cpus(record)
        } else {
            IndexMap::new()
        },
        elapsed: start
            .filter(|_| holds)
            .map_or(0, |start| (now - start).max(0)),
        expected_start: start.filter(|_| code == "PD").unwrap_or(0),
        state: code,
        gres_count: shown.count(&key),
        limit_minutes: num(record.get("time_limit")),
        limit_unlimited: record.get("time_limit").get("infinite").truthy(),
        priority: num(record.get("priority")).unwrap_or(0),
        reason: if reason.is_empty() {
            "None".to_owned()
        } else {
            reason
        },
        reason_detail: text("state_description"),
        tasks: tasks(record),
        task_spec: text("array_task_string"),
        held: Amount {
            cpu: held.count("cpu"),
            mem: memory_mib(held.get("mem")),
            gres: held.count(&key),
        },
        held_types: held.typed(gres),
        held_gpus: if holds && gres == "gpu" {
            of_job(record)
        } else {
            Vec::new()
        },
        asked_nodes: nonzero(Some(asked.count("node"))).unwrap_or(node_count),
        asked_gres: asked.count(&key),
    }
}

/// Adds what jobs without GPUs hold on each node: on a GPU node they have its cores outside
/// those kept for GPU jobs, and no more.
fn count_cpu_only(nodes: &mut [Node], jobs: &[Job]) {
    let mut on: BTreeMap<&str, i64> = BTreeMap::new();
    for job in jobs.iter().filter(|job| job.holds && job.held.gres == 0) {
        if job.node_cpus.is_empty() {
            let each = job.held.cpu.div_euclid(count(job.hosts.len()).max(1));
            for host in job.hosts.iter().collect::<BTreeSet<_>>() {
                *on.entry(host).or_insert(0) += each;
            }
        }
        for (host, cpus) in &job.node_cpus {
            *on.entry(host).or_insert(0) += cpus;
        }
    }
    for node in nodes {
        node.cpu_only_used += on.get(node.name.as_str()).copied().unwrap_or(0);
    }
}

/// Takes what a partition leaves its jobs without GPUs on a node (its twin's `MaxCPUsPerNode`) for
/// their room there.
fn limit_cpu_only(nodes: &mut [Node], partitions: &Reply) {
    for partition in partitions.records() {
        let Some(limit) = partition.dig(&["maximums", "cpu_jobs_per_node"]).as_int() else {
            continue;
        };
        let name = partition.get("name").text();
        for node in nodes
            .iter_mut()
            .filter(|node| node.partitions.iter().any(|own| own == name))
        {
            node.cpu_room = node.cpu_room.min(limit);
        }
    }
}

/// Each person's jobs and what they hold, those who hold most first.
fn read_users(chosen: &[Job]) -> Vec<User> {
    let mut users: IndexMap<&str, User> = IndexMap::new();
    // A finished job lingers for a while with nothing to report.
    for job in chosen.iter().filter(|job| job.holds || job.pending()) {
        let user = users.entry(&job.user).or_insert_with(|| User {
            name: job.user.clone(),
            gpus: qos_tiers()
                .iter()
                .map(|tier| ((*tier).to_owned(), Types::new()))
                .collect(),
            ..User::default()
        });
        if !job.holds {
            user.pending += job.tasks;
            continue;
        }
        user.running += 1;
        user.nodes.extend(job.hosts.iter().cloned());
        user.held.cpu += job.held.cpu;
        user.held.mem += job.held.mem;
        user.held.gres += job.held.gres;
        let tier = if job.qos.is_empty() {
            "low"
        } else {
            qos_tier(&job.qos)
        };
        let side = user.gpus.entry(tier.to_owned()).or_default();
        let untyped = Types::from_iter([(String::new(), job.held.gres)]);
        let types = if job.held_types.is_empty() {
            &untyped
        } else {
            &job.held_types
        };
        for (kind, &n) in types.iter().filter(|&(_, &n)| n != 0) {
            *side.entry(kind.clone()).or_insert(0) += n;
        }
    }
    let mut rows: Vec<User> = users.into_values().collect();
    rows.sort_by(|a, b| {
        let key = |user: &User| {
            (
                -user.held.gres,
                -count(user.nodes.len()),
                -user.held.cpu,
                -user.pending,
            )
        };
        key(a).cmp(&key(b)).then_with(|| a.name.cmp(&b.name))
    });
    rows
}

/// Why the chosen jobs wait, and Slurm's own words for each reason it gave some for.
fn read_waiting(chosen: &[Job]) -> (Vec<Waiting>, IndexMap<String, String>) {
    let mut found: IndexMap<(String, String, String), Waiting> = IndexMap::new();
    let mut details = IndexMap::new();
    for job in chosen.iter().filter(|job| job.pending()) {
        let partition = job.partition();
        let row = found
            .entry((job.reason.clone(), partition.clone(), job.user.clone()))
            .or_insert_with(|| Waiting {
                family: reason_family(&job.reason),
                code: job.reason.clone(),
                partition,
                user: job.user.clone(),
                asked: Asked::default(),
            });
        row.asked.jobs += job.tasks;
        row.asked.nodes += job.asked_nodes * job.tasks;
        row.asked.cpu += job.cpus * job.tasks;
        row.asked.gres += job.asked_gres * job.tasks;
        if !job.reason_detail.is_empty() {
            details
                .entry(job.reason.clone())
                .or_insert_with(|| job.reason_detail.clone());
        }
    }
    (found.into_values().collect(), details)
}

/// Each GPU of each node and the job that holds it. Which are in use is the node's own word, a
/// job hidden from this reader included: such a GPU is used, its holder not shown.
fn read_gpus(nodes: &[Node], jobs: &[Job], me: &str, live: Option<&Gpus>) -> Vec<Gpu> {
    let mut holders: BTreeMap<(&str, i64), &Job> = BTreeMap::new();
    for job in jobs.iter().filter(|job| job.holds) {
        for gpu in &job.held_gpus {
            holders.insert((&gpu.host, gpu.index), job);
        }
    }
    let mut gpus = Vec::new();
    for (place, node) in nodes.iter().enumerate() {
        for (index, kind) in (0..).zip(&node.index_types) {
            let holder = holders.get(&(node.name.as_str(), index)).copied();
            let figures = live.map(|live| {
                live.get(&(node.name.clone(), index))
                    .cloned()
                    .unwrap_or_default()
            });
            let outside = figures
                .as_ref()
                .map_or(&[][..], |figures| figures.outside.as_slice());
            let state = if holder.is_some() || node.index_used.contains(&index) {
                Use::Used
            } else if !node.open {
                Use::Off
            } else if outside.is_empty() {
                Use::Free
            } else {
                Use::Outside
            };
            gpus.push(Gpu {
                node: place,
                index,
                kind: kind.clone(),
                state,
                user: holder.map(|job| job.user.clone()).unwrap_or_default(),
                job: holder.map(|job| job.label.clone()).unwrap_or_default(),
                elapsed: holder.map_or(0, |job| job.elapsed),
                mine: holder.is_some_and(|job| job.user == me)
                    || outside.iter().any(|process| process.user == me),
                live: figures,
            });
        }
    }
    gpus
}

/// Where a job stands in its pool: those that hold nodes before those that wait.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum Standing {
    /// By the first of its nodes, then by the first of its GPUs there; without one last.
    Holds { node: Place, gpu: i64 },
    /// The highest priority first.
    Waits(Reverse<i64>),
}

fn standing(job: &Job, site: &Site) -> Standing {
    let nodes = job.hosts.iter().map(|host| (site.host_key(host), host));
    let Some((node, first)) = nodes.min_by(|(one, _), (other, _)| one.cmp(other)) else {
        return Standing::Waits(Reverse(job.priority));
    };
    let gpus = job.held_gpus.iter().filter(|gpu| gpu.host == *first);
    Standing::Holds {
        node,
        gpu: gpus.map(|gpu| gpu.index).min().unwrap_or(i64::MAX),
    }
}

/// Puts the jobs as the resource table under their list goes: by pool in the table's order, then
/// by where each stands there, those alike by their ids.
fn place(jobs: &mut [Job], pools: &Pools, site: &Site) {
    jobs.sort_by_cached_key(|job| {
        let pool = pools.place(&job.partitions);
        (pool, standing(job, site), job.id)
    });
}

impl Model {
    pub(crate) fn build(snapshot: Snapshot, view: View<'_>) -> Self {
        let cluster = Some(snapshot.nodes.cluster())
            .filter(|name| !name.is_empty())
            .unwrap_or("cluster")
            .to_owned();
        let (mut nodes, gres) = read_nodes(&snapshot.nodes, view.gres, view.site);
        let mut threads: BTreeMap<String, i64> = BTreeMap::new();
        for node in &nodes {
            for partition in &node.partitions {
                let most = threads.entry(partition.clone()).or_insert(1);
                *most = (*most).max(node.threads);
            }
        }
        let select = Select::of(snapshot.config.as_deref());
        let gpu_order = GpuOrder::of(view.site.get("gpu_order"));
        let read = |record: &Json| read_job(record, &gres, view.now, &threads, select, &gpu_order);
        let gpus_used = quota::gpu_used(&snapshot.jobs);
        // The largest reply by far: each record goes as soon as it is read.
        let records = snapshot.jobs.into_records();
        let jobs: Vec<Job> = records.map(|record| read(&record)).collect();
        count_cpu_only(&mut nodes, &jobs);
        limit_cpu_only(&mut nodes, &snapshot.partitions);

        let holding = || jobs.iter().filter(|job| job.holds);
        let mine: BTreeSet<String> = holding()
            .filter(|job| job.user == view.me)
            .flat_map(|job| job.hosts.clone())
            .collect();
        let held = holding().fold(Amount::default(), |sum, job| Amount {
            cpu: sum.cpu + job.held.cpu,
            mem: sum.mem + job.held.mem,
            gres: sum.gres + job.held.gres,
        });
        let title = if view.title.is_empty() {
            &cluster
        } else {
            view.title
        };
        let shown = pools::Shown {
            order: view.pool_order,
            site: view.site,
            filters: &view.filters,
            groups: view.groups.as_ref(),
            title,
            mine: &mine,
        };
        let pools = Pools::build(&nodes, &snapshot.partitions, &jobs, &shown);
        let (live, live_read) = match view.live {
            Live::None => (None, None),
            Live::Read(gpus) => (Some(gpus), Some(Ok(()))),
            Live::Failed(why) => (None, Some(Err(why))),
        };
        let gpus = read_gpus(&nodes, &jobs, &view.me, live.as_ref());

        let mut chosen = jobs;
        chosen.retain(|job| view.filters.takes_job(job));
        let mut users = read_users(&chosen);
        let classes = quota::classes(snapshot.qos.as_deref());
        let mut teams = Vec::new();
        if let Some(associations) = &snapshot.associations {
            let accounts = quota::teams_of_people(associations, &classes, &view.order.accounts);
            for user in &mut users {
                user.teams = accounts.get(&user.name).cloned().unwrap_or_default();
            }
            teams = quota::of_teams(
                associations,
                &classes,
                &gpus_used,
                &view.order.qos,
                &gpu_order,
            );
        }
        let types: BTreeSet<&String> = nodes
            .iter()
            .flat_map(|node| node.gres_types.keys())
            .collect();
        let mut gpu_types: Vec<String> = types.into_iter().cloned().collect();
        gpu_types.sort_by_cached_key(|kind| gpu_order.place(kind));
        let (waiting, reason_details) = read_waiting(&chosen);
        for job in &mut chosen {
            pools.arrange(&mut job.partitions);
        }
        place(&mut chosen, &pools, view.site);
        Model {
            cluster,
            gres_pinned: view.gres.is_some_and(|gres| !gres.is_empty()),
            has_gres: nodes.iter().any(|node| node.gres_total != 0),
            gres,
            filters: view.filters,
            me: view.me,
            nodes,
            mine,
            jobs: chosen,
            users,
            gpu_types,
            qos_read: !classes.is_empty(),
            teams,
            waiting,
            reason_details,
            pools,
            gpus,
            live_read,
            held,
        }
    }
}
