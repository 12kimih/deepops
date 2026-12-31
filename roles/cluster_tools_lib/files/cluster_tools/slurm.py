"""Reading Slurm: the one place the cluster's tools talk to it.

Slurm is read through its JSON output only. Free text such as a job name is a plain
value there, so it can never pose as another field, which every text parser of
`scontrol -o` has had to defend against. The JSON is read with plain `--json`, the
newest parser of the installed Slurm: a pinned data_parser version is dropped a few
releases later. So fields are read defensively, and the tests keep a fixture per
Slurm release. Binaries come from PATH, never a fixed prefix.

Python 3.9 or newer, standard library only.
"""

import json
import math
import os
import re
import socket
import sys
import time
from collections import defaultdict

from . import proc, site, sizes, vocab
from .render import printable
from .exits import CannotRun, NoAnswer


# A throttled RPC does not fail: the client library sleeps and retries it for ever,
# printing nothing below -v. Every call is therefore bounded, and running out of time
# is reported as what it most likely is. $CLUSTER_TOOLS_TIMEOUT, shared with the shell
# library, overrides the bound; a value that is not a positive number of seconds is
# named and ignored, so a typo never stops every command.
DEFAULT_TIMEOUT = 20


def _timeout(raw):
    try:
        seconds = int(raw) if raw else DEFAULT_TIMEOUT
    except ValueError:
        seconds = 0
    if seconds > 0:
        return seconds
    print(f"$CLUSTER_TOOLS_TIMEOUT={raw!r} is not a positive number of seconds; using {DEFAULT_TIMEOUT}",
          file=sys.stderr)  # fmt: skip
    return DEFAULT_TIMEOUT


TIMEOUT = _timeout(os.environ.get("CLUSTER_TOOLS_TIMEOUT"))


class Error(NoAnswer):
    """A Slurm read that did not give an answer. str() is one line on why. Everything
    this module raises about Slurm is one of these, so a caller catches Slurm's failures
    and nothing else: a file error or a bug of its own is never reported as Slurm's."""


class Missing(CannotRun, Error):
    """The Slurm client is not installed here: no answer, and none by waiting (exit 2)."""


class Failed(Error):
    """The client ran and failed, or did not answer in time."""


class SchemaError(Error):
    """A reply without what the tools rely on: an error inside it, unreadable JSON, or a
    release that renamed something."""


class NotOneJob(Error):
    """A job id that does not lead to exactly one job to act on."""


def run(*cmd):
    """stdout of a Slurm client command; Missing, or Failed when it fails or has not
    answered within TIMEOUT seconds. An array's task list comes whole: the client cuts it to
    64 bytes by default, and every count of the tasks came out short (scontrol(1),
    SLURM_BITSTR_LEN)."""
    env = {**os.environ, "SLURM_BITSTR_LEN": "0"}
    try:
        return proc.run(cmd, timeout=TIMEOUT, capture_output=True, text=True, env=env).stdout
    except FileNotFoundError:
        raise Missing(f"{cmd[0]} not found; run this on a Slurm client.") from None
    except (proc.CalledProcessError, proc.TimeoutExpired) as e:
        raise Failed(f"{cmd[0]}: {failure(e)}") from None


def step(*cmd, timeout):
    """(returncode, stdout, stderr) of a long Slurm call whose exit status is its own
    result to read (srun of a job step), bounded by TIMEOUT seconds; never raises: a
    timeout is 124, a missing client 127 (proc.outcome)."""
    return proc.outcome(cmd, timeout=timeout)


def failure(error):
    """One line on why a Slurm call failed: Slurm's own first line, or the timeout."""
    if isinstance(error, proc.TimeoutExpired):
        return f"no answer in {TIMEOUT} s (slurmctld slow, or rate limiting your requests)"
    text = (error.stderr or "").strip()
    return text.splitlines()[0] if text else f"{error.cmd[0]} exited with status {error.returncode}"


# How often one program may ask Slurm the same question, in seconds: what `sq -i` takes at
# the least, how old an answer the host's share gives (cluster_tools_slurm_share_max_age)
# and past what the login-load rule ends a loop (cluster_tools.login_load). One figure, so
# no rule ends what another offers.
ASK_SECONDS = 2

# --- What the tools read --------------------------------------------------------
# Every Slurm read the tools make, and the fields they rely on in it. One list, so a
# Slurm upgrade is checked in one place: a release that renames a field fails load() with
# that field's name, never with figures quietly read as zero, and tests check every
# fixture (one per Slurm release) against the same list.

# Every partition and every job (--all): without it scontrol leaves out the partitions
# that are Hidden or closed to the caller's groups and every job in them (scontrol(1)
# -a), so a job running in an administrators' hidden partition held its nodes unseen,
# and anything judging processes against the jobs took its for no job's.
QUERIES = {
    "nodes": (("scontrol", "--all", "--json", "show", "nodes"), "nodes"),
    "partitions": (("scontrol", "--all", "--json", "show", "partitions"), "partitions"),
    "jobs": (("scontrol", "--all", "--json", "show", "jobs"), "jobs"),
    "jobs_detail": (("scontrol", "--all", "-d", "--json", "show", "jobs"), "jobs"),
    # Those of every partition and person, begun or to begin (--all).
    "reservations": (("scontrol", "--all", "--json", "show", "reservations"), "reservations"),
    "qos": (("sacctmgr", "--json", "show", "qos"), "qos"),
    # slurm.conf as slurmctld holds it: one record, not a list.
    "config": (("scontrol", "--json", "show", "config"), "slurm_conf"),
    "associations": (("sacctmgr", "--json", "show", "assoc"), "associations"),
    # The database keeps every cluster's associations; parse() keeps this cluster's
    # (LOCAL_CLUSTER), so a renamed cluster's old grants never read as current.
    # Running and finished jobs from the accounting database, of every cluster it holds:
    # a renamed cluster's history stays under its old name (slurm-cluster-rename.yml).
    # The job ids follow -j; each record names its cluster.
    "accounting": (("sacct", "--json", "--clusters=all", "-j"), "jobs"),
    # Every run of every job that ran within a time window (-S/-E follow): --allocations
    # for the jobs alone, without their steps, and --duplicates for each run of a job
    # requeued, which held its resources for its own time (cluster_tools.usage_bill).
    "usage": (("sacct", "--json", "--clusters=all", "--allusers", "--allocations", "--duplicates"), "jobs"),
    # The clusters the accounting database holds: those a controller serves now are the
    # ones a read can name (load's CLUSTER; a renamed cluster's old name keeps its
    # history and no controller).
    "clusters": (("sacctmgr", "--json", "show", "clusters"), "clusters"),
}
# Kinds whose records name a cluster and mean the one the reply comes from (its meta).
LOCAL_CLUSTER = {"associations"}
_JOB_FIELDS = (
    "job_id",
    "name",
    "user_name",
    "account",
    "partition",
    "qos",
    "job_state",
    "state_reason",
    "state_description",
    "nodes",
    "node_count",
    "cpus",
    "tres_req_str",
    "tres_alloc_str",
    "tres_per_node",
    "array_job_id",
    "array_task_id",
    "array_task_string",
    "het_job_id",
    "het_job_offset",
    "time_limit",
    "start_time",
    "submit_time",
    "priority",
    "tasks",
    "cpus_per_task",
    "cpus_per_tres",
    "memory_per_cpu",
    "licenses",
    "job_resources",
    "end_time",
    "suspend_time",
    "admin_comment",
)
FIELDS = {
    "nodes": (
        "name",
        "state",
        "partitions",
        "cpus",
        "alloc_cpus",
        "effective_cpus",
        "real_memory",
        "alloc_memory",
        "specialized_memory",
        "threads",
        "res_cores_per_gpu",
        "gpu_spec",
        "gres",
        "tres",
        "tres_used",
        "reason",
        "reason_set_by_user",
        "reason_changed_at",
        "address",
        "boot_time",
        "reservation",
    ),
    "partitions": ("name", "partition", "nodes", "qos", "maximums"),
    "jobs": _JOB_FIELDS,
    "jobs_detail": (*_JOB_FIELDS, "gres_detail"),
    "reservations": ("name", "node_list", "start_time", "end_time"),
    "qos": ("name", "description", "priority", "preempt", "flags", "limits"),
    "config": ("SelectTypeParameters", "PreemptType", "PreemptMode"),
    "associations": ("cluster", "account", "parent_account", "user", "qos", "default", "is_default"),
    "accounting": (
        "cluster",
        "job_id",
        "user",
        "account",
        "partition",
        "nodes",
        "state",
        "time",
        "array",
        "steps",
        "tres",
    ),
    "usage": ("cluster", "job_id", "user", "account", "partition", "time", "tres", "qos"),
    "clusters": ("name", "controller"),
}


