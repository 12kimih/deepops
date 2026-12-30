//! Partitions as pools of nodes: the cluster, each partition, each family of partitions, with
//! what is in use and what is left.

use std::collections::BTreeSet;

use ct_site::Site;
use ct_slurm::pools::By;
use ct_text::Json;
use ct_text::json::{Map, object};

mod build;
use indexmap::IndexMap;

use crate::filters::Filters;
use crate::model::{Amount, Model, Node, count};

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
            free_cpu: node.free_cpu,
            used_from: node.used_from,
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
    places: IndexMap<String, usize>,
}

impl Pools {
    /// The place of the pool a job of these partitions stands in: the first of them, after every
    /// pool where none is shown.
    pub(crate) fn place(&self, partitions: &[String]) -> usize {
        let places = partitions.iter().filter_map(|name| self.places.get(name));
        places.min().copied().unwrap_or(usize::MAX)
    }
}

/// What of the pools is shown, in which order, and whose nodes are marked.
pub(crate) struct Shown<'a> {
    pub(crate) order: By,
    pub(crate) site: &'a Site,
    pub(crate) filters: &'a Filters,
    pub(crate) groups: Option<&'a BTreeSet<String>>,
    pub(crate) title: &'a str,
    pub(crate) mine: &'a BTreeSet<String>,
}

impl Pools {
    /// Puts the partitions a job is offered to as the table under it has them, one it does not
    /// have after them.
    pub(crate) fn arrange(&self, partitions: &mut [String]) {
        partitions.sort_by_key(|name| self.places.get_index_of(name).unwrap_or(usize::MAX));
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
