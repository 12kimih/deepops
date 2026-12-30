"""sq: the Slurm queue, who holds what, why jobs wait, and what each partition pool has left.

Every section comes from one snapshot (scontrol --json show nodes, partitions and jobs:
three controller calls), so the tables always agree with each other. The filters are
squeue's own (-u -p -w -t -j -A -q -n --me) and apply to every job-based section.
build() turns the snapshot into a model and the show_* functions draw it; --json prints
the model itself, so a script reads the figures a person sees.
"""

import grp
import json
import os
import re
import shutil
import sys
import time
from fnmatch import fnmatchcase

from . import gpu_live
from . import qos as quota
from . import dates, order, render, site, slurm, vocab
from . import cli
from .exits import OK, UNKNOWN
from .live import Live
from .pools import ORDERS as POOL_ORDERS
from .pools import ordered as pools_ordered
from .pools import without_gpus
from .cli import Command, Opt, opt_all, opt_json, opt_me, opt_user, run_main
from .render import Grid, width

MAX_BACKOFF = 60  # the longest wait while Slurm fails or does not answer
NAME_MAX = 30  # cap for pool and node names
STATE_MAX = 22  # cap for STATE, which --detail can make long
BAR = 10  # utilisation bar width (shrinks to fit)
BAR_MIN = 4  # below this the bars are dropped
GPU_BAR = 6  # the GPU view's bars (UTIL, MEM), which shrink to fit too
OUTSIDE_ROOM = 24  # the columns the GPU view keeps for OUTSIDE_SLURM before its bars
# A GPU's temperature is hot this many degrees below its slowdown temperature, crit this
# many; one that reports no slowdown temperature counts from TEMP_FALLBACK degrees.
TEMP_HOT, TEMP_CRIT, TEMP_FALLBACK = 15, 5, 90
# The resource table's layouts (--view).
VIEWS = ("grouped", "partitions", "nodes", "gpus")
FAMILY = re.compile(r"^(.+)-[0-9]+$")  # partitions differing only by this index form one pool


# --- Command line -------------------------------------------------------------------


def _interval(text):
    seconds = int(text)
    if seconds < slurm.ASK_SECONDS:
        raise ValueError
    return seconds


_interval.__name__ = f"whole number of seconds, at least {slurm.ASK_SECONDS}"


# The columns --sort takes, each with the job's value it goes by (a job of the model).
SORT = {
    "id": lambda j: j["id"], "name": lambda j: j["name"], "user": lambda j: j["user"],
    "state": lambda j: vocab.job_rank(j["state"]), "partition": lambda j: j["partition"],
    "qos": lambda j: j["qos"], "nodes": lambda j: j["node_count"], "cpu": lambda j: j["cpus"],
    "gres": lambda j: j["gres_count"], "time": lambda j: j["elapsed"],
    "limit": lambda j: float("inf") if j["limit_unlimited"] else j["limit_minutes"] or 0,
    "prio": lambda j: j["priority"], "start": lambda j: j["expected_start"] or float("inf"),
}  # fmt: skip


def _sort_keys(text):
    """--sort's columns as [(name, largest first)], or ValueError for one it has not."""
    keys = [(k.strip().lstrip("+-").lower(), k.strip().startswith("-")) for k in text.split(",") if k.strip()]
    if not keys or any(k not in SORT for k, _ in keys):
        raise ValueError(text)
    return keys


_sort_keys.__name__ = "list of " + ", ".join(SORT)


def _keys():
    """The state and reason keys under --help, from the vocabulary that classifies."""
    lines = ["A node's or a partition's state is one of five, where a flag that closes a node wins:"]
    lines += [f"  {c:<6} {vocab.NODE_HELP[c]}" for c in vocab.NODE_CLASSES]
    lines += ["  --detail prints Slurm's full state instead, e.g. mixed+drain, idle+not_responding.", ""]
    lines.append("Pending jobs show Slurm's reason code, in families as job_reason_codes groups them:")
    for c in vocab.REASON_CLASSES:
        lines += [
            f"  {vocab.REASON_TITLE[c]:<21} {vocab.REASON_CODES[c]}",
            f"  {'':<21} {vocab.REASON_HELP[c]}",
        ]
    return "\n".join(lines)


_SQUEUE = "use squeue itself for that; sq draws its own tables"
COMMAND = Command(
    "sq",
    "the Slurm queue, who holds what, and what each partition pool has left",
    [
        opt_me("only your jobs", section="Filters"),
        opt_user("only these users (comma list; * and ? match)", section="Filters"),
        Opt("-p", "--partition", metavar="PART", complete="partitions", brief=True, section="Filters",
            help="only these partitions"),
        Opt("-w", "--nodelist", metavar="NODES", complete="nodes", brief=True, section="Filters",
            help="only these nodes (a hostlist like gpu[1-3,8], or globs)"),
        Opt("-t", "--states", "--state", metavar="STATES", section="Filters",
            help="only these job states (R,PD or running,pending; all includes finished)"),
        Opt("-j", "--jobs", metavar="IDS", section="Filters", help="only these job IDs"),
        Opt("-A", "--account", metavar="ACCOUNTS", section="Filters", help="only these accounts"),
        Opt("-q", "--qos", metavar="QOS", section="Filters", help="only these QoS"),
        Opt("-n", "--name", metavar="NAMES", section="Filters", help="only these job names"),
        Opt("--queue", metavar="WHICH", choices=("mine", "all", "none"), fallback="all", section="Sections",
            help="the job list: mine (a job filter shows what it selects), all, or none"),
        opt_all("everything: everyone's jobs (--queue all), USERS, every pool's nodes, and after this cluster "
                "each other one its accounting database serves", section="Sections"),
        Opt("--no-queue", dest="queue", action="store_const", const="none", section="Sections",
            help="no job list (--queue none)"),
        Opt("-U", "--users", negate=True, fallback=True, section="Sections",
            help="who holds what (each GPU type under a high QoS and a low one), each user's share of the GPUs"),
        Opt("--teams", negate=True, fallback=True, section="Sections",
            help="with USERS, each user's team and each team's high QoS quota in use"),
        Opt("-W", "--why", negate=True, default=False, brief=True, section="Sections",
            help="why jobs wait: reason families, then Slurm's codes and its words for each"),
        Opt("--resources", negate=True, default=True, section="Sections", help="the CPU / memory / GPU table"),
        Opt("-d", "--detail", negate=True, default=False, brief=True, section="Sections",
            help="full node states and reasons, and who is behind each pending reason"),
        Opt("--group", negate=True, default=True, section="Sections",
            help="pending jobs above running ones, each by pool; then by node and QoS, or the pending "
            "by priority, the last of a pool to start next (--no-group: job ID order)"),
        Opt("--start", brief=True, section="Sections",
            help="only the pending jobs, with when Slurm expects each to start (empty: not worked out yet), "
            "the first to start first"),
        Opt("-S", "--sort", metavar="COLUMNS", type=_sort_keys, section="Sections",
            help="the job list by these columns, a - before one for the largest first, as --sort=-prio (" + ", ".join(SORT) + ")"),
        Opt("-r", "--array", section="Sections",
            help="each waiting task of a job array on a line of its own"),
        Opt("--split", negate=True, default=False, section="Sections",
            help="break each pool into the partitions it is split across"),
        Opt("--cpu-nodes", negate=True, fallback=True, section="Layout",
            help="the nodes of pools without GPUs, not only their totals"),
        Opt("--pool-order", metavar="BY", choices=POOL_ORDERS, fallback="gpus", section="Layout",
            help="the pools without GPUs, then the others by their GPUs (gpus: the oldest generation "
            "first) or by their nodes' numbers (nodes)"),
        Opt("--view", metavar="WHICH", choices=VIEWS, fallback="grouped", section="Layout",
            help="the resource table: grouped (pools, their nodes), partitions, nodes or gpus"),
        Opt("-P", "--partitions", dest="view", action="store_const", const="partitions",
            brief=True, section="Layout", help="pool totals only (--view partitions)"),
        Opt("-N", "--nodes", "--show-nodes", dest="view", action="store_const", const="nodes", brief=True,
            section="Layout", help="a flat node list, as in sinfo -N (--view nodes)"),
        Opt("-G", "--gpus", dest="view", action="store_const", const="gpus", brief=True, section="Layout",
            help="each GPU of each node: its type, who holds it and for how long, and from the "
            "monitoring stack what it does now and who uses it outside Slurm (--view gpus)"),
        Opt("--gres", metavar="NAME", section="Layout",
            help="the generic resource to count (default: the one most nodes have)"),
        Opt("-i", "--interval", "--iterate", metavar="SEC", type=_interval, brief=True, section="Layout",
            help=f"redraw in place every SEC seconds (at least {slurm.ASK_SECONDS}): arrows and PgUp/PgDn "
            f"move, q stops; while Slurm fails or does not answer, the wait doubles, up to "
            f"{MAX_BACKOFF}s or SEC if longer"),
        opt_json("the model as JSON, for scripts (ignores $SQ_OPTIONS)"),
    ],
    env="SQ_OPTIONS",
    machine="--json",
    theme_env="SQUEUE_THEME",
    presets=lambda args: _everything(args),
    notes=[
        "Defaults: $SQ_OPTIONS is read as if typed before the arguments (export SQ_OPTIONS=\"--no-users -W\"),\n"
        "so the command line always has the last word. --json ignores it.",
        "A pool's use comes from its nodes, or from its own jobs when it shares nodes with another partition.\n"
        "One whose nodes all stand in smaller pools shows its totals alone; -p with its name lists them.",
        "A CPU is what Slurm counts as one: a hardware thread where a core has several. A pending\n"
        "job's CPUs are those it will get: whole cores, and its GPUs' own (--cpus-per-gpu or\n"
        "DefCpuPerGPU), as 20-32 where its nodes give a GPU unlike numbers. FREE counts the GPUs a new job can still get, and the CPUs\n"
        "a new job without GPUs can: never the cores a GPU node keeps for GPU jobs\n"
        "(RestrictedCoresPerGPU).",
        _keys,
    ],
    refuse={
        "-o": _SQUEUE, "--format": _SQUEUE, "-O": _SQUEUE, "--Format": _SQUEUE, "-l": _SQUEUE,
        "--long": _SQUEUE, "--noheader": _SQUEUE,
    },
    summary_ko="큐, 사용자별 사용 자원, 파티션별 남은 자원",
)  # fmt: skip


