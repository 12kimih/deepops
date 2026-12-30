//! The pools of a snapshot: which partitions are one, in which order, and the sums over their nodes.

use std::collections::{BTreeMap, BTreeSet};

use ct_slurm::Reply;
use ct_slurm::pools::{Pool, ordered, without_gpus};
use ct_slurm::states::NodeState;
use ct_text::Json;
use ct_text::text::{all_digits, listed};
use indexmap::{IndexMap, IndexSet};

use super::{Family, Kind, PoolFigures, Pools, Row, Shown};
use crate::model::{Amount, Job, Node};

/// The sums over a pool's nodes.
#[derive(Debug, Clone, Copy, Default)]
struct Sum {
    nodes: i64,
    used: Amount,
    total: Amount,
    idle: i64,
    off: i64,
    free_gres: i64,
    free_cpu: i64,
    occupancy: i64,
}

impl Sum {
    fn over<'n>(nodes: impl IntoIterator<Item = &'n Node>) -> Self {
        let mut sum = Sum::default();
        for node in nodes {
            sum.nodes += 1;
            sum.used.cpu += node.cpu_used;
            sum.used.mem += node.mem_used;
            sum.used.gres += node.gres_used;
            sum.total.cpu += node.cpu_total;
            sum.total.mem += node.mem_total;
            sum.total.gres += node.gres_total;
            sum.idle += i64::from(node.class == "idle");
            sum.off += i64::from(!node.open);
            sum.free_gres += node.free_gres();
            sum.free_cpu += node.free_cpu;
            // The binding resource says how full a node is: every GPU taken is full.
            let share = |used: i64, total: i64| {
                if total == 0 {
                    0
                } else {
                    (1000 * used).div_euclid(total)
                }
            };
            sum.occupancy += share(node.cpu_used, node.cpu_total)
                .max(share(node.gres_used, node.gres_total))
                .min(1000);
        }
        sum
    }
}

/// Whether a partition is hidden, or closed to every one of the groups.
fn closed_to(partition: &Json, groups: &BTreeSet<String>) -> bool {
    if partition
        .get("flags")
        .items()
        .iter()
        .any(|flag| flag.text() == "HIDDEN")
    {
        return true;
    }
    let allowed = listed(partition.dig(&["groups", "allowed"]).text());
    !allowed.is_empty()
        && !allowed.contains(&"ALL")
        && !allowed.iter().any(|group| groups.contains(*group))
}

/// A partition's name without the index that sets it apart from others of one pool (a10-2).
fn family(partition: &str) -> &str {
    partition
        .rsplit_once('-')
        .filter(|(name, index)| !name.is_empty() && ascii_digits(index))
        .map_or(partition, |(name, _)| name)
}

fn ascii_digits(text: &str) -> bool {
    all_digits(text) && text.is_ascii()
}

/// The partitions of each pool: those differing only by an index, and those over the very same
/// nodes (short and long queues of one machine set), are one, those of the jobs without GPUs never
/// with others, named by what their names share.
fn gather<'a>(
    partitions: &[&'a str],
    members: &IndexMap<&'a str, Vec<usize>>,
    without: &BTreeSet<String>,
) -> Vec<(String, Vec<&'a str>)> {
    let mut families: IndexMap<&str, Vec<&str>> = IndexMap::new();
    for &partition in partitions {
        families
            .entry(family(partition))
            .or_default()
            .push(partition);
    }
    let mut by_nodes: IndexMap<(bool, BTreeSet<usize>), Vec<&str>> = IndexMap::new();
    for (name, own) in &families {
        let nodes = own
            .iter()
            .filter_map(|partition| members.get(partition))
            .flatten()
            .copied()
            .collect();
        let for_cpu_jobs = own.iter().all(|partition| without.contains(*partition));
        by_nodes
            .entry((for_cpu_jobs, nodes))
            .or_default()
            .push(name);
    }
    // One name for two pools leaves the last of them, as a mapping by name does.
    let mut pools: IndexMap<String, Vec<&str>> = IndexMap::new();
    for names in by_nodes.values() {
        let own = names
            .iter()
            .filter_map(|name| families.get(name))
            .flatten()
            .copied()
            .collect();
        pools.insert(common_name(names), own);
    }
    pools.into_iter().collect()
}

