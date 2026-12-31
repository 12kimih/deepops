"""pools: the one order of the cluster's pools of nodes and of its GPU types in every list,
the site's choice (slurm_pool_order, roles/slurm_paths).

    by()                       -> ORDERS' word for this cluster (the site facts' pool_order)
    ordered(on, types, by)     -> the names of pools or partitions, ON giving the nodes of each
    partitions(parts, nodes)   -> the names of Slurm's partitions in that order
    gpu_types(nodes, by, host) -> the GPU types of NODES ({name: [type, ...]}) in it: what a
                                  deploy publishes (the site facts' gpu_order), for
                                  vocab.gpu_order, the sort key of a type, to read

Everything ascends (cluster_tools.order). The pools without GPUs come first, one whose jobs
get none of its nodes' (without_gpus) as one whose nodes have none. gpus: then a
pool by its GPUs, the oldest generation first. nodes: then by the first of its nodes, as every
list has them (order.host), and a GPU type by the first node that has one, so a table by
type and one by node read the same way down. In both, one that spans another's nodes and
more (a maintenance partition of every node) comes after those that do not: it is no place of
its own. Pools alike stay as slurm.conf lists them. Python 3.9 or newer, standard library
only.
"""

from . import site, slurm, vocab
from .site import host_key

ORDERS = ("gpus", "nodes")


def by():
    chosen = site.info().get("pool_order")
    return chosen if chosen in ORDERS else ORDERS[0]


def partitions(parts, nodes, order=None):
    """PARTS and NODES: slurm.load's "partitions" and "nodes" (None: not read, slurm.conf's
    own order stays)."""
    listed = (parts or {}).get("partitions") or []
    if nodes is None:
        return [p["name"] for p in listed]
    types = {n["name"]: typed(n.get("gres")) for n in nodes.get("nodes") or []}
    on = {p["name"]: slurm.hostnames((p.get("nodes") or {}).get("configured") or "") for p in listed}
    return ordered(on, types, order, without=without_gpus())


def of_cluster(nodes):
    """The GPU types the cluster has (NODES as partitions() takes them), in no order; "" for GPUs
    without one."""
    return {t for n in (nodes or {}).get("nodes") or [] for t in slurm.node_gpus(n.get("gres"))}


def typed(gres):
    """The GPU types a node's GRES string names."""
    return [t for t in slurm.node_gpus(gres) if t]


def without_gpus(policy=None):
    """The partitions the submit POLICY (by default the site's) sends jobs without GPUs to and no
    GPU job: on GPU nodes too, a place of its own beside theirs."""
    if policy is None:
        policy = site.info().get("submit_policy") or {}
    gpu = (policy.get("gpu_partitions") or {}).values()
    return set(vocab.names(policy.get("cpu_partitions"))) - {n for of in gpu for n in vocab.names(of)}


def of_both(policy):
    """The partitions the submit POLICY sends jobs of both kinds to: the one of a small site."""
    gpu = {n for of in (policy.get("gpu_partitions") or {}).values() for n in vocab.names(of)}
    return gpu & set(vocab.names(policy.get("cpu_partitions")))


def ordered(on, types, order=None, host=host_key, without=()):
    """The names of ON ({name: [node, ...]}) in ORDER (by() when none is given), TYPES
    ({node: [type, ...]}) being the GPUs of each node, which the jobs of WITHOUT get none of
    (without_gpus)."""
    sets = {name: set(nodes) for name, nodes in on.items()}

    def key(name):
        own = name in without
        spans = not own and any(nodes and nodes < sets[name] for nodes in sets.values())
        found = set() if own else {t for h in sets[name] for t in types.get(h, ())}
        if (order or by()) == "nodes":
            return (spans, bool(found), min(((0, host(h)) for h in sets[name]), default=(1,)))
        return (spans, bool(found), min(map(vocab.gpu_rank, found), default=()))

    return sorted(on, key=key)


def gpu_types(nodes, order, host=host_key):
    has = {}
    for name, types in nodes.items():
        for t in types:
            has.setdefault(t, []).append(name)
    if order == "nodes":
        # Two types first met on one node stand as every other site has them.
        return sorted(has, key=lambda t: (min(map(host, has[t])), vocab.gpu_rank(t)))
    return sorted(has, key=vocab.gpu_rank)