def _everything(args):
    """-a: what the defaults leave out, wherever the command line did not say."""
    if args.all:
        for dest, value in (("queue", "all"), ("users", True), ("cpu_nodes", True)):
            if getattr(args, dest) is None:
                setattr(args, dest, value)


# --- Model --------------------------------------------------------------------------


def _globs(text):
    """A filter's comma-separated list, as squeue splits it: a job name may hold spaces."""
    return [g for g in (text or "").split(",") if g]


def _any(values, patterns):
    return any(fnmatchcase(v, p) for v in values for p in patterns)


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class Filters:
    """The squeue-style selection, applied to every job-based section."""

    def __init__(
        self, me="", user="", partition="", nodelist="", states="", jobs="", account="", qos="", name=""
    ):
        self.users = _globs(user) + ([me] if me else [])
        self.parts, self.accounts, self.qos, self.names = (
            _globs(partition), _globs(account), _globs(qos), _globs(name)
        )  # fmt: skip
        # -w takes Slurm hostlist syntax, as sinfo and squeue do; what is left is globs.
        self.nodes = slurm.hostnames(nodelist) if nodelist else []
        self.jobs = set(_globs(jobs))
        given = {s.upper() for s in _globs(states)}
        self.all_states = "ALL" in given
        self.states = {vocab.JOB_CODES.get(s, s) for s in given - {"ALL"}}

    def job(self, j):
        if self.states:
            if j["state"] not in self.states:
                return False
        elif not self.all_states and not j["active"]:
            return False
        checks = (
            (self.users, [j["user"]]), (self.parts, j["partitions"]), (self.nodes, j["hosts"]),
            (self.accounts, [j["account"]]), (self.qos, [j["qos"]]), (self.names, [j["name"]]),
        )  # fmt: skip
        if any(pats and not _any(vals, pats) for pats, vals in checks):
            return False
        return not self.jobs or any(self._names_job(want, j) for want in self.jobs)

    @staticmethod
    def _names_job(want, j):
        """Does a -j entry name J: its ID, its label, its array, or (ARRAY_TASK) a task
        still inside its pending array record, as squeue -j finds it."""
        if want in (str(j["id"]), j["label"], str(j["array"])):
            return True
        array, _, task = want.partition("_")
        return (
            bool(j["task_spec"]) and array == str(j["array"]) and task.isdigit()
            and slurm.array_has(j["task_spec"], int(task))
        )  # fmt: skip

    def narrows(self):
        """Was any job filter given? Then the job list shows what it selects."""
        return bool(self.users or self.parts or self.nodes or self.jobs or self.states or self.all_states
                    or self.accounts or self.qos or self.names)  # fmt: skip

    def node(self, node):
        if self.nodes and not _any([node["name"]], self.nodes):
            return False
        return not self.parts or _any(node["partitions"], self.parts)


def _read_nodes(data, gres):
    nodes = []
    for n in data["nodes"]:
        tres, used = slurm.tres_str(n["tres"]), slurm.tres_str(n["tres_used"])
        mem_t = (slurm.num(n["real_memory"]) or 0) - (slurm.num(n["specialized_memory"]) or 0)
        cpu_total = slurm.num(n["effective_cpus"]) or slurm.num(n["cpus"]) or 0
        threads = slurm.num(n["threads"]) or 1
        nodes.append({
            "name": n["name"], "state": vocab.node_state(n["state"]),
            "class": vocab.node_class(n["state"]), "open": vocab.node_schedulable(n["state"]),
            "partitions": list(n["partitions"] or []),
            "cpu_total": cpu_total, "cpu_used": slurm.num(n["alloc_cpus"]) or 0, "threads": threads,
            # The CPUs a job without GPUs may take: all but the cores kept for GPU jobs
            # (RestrictedCoresPerGPU; build takes a partition's limit on them off it too).
            "cpu_room": max(0, cpu_total - slurm.node_gpu_cores(n) * threads), "cpu_only_used": 0,
            "mem_only_used": 0, "used_from": "nodes",
            "mem_total": mem_t, "mem_used": slurm.num(n["alloc_memory"]) or 0,
            "_tres": tres, "_used": used, "_gres": n.get("gres") or "", "_gres_used": n.get("gres_used") or "",
        })  # fmt: skip
    if not gres:  # the resource configured on the most nodes, ties by name
        counts = {}
        for n in nodes:
            for key in n["_tres"]:
                if key.startswith("gres/") and ":" not in key:
                    counts[key[5:]] = counts.get(key[5:], 0) + 1
        gres = min(counts, key=lambda k: (-counts[k], k)) if counts else "gpu"
    for n in nodes:
        # Each GRES index's type, in the order the node's gres string counts them, as
        # Slurm numbers them (gres.conf order).
        n["index_types"] = [kind for name, kind, count, _ in slurm.gres_items(n.pop("_gres"))
                            if name == gres for _ in range(count or 0)]  # fmt: skip
        n["index_used"] = slurm.gres_indexes(n.pop("_gres_used"), gres)
        n["gres_types"] = _typed(n["_tres"], gres)
        n["gres_total"] = _int(n.pop("_tres").get(f"gres/{gres}"))
        n["gres_used"] = _int(n.pop("_used").get(f"gres/{gres}"))
    nodes.sort(key=lambda n: order.host(n["name"]))
    return nodes, gres


def _typed(tres, gres):
    """{type: count} of the typed TRES of GRES in TRES (gres/gpu:a10=4 -> {"a10": 4})."""
    head = f"gres/{gres}:"
    return {k[len(head) :]: _int(v) for k, v in tres.items() if k.startswith(head) and _int(v)}


def _parts(text):
    return sorted({p for p in (text or "").split(",") if p}, key=order.pool)


def _gres_label(tres, gres):
    """A job's GRES as Slurm spells a request, from its TRES: gpu:<type>:<count>, the
    count the untyped total (a typed request counts there too, never twice), gpu:<count>
    without a type; "" for none."""
    total = _int(tres.get(f"gres/{gres}"))
    if not total:
        return ""
    kinds = sorted(_typed(tres, gres), key=order.gpu_type)
    return f"{gres}:{','.join(kinds)}:{total}" if kinds else f"{gres}:{total}"


def _read_jobs(data, gres, now, threads=None, config=None, nodes=()):
    """The jobs of DATA. A pending job's CPUs are what it will hold (slurm.expected_cpus),
    its partitions' nodes having THREADS ({partition: threads a core}) and jobs taking
    what CONFIG says; where they depend on which of NODES, that reply's records, it starts on,
    the least, and cpus_most the most (slurm.waiting_cpus)."""
    threads = threads or {}
    jobs = []
    for j in data["jobs"]:
        holds = vocab.job_holds(j["job_state"])
        alloc = slurm.tres_str(j["tres_alloc_str"]) if holds else {}
        req = slurm.tres_str(j["tres_req_str"])
        start = slurm.num(j["start_time"])
        parts = _parts(j["partition"])
        cpus = most = slurm.num(j["cpus"]) or 0
        if not holds:
            cpus = most = slurm.expected_cpus(j, max((threads.get(p, 1) for p in parts), default=1), config)
            cpus, most = slurm.waiting_cpus(j, nodes) or (cpus, most)
        jobs.append({
            "id": j["job_id"], "label": slurm.job_label(j), "array": slurm.num(j["array_job_id"]) or "",
            "name": j["name"] or "", "user": j["user_name"], "account": j["account"] or "",
            # One canonical spelling of a job's partitions: Slurm keeps the order the user
            # gave, and "a,b" and "b,a" are one set, to group and to read.
            "partition": ",".join(_parts(j["partition"])), "partitions": _parts(j["partition"]),
            "qos": j["qos"] or "", "state": vocab.job_code(j["job_state"]), "active": vocab.job_active(j["job_state"]),
            "holds": holds, "nodes": j["nodes"] or "", "hosts": slurm.hostnames(j["nodes"] or ""),
            "node_count": slurm.num(j["node_count"]) or 0, "cpus": cpus, "cpus_most": most,
            "gres": _gres_label(alloc if holds else req, gres), "node_cpus": slurm.job_node_cpus(j) if holds else {},
            "elapsed": max(0, now - start) if holds and start else 0,
            # When Slurm expects a waiting job to start (the backfill scheduler's plan), 0
            # while it has worked none out.
            "expected_start": start if start and vocab.job_code(j["job_state"]) == "PD" else 0,
            "gres_count": _int((alloc if holds else req).get(f"gres/{gres}")),
            "limit_minutes": slurm.num(j["time_limit"]),
            "limit_unlimited": isinstance(j["time_limit"], dict) and bool(j["time_limit"].get("infinite")),
            "priority": slurm.num(j["priority"]) or 0,
            "reason": j["state_reason"] or "None", "reason_detail": j["state_description"] or "",
            "tasks": slurm.job_tasks(j), "task_spec": j["array_task_string"] or "",
            "alloc": {"cpu": _int(alloc.get("cpu")), "mem": slurm.mem_mib(alloc.get("mem")),
                      "gres": _int(alloc.get(f"gres/{gres}"))},
            "alloc_types": _typed(alloc, gres), "req_types": _typed(req, gres),
            # The GPUs it holds, by node and index (slurm.job_gpus, gres_detail).
            "gpu_slots": slurm.job_gpus(j)[0] if holds and gres == "gpu" else [],
            "req": {"nodes": _int(req.get("node")) or slurm.num(j["node_count"]) or 0,
                    "cpu": cpus,
                    "gres": _int(req.get(f"gres/{gres}"))},
        })  # fmt: skip
    return jobs


def _family(partition):
    m = FAMILY.match(partition)
    return m.group(1) if m else partition


def _pools(partitions, members, without=frozenset()):
    """{pool name: [partition, ...]} in slurm.conf order (_ordered then puts them in the
    order asked for): the partitions differing only by
    an index (FAMILY), and those over the very same nodes (short, standard and long queues
    of one machine set), are one pool, those of the jobs WITHOUT GPUs (pools.without_gpus)
    never with others. A pool of several is named by what its partitions'
    names share (cpu-day and cpu-week: cpu), each group of them by its first word."""
    families = {}
    for p in partitions:
        families.setdefault(_family(p), []).append(p)
    by_nodes = {}
    for fam, parts in families.items():
        key = without.issuperset(parts), frozenset(n for p in parts for n in members[p])
        by_nodes.setdefault(key, []).append(fam)
    out = {}
    for fams in by_nodes.values():
        out[_pool_name(fams)] = [p for f in fams for p in families[f]]
    return out


