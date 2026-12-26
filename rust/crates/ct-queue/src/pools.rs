//! Partitions as pools of nodes: the cluster, each partition, each family of partitions, with
//! what is in use and what is left.

use std::collections::{BTreeMap, BTreeSet};

use ct_site::Site;
use ct_site::facts::Place;
use ct_slurm::Reply;
use ct_slurm::order::{GpuPlace, gpu_place};
use ct_slurm::states::NodeState;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::text::{all_digits, listed};
use indexmap::{IndexMap, IndexSet};

use crate::filters::Filters;
use crate::model::{Amount, Job, Model, Node, count};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Kind {
    Cluster,
    Family,
    Partition,
    Node,
}

impl Kind {
    fn word(self) -> &'static str {
        match self {
            Kind::Cluster => "cluster",
            Kind::Family => "family",
            Kind::Partition => "part",
            Kind::Node => "node",
        }
    }
}

/// What a pool has beside what a node has.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct PoolFigures {
    pub(crate) idle: i64,
    pub(crate) off: i64,
    pub(crate) nodes: i64,
    /// How full its nodes are together, in thousandths each.
    pub(crate) occupancy: i64,
}

/// A row of the resource table: a pool or a node.
#[derive(Debug, Clone)]
pub(crate) struct Row {
    pub(crate) kind: Kind,
    pub(crate) name: String,
    parent: String,
    /// "" for a pool open to work.
    pub(crate) class: &'static str,
    pub(crate) state: String,
    pub(crate) used: Amount,
    pub(crate) total: Amount,
    pub(crate) free_gres: i64,
    pub(crate) free_cpu: i64,
    /// Whether the use is its nodes' or that of its own jobs.
    used_from: &'static str,
    /// None for a node.
    pub(crate) pool: Option<PoolFigures>,
    /// A node with a job of the reader's.
    pub(crate) mine: bool,
    /// A node's partitions.
    partitions: Vec<String>,
}

impl Row {
    fn of_node(node: &Node, parent: &str, mine: &BTreeSet<String>) -> Self {
        Row {
            kind: Kind::Node,
            name: node.name.clone(),
            parent: parent.to_owned(),
            class: node.class,
            state: node.state.clone(),
            used: Amount {
                cpu: node.cpu_used,
                mem: node.mem_used,
                gres: node.gres_used,
            },
            total: Amount {
                cpu: node.cpu_total,
                mem: node.mem_total,
                gres: node.gres_total,
            },
            free_gres: node.free_gres(),
            free_cpu: node.free_cpu(),
            used_from: "nodes",
            pool: None,
            mine: mine.contains(&node.name),
            partitions: node.partitions.clone(),
        }
    }

    pub(crate) fn into_json(self) -> Json {
        let mut fields = object([
            ("kind", self.kind.word().into()),
            ("name", self.name.into()),
            ("parent", self.parent.into()),
            ("class", self.class.into()),
            ("state", self.state.into()),
            ("cpu_used", self.used.cpu.into()),
            ("cpu_total", self.total.cpu.into()),
            ("mem_used", self.used.mem.into()),
            ("mem_total", self.total.mem.into()),
            ("gres_used", self.used.gres.into()),
            ("gres_total", self.total.gres.into()),
            ("idle", self.pool.map(|pool| pool.idle).into()),
            ("off", self.pool.map(|pool| pool.off).into()),
            ("free_gres", self.free_gres.into()),
            ("free_cpu", self.free_cpu.into()),
            ("used_from", self.used_from.into()),
        ]);
        if let Json::Map(map) = &mut fields {
            let last: (&str, Json) = match self.pool {
                Some(pool) => ("nodes", pool.nodes.into()),
                None => ("mine", self.mine.into()),
            };
            map.extend(Map::from_iter([(last.0.to_owned(), last.1)]));
        }
        fields
    }
}

/// Partitions shown as one pool.
#[derive(Debug, Clone)]
pub(crate) struct Family {
    /// The pool's own row, None for a pool of one partition, which is that partition's.
    pub(crate) row: Option<Row>,
    /// Those of its partitions the filters leave, each with its nodes.
    pub(crate) partitions: Vec<(Row, Vec<Row>)>,
    /// The nodes of them all.
    pub(crate) nodes: Vec<Row>,
}