/// One name for several: what they share word by word (gpu-big, gpu-big-bf: gpu-big), grouped by
/// their first word where they share none (cpu,rush-cpu).
fn common_name(names: &[&str]) -> String {
    if let [name] = names {
        return (*name).to_owned();
    }
    let mut groups: IndexMap<&str, Vec<&str>> = IndexMap::new();
    for name in names {
        let words: Vec<&str> = name.split('-').collect();
        let shared = groups
            .entry(words.first().copied().unwrap_or_default())
            .or_insert_with(|| words.clone());
        let same = shared
            .iter()
            .zip(&words)
            .take_while(|(a, b)| a == b)
            .count();
        shared.truncate(same);
    }
    groups
        .values()
        .map(|shared| shared.join("-"))
        .collect::<Vec<_>>()
        .join(",")
}

impl Pools {
    pub(crate) fn build(
        nodes: &[Node],
        partitions: &Reply,
        jobs: &[Job],
        shown: &Shown<'_>,
    ) -> Self {
        // One hidden or closed to the reader makes no pool unless -p names it: its jobs still
        // hold nodes.
        let hidden: BTreeSet<&str> = partitions
            .records()
            .iter()
            .filter(|partition| {
                shown
                    .groups
                    .is_some_and(|groups| closed_to(partition, groups))
            })
            .map(|partition| partition.get("name").text())
            .filter(|name| !shown.filters.names_partition(&(*name).to_owned()))
            .collect();
        let state = |partition: &'_ Json| NodeState::of(partition.dig(&["partition", "state"]));
        let states: IndexMap<&str, NodeState> = partitions
            .records()
            .iter()
            .map(|partition| (partition.get("name").text(), state(partition)))
            .filter(|(name, _)| !hidden.contains(name))
            .collect();
        let mut members: IndexMap<&str, Vec<usize>> = IndexMap::new();
        for (place, node) in nodes.iter().enumerate() {
            for partition in node
                .partitions
                .iter()
                .filter(|partition| !hidden.contains(partition.as_str()))
            {
                members.entry(partition).or_default().push(place);
            }
        }
        // slurm.conf's order, then any seen only on a node.
        let listed: IndexSet<&str> = states
            .keys()
            .filter(|name| members.contains_key(*name))
            .chain(members.keys())
            .copied()
            .collect();
        let listed: Vec<&str> = listed.into_iter().collect();
        let mut held: BTreeMap<&str, Amount> = BTreeMap::new();
        for job in jobs.iter().filter(|job| job.holds) {
            if let Some(partition) = job.partitions.first() {
                let sum = held.entry(partition).or_default();
                sum.cpu += job.held.cpu;
                sum.mem += job.held.mem;
                sum.gres += job.held.gres;
            }
        }
        let named = without_gpus(shown.site.get("submit_policy"));
        let cpu_side: Vec<Node> = nodes.iter().map(Node::cpu_side).collect();
        let builder = Builder {
            nodes,
            cpu_side: &cpu_side,
            without: &named,
            states,
            members,
            held,
            shown,
        };
        let families = gather(&listed, &builder.members, &named);
        let nodes_of = |partitions: &[&str]| -> Vec<String> {
            let nodes = partitions.iter().flat_map(|name| builder.nodes_of(name));
            nodes.map(|node| node.name.clone()).collect()
        };
        let on: Vec<Pool> = families
            .iter()
            .map(|(name, own)| (name.clone(), nodes_of(own)))
            .collect();
        let each: Vec<Pool> = families
            .iter()
            .flat_map(|(_, own)| own)
            .map(|name| ((*name).to_owned(), nodes_of(&[*name])))
            .collect();
        let by_name: IndexMap<&str, &Node> = nodes
            .iter()
            .map(|node| (node.name.as_str(), node))
            .collect();
        let types = |node: &str| {
            let node = by_name.get(node).into_iter();
            let types = node.flat_map(|node| node.gres_types.keys());
            types.map(String::as_str).collect()
        };
        // Pools alike stay as slurm.conf lists them.
        let gathers: BTreeSet<String> = families
            .iter()
            .filter(|(_, own)| own.iter().all(|name| named.contains(*name)))
            .map(|(name, _)| name.clone())
            .collect();
        let in_order = |pools: &[Pool], without: &BTreeSet<String>| {
            let host = |host: &str| shown.site.host_key(host);
            ordered(pools, types, shown.order, host, |name| {
                without.contains(name)
            })
        };
        let mut gathered: Vec<_> = families.into_iter().map(Some).collect();
        let mut families: Vec<_> = in_order(&on, &gathers)
            .into_iter()
            .filter_map(|place| gathered.get_mut(place)?.take())
            .collect();
        // The partitions of each stand in the same order.
        let ranks = in_order(&each, &named).into_iter();
        let ranks: Vec<&String> = ranks
            .filter_map(|place| Some(&each.get(place)?.0))
            .collect();
        for (_, own) in &mut families {
            own.sort_by_key(|name| ranks.iter().position(|rank| rank == name));
        }
        let cluster = builder.pool(
            Kind::Cluster,
            shown.title,
            "",
            &listed,
            nodes.iter().collect(),
            true,
        );
        let places = families.iter().enumerate();
        let places = places
            .flat_map(|(place, (_, own))| own.iter().map(move |name| ((*name).to_owned(), place)));
        Pools {
            places: places.collect(),
            cluster,
            families: families
                .iter()
                .map(|(name, own)| builder.family(name, own))
                .collect(),
        }
    }
}