def _ordered(families, members, by_name, by, without):
    """The pools FAMILIES in the order BY (cluster_tools.pools), the partitions of each in it
    too, the partitions WITHOUT GPUs being pools.without_gpus. Those alike are as slurm.conf
    lists them."""

    on = {name: [n for p in parts for n in members[p]] for name, parts in families.items()}
    types = {name: n["gres_types"] for name, n in by_name.items()}
    each = {p: members[p] for parts in families.values() for p in parts}
    each = pools_ordered(each, types, by, without=without)
    without = {name for name, parts in families.items() if without.issuperset(parts)}
    shown = pools_ordered(on, types, by, without=without)
    return {name: sorted(families[name], key=each.index) for name in shown}


def _placed(jobs, families):
    """JOBS as the resource table under the list goes: by pool (FAMILIES, in their order), in
    it as every list has a pool's jobs (order.job, order.waiting). A job of no pool shown
    comes last, one offered to several pools stands at the first."""
    rank = {p: i for i, parts in enumerate(families.values()) for p in parts}

    def place(partition):
        return rank.get(partition, len(rank))

    def key(job):
        if not job["hosts"]:
            return order.waiting(job["partitions"], job["priority"], job["id"], place)
        return order.job(job["partitions"], job["hosts"], job["gpu_slots"], job["qos"], job["id"], place)

    return sorted(jobs, key=key)


def _pool_name(names):
    """One name for NAMES: what they share word by word (gpu-big, gpu-big-bf:
    gpu-big), grouped by their first word where they share none (cpu,rush-cpu)."""
    if len(names) == 1:
        return names[0]
    groups = {}
    for n in names:
        groups.setdefault(n.split("-")[0], []).append(n.split("-"))
    labels = []
    for words in groups.values():
        common = []
        for parts in zip(*words):
            if len(set(parts)) > 1:
                break
            common.append(parts[0])
        labels.append("-".join(common))
    return ",".join(labels)


def _user_teams(assoc_data, classes):
    """{user: [account, ...]}: each person's own accounts inside a team, a team being an
    account below the root that grants a team's QoS its parent does not (its sub-accounts
    are in it). The person's, not a job's: a job under another account (an admin one)
    still shows the team the QoS belongs to. Read from the associations the roster makes."""
    if not assoc_data:
        return {}
    rows = assoc_data.get("associations") or []
    parent, grants = {}, {}
    for a in rows:
        if not a.get("user"):
            parent[a["account"]] = a.get("parent_account") or ""
            grants[a["account"]] = set(a.get("qos") or [])

    def in_team(account, seen=()):
        if not account or account in seen or not parent.get(account):
            return False
        own = grants.get(account, set()) - grants.get(parent.get(account, ""), set())
        return any((classes.get(q) or {}).get("team") for q in own) or in_team(
            parent.get(account), (*seen, account)
        )

    out = {}
    for a in rows:
        if a.get("user") and in_team(a["account"]):
            out.setdefault(a["user"], set()).add(a["account"])
    return {u: sorted(accounts, key=order.account) for u, accounts in out.items()}


def _team_quotas(assoc_data, classes, jobs_data):
    """[{"team", "qos", "gpu": {column: {"used", "limit"}}}, ...] and the GPU columns: per
    team's QoS, the account below the root that grants it (its parent does not), its quota
    and what its jobs hold now, counted as the qos command counts (qos.gpu_used), so the
    two show the same figures. Every row has every column; a limit of None is none set."""
    high = [name for name, c in classes.items() if c["team"]]
    if not high or not assoc_data:
        return [], []
    parent, grants = {}, {}
    for a in assoc_data.get("associations") or []:
        if not a.get("user"):
            parent[a["account"]] = a.get("parent_account") or ""
            grants[a["account"]] = set(a.get("qos") or [])
    team_of = {}
    for account, own in grants.items():
        if not parent.get(account):
            continue
        for q in own - grants.get(parent.get(account, ""), set()):
            team_of.setdefault(q, account)
    used = quota.gpu_used(jobs_data)
    columns = sorted({k for q in high for k in classes[q]["limits"]}, key=order.gpu_type)
    rows = [
        {"team": team_of.get(q, ""), "qos": q,
         "gpu": {k: {"used": used.get((q, k), 0), "limit": classes[q]["limits"].get(k)} for k in columns}}
        for q in high if q in team_of
    ]  # fmt: skip
    return sorted(rows, key=lambda r: (order.qos(r["qos"]), order.account(r["team"]))), columns


def _gpu_split(held):
    """{user: {tier: {type: n}}}: the GPUs each holds by type, under each tier of QoS
    (vocab.QOS_TIERS), a QoS whose name says none under its own name ("" for GPUs held
    without a type)."""
    rows = {}
    for j in held:
        u = rows.setdefault(j["user"], {tier: {} for tier in vocab.QOS_TIERS})
        side = u.setdefault(vocab.qos_tier(j["qos"]) if j["qos"] else "low", {})
        for kind, n in (j["alloc_types"] or {"": j["alloc"]["gres"]}).items():
            if n:
                side[kind] = side.get(kind, 0) + n
    return rows


def _closed(part, groups):
    """Is PART hidden, or closed to every one of GROUPS (its AllowGroups names none)?"""
    if "HIDDEN" in (part.get("flags") or []):
        return True
    allowed = {g for g in ((part.get("groups") or {}).get("allowed") or "").split(",") if g}
    return bool(allowed) and "ALL" not in allowed and not allowed & groups


def reader_groups(everything):
    """The group names sinfo judges this reader by, or None for every partition: with -a,
    and for root, whom no AllowGroups closes a partition to."""
    if everything or os.geteuid() == 0:
        return None
    names = set()
    for gid in os.getgroups():
        try:
            names.add(grp.getgrgid(gid).gr_name)
        except KeyError:
            continue
    return names


