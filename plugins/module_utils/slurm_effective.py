"""What a running slurmctld holds, read before and after a configuration change, so a
change does only what its files say (roles/slurm library/slurm_conf_guard,
tasks/conf-change.yml).

    config(show)                  {key: value} of `scontrol show config`
    records(listing, kind)        {name: {field: value}} of `scontrol --json show nodes`
                                  or partitions, the fields a configuration sets
    jobs(listing)                 {job id: [states]} of `scontrol --json show jobs`
    undeclared(before, after, declared, accepted)
                                  what differs that the files' own differences
                                  (plugins/filter/slurm_conf.py slurm_conf_diff) do not
                                  explain, as lines
    accounting(before, after)     the accounting database holds other associations, as lines
    unwell(before, after, pending)
                                  nodes that were in service and are not, as lines
    in_service(before, names)     of NAMES, the nodes in service before
    unsettled(after)              nodes still on their way back (a reader waits)
    missing(before, after)        the jobs slurmctld knew and no longer does

slurmctld takes a file it can parse and starts; nothing in it says that the nodes then
registered as configured, that a partition is as it was, or that the jobs it knew are
still there. A setting's effect is read where Slurm states it: its own listing.
"""

import re

# Lines of `scontrol show config` that are not settings: they move with the clock, the
# queue or a restart.
VOLATILE = {"configuration data as of", "boot_time", "next_job_id", "hash_val", "last_update"}
# A setting whose listing follows another's: {listed key: the file keys that explain it}.
FOLLOWS = {
    "propagateresourcelimits": {"propagateresourcelimitsexcept"},
    "propagateresourcelimitsexcept": {"propagateresourcelimits"},
    "maxnodecount": {"nodename"},
    "accountingstoragetres": {"grestypes", "nodename"},
    # Unset, JobCompLoc means what JobCompType's plugin gives it: jobcomp/filetxt's
    # /var/log/slurm_jobcomp.log, none without a plugin (slurm.conf(5), 26.05).
    "jobcomploc": {"jobcomptype"},
    # Unset, each is computed from, or implied by, the ones named (slurm.conf(5), 26.11).
    "maxdbdmsgs": {"maxjobcount", "nodename"},
    "epilogtimeout": {"prologepilogtimeout"},
    "prologtimeout": {"prologepilogtimeout"},
    "trackwckey": {"accountingstorageenforce"},
    "unkillablesteptimeout": {"messagetimeout"},
}
# What a node's and a partition's configuration sets, of scontrol's JSON; the rest
# (load, allocations, times) moves by itself.
NODE_FIELDS = (
    "address", "hostname", "port", "cpus", "boards", "sockets", "cores", "threads", "real_memory",
    "temporary_disk", "gres", "features", "weight", "partitions", "specialized_cores", "specialized_cpus",
    "specialized_memory", "res_cores_per_gpu", "cpu_binding",
)  # fmt: skip
# A partition's totals, which follow its nodes' lines.
PARTITION_TOTALS = {"tres.configured", "cpus.total", "nodes.total"}
# The cluster's licenses (slurm.conf Licenses) are in every partition's configured TRES
# (license/NAME=COUNT): a Licenses change explains those entries there, and only those.
_LICENSE = re.compile(r"^license/")


def _without_licenses(tres):
    return ",".join(x for x in str(tres or "").split(",") if x and not _LICENSE.match(x))


# Flags of a node out of service, or not heard from.
OUT = {"DOWN", "DRAIN", "ERROR", "FAIL", "INVALID", "INVALID_REG", "NOT_RESPONDING", "FUTURE", "UNKNOWN"}
# Not heard from yet after a restart: slurmctld asks every node again.
ARRIVING = {"NOT_RESPONDING", "UNKNOWN", "REBOOT_ISSUED", "REBOOT_REQUESTED"}
# States a job is in for good; slurmctld forgets it MinJobAge later.
ENDED = {
    "COMPLETED", "CANCELLED", "FAILED", "TIMEOUT", "OUT_OF_MEMORY", "DEADLINE", "PREEMPTED", "NODE_FAIL",
    "BOOT_FAIL", "REVOKED", "SPECIAL_EXIT",
}  # fmt: skip
_INDEXED = re.compile(r"\[\d+\]$")


def config(show):
    """{key (lower-case): value} of `scontrol show config`, every section together (a
    key Slurm lists more than once, Prolog[0] and the like, joined in order)."""
    out = {}
    for line in show.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = _INDEXED.sub("", key.strip()).lower()
        value = value.strip()
        out[key] = f"{out[key]} | {value}" if key in out else value
    return {k: v for k, v in out.items() if k not in VOLATILE}


def _flat(value, prefix=""):
    """A nested value as {dotted name: scalar}, lists as sorted text."""
    if isinstance(value, dict):
        out = {}
        for key, inner in value.items():
            out.update(_flat(inner, f"{prefix}{key}."))
        return out
    if isinstance(value, (list, tuple)):
        value = ",".join(sorted(str(x) for x in value))
    return {prefix[:-1]: value}


def records(listing, kind):
    """{name: {field: value}} of scontrol's JSON LISTING (its "nodes" or "partitions"):
    a node's configured fields and its state flags (sorted), a partition's every field."""
    out = {}
    for item in listing.get(kind) or []:
        if kind == "nodes":
            fields = _flat({k: item[k] for k in NODE_FIELDS if k in item})
            fields["state"] = sorted(str(x) for x in item.get("state") or [])
            fields["reason"] = item.get("reason") or ""
        else:
            fields = _flat(item)
        out[str(item["name"])] = fields
    return out