#[derive(Debug, Clone)]
pub(crate) struct Pools {
    pub(crate) cluster: Row,
    pub(crate) families: Vec<Family>,
    /// The place of each partition's pool among the pools.
    places: BTreeMap<String, usize>,
}

impl Pools {
    /// The place of the pool a job of these partitions stands in: the first of them, after every
    /// pool where none is shown.
    pub(crate) fn place(&self, partitions: &[String]) -> usize {
        let places = partitions.iter().filter_map(|name| self.places.get(name));
        places.min().copied().unwrap_or(usize::MAX)
    }
}

/// What the pools stand in the order of (--pool-order).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum PoolOrder {
    /// The newest GPUs first, those without a GPU last.
    Gpus,
    /// By the first of their nodes, so the table under them counts the nodes up.
    Nodes,
}

/// What of the pools is shown, in which order, and whose nodes are marked.
pub(crate) struct Shown<'a> {
    pub(crate) order: PoolOrder,
    pub(crate) site: &'a Site,
    pub(crate) filters: &'a Filters,
    pub(crate) groups: Option<&'a BTreeSet<String>>,
    pub(crate) title: &'a str,
    pub(crate) mine: &'a BTreeSet<String>,
}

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
            sum.free_cpu += node.free_cpu();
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
/// nodes (short and long queues of one machine set), are one, named by what their names share.
fn gather<'a>(
    partitions: &[&'a str],
    members: &IndexMap<&'a str, Vec<usize>>,
) -> Vec<(String, Vec<&'a str>)> {
    let mut families: IndexMap<&str, Vec<&str>> = IndexMap::new();
    for &partition in partitions {
        families
            .entry(family(partition))
            .or_default()
            .push(partition);
    }
    let mut by_nodes: IndexMap<BTreeSet<usize>, Vec<&str>> = IndexMap::new();
    for (name, own) in &families {
        let nodes = own
            .iter()
            .filter_map(|partition| members.get(partition))
            .flatten()
            .copied()
            .collect();
        by_nodes.entry(nodes).or_default().push(name);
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
        let builder = Builder {
            nodes,
            states,
            members,
            held,
            shown,
        };
        let mut families = gather(&listed, &builder.members);
        // Pools alike stay as slurm.conf lists them.
        match shown.order {
            PoolOrder::Gpus => families.sort_by_cached_key(|(_, own)| builder.newest_gpu(own)),
            PoolOrder::Nodes => families.sort_by_cached_key(|(_, own)| builder.first_node(own)),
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

    /// Every row of the tree in its order, as --json lists them.
    pub(crate) fn every_row(&self, model: &Model) -> Vec<Row> {
        let shown = |rows: &[Row]| -> Vec<Row> {
            rows.iter()
                .filter(|row| row.shown(&model.filters))
                .cloned()
                .collect()
        };
        let mut rows = vec![self.cluster.clone()];
        for family in self.families(&model.filters) {
            rows.extend(family.row.clone());
            for (partition, nodes) in &family.partitions {
                rows.push(partition.clone());
                rows.extend(shown(nodes));
            }
        }
        rows
    }

    /// The families with a partition and, where nodes are asked for, a node left to show.
    pub(crate) fn families<'a>(&'a self, filters: &'a Filters) -> impl Iterator<Item = &'a Family> {
        self.families.iter().filter(|family| {
            !family.partitions.is_empty()
                && (!filters.by_nodes() || family.nodes.iter().any(|node| node.shown(filters)))
        })
    }
}

impl Model {
    /// Every node the filters leave, for the flat list.
    pub(crate) fn node_rows(&self) -> Vec<Row> {
        let rows = self
            .nodes
            .iter()
            .map(|node| Row::of_node(node, "", &self.mine));
        rows.filter(|row| row.shown(&self.filters)).collect()
    }
}

impl Row {
    pub(crate) fn shown(&self, filters: &Filters) -> bool {
        filters.takes_node(&self.name, &self.partitions)
    }
}

struct Builder<'a> {
    nodes: &'a [Node],
    states: IndexMap<&'a str, NodeState>,
    members: IndexMap<&'a str, Vec<usize>>,
    /// What the jobs of each partition hold.
    held: BTreeMap<&'a str, Amount>,
    shown: &'a Shown<'a>,
}

impl<'a> Builder<'a> {
    fn nodes_of(&self, partition: &str) -> impl Iterator<Item = &'a Node> {
        self.members
            .get(partition)
            .into_iter()
            .flatten()
            .filter_map(|&place| self.nodes.get(place))
    }

    /// The place of the newest type of GPU in a pool, that of no GPU where it has none.
    fn newest_gpu(&self, partitions: &[&str]) -> GpuPlace {
        let types = partitions
            .iter()
            .flat_map(|name| self.nodes_of(name))
            .flat_map(|node| node.gres_types.keys());
        types
            .map(|kind| gpu_place(kind))
            .min()
            .unwrap_or_else(|| gpu_place(""))
    }

    /// The place of a pool's first node. The nodes stand in the site's order already; two whose
    /// names say the same number (n1, n01) are alike in it.
    fn first_node(&self, partitions: &[&str]) -> Option<Place> {
        let places = partitions
            .iter()
            .filter_map(|name| self.members.get(name))
            .flatten();
        let first = self.nodes.get(*places.min()?)?;
        Some(self.shown.site.host_key(&first.name))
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
            .filter_map(|&place| self.nodes.get(place))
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

/// How full the cluster is, in whole per cent.
pub(crate) fn occupied(pool: PoolFigures) -> i64 {
    if pool.nodes == 0 {
        0
    } else {
        (pool.occupancy.div_euclid(pool.nodes) + 5).div_euclid(10)
    }
}

/// The most of a figure over rows, for the width of its column.
pub(crate) fn widest(rows: &[&Row], figure: impl Fn(&Row) -> i64) -> usize {
    rows.iter()
        .map(|row| figure(row).to_string().len())
        .max()
        .unwrap_or(0)
}

/// The number of nodes, as the tables count them.
pub(crate) fn number(nodes: &[Node]) -> i64 {
    count(nodes.len())
}

#[cfg(test)]
mod tests {
    use ct_slurm::Kind as Read;
    use ct_text::json;

    use super::*;
    use crate::model::{Snapshot, View};

    /// The pools of made-up nodes, NAME PARTITION GRES each, in an order.
    fn pools_in(order: PoolOrder, nodes: &[(&str, &str, &str)]) -> Vec<String> {
        let site = Site::default();
        let records = nodes.iter().map(|(name, partition, gres)| {
            let text = format!(
                r#"{{"name": "{name}", "partitions": ["{partition}"], "state": ["IDLE"],
                "tres": "cpu=1{gres}", "tres_used": ""}}"#
            );
            json::parse(&text).unwrap()
        });
        let model = Model::build(
            Snapshot {
                nodes: Reply::of(Read::Nodes, records.collect()),
                partitions: Reply::of(Read::Partitions, Vec::new()),
                jobs: Reply::of(Read::Jobs, Vec::new()),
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
                site: &site,
                order: &ct_site::rules::Order::default(),
                live: crate::model::Live::None,
            },
        );
        let families = model.pools.families.iter();
        families
            .filter_map(|family| Some(family.partitions.first()?.0.name.clone()))
            .collect()
    }

    #[test]
    fn pools_stand_by_their_gpus_or_by_their_nodes() {
        let (h100, h200) = (",gres/gpu=8,gres/gpu:h100=8", ",gres/gpu=8,gres/gpu:h200=8");
        let nodes = [
            ("n28", "new", h200),
            ("n23", "half", h100),
            ("n9", "fast", h100),
            ("n2", "cpu", ""),
            ("n1", "cpu", ""),
        ];
        assert_eq!(
            pools_in(PoolOrder::Gpus, &nodes),
            ["new", "fast", "half", "cpu"]
        );
        assert_eq!(
            pools_in(PoolOrder::Nodes, &nodes),
            ["cpu", "fast", "half", "new"]
        );
        // One number written in two ways is one place: the pools stay as they are listed.
        let alike = [("n01", "b", ""), ("n1", "a", ""), ("n01x", "a", "")];
        assert_eq!(pools_in(PoolOrder::Nodes, &alike), ["b", "a"]);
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
            gather(&names, &members),
            expected.map(|(name, own)| (name.to_owned(), own))
        );
    }
}