def build(
    nodes_data,
    parts_data,
    jobs_data,
    sel,
    me,
    gres=None,
    now=None,
    title=None,
    qos_data=None,
    assoc_data=None,
    groups=None,
    config=None,
    live=None,
    live_read=None,
    pool_order="gpus",
):
    """The model of one snapshot: jobs, users, why jobs wait, and the resource pools, in
    POOL_ORDER (_ordered).
    TITLE names the cluster row; Slurm's ClusterName otherwise. GROUPS, the reader's group
    names, leaves out the pools of partitions closed to them, as sinfo does; None lists
    every partition (sq -a, as sinfo -a). CONFIG, slurm.conf as Slurm holds it, says how
    a pending job's CPUs will be counted. LIVE, what each GPU is doing now
    (cluster_tools.gpu_live, {(node, index): figures}; None where it was not read), adds
    those figures to each GPU, and a GPU Slurm leaves free that a process outside any
    job uses is vocab.OUTSIDE_SLURM. LIVE_READ says whether they were read (True), why not (a
    line), or that the cluster has no monitoring stack (None)."""
    now = int(time.time() if now is None else now)  # whole seconds, as Slurm keeps time
    nodes, key = _read_nodes(nodes_data, gres)
    by_name = {n["name"]: n for n in nodes}
    has_gres = any(n["gres_total"] for n in nodes)
    threads = {}
    for n in nodes:
        for p in n["partitions"]:
            threads[p] = max(threads.get(p, 1), n["threads"])
    jobs = _read_jobs(jobs_data, key, now, threads, config, nodes_data["nodes"])
    # What the jobs without GPUs hold on each node: on a GPU node they have its cores
    # outside those kept for GPU jobs (cpu_room) and no more.
    for j in jobs:
        if not j["holds"] or j["alloc"]["gres"]:
            continue
        on = j["node_cpus"] or {h: j["alloc"]["cpu"] // max(len(j["hosts"]), 1) for h in j["hosts"]}
        for host, cpus in on.items():
            if host in by_name:
                by_name[host]["cpu_only_used"] += cpus
                by_name[host]["mem_only_used"] += j["alloc"]["mem"] * cpus // max(j["alloc"]["cpu"], 1)
    # Where a partition limits what CPU-only jobs hold on a node, that is their room there.
    for host, limit in slurm.cpu_jobs_limits(parts_data["partitions"]).items():
        if host in by_name:
            by_name[host]["cpu_room"] = min(by_name[host]["cpu_room"], limit)
    for n in nodes:
        n["free_gres"], n["free_cpu"] = _free_gres(n), _free_cpu(n)
    # The partitions of the jobs without GPUs have of a node what those may take, not all of it.
    without = without_gpus()
    cpu_side = {n["name"]: _cpu_side(n) for n in nodes}

    def seen(parts):
        """{name: node} as the jobs of PARTS have the nodes."""
        return cpu_side if without.issuperset(parts) else by_name

    # Partitions: slurm.conf order, then any seen only on a node. One hidden (Hidden=YES)
    # or closed to the reader's groups (AllowGroups) is read for its jobs, which hold
    # nodes, but makes no pool unless -p names it or -a asks for all, as sinfo lists it
    # only with -a.
    part_state = {p["name"]: p["partition"]["state"] for p in parts_data["partitions"]}
    hidden = set() if groups is None else {p["name"] for p in parts_data["partitions"] if _closed(p, groups)}
    hidden -= {p for p in hidden if sel.parts and _any([p], sel.parts)}
    part_state = {k: v for k, v in part_state.items() if k not in hidden}
    members = {}
    for n in nodes:
        for p in n["partitions"]:
            if p not in hidden:
                members.setdefault(p, []).append(n["name"])
    partitions = [p for p in part_state if p in members] + [p for p in members if p not in part_state]

    # Job-based figures. Allocations count only while a job still holds them.
    held = [j for j in jobs if j["holds"]]
    chosen = [j for j in jobs if sel.job(j)]
    mine = {h for j in held if j["user"] == me for h in j["hosts"]}
    by_partition = {}
    for j in held:
        for p in j["partitions"][:1]:
            acc = by_partition.setdefault(p, {"cpu": 0, "mem": 0, "gres": 0})
            for k in acc:
                acc[k] += j["alloc"][k]

    users = {}
    for j in chosen:
        if not (j["holds"] or j["state"] == "PD"):
            continue  # a finished job lingers for MinJobAge with nothing to report
        u = users.setdefault(
            j["user"],
            {"user": j["user"], "running": 0, "pending": 0, "nodes": set(), "cpu": 0, "mem": 0, "gres": 0},
        )
        if j["holds"]:
            u["running"] += 1
            u["nodes"].update(j["hosts"])
            for k in ("cpu", "mem", "gres"):
                u[k] += j["alloc"][k]
        else:
            u["pending"] += j["tasks"]
    user_rows = sorted(
        users.values(), key=lambda u: (-u["gres"], -len(u["nodes"]), -u["cpu"], -u["pending"], u["user"])
    )
    user_nodes = len({h for u in user_rows for h in u["nodes"]})
    classes = quota.classes(qos_data)
    split = _gpu_split([j for j in chosen if j["holds"]])
    teams = _user_teams(assoc_data, classes)
    team_quotas, quota_columns = _team_quotas(assoc_data, classes, jobs_data)
    for u in user_rows:
        u["nodes"] = len(u["nodes"])
        u["teams"] = teams.get(u["user"], [])
        u["gpus"] = split.get(u["user"]) or {tier: {} for tier in vocab.QOS_TIERS}
    gpu_types = sorted({k for n in nodes for k in n["gres_types"]}, key=order.gpu_type)

    why, details = {}, {}  # drawn by what waits the most
    for j in chosen:
        if j["state"] != "PD":
            continue
        k = (vocab.reason_class(j["reason"]), j["reason"], j["partition"], j["user"])
        acc = why.setdefault(k, {"jobs": 0, "nodes": 0, "cpu": 0, "gres": 0})
        acc["jobs"] += j["tasks"]
        acc["nodes"] += j["req"]["nodes"] * j["tasks"]
        acc["cpu"] += j["req"]["cpu"] * j["tasks"]
        acc["gres"] += j["req"]["gres"] * j["tasks"]
        if j["reason_detail"]:
            details.setdefault(j["reason"], j["reason_detail"])

    # Pools: the cluster, each partition, each family of partitions. The cluster's exists
    # with no nodes at all, so an empty reply is shown as one, not a crash.
    def empty():
        return dict.fromkeys(
            ("nodes", "cpu_total", "cpu_used", "mem_total", "mem_used", "gres_total", "gres_used",
             "idle", "off", "free_gres", "free_cpu", "occupancy"), 0)  # fmt: skip

    pools = {"c": empty()}

    def add(pool, n):
        a = pools.setdefault(pool, empty())
        a["nodes"] += 1
        for k in ("cpu_total", "cpu_used", "mem_total", "mem_used", "gres_total", "gres_used"):
            a[k] += n[k]
        a["idle"] += n["class"] == "idle"
        a["off"] += not n["open"]
        a["free_gres"] += n["free_gres"]
        a["free_cpu"] += n["free_cpu"]
        # The binding resource sets how full a node is: every GPU taken is full.
        occ = 1000 * n["cpu_used"] // n["cpu_total"] if n["cpu_total"] else 0
        if n["gres_total"]:
            occ = max(occ, 1000 * n["gres_used"] // n["gres_total"])
        a["occupancy"] += min(occ, 1000)

    for n in nodes:
        add("c", n)
    exclusive = {"c": True}
    for p in partitions:
        exclusive[f"p/{p}"] = all(by_name[n]["partitions"] == [p] for n in members[p])
        for n in members[p]:
            add(f"p/{p}", seen([p])[n])
    families = _ordered(_pools(partitions, members, without), members, by_name, pool_order, without)
    rank = {p: i for i, p in enumerate(p for parts in families.values() for p in parts)}
    for j in jobs:  # a job offered to several names them as the table under it does
        j["partitions"].sort(key=lambda p: rank.get(p, len(rank)))
        j["partition"] = ",".join(j["partitions"])
    family_members = {}
    for fam, parts in families.items():
        names = sorted({n for p in parts for n in members[p]}, key=order.host)
        family_members[fam] = names
        exclusive[f"f/{fam}"] = all(q in parts for n in names for q in by_name[n]["partitions"])
        for n in names:
            add(f"f/{fam}", seen(parts)[n])

    def used(pool, parts):
        """A pool's use: its nodes' allocation when it has them to itself, else its own
        jobs, since node figures cannot split a shared node."""
        a = pools[pool]
        if exclusive[pool]:
            return a["cpu_used"], a["mem_used"], a["gres_used"], "nodes"
        tot = [sum(by_partition.get(p, {}).get(k, 0) for p in parts) for k in ("cpu", "mem", "gres")]
        return (*tot, "jobs")

    def pool_row(kind, name, pool, parts, parent, state_of):
        a = pools[pool]
        cu, mu, gu, src = used(pool, parts)
        state = part_state.get(state_of) if state_of else None
        return {
            "kind": kind, "name": name, "parent": parent,
            "class": vocab.node_class(state) if state else "", "state": vocab.node_state(state) if state else "",
            "cpu_used": cu, "cpu_total": a["cpu_total"], "mem_used": mu, "mem_total": a["mem_total"],
            "gres_used": gu, "gres_total": a["gres_total"], "idle": a["idle"], "off": a["off"],
            "free_gres": a["free_gres"], "free_cpu": a["free_cpu"], "used_from": src, "nodes": a["nodes"],
            "occupancy": a["occupancy"],
        }  # fmt: skip

    def node_row(n, parent):
        return {
            "kind": "node", "name": n["name"], "parent": parent, "class": n["class"], "state": n["state"],
            "cpu_used": n["cpu_used"], "cpu_total": n["cpu_total"], "mem_used": n["mem_used"],
            "mem_total": n["mem_total"], "gres_used": n["gres_used"], "gres_total": n["gres_total"],
            "idle": None, "off": None, "free_gres": n["free_gres"], "free_cpu": n["free_cpu"], "used_from": n["used_from"],
            "mine": n["name"] in mine,
            "partitions": n["partitions"],
        }  # fmt: skip

    def closed(parts):
        """The partition whose state a pool of PARTS shows: the first, when every one of
        them is closed to work (down, drain, inactive); none while one is open. A pool
        of one partition and one of several say it alike."""
        known = [p for p in parts if p in part_state]
        return known[0] if known and all(vocab.node_class(part_state[p]) for p in known) else None

    cluster = slurm.cluster_name(nodes_data) or "cluster"
    pool_tree = {"cluster": pool_row("cluster", title or cluster, "c", partitions, "", closed(partitions))}
    pool_tree["families"] = []
    for fam, parts in families.items():
        shown = [p for p in parts if not sel.parts or _any([p], sel.parts)]
        entry = {
            "name": fam, "parts": shown,
            "row": pool_row("family", fam, f"f/{fam}", parts, "", closed(parts)) if len(parts) > 1 else None,
            "part_rows": [pool_row("part", p, f"p/{p}", [p], fam if len(parts) > 1 else "", p) for p in shown],
            "nodes": {p: [node_row(seen([p])[n], p) for n in sorted(members[p], key=order.host)] for p in shown},
            "family_nodes": [node_row(seen(parts)[n], fam) for n in family_members[fam]],
        }  # fmt: skip
        pool_tree["families"].append(entry)

    # Each GPU of each node and the job that holds it: a running job holds what its
    # gres_detail names. One a hidden job holds counts as held, its holder unknown.
    # Which are in use is the node's own word (gres_used IDX), a job hidden from this
    # reader (PrivateData) included: such a GPU is used, its holder not shown.
    holder = {slot: j for j in held for slot in j["gpu_slots"]}
    gpus = []
    for n in nodes:
        for index, kind in enumerate(n["index_types"]):
            j = holder.get((n["name"], index))
            busy = bool(j) or index in n["index_used"]
            now_ = (live or {}).get((n["name"], index)) or {**dict.fromkeys(gpu_live.FIGURES), "outside": []}
            state = "used" if busy else ("off" if not n["open"] else "free")
            if state == "free" and now_["outside"]:
                state = vocab.OUTSIDE_SLURM
            gpus.append({
                "node": n["name"], "index": index, "type": kind,
                "state": state, "node_class": n["class"],
                "user": j["user"] if j else "", "job": j["label"] if j else "", "elapsed": j["elapsed"] if j else 0,
                "mine": bool(j) and j["user"] == me or any(p["user"] == me for p in now_["outside"]),
                **({"live": now_} if live is not None else {}),
            })  # fmt: skip

    return {
        "cluster": cluster, "gres": key, "has_gres": has_gres, "gpus": gpus,
        "gres_pinned": bool(gres), "jobs": [_public(j) for j in _placed(chosen, families)],
        "users": user_rows, "user_nodes": user_nodes, "gpu_types": gpu_types,
        "qos_read": bool(classes), "teams": team_quotas, "quota_columns": quota_columns,
        "why": [{"family": k[0], "code": k[1], "partition": k[2], "user": k[3], **v} for k, v in why.items()],
        "why_details": details, "pools": pool_tree,
        "nodes": [node_row(n, "") for n in nodes], "node_filter": sel,
        "held_cpu": sum(j["alloc"]["cpu"] for j in held), "held_gres": sum(j["alloc"]["gres"] for j in held),
        "mine": me, "live_read": live_read,
    }  # fmt: skip


def _free_gres(n):
    """The GRES a node could still give a new job; none on one closed to work."""
    return max(0, n["gres_total"] - n["gres_used"]) if n["open"] else 0


def _free_cpu(n):
    """The CPUs a node could still give a new job without GPUs: of its free CPUs, those
    outside the cores it keeps for GPU jobs that such jobs do not hold yet; none on one
    closed to work."""
    if not n["open"]:
        return 0
    return max(0, min(n["cpu_total"] - n["cpu_used"], n["cpu_room"] - n["cpu_only_used"]))


def _cpu_side(n):
    """N as the jobs without GPUs have it: the CPUs outside those kept for GPU jobs, their share
    of the memory (Slurm gives a job its memory by the CPU), none of the GPUs, and of a node
    kept in part what those jobs hold, which its own figures do not tell from the rest."""
    side = {**n, "gres_total": 0, "gres_used": 0, "free_gres": 0}
    if n["cpu_room"] < n["cpu_total"]:
        side.update(cpu_total=n["cpu_room"], mem_total=n["mem_total"] * n["cpu_room"] // n["cpu_total"],
                    cpu_used=n["cpu_only_used"], mem_used=n["mem_only_used"], used_from="jobs")  # fmt: skip
    return side


def _public(j):
    return {k: v for k, v in j.items()
            if k not in ("hosts", "partitions", "alloc", "req", "active", "alloc_types", "req_types",
                         "node_cpus", "gpu_slots")}  # fmt: skip


def resource_rows(model, view, split, glyphs, cpu_nodes=True, again=False):
    """The resource table's rows for a view, as (prefix, row) pairs; None is a rule.
    GLYPHS draw the tree: end, tee, gap and pipe. Without CPU_NODES a pool without GPUs
    shows its totals alone, where the cluster has GPUs, and so does always one whose nodes all
    stand in smaller pools of the table: one for jobs without GPUs over those of each GPU type.
    With AGAIN such a pool names its nodes too."""
    sel, pools, G = model["node_filter"], model["pools"], glyphs
    rows = [("", pools["cluster"])]

    def tree(cont, node_rows):
        shown = [r for r in node_rows if sel.node(r)]
        for i, r in enumerate(shown):
            rows.append((cont + (G["end"] if i == len(shown) - 1 else G["tee"]), r))

    if view == "nodes":
        rows.append(None)
        rows += [("", r) for r in model["nodes"] if sel.node(r)]
        return rows
    on = [{r["name"] for r in fam["family_nodes"]} for fam in pools["families"]]
    for fam, own in zip(pools["families"], on):
        if not fam["parts"]:
            continue
        if view != "partitions" and sel.nodes and not any(sel.node(r) for r in fam["family_nodes"]):
            continue
        rows.append(None)
        pool = fam["row"] or fam["part_rows"][0]
        with_nodes = view != "partitions" and (cpu_nodes or not model["has_gres"] or pool["gres_total"] > 0)
        with_nodes = with_nodes and (again or own != set().union(*(other for other in on if other < own)))
        if fam["row"] is None:  # a pool of one partition is that partition
            rows.append(("", fam["part_rows"][0]))
            if with_nodes:
                tree("", fam["nodes"][fam["parts"][0]])
            continue
        rows.append(("", fam["row"]))
        if not split:
            if with_nodes:
                tree("", fam["family_nodes"])
            continue
        for i, prow in enumerate(fam["part_rows"]):
            last = i == len(fam["part_rows"]) - 1
            rows.append((G["end"] if last else G["tee"], prow))
            if with_nodes:
                tree(G["gap"] if last else G["pipe"], fam["nodes"][prow["name"]])
    return rows


# --- Drawing ------------------------------------------------------------------------

NODE_ROLE = {"idle": "ok", "maint": "hot", "drain": "hot", "down": "crit"}
REASON_ROLE = {"wait": "warn", "limit": "hot", "over": "crit", "error": "crit", "nodes": "info", "start": "done",
               "held": "muted"}  # fmt: skip
JOB_STYLE = {  # squeue code -> (role, ASCII mark, mark)
    "R": ("ok", "*", "●"), "PD": ("warn", "o", "○"), "CG": ("info", "~", "◐"), "CD": ("done", "+", "✓"),
    **dict.fromkeys(("S", "ST", "PR"), ("hot", "=", "◼")),
    **dict.fromkeys(("F", "NF", "CA", "TO", "BF", "DL", "OOM"), ("crit", "x", "✕")),
}  # fmt: skip
STATE_LABEL = {"R": "running", "PD": "pending", "CG": "completing", "CD": "completed", "S": "suspended"}


def _tasks_apart(jobs):
    """JOBS with each record of a job array's waiting tasks as one row a task. A list Slurm
    cut short ("...") keeps its record: its tasks are not all named."""
    out = []
    for j in jobs:
        ids = slurm.array_task_ids(j["task_spec"])
        out += [{**j, "label": f"{j['array']}_{n}", "tasks": 1} for n in ids] if ids else [j]
    return out


def _sorted(jobs, group, sort):
    """JOBS as the list has them: pending above running where GROUP, then by SORT
    (_sort_keys), or as the model has them (_placed; by job ID without GROUP)."""
    if not sort and not group:
        jobs = sorted(jobs, key=lambda j: j["id"])
    for name, largest in reversed(sort or []):  # stable: the first column has the last word
        jobs = sorted(jobs, key=SORT[name], reverse=largest)
    return sorted(jobs, key=lambda j: vocab.job_rank(j["state"])) if group else jobs


def show_jobs(t, model, group=True, detail=False, scope="mine", start=False, sort=None, tasks=False):
    """The job list. SCOPE mine shows your own jobs unless a job filter chose others;
    the sections below it summarise everyone's. START: the waiting jobs alone, by when
    Slurm expects them to start; SORT: the columns the list goes by (_sort_keys); TASKS:
    a waiting array's tasks each on a line."""
    jobs = model["jobs"]
    me, dot = model["mine"], t.g["dot"]
    only_mine = scope == "mine" and not model["node_filter"].narrows()
    if only_mine:
        jobs = [j for j in jobs if j["user"] == me]
    if start:
        jobs = [j for j in jobs if j["state"] == "PD"]
        sort = sort or [("start", False), ("prio", True)]
    if tasks:
        jobs = _tasks_apart(jobs)
    jobs = _sorted(jobs, group, sort)
    # The one column order (as every table: who, state, where, resources in Slurm's TRES
    # order, then time and priority): header, align, max width (a clipped job ID says
    # nothing true), min width, want (0 always shown; else added by rank as room allows),
    # flex (only free text narrows, lower first; 0 never), soft width, short header.
    columns = [
        ("JOBID", "r", 20, 5, 0, 0, 8, ""), ("NAME", "l", 20, 10, 0, 1, 14, ""),
        ("USER", "l", 12, 6, 0, 3, 7, ""), ("ST", "l", 4, 4, 0, 0, 4, ""),
        ("PARTITION", "l", 12, 4, 0, 0, 12, ""), ("QOS", "l", 10, 4, 0, 0, 10, ""),
        ("N", "r", 3, 1, 1, 0, 3, ""), ("CPU", "r", 5, 3, 0, 0, 5, ""), ("GRES", "l", 14, 4, 0, 0, 14, ""),
        ("NODE(REASON)", "l", 22, 8, 0, 2, 16, "NODE"),
        ("START", "r", 16, 5, 0, 0, 16, "") if start else ("TIME", "r", 10, 5, 0, 0, 10, ""),
        ("LIMIT", "r", 10, 5, 2, 0, 10, ""), ("PRIO", "r", 11, 4, 0, 0, 11, ""),
    ]  # fmt: skip
    heads, align, maxw, minw, want, flex, softw, shorts = (list(x) for x in zip(*columns))
    short = {i: x for i, x in enumerate(shorts) if x}

    rows = []
    for j in jobs:
        role, ascii_mark, mark = JOB_STYLE.get(j["state"], ("sub", ".", "◇"))
        reason_role = ""
        where = j["nodes"]
        if j["state"] == "PD":
            reason_role = REASON_ROLE.get(vocab.reason_class(j["reason"]), "sub")
            where = (
                f"({j['reason']}: {j['reason_detail']})"
                if detail and j["reason_detail"]
                else f"({j['reason']})"
            )
        limit = (
            t.g["inf"]
            if j["limit_unlimited"]
            else (render.duration(j["limit_minutes"] * 60) if j["limit_minutes"] else dot)
        )
        cells = [
            j["label"], j["name"], j["user"], f"{ascii_mark if t.ascii else mark} {j['state']}",
            j["partition"] or dot, j["qos"] or dot, str(j["node_count"]),
            str(j["cpus"]) if j["cpus"] == j["cpus_most"] else f"{j['cpus']}-{j['cpus_most']}", j["gres"] or dot, where,
            (dates.minute(j["expected_start"]) if j["expected_start"] else dot) if start
            else (render.duration(j["elapsed"]) if j["holds"] and j["elapsed"] else dot),
            limit, str(j["priority"]),
        ]  # fmt: skip
        rows.append(
            (j, [render.trunc(c, maxw[i], t.g["ell"]) for i, c in enumerate(cells)], role, reason_role)
        )

    w = [max([width(h)] + [width(r[1][c]) for r in rows]) for c, h in enumerate(heads)]
    show = [x == 0 for x in want]
    # Room permitting, add the optional columns at natural width, cheapest first, and stop
    # at the first that does not fit: a wider window only ever adds columns.
    for rank in sorted({x for x in want if x}):
        c = want.index(rank)
        if 2 + sum(w[i] + 1 for i in range(len(w)) if show[i]) + w[c] + 1 > t.cols:
            break
        show[c] = True
    # No shown column is taken away: room comes from the free-text ones, the comfortable
    # floor first, then the hard one. Past that the table is what it is.
    while 2 + sum(w[i] + 1 for i in range(len(w)) if show[i]) > t.cols:
        cands = [c for c in range(len(w)) if show[c] and flex[c] and w[c] > softw[c]] or [
            c for c in range(len(w)) if show[c] and flex[c] and w[c] > minw[c]
        ]
        if not cands:
            break
        w[min(cands, key=lambda c: flex[c])] -= 1

    cols = [c for c in range(len(heads)) if show[c]]
    headers = [short.get(c, heads[c]) if width(heads[c]) > w[c] else heads[c] for c in cols]
    g = Grid(t, headers, align=[align[c] for c in cols], maxw=[w[c] for c in cols])
    counts, codes_seen, mine_count = {}, [], 0
    prev = None
    for j, cells, role, reason_role in rows:
        rank = vocab.job_rank(j["state"])
        if group and rank != prev:
            label, style = {0: ("PENDING", "warn"), 1: ("RUNNING", "ok")}.get(rank, ("OTHER", "sub"))
            g.divider(f"{label} ({sum(1 for r in rows if vocab.job_rank(r[0]['state']) == rank)})", style)
        prev = rank
        if j["state"] not in counts:
            codes_seen.append(j["state"])
        counts[j["state"]] = counts.get(j["state"], 0) + 1
        own = j["user"] == me
        mine_count += own
        # One tone per row from two axes: whose job it is, and whether it has started.
        step = (0 if own else 1) + (rank == 0)
        base, dim = t.tone(step), t.tone(step + 1)
        styled = []
        for c in cols:
            text, h = cells[c], heads[c]
            if text == t.g["dot"]:
                style = "faint"  # a placeholder is the absence of a value
            elif h == "ST":
                style = role
            elif h == "NAME":
                style = t.c[base] + t.bold if own else base
            elif h == "USER":
                style = "self" if own else base
            elif h == "NODE(REASON)":
                style = reason_role or base
            elif h in ("JOBID", "TIME", "START"):
                style = base
            else:
                style = dim
            styled.append((text, style))
        g.row(styled, gutter=(t.g["self"], "self") if own else "")

    tally = []
    if not rows:
        tally = [("none of yours" if only_mine else "queue empty", "faint")]
    elif group:
        tally = [(f"{len(rows)} job{'s' * (len(rows) != 1)}", "sub")]
    else:
        tally = [(f"{counts[s]} {STATE_LABEL.get(s, s)}", JOB_STYLE.get(s, ("sub",))[0]) for s in codes_seen]
    if mine_count and not only_mine:
        tally.append((f"{mine_count} yours", "self"))
    if not rows:
        return t.section("Jobs", 40, tally) + "\n"
    return g.render("Jobs", tally) + "\n"


def _type_label(kind):
    return kind.upper() if kind else "ANY"


def _gpu_kinds(model):
    """The GPU types USERS gives a column each: the cluster's, then "" for GPUs held
    without a type, when some are."""
    kinds = list(model["gpu_types"]) if model["has_gres"] else []
    if kinds and any("" in side for u in model["users"] for side in u["gpus"].values()):
        kinds.append("")
    return kinds


def show_users(t, model, teams=True):
    """Per user: who (user, team), their jobs by state, then what they hold in Slurm's
    TRES order (nodes, CPUs, memory, GPUs, and each GPU type by the tier of the QoS it is
    held under), the share bar last."""
    users, gl = model["users"], model["gres"].upper()
    if not users:
        return t.section("Users", 40, [("nobody", "faint")]) + "\n"
    kinds = _gpu_kinds(model)
    s = t.c["sub"] + t.bold

    def num(n, style):
        return (str(n), style if n else "faint")

    def mem(mib, style):
        return (f"{(mib + 512) // 1024}G", style if mib else "faint")

    def count(n):
        return (str(n), "text") if n else ("-", "faint")

    def held(u, k, side):
        return u["gpus"].get(side, {}).get(k, 0)

    # The one column order: (header, align, width cap, cell of a user, cell of the total).
    # Each GPU type is a group of columns under its name: HIGH, held under a high QoS (the
    # team's quota), LOW, under a low one (preemptible), and MEDIUM or a QoS whose name
    # says no tier, each by its name, while someone holds a GPU under one, all in the
    # site's order; "-" for none.
    held_sides = {side for u in users for side, kinds_held in u["gpus"].items() if kinds_held}
    sides = sorted({"high", "low"} | held_sides, key=order.qos)
    cols = [("USER", "l", 16, None, lambda: ("total", s))]
    if teams and model["qos_read"] and kinds:
        cols.append(("TEAM", "l", 16, lambda u: (",".join(u["teams"]) or "-", "sub" if u["teams"] else "faint"),
                     lambda: ("", s)))  # fmt: skip
    cols += [
        (
            "RUN",
            "r",
            0,
            lambda u: num(u["running"], "ok"),
            lambda: (str(sum(u["running"] for u in users)), s),
        ),
        (
            "PEND",
            "r",
            0,
            lambda u: num(u["pending"], "warn"),
            lambda: (str(sum(u["pending"] for u in users)), s),
        ),
        ("NODES", "r", 0, lambda u: num(u["nodes"], "text"), lambda: (str(model["user_nodes"]), s)),
        ("CPU", "r", 0, lambda u: num(u["cpu"], "text"), lambda: (str(sum(u["cpu"] for u in users)), s)),
        ("MEMORY", "r", 0, lambda u: mem(u["mem"], "text"), lambda: mem(sum(u["mem"] for u in users), s)),
    ]
    if model["has_gres"]:
        cols.append((gl, "r", 0, lambda u: num(u["gres"], t.c["text"] + t.bold),
                     lambda: (str(sum(u["gres"] for u in users)), s)))  # fmt: skip
    groups = []
    for k in kinds:
        groups.append((_type_label(k), len(cols), len(cols) + len(sides) - 1))
        for side in sides:
            cols.append((side.upper(), "r", 0, lambda u, k=k, side=side: count(held(u, k, side)),
                         lambda k=k, side=side: (str(sum(held(u, k, side) for u in users)), s)))  # fmt: skip

    g = Grid(t, [c[0] for c in cols], align=[c[1] for c in cols], maxw=[c[2] for c in cols], tail_header="SHARE",
             tail_width=15, groups=groups)  # fmt: skip
    cap = model["pools"]["cluster"]["gres_total" if model["has_gres"] else "cpu_total"]
    for u in users:
        own = u["user"] == model["mine"]
        name = (u["user"], t.c["self"] + t.bold if own else ("text" if u["running"] else "muted"))
        share = u["gres"] if model["has_gres"] else u["cpu"]
        pct = (100 * share + cap // 2) // cap if cap else 0
        tail = t.bar(share, cap, 10, "self" if own else "part") + " " + t.paint("sub", f"{pct:>3}%")
        g.row([name] + [c[3](u) for c in cols[1:]], gutter=(t.g["self"], "self") if own else "", tail=tail)
    g.rule()
    g.row([c[4]() for c in cols])
    tally = [(f"{len(users)} user{'s' * (len(users) != 1)}", "sub")]
    if kinds and not model["qos_read"]:
        tally.append(("QoS unread: all shown as low", "warn"))
    return g.render("Users", tally) + "\n"


def show_teams(t, model):
    """Per team, its high QoS quota of each GPU type and how much of it its jobs hold now,
    with the qos command's figures and quota cells (qos.quota_cell), then the totals.
    Nothing when QoS was not read or no QoS is a team's."""
    rows, columns = model["teams"], model["quota_columns"]
    if not rows:
        return ""
    s = t.c["sub"] + t.bold

    totals = {}
    for k in columns:
        limits = [r["gpu"][k]["limit"] for r in rows if r["gpu"][k]["limit"] is not None]
        totals[k] = (sum(r["gpu"][k]["used"] for r in rows), sum(limits) if limits else None)
    figures = {k: max(width(quota.quota_figure(t, *totals[k])),
                      *(width(quota.quota_figure(t, r["gpu"][k]["used"], r["gpu"][k]["limit"])) for r in rows))
               for k in columns}  # fmt: skip

    def table(bar):
        g = Grid(t, ["TEAM", "QOS", *[_type_label("" if k == quota.ANY else k) for k in columns]],
                 align=["l", "l", *["l"] * len(columns)])  # fmt: skip
        for r in rows:
            g.row([(r["team"], "text"), (r["qos"], "sub")]
                  + [quota.quota_cell(t, r["gpu"][k]["used"], r["gpu"][k]["limit"], bar, figures[k])
                     for k in columns])  # fmt: skip
        g.rule()
        g.row([("total", s), ("", s)] + [quota.quota_cell(t, *totals[k], bar, figures[k]) for k in columns])
        return g

    bar = BAR
    g = table(bar)
    while g.total() > t.cols and bar >= BAR_MIN:
        bar = bar - 1 if bar > BAR_MIN else 0
        g = table(bar)
    return g.render("Teams", [("high QoS quota in use", "sub")]) + "\n"


def show_why(t, model, detail=False):
    """Why jobs wait, as a tree: family, then Slurm's code, then (-d) the partition and
    user behind it, with Slurm's own words for a code in a last column. Nothing is
    written between the rows, so the tree and the figures stay unbroken; what a family
    means is in `sq --help`."""
    rows = model["why"]
    if not rows:
        return t.section("Why", 40, [("nothing pending", "faint")]) + "\n"
    gl, has_gres = model["gres"].upper(), model["has_gres"]
    figures = ("jobs", "nodes", "cpu") + (("gres",) if has_gres else ())

    def total(items):
        return {k: sum(i[k] for i in items) for k in ("jobs", "nodes", "cpu", "gres")}

    def weight(item):
        return (-item[1]["gres"], -item[1]["nodes"], -item[1]["jobs"], item[0])

    families = {}
    for r in rows:
        families.setdefault(r["family"], []).append(r)

    def grid(detail_width):
        heads = (
            ["REASON"] + (["USER"] if detail else []) + ["JOBS", "NODES", "CPU"] + ([gl] if has_gres else [])
        )
        heads += ["DETAIL"] if detail_width else []
        g = Grid(t, heads, align=["l"] + (["l"] if detail else []) + ["r"] * len(figures) + ["l"],
                 maxw=([34, 16] if detail else [34]) + [0] * len(figures) + [detail_width])  # fmt: skip

        def row(prefix, label, label_style, figs, num_style, user="", user_style="", note=""):
            cells = [(label, label_style)] + ([(user, user_style)] if detail else [])
            cells += [(str(figs[k]), num_style if figs[k] else "faint") for k in figures]
            if detail_width:
                cells.append((note, "faint"))
            g.row(
                cells, prefix=prefix, gutter=(t.g["self"], "self") if user and user == model["mine"] else ""
            )

        for fam, fam_figs in sorted(((f, total(rs)) for f, rs in families.items()), key=weight):
            style = REASON_ROLE.get(fam, "sub")
            row("", vocab.REASON_TITLE[fam], t.c[style] + t.bold, fam_figs, t.c["text"] + t.bold)
            codes = {}
            for r in families[fam]:
                codes.setdefault(r["code"], []).append(r)
            code_list = sorted(((c, total(rs)) for c, rs in codes.items()), key=weight)
            for i, (code, figs) in enumerate(code_list):
                last = i == len(code_list) - 1
                row(t.g["end"] if last else t.g["tee"], code, style, figs, "text",
                    note=model["why_details"].get(code, ""))  # fmt: skip
                if not detail:
                    continue
                leaves = sorted(((f"{r['partition']}\x00{r['user']}", r) for r in codes[code]), key=weight)
                for k, (_, leaf) in enumerate(leaves):
                    tee = t.g["end"] if k == len(leaves) - 1 else t.g["tee"]
                    own = leaf["user"] == model["mine"]
                    row((t.g["gap"] if last else t.g["pipe"]) + tee, leaf["partition"], "sub", leaf, "sub",
                        leaf["user"], t.c["self"] + t.bold if own else "text")  # fmt: skip
        g.rule()
        s = t.c["sub"] + t.bold
        row("", "total", s, total(rows), s)
        return g

    # Slurm's own words for a code (Reserved for maintenance) take what the window has
    # left, and only when Slurm gave some.
    width = 0
    if any(model["why_details"].get(r["code"]) for r in rows):
        width = max(0, t.cols - grid(0).total() - 1)
        width = width if width >= 12 else 0
    sums = total(rows)
    tally = [(f"{sums['jobs']} job{'s' * (sums['jobs'] != 1)} waiting", "warn")]
    if has_gres and sums["gres"]:
        tally.append((f"{sums['gres']} {model['gres']} requested", "sub"))
    return grid(width).render("Why", tally) + "\n"


GPU_ROLE = {"free": "ok", "used": "sub", "off": "hot", vocab.OUTSIDE_SLURM: "warn"}


def _outside_users(live):
    """The people with a process on a GPU outside any Slurm job, largest first, once each."""
    return list(dict.fromkeys(p["user"] for p in live["outside"] if p["user"]))


def _temperature_role(temp, slowdown):
    """How near a GPU runs to the temperature its clocks slow down at: hot within
    TEMP_HOT degrees, crit within TEMP_CRIT; without that figure, by TEMP_FALLBACK."""
    if temp is None:
        return "faint"
    margin = (slowdown or TEMP_FALLBACK) - temp
    return "crit" if margin <= TEMP_CRIT else ("hot" if margin <= TEMP_HOT else "sub")


def _live_cells(t, live, barw, named):
    """The cells UTIL, MEM, TEMP, POWER and OUTSIDE_SLURM of one GPU's live figures,
    with bars of BARW columns (none at 0); NAMED: OUTSIDE_SLURM names each process's
    user, which USER does not already say alone."""
    busy, mem, cap, power, temp, slowdown = (live.get(k) for k in gpu_live.FIGURES)
    pct = round(100 * busy) if busy is not None else None
    role = "faint" if not pct else ("ok" if pct >= 50 else "sub")
    util = [("-" if pct is None else f"{pct}%", role)]
    if barw:
        util = [(f"{util[0][0]:>4}", role), (" ", "")] + t.bar_pieces(
            pct or 0, 100 if pct is not None else 0, barw, role
        )
    used = render.size(mem) if mem is not None else "-"
    memory = [(f"{used}/{render.size(cap)}" if cap else used, t.load(mem or 0, cap) if cap else "sub")]
    if barw:
        memory += [(" ", "")] + t.bar_pieces(int(mem or 0), int(cap or 0), barw)
    degree = "C" if t.ascii else "\u00b0C"
    outside = ", ".join(
        f"{p['user'] + ' ' if named else ''}{p['process']} {render.size(p['bytes'])}".strip()
        for p in live["outside"]
    )
    return [
        util,
        memory,
        ("-" if temp is None else f"{temp:.0f}{degree}", _temperature_role(temp, slowdown)),
        ("-" if power is None else f"{power:.0f}W", "muted"),
        (outside, "warn" if outside else "text"),
    ]


def _watts(total):
    return f"{total / 1000:.1f} kW" if total >= 1000 else f"{total:.0f} W"


def show_gpus(t, model, detail=False):
    """Each GPU of each node the filters leave: its index and type, whether it is free,
    who holds it with which job and for how long (sq --view gpus); where the monitoring
    stack answers, what it does now (UTIL, MEM, TEMP, POWER) and who runs on it outside
    any Slurm job: USER names them on a GPU no job holds, OUTSIDE_SLURM each process
    and its memory."""
    sel = model["node_filter"]
    by_node = {r["name"]: r for r in model["nodes"]}
    rows = [g for g in model["gpus"] if sel.node(by_node[g["node"]])]
    if not rows:
        return t.note([(f"No node here has a {model['gres']}.", "faint")]) + "\n"
    nodes = len({g["node"] for g in rows})
    live = model.get("live_read") is True
    headers = ["NODE", model["gres"].upper(), "TYPE", "STATE", "USER", "JOB", "TIME"]
    align = ["l", "r", "l", "l", "l", "l", "r"]
    if live:
        headers += ["UTIL", "MEM", "TEMP", "POWER", vocab.OUTSIDE_SLURM.upper()]
        align += ["l", "l", "r", "r", "l"]

    def grid(barw):
        g = Grid(t, headers, align=align, maxw=[NAME_MAX], wrap=(len(headers) - 1,) if live else ())
        last = None
        for r in rows:
            if last is not None and r["node"] != last:
                g.rule()
            node = by_node[r["node"]]
            state = r["state"] if r["state"] != "off" else (node["state"] if detail else node["class"])
            outside = _outside_users(r["live"]) if live else []
            if r["user"]:
                who = (r["user"], t.c["node"] + t.bold if r["mine"] else "text")
            elif outside:
                who = (",".join(outside), t.c["warn"] + t.bold if r["mine"] else "warn")
            else:
                who = ("?" if r["state"] == "used" else "", "text")
            cells = [
                (r["node"] if r["node"] != last else "", "node"), (str(r["index"]), "sub"), (r["type"] or "-", "sub"),
                (state, GPU_ROLE[r["state"]]), who,
                (r["job"], "sub"), (render.duration(r["elapsed"]) if r["elapsed"] else "", "muted"),
            ]  # fmt: skip
            if live:
                cells += _live_cells(t, r["live"], barw, named=bool(r["user"]) or len(outside) > 1)
            g.row(cells, gutter=(t.g["self"], "self") if r["mine"] else "")
            last = r["node"]
        return g

    barw = 0
    if live:
        g = grid(0)
        widths = g.widths()
        room = t.cols - g.total() + widths[-1] - min(widths[-1], OUTSIDE_ROOM)
        barw = min(GPU_BAR, room // 2 - 1)
        barw = barw if barw >= BAR_MIN else 0
    free = sum(1 for r in rows if r["state"] == "free")
    outside = sum(1 for r in rows if r["state"] == vocab.OUTSIDE_SLURM)
    tally = [(f"{nodes} node{'s' * (nodes != 1)}", "sub"), (f"{len(rows)} {model['gres']}s", "sub"),
             (f"{free} free", "ok" if free else "faint")]  # fmt: skip
    if outside:
        tally.append((f"{outside} {vocab.OUTSIDE_SLURM}", "warn"))
    if live:
        busy = [
            r["live"]["busy"]
            for r in rows
            if r["state"] in ("used", vocab.OUTSIDE_SLURM) and r["live"]["busy"] is not None
        ]
        if busy:
            tally.append((f"in use {round(100 * sum(busy) / len(busy))}% busy", "sub"))
        power = [r["live"]["power"] for r in rows if r["live"]["power"] is not None]
        if power:
            tally.append((_watts(sum(power)), "muted"))
    if model.get("live_read") not in (True, None):
        tally.append((f"no live figures: {model['live_read']}", "faint"))
    return grid(barw).render("Resources", tally) + "\n"


def show_resources(t, model, view="grouped", split=False, detail=False, cpu_nodes=True):
    if not model["nodes"]:
        return t.note([("No node data (run on a Slurm client with scontrol access).", "warn")]) + "\n"
    if view == "gpus":
        return show_gpus(t, model, detail)
    rows = resource_rows(model, view, split, t.g, cpu_nodes)
    gl, has_gres = model["gres"].upper(), model["has_gres"]
    real = [r for p, r in (x for x in rows if x)]

    def gib(mib):
        return (mib + 512) // 1024

    widths = {
        "cpu": (max(len(str(r["cpu_used"])) for r in real), max(len(str(r["cpu_total"])) for r in real)),
        "mem": (
            max(len(str(gib(r["mem_used"]))) for r in real),
            max(len(f"{gib(r['mem_total'])}G") for r in real),
        ),
        "gres": (max(len(str(r["gres_used"])) for r in real), max(len(str(r["gres_total"])) for r in real)),
    }

    def figure(used, total, key, unit, barw):
        uw, tw = widths[key]
        pieces = [(f"{used:>{uw}}", t.load(used, total)), (f"/{f'{total}{unit}':<{tw}}", "muted")]
        return pieces + ([(" ", "")] + t.bar_pieces(used, total, barw) if barw else [])

    def count(n, style):
        return ("", "") if n is None else (str(n), style if n else "faint")

    def grid(barw):
        # Who and state, then Slurm's TRES order: nodes (idle, off), CPUs, memory, GPUs and
        # the free ones as their breakdown: on a cluster with GPUs, the GPUs a new job may
        # take and the CPUs a new job without GPUs may (FREE CPU leaves out the cores a node
        # keeps for GPU jobs).
        free = [gl, "CPU"] if has_gres else ["FREE"]
        heads = ["NAME", "STATE", "IDLE", "OFF", "CPU", "MEMORY"] + ([gl] if has_gres else []) + free
        groups = [("FREE", len(heads) - 2, len(heads) - 1)] if has_gres else []
        g = Grid(t, heads, align=["l", "l", "r", "r", "l", "l"] + (["l"] if has_gres else []) + ["r"] * len(free),
                 maxw=[NAME_MAX, STATE_MAX], groups=groups)  # fmt: skip
        for item in rows:
            if item is None:
                g.rule()
                continue
            prefix, r = item
            kind = r["kind"]
            name_style = {"cluster": t.c["text"] + t.bold, "family": t.c["part"] + t.bold}.get(kind)
            if kind == "part":
                name_style = "part" if prefix else t.c["part"] + t.bold
            elif kind == "node":
                name_style = t.c["node"] + t.bold if r.get("mine") else "node"
            state = r["state"] if detail else r["class"]
            cells = [(r["name"], name_style), (state, NODE_ROLE.get(r["class"], "sub")),
                     count(r["idle"], "ok"), count(r["off"], "hot"),
                     figure(r["cpu_used"], r["cpu_total"], "cpu", "", barw),
                     figure(gib(r["mem_used"]), gib(r["mem_total"]), "mem", "G", barw)]  # fmt: skip
            if has_gres:
                cells.append(figure(r["gres_used"], r["gres_total"], "gres", "", barw))
            if has_gres:
                cells.append(count(r["free_gres"], "ok"))
            cells.append(count(r["free_cpu"], "ok"))
            g.row(cells, prefix=prefix, gutter=(t.g["self"], "self") if r.get("mine") else "")
        return g

    nbars = 3 if has_gres else 2
    fixed = grid(0).total()
    barw = min(BAR, (t.cols - fixed) // nbars - 1)
    barw = barw if barw >= BAR_MIN else 0
    c = model["pools"]["cluster"]
    occ = (c["occupancy"] // c["nodes"] + 5) // 10 if c["nodes"] else 0
    tally = [(f"{len(model['nodes'])} node{'s' * (len(model['nodes']) != 1)}", "sub")]
    if c["off"]:
        tally.append((f"{c['off']} off", "hot"))
    tally.append((f"{occ}% in use", "sub"))
    out = ""
    if model["gres_pinned"] and not has_gres:
        out = (
            "  "
            + t.paint("warn", f"no node advertises gres/{model['gres']}; FREE counts CPUs alone.")
            + "\n\n"
        )
    return out + grid(barw).render("Resources", tally) + "\n"


def privacy_note(t, model):
    """Every allocated core and GRES belongs to some job. When the visible jobs hold far
    less, Slurm is hiding the rest (PrivateData=jobs) and job-derived figures are partial."""
    c, short = model["pools"]["cluster"], []
    if model["has_gres"] and c["gres_used"] and 100 * model["held_gres"] < 95 * c["gres_used"]:
        short.append(f"{model['held_gres']} of {c['gres_used']} allocated {model['gres']}")
    if c["cpu_used"] and 100 * model["held_cpu"] < 95 * c["cpu_used"]:
        short.append(f"{model['held_cpu']} of {c['cpu_used']} allocated cpu")
    if not short:
        return ""
    return (
        "  "
        + t.paint("hot", f"! only {' and '.join(short)} belong to jobs you can see (PrivateData);")
        + "\n"
        "    "
        + t.paint("hot", "USERS, WHY and shared pools (counted from jobs) are partial; node figures are not.")
        + "\n\n"
    )


def show(t, model, args):
    parts = []
    if args.queue != "none":
        parts.append(
            show_jobs(t, model, args.group, args.detail, args.queue, args.start, args.sort, args.array)
        )
    if args.users:
        parts.append(show_users(t, model, args.teams))
        if args.teams:
            parts.append(show_teams(t, model))
    if args.why:
        parts.append(show_why(t, model, args.detail))
    if args.resources:
        parts.append(show_resources(t, model, args.view, args.split, args.detail, args.cpu_nodes))
    if args.users or args.why or args.resources:
        parts.append(privacy_note(t, model))
    return "\n".join(p for p in parts if p)


def to_json(model, args):
    """The model as JSON: the tables' figures, and the resource tree in full."""
    plain = dict.fromkeys(("end", "tee", "gap", "pipe"), "")
    resources = [item[1] for item in resource_rows(model, "grouped", True, plain, again=True) if item]
    return {
        "cluster": model["cluster"], "gres": model["gres"],
        "jobs": model["jobs"], "users": model["users"], "gpu_types": model["gpu_types"], "teams": model["teams"],
        "pending": model["why"], "gpus": model["gpus"], "live_read": model.get("live_read"),
        "resources": [{k: v for k, v in r.items() if k not in ("occupancy", "partitions")} for r in resources],
    }  # fmt: skip


# --- Running ------------------------------------------------------------------------


QOS_TTL = 60  # how long a watch reuses an accounting read (sacctmgr asks slurmdbd)
CONFIG_TTL = 3600  # and slurm.conf, which changes with a deploy
_cache = {}


def _accounting(kind, watching, ttl=QOS_TTL, cluster=""):
    """Slurm's KIND (qos, associations: for the USERS view's high/low split and each
    person's team; config: for the CPUs a pending job will get; clusters: the others -a
    shows) of CLUSTER (slurm.load's); None when it does not answer (the view goes
    without). A watch reads it again every TTL seconds, not at every redraw."""
    hit = _cache.get((kind, cluster))
    if watching and hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        data = slurm.served() if kind == "clusters" else slurm.load(kind, cluster=cluster)
    except slurm.Error:  # no sacctmgr here, or slurmdbd away: the view goes without
        return None
    _cache[(kind, cluster)] = (time.time(), data)
    return data


def snapshot(args, cluster=""):
    """One consistent read: three controller calls; slurm.conf, read once a watch, for the
    CPUs pending jobs will get; the QoS for the USERS view, and the associations for its
    teams. CLUSTER: another cluster of the accounting database (slurm.load's), its live
    GPU figures from the monitoring stack that watches it (prometheus_of)."""
    nodes, parts, jobs = (slurm.load(k, cluster=cluster) for k in ("nodes", "partitions", "jobs"))
    watching = bool(args.interval)
    wanted = args.users or args.json
    qos = _accounting("qos", watching) if wanted else None
    assoc = (
        _accounting("associations", watching, cluster=cluster)
        if (args.teams and args.users or args.json) and qos
        else None
    )
    config = _accounting("config", watching, CONFIG_TTL, cluster)
    me = cli.me()
    sel = Filters(me if args.me else "", args.user, args.partition, args.nodelist, args.states, args.jobs,
                  args.account, args.qos, args.name)  # fmt: skip
    live, live_read = None, None
    if args.json or (args.resources and args.view == "gpus"):
        live, live_read = _live(prometheus_of(cluster))
    return build(
        nodes,
        parts,
        jobs,
        sel,
        me,
        args.gres,
        title=cluster or site.info().get("title"),
        qos_data=qos,
        assoc_data=assoc,
        groups=reader_groups(args.all),
        config=config,
        live=live,
        live_read=live_read,
        pool_order=args.pool_order,
    )


def prometheus_of(cluster=""):
    """The URL of the Prometheus that watches CLUSTER (the site facts' clusters), this
    cluster's (prometheus_url) for ''; '' where the site names none."""
    if not cluster:
        return site.info().get("prometheus_url") or ""
    listed = (c for c in site.info().get("clusters") or () if c.get("name") == cluster)
    return next((c.get("prometheus_url") or "" for c in listed), "")


def in_order(local, served):
    """The clusters -a shows: SERVED (the accounting database's) and LOCAL, this one, in
    the site's order (the site facts' clusters: as every list has their servers),
    any the site does not list after them by name."""
    names = {*served, local}
    listed = [c.get("name") for c in site.info().get("clusters") or ()]
    first = [n for n in dict.fromkeys(listed) if n in names]
    return first + sorted(names - set(first))


def _live(url):
    """(what each GPU does now, True) from the monitoring stack at URL (cluster_tools.
    gpu_live); (None, why) where it does not answer, (None, None) where the cluster has
    none: the GPU view goes without those columns, saying why."""
    api = gpu_live.api_for(url)
    if api is None:  # a cluster without monitoring: Slurm's columns alone, nothing to say
        return None, None
    try:
        return gpu_live.read(api), True
    except gpu_live.Error as e:
        return None, str(e)


def every(args, model):
    """[(name, model or the error it was not read for)] of each cluster -a shows, MODEL's
    (this one's) among them, in_order: the accounting database's that a controller serves,
    a failing one not failing the rest. Without -a, MODEL's alone."""
    if not args.all:
        return [(model["cluster"], model)]
    out = []
    for name in in_order(model["cluster"], _accounting("clusters", bool(args.interval), CONFIG_TTL) or ()):
        if name == model["cluster"]:
            out.append((name, model))
            continue
        try:
            out.append((name, snapshot(args, name)))
        except slurm.Error as e:
            out.append((name, e))
    return out


def frame(theme, args):
    """The text of one read; with other clusters (-a), each one's in the site's order
    (in_order), under a heading that names it, each the same parts and columns."""
    model = snapshot(args)
    shown = every(args, model)
    parts = []
    for name, one in shown:
        failed = isinstance(one, slurm.Error)
        body = theme.note([(str(one), "crit")]) + "\n" if failed else show(theme, one, args)
        parts.append(_cluster_part(theme, name, body) if len(shown) > 1 else body)
    # A blank line more between clusters than between the parts of one.
    text = ("\n\n" if len(shown) > 1 else "\n").join(parts)
    # No nodes: Slurm's answer held nothing to show (no scontrol access here).
    return text, UNKNOWN if not model["nodes"] else OK


def _cluster_part(theme, name, body):
    return theme.banner(f"Cluster {name}", theme.cols) + "\n\n" + body


def watch(theme, args):
    """Redraw every interval; back off while Slurm fails or does not answer, so a
    struggling or throttling slurmctld is not asked again at full rate."""
    wait, going = args.interval, True
    try:
        with Live() as live:
            while going:
                if live.screen and not args.wide:
                    theme.cols = shutil.get_terminal_size((theme.cols, 24)).columns
                try:
                    text, _ = frame(theme, args)
                    wait, pace = args.interval, f"every {args.interval}s"
                except slurm.Missing:
                    raise  # it will not appear by waiting
                except slurm.Error as e:  # a failing, silent or garbled reply may pass
                    text = theme.note([(str(e), "crit")]) + "\n"
                    wait = max(args.interval, min(wait * 2, MAX_BACKOFF))  # never sooner than asked
                    pace = theme.paint("warn", f"Slurm read failed, next try in {wait}s")
                going = live.show(text, f"{time.strftime('%H:%M:%S')}, {pace}", wait)
    except KeyboardInterrupt:
        pass
    return OK


def main(argv=None):
    def body():
        args, theme = COMMAND.parse(argv)
        if args.interval and not args.json:
            return watch(theme, args)
        if args.json:
            model = snapshot(args)
            data = to_json(model, args)
            if args.all:
                data["other_clusters"] = [
                    {"cluster": name, "error": str(m)} if isinstance(m, slurm.Error) else to_json(m, args)
                    for name, m in every(args, model)
                    if m is not model
                ]
            json.dump(data, sys.stdout, indent=1, default=str)
            sys.stdout.write("\n")
            return OK if model["nodes"] else UNKNOWN
        text, rc = frame(theme, args)
        sys.stdout.write(text)
        return rc

    return run_main("sq", body)


if __name__ == "__main__":
    sys.exit(main())