def jobs(listing):
    """{job id: [states]} of `scontrol --json show jobs`."""
    return {
        str(j["job_id"]): sorted(str(x) for x in j.get("job_state") or []) for j in listing.get("jobs") or []
    }


def _explained(declared):
    """(global keys, node names, partition names) the files' differences name, and
    whether any node or partition line differs at all."""
    keys, nodes, partitions = set(), set(), set()
    for d in declared or []:
        kind, _, name = str(d.get("where", "")).partition(" ")
        if kind == "node":
            nodes.add(name)
        elif kind == "partition":
            partitions.add(name)
        elif kind == "line":  # gres.conf: its first name is the node (a host list, expanded)
            nodes.update(name.split(" ", 1)[0].split(","))
        else:
            keys.add(str(d.get("key", "")).lower())
    return keys, nodes, partitions


def undeclared(before, after, declared, accepted=()):
    """What AFTER holds that BEFORE did not and DECLARED (slurm_conf_diff entries) does
    not explain, as lines; [] when the change did what its files say. BEFORE and AFTER
    are snapshots: {"version", "config", "nodes", "partitions"}. A setting is explained
    by its own key among the differences (or the one it follows), a node's fields by a
    difference on its line or its gres.conf lines, a partition's by one on its line or on
    a node of it. ACCEPTED names listed keys ("MaxNodeCount") an operator lets differ.
    Settings are not compared across a Slurm upgrade, which renames and adds them."""
    keys, nodes, partitions = _explained(declared)
    allowed = keys | {str(x).lower() for x in accepted}
    if nodes:
        allowed.add("nodename")
    out = []
    if before.get("version") == after.get("version"):
        a, b = before.get("config") or {}, after.get("config") or {}
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key) and key not in allowed and not FOLLOWS.get(key, set()) & allowed:
                out.append(f"setting {key}: {a.get(key, '(not listed)')} -> {b.get(key, '(not listed)')}")
    a, b = before.get("nodes") or {}, after.get("nodes") or {}
    for name in sorted(set(a) | set(b)):
        if name in nodes:
            continue
        x, y = a.get(name), b.get(name)
        if x is None or y is None:
            out.append(f"node {name}: {'gone' if y is None else 'new'}")
            continue
        for field in sorted((set(x) | set(y)) - {"state", "reason"}):
            if x.get(field) != y.get(field) and not (field == "partitions" and partitions):
                out.append(f"node {name}: {field}: {x.get(field)} -> {y.get(field)}")
    a, b = before.get("partitions") or {}, after.get("partitions") or {}
    for name in sorted(set(a) | set(b)):
        if name in partitions:
            continue
        x, y = a.get(name), b.get(name)
        if x is None or y is None:
            out.append(f"partition {name}: {'gone' if y is None else 'new'}")
            continue
        for field in sorted(set(x) | set(y)):
            if x.get(field) == y.get(field) or (field in PARTITION_TOTALS and nodes):
                continue
            if (
                field == "tres.configured"
                and "licenses" in keys
                and _without_licenses(x.get(field)) == _without_licenses(y.get(field))
            ):
                continue
            out.append(f"partition {name}: {field}: {x.get(field)} -> {y.get(field)}")
    return out


def accounting(before, after):
    """The accounting database's associations ([how many, digest]) differ, as lines; []
    when the same, or when slurmdbd did not answer before. Read right after slurmdbd
    comes back on a changed slurmdbd.conf, before this run adds any account or user: a
    database that holds other associations is another, or an emptied, one."""
    a, b = before.get("associations") or [], after.get("associations") or []
    if not a or a == b:
        return []
    if not b:
        return ["accounting: slurmdbd answered before the change and does not now"]
    return [f"accounting: {a[0]} associations before, {b[0]} now (or other ones): another database?"]


def unwell(before, after, pending=()):
    """The nodes that were in service before and are not now, as lines with slurmctld's
    reason. A node that was already out stays the operator's. PENDING: nodes whose own
    registered fields or GRES lines the files change, judged only once they have fetched
    the files (until then they register as before, which the new files call invalid)."""
    out = []
    for name, was in sorted((before.get("nodes") or {}).items()):
        now = (after.get("nodes") or {}).get(name)
        if now is None or OUT & set(was["state"]) or name in pending:
            continue
        bad = sorted(OUT & set(now["state"]))
        if bad:
            out.append(f"node {name}: {'+'.join(was['state'])} -> {'+'.join(now['state'])}"
                       + (f" ({now['reason']})" if now.get("reason") else ""))  # fmt: skip
    return out


def in_service(before, names):
    """Of NAMES, the nodes in service before, sorted."""
    nodes = before.get("nodes") or {}
    return sorted(n for n in set(names) if n in nodes and not OUT & set(nodes[n]["state"]))


def unsettled(before, after):
    """The nodes in service before that slurmctld has not heard from yet."""
    return sorted(
        name
        for name, was in (before.get("nodes") or {}).items()
        if not OUT & set(was["state"])
        and ARRIVING & set((after.get("nodes") or {}).get(name, {}).get("state", []))
    )


def missing(before, after):
    """The job ids slurmctld held before, not ended, that it no longer lists. One that
    ended meanwhile stays listed for MinJobAge, so most of these are lost; the caller
    asks the accounting database about each."""
    now = after.get("jobs") or {}
    return sorted(
        (
            job
            for job, states in (before.get("jobs") or {}).items()
            if not ENDED & set(states) and job not in now
        ),
        key=int,
    )