def check(kind, data):
    """DATA, a parsed reply to QUERIES[KIND], or SchemaError naming what is missing. An
    error Slurm reported inside the reply is raised too: it would otherwise leave an
    empty list that reads as an idle cluster."""
    key = QUERIES[kind][1]
    release = ((data.get("meta") or {}).get("slurm") or {}).get("release", "?")
    errors = [e.get("description") or e.get("error") for e in data.get("errors") or []]
    if errors:
        raise SchemaError(f"Slurm {release} reported an error reading {kind}: {errors[0]}")
    records = [data.get(key)] if kind == "config" else data.get(key)
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise SchemaError(
            f"Slurm {release} gave no '{key}' {'object' if kind == 'config' else 'list'} for {kind}; "
            "cluster_tools.slurm.QUERIES needs updating for this release"
        )
    for record in records:
        missing = [f for f in FIELDS[kind] if f not in record]
        if missing:
            raise SchemaError(
                f"Slurm {release} {kind} lack {', '.join(missing)}; "
                "cluster_tools.slurm.FIELDS needs updating for this release"
            )
    return data


def load(kind, *names, cluster=""):
    """Read QUERIES[KIND] from Slurm (only the records NAMES, when given), checked
    against FIELDS[KIND]: through the host's share when it has one for KIND. CLUSTER:
    another cluster of the accounting database (served()), whose controller answers what
    scontrol asks (Slurm's multi-cluster operation, --clusters); the database answers the
    rest for every cluster alike."""
    cmd = QUERIES[kind][0]
    if cluster:
        if cmd[0] == "scontrol":
            cmd = (cmd[0], f"--clusters={cluster}", *cmd[1:])
        return parse(kind, run(*cmd, *names), cluster)
    text = None if names else shared(kind)
    data = parse(kind, run(*cmd, *names) if text is None else text)
    return own_sizes(data) if kind == "nodes" else data


# Where Slurm's own commands find slurm.conf (configless_slurm.html): the build's
# sysconfdir, and the copy slurmd fetched on a configless node.
SLURM_DIR = "/etc/slurm"
SLURMD_COPY = "/run/slurm/conf"


def slurm_conf(slurm_dir=SLURM_DIR, environ=os.environ):
    """The slurm.conf Slurm reads here: SLURM_CONF's, SLURM_DIR's, or slurmd's configless
    copy."""
    if environ.get("SLURM_CONF"):
        return environ["SLURM_CONF"]
    for d in (slurm_dir, SLURMD_COPY):
        if os.path.exists(os.path.join(d, "slurm.conf")):
            return os.path.join(d, "slurm.conf")
    return os.path.join(slurm_dir, "slurm.conf")


def conf_nodes(text):
    """{node: {key in lower case: value}} of the node lines of the slurm.conf TEXT, each over
    the DEFAULT lines before it."""
    out, default = {}, {}
    for line in text.replace("\\\n", " ").splitlines():
        fields = {k.lower(): v for k, sep, v in (w.partition("=") for w in line.split("#")[0].split()) if sep}
        name = fields.pop("nodename", None)
        if name is None:
            continue
        if name.upper() == "DEFAULT":
            default = {**default, **fields}
        else:
            out.update({node: {**default, **fields} for node in hostnames(name)})
    return out