struct Builder<'a> {
    nodes: &'a [Node],
    /// The same nodes as the jobs without GPUs have them (`Node::cpu_side`).
    cpu_side: &'a [Node],
    /// The partitions of those jobs.
    without: &'a BTreeSet<String>,
    states: IndexMap<&'a str, NodeState>,
    members: IndexMap<&'a str, Vec<usize>>,
    /// What the jobs of each partition hold.
    held: BTreeMap<&'a str, Amount>,
    shown: &'a Shown<'a>,
}

impl<'a> Builder<'a> {
    /// The nodes as the jobs of some partitions have them.
    fn seen(&self, partitions: &[&str]) -> &'a [Node] {
        if partitions.iter().all(|name| self.without.contains(*name)) {
            self.cpu_side
        } else {
            self.nodes
        }
    }

    fn nodes_of(&self, partition: &str) -> impl Iterator<Item = &'a Node> {
        self.members
            .get(partition)
            .into_iter()
            .flatten()
            .filter_map(|&place| self.seen(&[partition]).get(place))
    }

    /// The partition whose state a pool shows: the first, when every one of them is closed to
    /// work; none while one is open.
    fn closed(&self, partitions: &[&str]) -> Option<&NodeState> {
        let known: Vec<&NodeState> = partitions
            .iter()
            .filter_map(|name| self.states.get(*name))
            .collect();
        known
            .first()
            .copied()
            .filter(|_| known.iter().all(|state| !state.class().is_empty()))
    }

    fn pool(
        &self,
        kind: Kind,
        name: &str,
        parent: &str,
        partitions: &[&str],
        nodes: Vec<&Node>,
        whole: bool,
    ) -> Row {
        // A pool's use: its nodes' allocation when it has them to itself, else its own jobs,
        // since node figures cannot split a shared node.
        let own = |node: &&Node| {
            node.partitions
                .iter()
                .all(|partition| partitions.contains(&partition.as_str()))
        };
        let alone = whole || nodes.iter().all(own);
        let sum = Sum::over(nodes);
        let mut used = sum.used;
        if !alone {
            let held = || {
                partitions
                    .iter()
                    .filter_map(|partition| self.held.get(partition))
            };
            used = Amount {
                cpu: held().map(|held| held.cpu).sum(),
                mem: held().map(|held| held.mem).sum(),
                gres: held().map(|held| held.gres).sum(),
            };
        }
        let state = if kind == Kind::Partition {
            self.states.get(name)
        } else {
            self.closed(partitions)
        };
        Row {
            kind,
            name: name.to_owned(),
            parent: parent.to_owned(),
            class: state.map_or("", NodeState::class),
            state: state.map(NodeState::full).unwrap_or_default(),
            used,
            total: sum.total,
            free_gres: sum.free_gres,
            free_cpu: sum.free_cpu,
            used_from: if alone { "nodes" } else { "jobs" },
            pool: Some(PoolFigures {
                idle: sum.idle,
                off: sum.off,
                nodes: sum.nodes,
                occupancy: sum.occupancy,
            }),
            mine: false,
            partitions: Vec::new(),
        }
    }

    fn family(&self, name: &str, partitions: &[&'a str]) -> Family {
        let several = partitions.len() > 1;
        let own: BTreeSet<usize> = partitions
            .iter()
            .filter_map(|name| self.members.get(name))
            .flatten()
            .copied()
            .collect();
        // The nodes stand in the site's order already, so their places are that order.
        let nodes: Vec<&Node> = own
            .iter()
            .filter_map(|&place| self.seen(partitions).get(place))
            .collect();
        let row = |node: &Node, parent: &str| Row::of_node(node, parent, self.shown.mine);
        let partition = |partition: &&str| {
            // An exclusive partition's nodes are in it alone, not twice.
            let nodes: Vec<&Node> = self.nodes_of(partition).collect();
            let rows = nodes.iter().map(|node| row(node, partition)).collect();
            (
                self.pool(
                    Kind::Partition,
                    partition,
                    if several { name } else { "" },
                    &[partition],
                    nodes,
                    false,
                ),
                rows,
            )
        };
        let taken = partitions.iter().filter(|partition| {
            self.shown
                .filters
                .takes_partition(&(**partition).to_owned())
        });
        Family {
            partitions: taken.map(partition).collect(),
            nodes: nodes.iter().map(|node| row(node, name)).collect(),
            row: several.then(|| self.pool(Kind::Family, name, "", partitions, nodes, false)),
        }
    }
}

