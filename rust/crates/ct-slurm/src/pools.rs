//! The one order of the cluster's pools of nodes and of its GPU types in every list, the site's
//! choice.

use std::collections::{BTreeMap, BTreeSet};

use ct_text::Json;
use indexmap::{IndexMap, IndexSet};

use crate::gres::node_gpus;
use crate::hosts::hostnames;
use crate::order::{GpuRank, gpu_rank};

/// What pools stand in the order of. In either, one that spans another's nodes and more (a
/// maintenance partition of every node) comes after those that do not: it is no place of its own;
/// among those alike in that the ones without GPUs come first.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum By {
    /// By their GPUs, the oldest generation first.
    #[default]
    Gpus,
    /// By the first of their nodes, so a table by type and one by node read the same way down.
    Nodes,
}

impl By {
    /// The site's word (its facts' `pool_order`); any other is the usual order.
    pub fn of(word: &str) -> Self {
        if word == "nodes" { By::Nodes } else { By::Gpus }
    }
}

/// A pool and the nodes it has.
pub type Pool = (String, Vec<String>);

/// Where a pool stands among those that span as much: by its GPUs, or by its first node, one
/// without nodes last.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum Standing<K> {
    Gpu(Option<GpuRank>),
    Node(K),
    NoNode,
}

/// The places of these pools in their order, those alike as they are given. `types` are the GPU
/// types of a node, `host` its place among the site's hosts.
pub fn ordered<'n, K: Ord>(
    pools: &[Pool],
    types: impl Fn(&str) -> Vec<&'n str>,
    by: By,
    host: impl Fn(&str) -> K,
) -> Vec<usize> {
    let sets: Vec<BTreeSet<&str>> = pools
        .iter()
        .map(|(_, nodes)| nodes.iter().map(String::as_str).collect())
        .collect();
    let standing = |own: &BTreeSet<&str>| {
        let within = |other: &BTreeSet<&str>| {
            !other.is_empty() && other.len() < own.len() && other.is_subset(own)
        };
        let ranks = own.iter().flat_map(|node| types(node)).map(gpu_rank);
        let first = ranks.min();
        let has_gpus = first.is_some();
        let place = match by {
            By::Gpus => Standing::Gpu(first),
            By::Nodes => {
                let first = own.iter().map(|node| host(node)).min();
                first.map_or(Standing::NoNode, Standing::Node)
            }
        };
        (sets.iter().any(within), has_gpus, place)
    };
    let mut places: Vec<_> = sets.iter().map(standing).zip(0..).collect();
    places.sort();
    places.into_iter().map(|(_, place)| place).collect()
}

/// The names of Slurm's partitions in that order; Slurm's own where the nodes were not read.
pub fn partitions<K: Ord>(
    partitions: &[Json],
    nodes: Option<&[Json]>,
    by: By,
    host: impl Fn(&str) -> K,
) -> Vec<String> {
    let name = |record: &Json| record.get("name").text().to_owned();
    let Some(nodes) = nodes else {
        return partitions.iter().map(name).collect();
    };
    let has: BTreeMap<&str, Vec<String>> = nodes
        .iter()
        .map(|node| {
            let types = node_gpus(node.get("gres").text()).into_keys();
            let types = types.filter(|kind| !kind.is_empty()).collect();
            (node.get("name").text(), types)
        })
        .collect();
    let types = |node: &str| {
        let types = has.get(node).into_iter().flatten();
        types.map(String::as_str).collect()
    };
    let on = |partition: &Json| hostnames(partition.dig(&["nodes", "configured"]).text());
    let pools: IndexMap<String, Vec<String>> =
        partitions.iter().map(|one| (name(one), on(one))).collect();
    let pools: Vec<Pool> = pools.into_iter().collect();
    let places = ordered(&pools, types, by, host);
    let named = places.into_iter().filter_map(|place| pools.get(place));
    named.map(|(name, _)| name.clone()).collect()
}

/// The GPU types of these nodes in the order.
pub fn gpu_types<K: Ord>(nodes: &[Pool], by: By, host: impl Fn(&str) -> K) -> Vec<String> {
    let types: IndexSet<&String> = nodes.iter().flat_map(|(_, types)| types).collect();
    let mut types: Vec<String> = types.into_iter().cloned().collect();
    let first = |kind: &String| {
        let with = nodes.iter().filter(|(_, types)| types.contains(kind));
        with.map(|(name, _)| host(name)).min()
    };
    types.sort_by_cached_key(|kind| {
        // Two types first met on one node stand as every other site has them.
        let first = (by == By::Nodes).then(|| first(kind));
        (first, gpu_rank(kind))
    });
    types
}