def own_sizes(data, text=None):
    """DATA, a reply of the nodes, with def_cpu_per_gpu and def_mem_per_cpu on each node whose
    slurm.conf line has them (DefCpuPerGPU, DefMemPerCPU: a Slurm built with roles/slurm's
    patch nodedefaults), which scontrol does not show. TEXT: that slurm.conf, by default the
    one Slurm reads here."""
    if text is None:
        try:
            with open(slurm_conf(), encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return data
    own = conf_nodes(text)
    for node in data["nodes"]:
        said = own.get(node["name"], {})
        for field, key in (("def_cpu_per_gpu", "defcpupergpu"), ("def_mem_per_cpu", "defmempercpu")):
            if said.get(key, "").isdigit() and int(said[key]):
                node[field] = int(said[key])
    return data


def once(load=load):
    """LOAD for one answer made of several parts: each kind is read the first time a part asks
    for it, and its failure is as final as its reply, so a database that does not answer is
    waited for once. The parts share the reply and change nothing in it."""
    known = {}

    def read(kind):
        if kind not in known:
            try:
                known[kind] = load(kind), None
            except Exception as e:  # noqa: BLE001 - raised below, each time it is asked for
                known[kind] = None, e
        data, failed = known[kind]
        if failed:
            raise failed
        return data

    return read


def served():
    """The names of the clusters of the accounting database a controller serves now."""
    return sorted(
        (c["name"] for c in load("clusters")["clusters"] if (c["controller"] or {}).get("host")),
        key=site.host_key,
    )


# --- The host's share -------------------------------------------------------------
# The reads that are the same whoever asks (every node, partition and job, --all), made
# once for everyone on the host by cluster_tools.slurm_share at the unix socket
# SHARE_SOCKET (roles/cluster_tools), so people watching `sq` together cost slurmctld
# what one does. Its reply: "ok" and Slurm's JSON, "private" (Slurm shows each person
# their own: each reads Slurm), or "error" and why. $CLUSTER_TOOLS_SLURM_SHARE names
# another socket, empty none (a check keeps its tools off the host's: tests/lib/host_guard).
SHARE_SOCKET = "/run/slurm-share/slurm-share.sock"  # roles/cluster_tools _cluster_tools_share_socket
SHARE_ENV = "CLUSTER_TOOLS_SLURM_SHARE"
SHARED = ("nodes", "partitions", "jobs")


def shared(kind):
    """Slurm's reply to QUERIES[KIND] from the host's share; None where the caller reads
    Slurm itself: KIND is not shared, the host has no share or it cannot be reached (a
    service sandboxed away from it, one systemd stopped starting), or Slurm shows each
    person their own. Failed when the share's read failed or it did not answer in time."""
    path = os.environ.get(SHARE_ENV, SHARE_SOCKET)
    if kind not in SHARED or not path or not os.path.exists(path):
        return None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:  # a sandbox without this kind of socket
        return None
    with sock:
        try:
            sock.settimeout(TIMEOUT)
            sock.connect(path)
        except OSError:
            return None
        # The share reads Slurm within its own TIMEOUT before it answers.
        sock.settimeout(TIMEOUT + 5)
        try:
            sock.sendall(kind.encode() + b"\n")
            reply = b"".join(iter(lambda: sock.recv(1 << 16), b""))
        except OSError as e:
            raise Failed(f"the host's shared Slurm read ({path}): {e}") from None
    head, _, body = reply.partition(b"\n")
    if head == b"ok":
        return body.decode()
    if head == b"private":
        return None
    raise Failed(head.decode(errors="replace").partition(" ")[2] or f"{path}: no answer")


# --- One partition by several names -----------------------------------------------
# A GPU partition CPU-only jobs may use too has twins over the same nodes for those jobs
# alone, one for its nodes whose GPUs' jobs leave the same CPUs, which is its MaxCPUsPerNode
# (plugins/filter/slurm_conf.py slurm_cpu_partitions, which names them by this suffix, a
# number after it from the second on, and lets no site use it). Slurm needs them all; people
# know one, and so does every tool: parse() reads a twin as its partition.
TWIN = ".cpu"


def twin_name(name, place):
    """The name of partition NAME's twin at PLACE, from 1."""
    return f"{name}{TWIN}{place if place > 1 else ''}"


def twin_of(name):
    """The partition NAME is a twin of by its name; None for no twin's name."""
    own, suffix, number = (name or "").rpartition(TWIN)
    return own if suffix and (not number or (number.isascii() and number.isdigit())) else None


def own_partition(name, renamed=None):
    """The partition people know of a partition or its twin, by the name it has now: RENAMED,
    {old: new}, by default the site's (slurm_partitions_renamed). Of a comma-separated list,
    each once."""
    if renamed is None:
        renamed = site.info().get("partitions_renamed") or {}
    names = (n if (own := twin_of(n)) is None else own for n in (name or "").split(","))
    return ",".join(dict.fromkeys(renamed.get(n, n) for n in names))


def _one_pool(kind, data):
    """DATA's records with each twin under its partition's name: a job's partitions, a
    node's, and of the partitions the twins themselves left out, each kept in its partition's
    maximums as one of cpu_jobs: its name, its nodes and the CPUs it lets jobs have on each.
    So with a partition the site renamed or merged into another, which Slurm keeps, closed,
    until its last job ends and its accounting for good: its records are the other's."""
    records = data[QUERIES[kind][1]]
    renamed = site.info().get("partitions_renamed") or {}
    if kind == "partitions":
        by_name = {p["name"]: p for p in records}
        twins = [p for p in records if twin_of(p["name"]) in by_name]
        for twin in twins:
            of, nodes = by_name[twin_of(twin["name"])], twin["nodes"] or {}
            limit = {
                "partition": twin["name"],
                "nodes": nodes.get("configured") or "",
                "total": nodes.get("total") or 0,
                "per_node": num((twin["maximums"] or {}).get("cpus_per_node")),
            }
            most = of["maximums"] or {}
            of["maximums"] = {**most, "cpu_jobs": [*(most.get("cpu_jobs") or []), limit]}
        gone = [p for p in records if renamed.get(p["name"], p["name"]) in by_name.keys() - {p["name"]}]
        data["partitions"] = [p for p in records if p not in twins and p not in gone]
    elif kind == "nodes":
        for n in records:
            n["partitions"] = list(dict.fromkeys(own_partition(p, renamed) for p in n["partitions"] or []))
    elif kind in ("jobs", "jobs_detail", "accounting", "usage"):
        for j in records:
            j["partition"] = own_partition(j["partition"], renamed)
    return data


def cpu_twins(partition):
    """The twins of PARTITION, a record of that query, that limit what jobs without GPUs hold
    on a node (_one_pool)."""
    return [t for t in (partition.get("maximums") or {}).get("cpu_jobs") or [] if t["per_node"] is not None]


def cpu_jobs_limits(partitions, nodes=()):
    """{node: the CPUs jobs without GPUs may hold there} of the nodes one of PARTITIONS, the
    records of that query, limits, or that NODES, load's, say themselves (def_cpu_per_gpu): the
    least where several do."""
    out = {
        n["name"]: max((num(n["effective_cpus"]) or 0) - node_gpu_cores(n) * (num(n["threads"]) or 1), 0)
        for n in nodes
        if n.get("def_cpu_per_gpu")
    }
    for partition in partitions:
        for twin in cpu_twins(partition):
            for node in hostnames(twin["nodes"]):
                out[node] = min(out.get(node, twin["per_node"]), twin["per_node"])
    return out


def parse(kind, text, cluster=""):
    """TEXT, Slurm's reply to QUERIES[KIND], parsed, made printable and checked, each
    partition's twin under its name (_one_pool): what load() does with the reply, for a
    caller that runs the command itself. CLUSTER: the cluster the reply is for, where not
    the one it comes from (load's)."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise SchemaError(f"{QUERIES[kind][0][0]}: unreadable JSON for {kind}: {e}") from None
    if not isinstance(data, dict):
        raise SchemaError(f"{QUERIES[kind][0][0]}: the reply for {kind} is not a JSON object")
    data = check(kind, printable(data))
    if kind in LOCAL_CLUSTER:
        key, here = QUERIES[kind][1], cluster or cluster_name(data)
        data[key] = [r for r in data[key] if r["cluster"] == here]
    return _one_pool(kind, data)


def cluster_name(data):
    """The cluster name any Slurm JSON reply carries in its meta block, or ""."""
    return ((data.get("meta") or {}).get("slurm") or {}).get("cluster") or ""


def num(value):
    """A Slurm JSON number: a {"set", "infinite", "number"} object or a plain int.
    Unset and infinite are None."""
    if isinstance(value, dict):
        return value.get("number") if value.get("set") and not value.get("infinite") else None
    return value


def job_ends(jobs):
    """{node: when the last of the JOBS that hold it (vocab.job_holds) ends, by their time
    limits}; inf for a job with no end. A node without a job is not in it."""
    out = {}
    for job in jobs:
        if not vocab.job_holds(job["job_state"]):
            continue
        end = num(job.get("end_time")) or math.inf
        for node in hostnames(job["nodes"]):
            out[node] = max(out.get(node, 0), end)
    return out


def seconds(value):
    """A Slurm JSON CPU time ({"seconds", "microseconds"}) in seconds. The microseconds
    may exceed a second (sacct sums them per step), so they are added, not appended."""
    value = value or {}
    return (value.get("seconds") or 0) + (value.get("microseconds") or 0) / 1e6


# --- Host lists -----------------------------------------------------------------


def expand_ranges(spec):
    """'0-2,5' -> [0, 1, 2, 5]; ValueError for anything else."""
    out = []
    for part in spec.split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"not an index range: {spec!r}")
        out.extend(range(int(m.group(1)), int(m.group(2) or m.group(1)) + 1))
    return out


_BRACKET = re.compile(r"([^\[]*)\[([^\]]*)\](.*)")
_RANGE = re.compile(r"(\d+)-(\d+)")


def _expand(token):
    m = _BRACKET.fullmatch(token)
    if not m:
        return [token] if token else []
    prefix, spec, suffix = m.groups()
    names = []
    for part in spec.split(","):
        r = _RANGE.fullmatch(part)
        if r:
            lo, hi = r.groups()
            for i in range(int(lo), int(hi) + 1):
                names.extend(_expand(f"{prefix}{i:0{len(lo)}d}{suffix}"))
        elif part:
            names.extend(_expand(prefix + part + suffix))
    return names


def hostnames(nodelist):
    """Expand a Slurm host list ('gpu[1,3-5],rack[1-2]-n[01-02]') into names, keeping
    zero padding. In process: a call to `scontrol show hostnames` per job would
    dominate the run time of anything that walks the job list."""
    if not nodelist or nodelist == "(null)" or nodelist.startswith("None"):
        return []
    names, token, depth = [], "", 0
    for c in nodelist:
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == "," and depth == 0:
            names.extend(_expand(token))
            token = ""
            continue
        token += c
    names.extend(_expand(token))
    return names


_NUMBERED = re.compile(r"(.*?)(\d+)(\D*)")


def hostlist(names, key=site.host_key):
    """NAMES as one short host list, the inverse of hostnames(): ['gpu1', 'gpu2', 'gpu3',
    'gpu5', 'master'] -> 'gpu[1-3,5],master'. Names that differ only in their last number
    share a bracket, zero padding kept (n08, n09, n10 -> n[08-10]), one bracket for each
    width of it: n01 beside n002 is another host than n1. The rest are listed as they are.
    Sorted as every list of hosts is (KEY), a bracket by its first host, each name once."""
    numbered, out = {}, []
    for name in set(names):
        m = _NUMBERED.fullmatch(name)
        if m:
            numbered.setdefault((m.group(1), m.group(3)), set()).add(m.group(2))
        else:
            out.append((key(name), name))
    for (prefix, suffix), digits in numbered.items():
        # Each padded width, and the numbers that fill it, in a bracket of its own.
        widths = {len(d) for d in digits if d.startswith("0") and len(d) > 1}
        brackets = {width: set() for width in (*widths, 0)}
        for d in digits:
            brackets[len(d) if len(d) in widths else 0].add(int(d))
        for w, numbers in brackets.items():
            if not numbers:
                continue
            numbers, ranges = sorted(numbers), []
            for n in numbers:
                if ranges and n == ranges[-1][1] + 1:
                    ranges[-1][1] = n
                else:
                    ranges.append([n, n])
            if len(numbers) == 1:
                shown = f"{prefix}{numbers[0]:0{w}d}{suffix}"
            else:
                spec = ",".join(f"{a:0{w}d}" + (f"-{b:0{w}d}" if b > a else "") for a, b in ranges)
                shown = f"{prefix}[{spec}]{suffix}"
            out.append((key(f"{prefix}{numbers[0]:0{w}d}{suffix}"), shown))
    return ",".join(shown for _, shown in sorted(out))


# --- Jobs ---------------------------------------------------------------------------


def _array_ranges(spec):
    """(first, last, step) for each part of an ArrayTaskId spec (1-100:2,200%10). The
    %N throttle limits how many run at once, not which tasks exist."""
    for part in (spec or "").split("%")[0].split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+)(?::(\d+))?)?", part)
        if m:
            first = int(m.group(1))
            yield first, int(m.group(2) or first), int(m.group(3) or 1) or 1


def array_tasks(spec):
    """How many tasks a pending array record stands for. Slurm keeps an array's
    unstarted tasks as one record; each is a job to the scheduler and to every limit."""
    return max(sum((last - first) // step + 1 for first, last, step in _array_ranges(spec)), 1)


def array_task_ids(spec):
    """The task numbers of the array record with SPEC, in order; [] for none, or for a list
    Slurm cut short ("...")."""
    if not spec or "..." in spec:
        return []
    return [n for first, last, step in _array_ranges(spec) for n in range(first, last + 1, step)]


def array_has(spec, task):
    """Is TASK (an int) among the tasks of the array record with SPEC?"""
    return any(
        first <= task <= last and (task - first) % step == 0 for first, last, step in _array_ranges(spec)
    )


def job_tasks(job):
    """How many jobs a record of `show jobs` stands for: an array's pending tasks, else 1."""
    return array_tasks(job["array_task_string"]) if job.get("array_task_string") else 1


LABEL_TASKS = 60  # the longest task list a label shows, about what squeue does


def _label(job_id, array, task, pending=""):
    if array and task is not None:
        return f"{array}_{task}"
    if array and pending:
        tasks, percent, most = pending.partition("%")
        if len(tasks) > LABEL_TASKS:
            tasks = tasks[:LABEL_TASKS].rpartition(",")[0] + ",..."
        return f"{array}_[{tasks}{percent}{most}]"
    return str(job_id)


def job_label(job):
    """The job as squeue names it: ARRAY_TASK for an array task (task 0 included), and
    ARRAY_[TASKS] for the record holding an array's tasks that have not started."""
    return _label(
        job["job_id"],
        num(job.get("array_job_id")),
        num(job.get("array_task_id")),
        job.get("array_task_string"),
    )


def job_waiting(job):
    """(jobs, GPUs) JOB, a waiting record of `scontrol show jobs`, asks for, else None. A
    pending array record is all its unstarted tasks, each asking for the record's request,
    as sq and the scheduler count them."""
    if "PENDING" not in {f.upper() for f in job.get("job_state") or []}:
        return None
    tasks = job_tasks(job)
    return tasks, tasks * int(tres_str(job.get("tres_req_str")).get("gres/gpu") or 0)


def twins_for(job, partition):
    """The names of the twins of PARTITION (cpu_twins) that can hold JOB, one without GPUs: a
    task on one node, and all of them on all its nodes."""
    cpus = int(tres_str(job.get("tres_req_str")).get("cpu") or 0)
    on_one = cpus if (num(job.get("tasks")) or 1) <= 1 else num(job.get("cpus_per_task")) or 1
    return [
        t["partition"]
        for t in cpu_twins(partition)
        if on_one <= t["per_node"] and cpus <= t["per_node"] * (t["total"] or 1)
    ]


def cpus_over(job, partition):
    """Whether JOB, one without GPUs, asks for more CPUs than PARTITION, a record of that query,
    lets such jobs hold on any of its nodes. False where it limits none."""
    return bool(cpu_twins(partition)) and not twins_for(job, partition)


def over_cpu_limit(job, partitions):
    """Whether JOB waits for good as it asks for more CPUs than any of its partitions lets jobs
    without GPUs have on a node, of PARTITIONS, the records of that query. The submit policy
    refuses such a request, so the limit fell after it was submitted (a larger DefCpuPerGPU).
    Slurm goes on trying it and says only why (vocab.OVER_CPU_LIMIT; measured, 26.05.6 and
    26.11.1)."""
    if job.get("state_reason") not in vocab.OVER_CPU_LIMIT:
        return False
    if tres_str(job.get("tres_req_str")).get("gres/gpu"):
        return False
    by_name = {p["name"]: p for p in partitions}
    named = [by_name.get(n) for n in (job.get("partition") or "").split(",") if n]
    return bool(named) and all(p and cpus_over(job, p) for p in named)


def job_unrunnable(job, partitions=()):
    """Whether JOB (a `scontrol show jobs` record) can never run as asked: over the CPUs its
    PARTITIONS (that query's records) let it have (over_cpu_limit), or as Slurm judged: it
    waits with reason vocab.UNRUNNABLE and priority 0 (job_scheduler.c "non-runnable": no
    node of its partitions can hold it). The same reason at another priority is one
    partition's passing try (node_scheduler.c); a change of the nodes' features gives
    such a job its priority back (job_mgr.c), so it is not unrunnable any more."""
    if "PENDING" not in {f.upper() for f in job.get("job_state") or []}:
        return False
    judged = job.get("state_reason") == vocab.UNRUNNABLE and num(job.get("priority")) == 0
    return judged or over_cpu_limit(job, partitions)


def accounting_label(job):
    """job_label for a record of sacct --json (the accounting query): the same name, so
    a job is one label in Slurm's output and in the metrics alike. The record of an
    array's unstarted tasks keeps its own id: sacct gives their set as a bitmap."""
    array = job.get("array") or {}
    return _label(job["job_id"], num(array.get("job_id")), num(array.get("task_id")))


def sacct_time(t):
    """T (a Unix time) as sacct and sacctmgr take a time: local, to the second."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def window(start, end):
    """sacct's options for the job runs from START to END (Unix times)."""
    return (f"--starttime={sacct_time(start)}", f"--endtime={sacct_time(end)}")


# What one list of job ids in an argument holds at most, in bytes: the kernel starts no
# program with an argument past 128 KiB (MAX_ARG_STRLEN, execve(2)).
ID_LIST = 100_000


def id_lists(ids):
    """IDS in comma-separated lists of ID_LIST bytes at most, in their order."""
    part, size = [], 0
    for job in ids:
        if part and size + len(job) >= ID_LIST:
            yield ",".join(part)
            part, size = [], 0
        part.append(job)
        size += len(job) + 1
    if part:
        yield ",".join(part)


def accounting_runs(jobs, start, end, read=None):
    """{(job id, user, account): ((start, end, QoS), ...)} of JOBS, such triples, from the
    job runs Slurm's accounting has from START to END (Unix times), the earliest first; an
    end of 0 is a run still going. One read of the window (the usage query), where a list
    of thousands of ids took longer than a client waits. READ: run. An id is a job's label
    (accounting_label) or its own. A job requeued may run again under another QoS (its
    QoS changed meanwhile), so each run keeps its own; a triple whose QoS differs between
    clusters is left out (of the clusters one database holds, the job's own cannot be
    told), as is one no record answers for. The window's read misses a job whose record
    has no eligible time (slurmdbd selects a window by it; an array's task recorded with
    none, 26.05): the ids it left out are read again by id, those alone, in as many reads
    as their list needs (id_lists). A database that does not answer leaves them all out, said on stderr: the hours stand without
    their QoS."""
    if not jobs:
        return {}
    found = defaultdict(list)

    def add(*selection):
        for r in parse("usage", (read or run)(*QUERIES["usage"][0], *selection))["jobs"]:
            times = r.get("time") or {}
            run_ = (num(times.get("start")) or 0, num(times.get("end")) or 0, r.get("qos") or "")
            for job in {accounting_label(r), str(r["job_id"])}:
                found[(job, r["user"], r.get("account") or "")].append((r.get("cluster"), run_))

    try:
        add(*window(start, end))
        for missed in id_lists(sorted({job for job, *_ in jobs} - {job for job, *_ in found})):
            add(f"--jobs={missed}")
    except Error as e:
        print(f"the QoS of jobs recorded without it: {e}", file=sys.stderr)
        return {}
    out = {}
    for key in jobs:
        recs = found.get(key, ())
        qos = {q for _, (_, _, q) in recs}
        if not recs or "" in qos or (len(qos) > 1 and len({c for c, _ in recs}) > 1):
            continue
        out[key] = tuple(sorted({r for _, r in recs}))
    return out


# --- Acting on one job ---------------------------------------------------------------
#
# A bare job id selects more than its job: the last task of an array to start keeps the
# array's own id, and to scancel and scontrol update that id is every task, running and
# pending (scancel(1), scontrol(1) JobId=; Slurm 26.05.6 src/slurmctld/job_mgr.c
# job_str_signal, update_job_str); a heterogeneous job's first component has the whole
# job's id. `scontrol --json show job` answers with every task or component as well,
# whichever form it is given. So these functions are the only ones that name a job to
# Slurm, and they take its record (tests/cluster-tools-lib/test_boundaries.py).


def job_records(job_id, run=run, kind="jobs"):
    """What Slurm answers for JOB_ID, through RUN: the job, or every task of the array or
    component of the heterogeneous job that has this id. [] when it knows none. KIND
    jobs_detail: with the GPUs each holds. Asked by the number JOB_ID starts with: scontrol
    reads no list of tasks (ARRAY_[TASKS]), and answers with every task to any form."""
    number = re.match(r"\d*", str(job_id))[0] or str(job_id)
    return parse(kind, run(*QUERIES[kind][0], number))["jobs"]


def with_id(job_id, jobs):
    """The record among JOBS whose own id is JOB_ID, or None."""
    return next((j for j in jobs if str(j["job_id"]) == str(job_id)), None)


def named(job_id, jobs):
    """The record among JOBS that JOB_ID names, by its own id or as every message and
    series names it (job_label: an array's task is ARRAY_TASK there), or None."""
    return with_id(job_id, jobs) or next((j for j in jobs if job_label(j) == str(job_id)), None)


def address(job, waiting=False):
    """The form that selects exactly the job of the record JOB: ARRAY_TASK, JOB+OFFSET
    for a component of a heterogeneous job, else its id. The record of an array's tasks
    that have not started is NotOneJob, unless WAITING: a rule on jobs that wait means them
    all, ARRAY_[TASKS]; one whose list Slurm cut short stays NotOneJob."""
    array, task, het = num(job["array_job_id"]), num(job["array_task_id"]), num(job["het_job_id"])
    if array:
        tasks = (job.get("array_task_string") or "").split("%")[0]
        if task is None and waiting and re.fullmatch(r"[0-9,:-]+", tasks):
            return f"{array}_[{tasks}]"
        if task is None:
            raise NotOneJob(f"job {job['job_id']} is the tasks of array {array} not started yet, not one job")
        return f"{array}_{task}"
    return f"{het}+{num(job['het_job_offset']) or 0}" if het else str(job["job_id"])


def cancel_takes(job, run=run):
    """The ids of the jobs a cancel of the record JOB ends with it: none, but for a
    heterogeneous job, whose component 0 cannot be cancelled alone (scancel(1)), nor any
    component with SchedulerParameters=whole_hetjob."""
    het = num(job["het_job_id"])
    if not het:
        return []
    if num(job["het_job_offset"]) and not re.search(
        r"whole_(hetjob|pack)", run("scontrol", "show", "config")
    ):
        return []
    others = (
        j for j in job_records(het, run) if num(j["het_job_id"]) == het and j["job_id"] != job["job_id"]
    )
    return [str(j["job_id"]) for j in others if {"RUNNING", "SUSPENDED", "PENDING"} & set(j["job_state"])]


def of_before(job, since):
    """Whether JOB was submitted before SINCE, when what sizes and places jobs last changed
    (metrics.policy_since). So is one that was requeued: Slurm gives it a new submit time
    then, and what it asks for is from before (measured, 26.05.6 and 26.11.1)."""
    return (num(job.get("submit_time")) or 0) < since or bool(num(job.get("restart_cnt")))


def elsewhere(job, partitions, policy):
    """Where else JOB (a record), which Slurm judged its partitions can never run, may be
    offered, in turn, each a list as scontrol takes it: its own partitions and those the
    submit POLICY (site.info's submit_policy) sends such a job to, that take its QoS. A
    CPU-only job goes to the twins of a partition that has any (_one_pool) whose limit holds
    it, and last to such partitions themselves, whose nodes have more than that. PARTITIONS:
    the partitions query's records."""
    by_name = {p["name"]: p for p in partitions}
    tres, own = tres_str(job.get("tres_req_str")), vocab.names(job.get("partition") or "")
    types = [k.split(":", 1)[1] for k in tres if k.startswith("gres/gpu:")]
    aside = {*vocab.names(policy.get("named_partitions")), *(policy.get("partition_access") or {})}
    sent = policy.get("cpu_partitions") if not tres.get("gres/gpu") else (
        (policy.get("gpu_partitions") or {}).get(types[0]) if len(types) == 1 else [])  # fmt: skip
    if aside & set(own):  # reached by its name alone: nobody is moved out of it, or into it
        sent = []

    qos = set(vocab.names(job.get("qos") or ""))  # any of several: Slurm tries each

    def takes(partition):
        listed = vocab.names(((partition or {}).get("qos") or {}).get("allowed"))
        return partition and (not listed or "ALL" in listed or qos & set(listed))

    to = [
        n
        for n in dict.fromkeys([*own, *(n for n in vocab.names(sent) if n not in aside)])
        if takes(by_name.get(n))
    ]
    if tres.get("gres/gpu"):
        return [",".join(to)] if set(to) - set(own) else []
    limited = [n for n in to if cpu_twins(by_name[n])]
    first = [t for n in to for t in (twins_for(job, by_name[n]) if n in limited else [n])]
    return [",".join(t) for t in (first if limited or set(to) - set(own) else [], limited) if t]


def offer(job, to, run=run):
    """Offer the waiting job of the record JOB to the partitions TO (elsewhere): the update
    has Slurm judge it anew too (judge_again). root's, which the submit policy leaves as it is."""
    return run("scontrol", "update", f"JobId={address(job, waiting=True)}", f"Partition={to}")


def judge_again(job, run=run):
    """Have Slurm judge the job of the record JOB anew, one it judged never to run
    (job_unrunnable): that leaves it at priority 0, which no scheduling pass looks at, so
    one judged under a slurm.conf wrong for a moment would wait for good. Any update of such a
    job drops the reason and gives its priority back (Slurm 26.05.6 src/slurmctld/job_mgr.c
    _update_job, "removing the bad constraints to reevaluate"); this one writes its
    AdminComment as it is, and releases no hold, as `scontrol release` would."""
    comment_ = f"AdminComment={job.get('admin_comment') or ''}"
    return run("scontrol", "update", f"JobId={address(job, waiting=True)}", comment_)


def cancel(jobs, run=run, comment="", waiting=False):
    """Cancel the jobs of the records JOBS (WAITING: address), and no other, COMMENT in the
    AdminComment of each by the same request (slurmctld writes it before it ends the job:
    src/slurmctld/job_mgr.c _foreach_signal_job)."""
    marked = [f"--admin-comment={comment}"] if comment else []
    return run("scancel", *marked, *[address(j, waiting) for j in jobs])


def cancel_marked(job, text, run=run, waiting=False):
    """cancel() of the one job of the record JOB, TEXT its comment."""
    return cancel([job], run, text, waiting)


def requeue(jobs, run=run):
    """Send the batch jobs of the records JOBS, and no other, back to the queue."""
    return run("scontrol", "requeue", ",".join(address(j) for j in jobs))


# --- Generic resources (GRES) -------------------------------------------------------


def gres_items(text):
    """(name, type, count, extra) for each item of a GRES string: a node's gres
    ("gpu:a10:4(S:0-1),gpu:2") or a job's gres_detail entry ("gpu:a10:2(IDX:0,2)").
    Commas inside the parentheses belong to the item. type is "" for an untyped item,
    count None when the item gives none."""
    items, token, depth = [], "", 0
    for c in (text or "") + ",":
        depth += (c == "(") - (c == ")")
        if c == "," and depth == 0:
            if token:
                items.append(token)
            token = ""
        else:
            token += c
    out = []
    for item in items:
        head, _, extra = item.partition("(")
        name, *rest = head.split(":")
        count = int(rest.pop()) if rest and rest[-1].isdigit() else None
        out.append((name, ":".join(rest), count, extra.rstrip(")")))
    return out


def node_gpus(gres):
    """{type: count} configured on a node, from its gres string; "" for untyped GPUs."""
    counts = {}
    for name, gtype, count, _ in gres_items(gres):
        if name == "gpu" and count:
            counts[gtype] = counts.get(gtype, 0) + count
    return counts


def gres_slots(text, name="gpu"):
    """[(type, index)] of NAME a GRES string with IDX names (a node's gres_used, a job's
    gres_detail entry: "gpu:a10:2(IDX:0,2)"); IDX:N/A is none."""
    out = []
    for item, kind, _, extra in gres_items(text):
        key, _, spec = extra.partition(":")
        if item == name and key == "IDX" and spec != "N/A":
            out += [(kind, i) for i in expand_ranges(spec)]
    return out


def gres_indexes(text, name="gpu"):
    """The indexes of NAME in use a GRES string names (gres_slots), as a set."""
    return {i for _, i in gres_slots(text, name)}


def job_gpus(job):
    """([(host, index)], {(host, index): gpu type}) from gres_detail, which has one entry
    per allocated node; IDX:N/A is a node where the job holds none. A detail list that
    does not match the node list attributes nothing rather than guessing which node
    holds what."""
    hosts, details = hostnames(job.get("nodes") or ""), job.get("gres_detail") or []
    if details and len(details) != len(hosts):
        print(
            f"job {job['job_id']}: {len(details)} GRES entries for {len(hosts)} nodes; GPUs not attributed",
            file=sys.stderr,
        )
        return [], {}
    gpus, types = [], {}
    for host, detail in zip(hosts, details):
        for gtype, i in gres_slots(detail):
            gpus.append((host, i))
            types[(host, i)] = gtype
    return gpus, types


# --- CPUs ---------------------------------------------------------------------------
# A CPU to Slurm is what the node calls one: a hardware thread where ThreadsPerCore is
# above 1. Where jobs are given whole cores (a core-based SelectTypeParameters), a job
# holds every thread of each core it has; where every task takes a core of its own
# (CR_ONE_TASK_PER_CORE), each task does, and --cpus-per-gpu (DefCpuPerGPU) counts cores:
# on Slurm 26.05, two threads a core, --cpus-per-gpu=12 gave 24 CPUs a GPU, -c 16 gave 16
# and -c 1 gave 2 (roles/slurm _slurm_core_cpus).


def select_flags(config):
    """SelectTypeParameters of a config reply (QUERIES config), upper case; () without one."""
    flags = ((config or {}).get("slurm_conf") or {}).get("SelectTypeParameters") or []
    return tuple(str(f).upper() for f in ([flags] if isinstance(flags, str) else flags))


def whole_cores(config):
    """Are jobs given whole cores (CR_Core, CR_Socket and their _Memory forms)?"""
    return any(
        f.startswith(("CR_CORE", "CR_SOCKET")) and "DEFAULT_DIST" not in f for f in select_flags(config)
    )


def task_per_core(config):
    """Does every task take a core of its own (CR_ONE_TASK_PER_CORE)?"""
    return "CR_ONE_TASK_PER_CORE" in select_flags(config)


def node_gpu_cores(node):
    """The cores of NODE kept for GPU jobs: its gpu_spec core list, else res_cores_per_gpu for
    each of its GPUs (RestrictedCoresPerGPU), else the cores of its def_cpu_per_gpu (own_sizes);
    0 where none are."""
    spec = node.get("gpu_spec") or ""
    if spec:
        try:
            return len(expand_ranges(spec))
        except ValueError:
            pass
    each = node.get("res_cores_per_gpu") or (node.get("def_cpu_per_gpu") or 0) // (
        num(node.get("threads")) or 1
    )
    return each * sum(node_gpus(node.get("gres")).values())