#[cfg(test)]
mod tests {
    use ct_site::Site;
    use ct_slurm::Kind as Read;
    use ct_slurm::pools::By;
    use ct_text::json;

    use super::*;
    use crate::filters::Filters;
    use crate::model::{Model, Snapshot, View};

    /// The pools of made-up nodes, NAME PARTITION GRES each, in an order.
    fn pools_in(order: By, nodes: &[(&str, &str, &str)]) -> Vec<String> {
        let records = nodes.iter().map(|(name, partition, gres)| {
            let text = format!(
                r#"{{"name": "{name}", "partitions": ["{partition}"], "state": ["IDLE"],
                "tres": "cpu=1{gres}", "tres_used": ""}}"#
            );
            json::parse(&text).unwrap()
        });
        let pools = pools_of(&Site::default(), order, records.collect(), Vec::new());
        let families = pools.families.iter();
        families
            .filter_map(|family| Some(family.partitions.first()?.0.name.clone()))
            .collect()
    }

    fn pools_of(site: &Site, order: By, nodes: Vec<Json>, jobs: Vec<Json>) -> Pools {
        let model = Model::build(
            Snapshot {
                nodes: Reply::of(Read::Nodes, nodes),
                partitions: Reply::of(Read::Partitions, Vec::new()),
                jobs: Reply::of(Read::Jobs, jobs),
                qos: None,
                associations: None,
                config: None,
            },
            View {
                filters: Filters::default(),
                me: String::new(),
                gres: None,
                title: "",
                groups: None,
                pool_order: order,
                now: 0,
                site,
                order: &ct_slurm::order::SiteOrder::default(),
                live: crate::model::Live::None,
            },
        );
        model.pools
    }

    #[test]
    fn the_cpu_jobs_partition_counts_what_gpu_jobs_leave_of_a_gpu_node() {
        let site = json::parse(
            r#"{"submit_policy": {"cpu_partitions": "cpu", "gpu_partitions": {"h100": ["gpu"]}}}"#,
        );
        let site = Site::new(site.unwrap());
        let node = r#"{"name": "n1", "partitions": ["cpu", "gpu"], "state": ["MIXED"], "threads": 2,
            "effective_cpus": 32, "alloc_cpus": 16, "real_memory": 32000, "alloc_memory": 16000,
            "res_cores_per_gpu": 3, "gres": "gpu:h100:4", "tres": "cpu=32,gres/gpu=4,gres/gpu:h100=4",
            "tres_used": "cpu=16,gres/gpu=2,gres/gpu:h100=2"}"#;
        let job = r#"{"job_id": 1, "partition": "cpu", "job_state": ["RUNNING"], "nodes": "n1",
            "tres_alloc_str": "cpu=4,mem=4000M"}"#;
        let records = |text| vec![json::parse(text).unwrap()];
        let pools = pools_of(&site, By::Gpus, records(node), records(job));
        let figures = |row: &Row| (row.used, row.total, row.free_gres, row.free_cpu);
        let amount = |cpu, mem, gres| Amount { cpu, mem, gres };
        let [cpu, gpu] = pools.families.as_slice() else {
            panic!("two pools");
        };
        let own = (amount(4, 4000, 0), amount(8, 8000, 0), 0, 4);
        assert_eq!(figures(&cpu.partitions[0].0), own);
        assert_eq!(figures(&cpu.nodes[0]), own);
        let whole = (amount(16, 16000, 2), amount(32, 32000, 4), 2, 4);
        assert_eq!(figures(&gpu.nodes[0]), whole);
        assert_eq!(figures(&pools.cluster), whole);
    }

    #[test]
    fn pools_stand_by_their_gpus_or_by_their_nodes() {
        let (h100, h200) = (",gres/gpu=8,gres/gpu:h100=8", ",gres/gpu=8,gres/gpu:h200=8");
        let nodes = [
            ("n3", "new", h200),
            ("n23", "half", h100),
            ("n9", "fast", h100),
            ("n2", "cpu", ""),
            ("n1", "cpu", ""),
        ];
        assert_eq!(pools_in(By::Gpus, &nodes), ["cpu", "fast", "half", "new"]);
        assert_eq!(pools_in(By::Nodes, &nodes), ["cpu", "new", "fast", "half"]);
        // One number written in two ways is one place: the pools stay as they are listed.
        let alike = [("n01", "b", ""), ("n1", "a", ""), ("n01x", "a", "")];
        assert_eq!(pools_in(By::Nodes, &alike), ["b", "a"]);
    }

    #[test]
    fn partitions_of_one_index_or_one_node_set_are_one_pool() {
        let members: IndexMap<&str, Vec<usize>> = [
            ("cpu-day", vec![0, 1]),
            ("cpu-week", vec![0, 1]),
            ("rush-cpu", vec![0, 1]),
            ("gpu-big", vec![2]),
            ("gpu-big-bf", vec![2]),
            ("a10-1", vec![3]),
            ("a10-2", vec![4]),
            ("solo", vec![0]),
        ]
        .into_iter()
        .collect();
        let names: Vec<&str> = members.keys().copied().collect();
        let expected = [
            ("cpu,rush-cpu", vec!["cpu-day", "cpu-week", "rush-cpu"]),
            ("gpu-big", vec!["gpu-big", "gpu-big-bf"]),
            ("a10", vec!["a10-1", "a10-2"]),
            ("solo", vec!["solo"]),
        ];
        assert_eq!(
            gather(&names, &members, &BTreeSet::new()),
            expected.map(|(name, own)| (name.to_owned(), own))
        );
    }
}