def job_node_cpus(job):
    """{host: CPUs} the job holds on each of its nodes (its job_resources); {} before it
    starts."""
    nodes = (job.get("job_resources") or {}).get("nodes") or {}
    out = {}
    for a in nodes.get("allocation") or [] if isinstance(nodes, dict) else []:
        count = ((a.get("cpus") or {}).get("count")) if isinstance(a.get("cpus"), dict) else a.get("cpus")
        if a.get("name") and count:
            out[a["name"]] = out.get(a["name"], 0) + int(count)
    return out


def _per_gpu(job):
    """The CPUs a job asks for each GPU (cpus_per_tres gpu:N), or 0."""
    for item in (job.get("cpus_per_tres") or "").split(","):
        name, _, count = item.rpartition(":")
        if name.split("/")[-1] == "gpu" and count.isdigit():
            return int(count)
    return 0


def expected_cpus(job, threads, config):
    """The CPUs a pending JOB will hold when it starts, as Slurm counts them where its
    nodes have THREADS a core and jobs take what CONFIG says: its tasks' CPUs, whole
    cores each, or its GPUs' cores, whichever is more. A job past its start holds what it
    holds (num(cpus))."""
    cpus = num(job.get("cpus")) or 0
    threads = max(int(threads or 1), 1)
    tasks, per_task = num(job.get("tasks")) or 1, num(job.get("cpus_per_task")) or 1
    if threads > 1 and task_per_core(config):
        cpus = max(cpus, tasks * -(-per_task // threads) * threads)
    elif threads > 1 and whole_cores(config):
        nodes = num(job.get("node_count")) or 1
        per_node = -(-cpus // nodes)
        cpus = max(cpus, nodes * -(-per_node // threads) * threads)
    gpus = int(tres_str(job.get("tres_req_str")).get("gres/gpu") or 0)
    per_gpu = _per_gpu(job) * (threads if task_per_core(config) else 1)
    return max(cpus, gpus * per_gpu)


def waiting_cpus(job, nodes):
    """(the least, the most) CPUs a pending JOB will hold, whose CPUs come with its GPUs, where
    its nodes say their own for a GPU (own_sizes): Slurm notes its partition's default on it as
    gpu:N (a number of its owner's own stands as gres/gpu:N) and gives it the node's as it
    starts. None for any other job. NODES: that reply's records."""
    noted = _per_gpu(job) if (job.get("cpus_per_tres") or "").startswith("gpu:") else 0
    each = _own_cpus(job, nodes, noted) if noted else None
    if each is None:
        return None
    each = each or [noted * int(tres_str(job.get("tres_req_str")).get("gres/gpu") or 0)]
    return min(each), max(each)


def _own_cpus(job, nodes, noted=0):
    """The CPUs the GPUs of a pending JOB bring on each of its partitions' nodes with as many of
    its type as it asks on one: the node's own for a GPU, or NOTED where it has none (left out
    without that). None where no node says its own. NODES: that reply's records."""
    named = set((job.get("partition") or "").split(","))
    on = [n for n in nodes if named & set(n.get("partitions") or [])]
    if not any(n.get("def_cpu_per_gpu") for n in on):
        return None
    tres = tres_str(job.get("tres_req_str"))
    gpus = int(tres.get("gres/gpu") or 0)
    kinds = {key.partition(":")[2] for key in tres if key.startswith("gres/gpu:")}
    on_one = -(-gpus // max(num(job.get("node_count")) or 1, 1))

    def holds(node):
        here = node_gpus(node.get("gres"))
        return sum(count for kind, count in here.items() if not kinds or kind in kinds) >= on_one

    each = [n.get("def_cpu_per_gpu") or noted for n in on if holds(n)]
    return [gpus * per_gpu for per_gpu in each if per_gpu]


def waiting_size(job, threads, config):
    """(CPUs, MiB) a pending JOB will hold when it starts, on nodes of THREADS a core. One
    whose CPUs come with its GPUs (cpus_per_tres) is counted at one CPU until it starts, and
    again after each preemption, though every start gives it the whole (measured, 26.05.6:
    cpu=1,mem=9280M waiting, 96 CPUs and 870G each of nine times it ran); memory per CPU
    follows those CPUs. Any other holds what it asks."""
    tres = tres_str(job.get("tres_req_str"))
    if not _per_gpu(job):
        return int(tres.get("cpu") or 0), mem_mib(tres.get("mem"))
    cpus = expected_cpus(job, threads, config)
    return cpus, cpus * (num(job.get("memory_per_cpu")) or 0) or mem_mib(tres.get("mem"))


# --- What a job's GPUs and CPUs bring --------------------------------------------------
# Read from Slurm alone, never from what the submit policy was told: the policy sizes some
# jobs and Slurm the others, and only a judge apart from both sees them differ (2026-12:
# jobs naming their tasks held half their GPUs' memory for three days, unseen).


def partition_defaults(text):
    """{partition: {DefCpuPerGPU, DefMemPerCPU, DefMemPerGPU, DefMemPerNode: int}} from
    `scontrol show partition -o`, those it sets itself (JobDefaults and DefMemPer*; Slurm
    26.05's JSON leaves JobDefaults empty)."""
    out = {}
    for line in text.splitlines():
        name = re.search(r"PartitionName=(\S+)", line)
        if name:
            out[name.group(1)] = {
                k: int(v)
                for k, v in re.findall(
                    r"\b(DefCpuPerGPU|DefMemPerCPU|DefMemPerGPU|DefMemPerNode)=(\d+)", line
                )
            }
    return out


def _defaults_in(partition, defaults, config):
    """What Slurm gives a job in PARTITION by default: what the partition sets (DEFAULTS,
    partition_defaults) over slurm.conf's own for every partition (CONFIG), which `scontrol
    show partition` does not show (JobDefaults=(null)). A default memory of the partition's,
    per CPU, GPU or node, stands for every one of the cluster's."""
    if partition not in defaults:
        return {}
    conf, own, out = (config or {}).get("slurm_conf") or {}, defaults[partition], {}
    for item in conf.get("JobDefaults") or []:
        out.update({kind: num(item.get("value")) for kind in item.get("type") or []})
    out["DefMemPerCPU"] = num(conf.get("DefMemPerCPU"))
    if any(k.startswith("DefMemPer") for k in own):
        out = {k: v for k, v in out.items() if not k.startswith("DefMemPer")}
    return {**{k: v for k, v in out.items() if v}, **own}


def _own_defaults(defaults, node):
    """DEFAULTS, a partition's (_defaults_in), as they are on NODE, a record of the nodes or
    None: its own DefCpuPerGPU and DefMemPerCPU (own_sizes) in place of the same of the
    partition's; one the partition does not have gives a job nothing."""
    own = {"DefCpuPerGPU": "def_cpu_per_gpu", "DefMemPerCPU": "def_mem_per_cpu"}
    return {k: (v and (node or {}).get(own.get(k, "")) or v) for k, v in defaults.items()}


def _mixes(job, holds, partition, defaults, nodes):
    """The defaults JOB may go by in PARTITION, whose own are DEFAULTS, each as [(the share of
    its CPUs or GPUs, the defaults there)]: for one that HOLDS its nodes the one of those
    nodes, each its even share of the GPUs or the CPUs it has there; for one that waits the
    partition's, and any of its nodes'. NODES: that reply's records."""
    if not holds:
        alone = [defaults] + [
            _own_defaults(defaults, n) for n in nodes if partition in (n.get("partitions") or [])
        ]
        return [[(1, d)] for n, d in enumerate(alone) if d not in alone[:n]]
    by_name = {n.get("name"): n for n in nodes}
    hosts = hostnames(job.get("nodes"))
    each = [_own_defaults(defaults, by_name.get(h)) for h in hosts] or [defaults]
    if all(d == each[0] for d in each):
        return [[(1, each[0])]]
    gpus = int(tres_str(job.get("tres_alloc_str")).get("gres/gpu") or 0)
    if gpus:  # uneven, nobody tells which node has how many
        return [] if gpus % len(hosts) else [[(1 / len(hosts), d) for d in each]]
    cpus = job_node_cpus(job)
    total = sum(cpus.get(h, 0) for h in hosts)
    return [[(cpus.get(h, 0) / total, d) for h, d in zip(hosts, each)]] if total else []


def off_default(job, defaults, nodes, config, gpu_jobs=True, cpu_jobs=True):
    """{"cpu" or "memory": the share held of the default} of JOB where it is not its
    partition's (DEFAULTS, partition_defaults; NODES and CONFIG the replies of those
    queries), or its nodes' own (_mixes); {} for a job sized right, or that cannot be told. A GPU job's CPUs and memory
    follow from its GPUs (GPU_JOBS) by the partition it runs in: the same GPUs there bring
    the same, however the job asked for them. One that waits is judged where the submit
    policy sizes it at submission, on nodes whose tasks take whole cores of several CPUs
    (job_submit.lua [2c]), by any partition it is offered to, by what it will hold there
    (waiting_size); elsewhere Slurm sizes it when it starts, unless somebody set its CPUs, which
    must then be those of every node it may start on (_own_cpus). A CPU job's memory follows from its CPUs (CPU_JOBS) from its submission on,
    so a waiting one is judged by any it is offered to. A job of two GPU types is
    root's alone (job_submit.lua names_a_mixed_node: a diagnosis of a node of two models),
    which takes the node whole and is sized by no default."""
    holds = vocab.job_holds(job["job_state"])
    if not holds and "PENDING" not in {f.upper() for f in job["job_state"]}:
        return {}
    tres = tres_str(job.get("tres_alloc_str" if holds else "tres_req_str"))
    cpus, memory, gpus = int(tres.get("cpu") or 0), mem_mib(tres.get("mem")), int(tres.get("gres/gpu") or 0)
    if not cpus or not memory or sum(k.startswith("gres/gpu:") for k in tres) > 1:
        return {}
    named = [p for p in (job.get("partition") or "").split(",") if p]
    if not gpus:
        found = [
            sum(round(cpus * share) * d.get("DefMemPerCPU", 0) for share, d in mix)
            for p in named
            for mix in _mixes(job, holds, p, _defaults_in(p, defaults, config), nodes["nodes"])
        ]
        return _off("memory", memory, [m for m in found if m]) if cpu_jobs else {}
    if not gpu_jobs or not named or (holds and len(named) > 1):
        return {}
    if not holds and not task_per_core(config):
        if waiting_cpus(job, nodes["nodes"]):
            return {}  # its node sizes it as it starts
        # Without Slurm's note somebody set its CPUs, and it takes them to any node it starts on
        # (2026-12-31: seventeen jobs waited for days with the CPUs of no node there is).
        each = _own_cpus(job, nodes["nodes"])
        if each:
            return _off("cpu", cpus, [max(each, key=lambda want: (abs(1 - cpus / want), want))])
    found = []
    for partition in named:
        d = _defaults_in(partition, defaults, config)
        threads = [
            int(n.get("threads") or 1) for n in nodes["nodes"] if partition in (n.get("partitions") or [])
        ]
        core = max(threads, default=1) if task_per_core(config) else 1
        if not d.get("DefCpuPerGPU") or not (holds or core > 1):
            return {}
        if not holds:
            cpus, memory = waiting_size(job, core, config)
        # Sized by its tasks (cores of several CPUs), tasks that do not divide the CPUs leave
        # the rest, in whole cores each.
        spare = (num(job.get("tasks")) or 1) * core if core > 1 else 1
        for mix in _mixes(job, holds, partition, d, nodes["nodes"]):
            each = [(round(gpus * share), own, own["DefCpuPerGPU"] * core) for share, own in mix]
            want = sum(n * per_gpu for n, _, per_gpu in each)
            of_gpus = sum(
                n * (own.get("DefMemPerGPU") or per_gpu * own.get("DefMemPerCPU", 0))
                for n, own, per_gpu in each
            )
            off = {
                **({} if want - spare < cpus <= want else _off("cpu", cpus, [want])),
                **_off("memory", memory, [of_gpus] if of_gpus else []),
            }
            if not off:
                return {}
            found.append(off)
    return min(found, key=lambda off: sum(abs(1 - share) for share in off.values()), default={})


def _off(what, got, wants):
    """{WHAT: GOT's share of the nearest of WANTS} unless it is one of them to 1 % (Slurm
    prints memory rounded); {} without any. Of two as near, the smaller: the partitions
    come from a set, whose order changes with every run."""
    if not wants:
        return {}
    near = min(wants, key=lambda w: (abs(got - w), w))
    return {} if abs(got - near) <= near * 0.01 else {what: round(got / near, 3)}


# --- Trackable resources (TRES) -----------------------------------------------------


def tres_list(items):
    """{"gres/gpu:a10": 6, "cpu": 8} from a JSON TRES list ([{"type", "name", "count"}])."""
    out = {}
    for t in items or []:
        key = f"{t.get('type')}/{t['name']}" if t.get("name") else t.get("type")
        if key and t.get("count") is not None:
            out[key] = t["count"]
    return out


def step_usage(step, stat="max"):
    """{tres: count} a step of the accounting query used, by STAT over its tasks (max,
    min, average or total): sacct's TRESUsageIn<Stat>, which Slurm's JSON keeps under
    tres.requested. Memory TRES (mem, gres/gpumem) count bytes, cpu milliseconds."""
    return tres_list(((step.get("tres") or {}).get("requested") or {}).get(stat))


def tres_str(text):
    """{"cpu": "8", "mem": "64G", "gres/gpu": "2"} from a TRES string. Keys are whole,
    so gres/gpu never answers for gres/gpu:a10."""
    out = {}
    for part in (text or "").split(","):
        key, sep, value = part.partition("=")
        if sep:
            out[key] = value
    return out


def mem_mib(value):
    """MiB from a TRES memory value: plain MiB, or a number with a unit and possibly a
    fraction (1.50T), whole MiB rounded down. Anything unreadable is 0."""
    try:
        return sizes.parse(str(value or ""), "slurm") // sizes.MiB
    except ValueError:
        return 0
