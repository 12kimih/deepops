"""metrics: GPU allocation from Slurm as Prometheus metrics, for node_exporter.

Slurm's own exporters report jobs and nodes, not which GPU each job holds. This writes:
  slurm_gpu_allocated{node,gpu,gpu_type,user,account,partition,qos,job_id} 1 per allocated GPU
  slurm_job_unrunnable{user,account,partition,qos,job_id}   since when (its submit time) a
                                       job Slurm judged never to run waits (slurm.job_unrunnable)
  slurm_job_off_default{user,account,partition,qos,job_id,what,policy}   the share of its
                                       default CPUs or memory (what) a job has whose GPUs or
                                       CPUs should bring exactly that (slurm.off_default);
                                       policy: submitted under the current one or an earlier
  slurm_waiting_jobs, slurm_waiting_gpus   the jobs waiting (each task of an array) and the
                                       GPUs they ask for (slurm.job_waiting)
  slurm_accounting_undeclared{kind,name}   1 for a QoS, account or cluster of the accounting
                                       database that the site's files do not declare
  slurm_user_teams{user,teams}         1 for each person of a team (cluster_tools.quota),
                                       every team of theirs in one label, for an alert or a
                                       status message that names them
  slurm_gpu_configured{node,gpu_type}                                   GPUs configured
  slurm_gpu_nvml_order{node}           1 when Slurm's GPU indexes there are NVML's (nvml_order)
  slurm_node_state{node,state}         1 per node, Slurm's base state (idle, mixed, down...)
  slurm_node_drain{node}               1 when the drain flag is set beside that state
  slurm_node_schedulable{node}         1 when a new job can start there (vocab.node_schedulable,
                                       the definition sq's free capacity uses)
  slurm_node_out_since_seconds{node,kind,reason}   a node that is down or drained: since
                                       when (Slurm's reason_changed_at), Slurm's reason,
                                       and whose doing it is (out_kind)
  slurm_metrics_updated_timestamp_seconds   when this data was read from Slurm
  slurm_metrics_max_age_seconds        how old that may grow before the data counts as
                                       stale (--max-age, from the timer's interval): the
                                       alerts compare with it, so any interval holds
so a dashboard can show who holds which GPU, and an alert can compare DCGM utilisation
with allocation (a busy GPU no job holds). Label names avoid those the scrape attaches
itself, which would be renamed exported_*: `job` and `instance` (Prometheus's own) and
`host` (this site's target label). Hence `node`, as in Slurm's own metrics, and `job_id`.
No name is one slurmctld serves itself (MetricsType=metrics/openmetrics): two sources
of one name add up in every sum (tests/cluster-tools/test_metrics.py checks it).

`metrics PATH` writes the text file atomically (a temporary file in the same directory,
fsync, rename), which node_exporter's textfile collector needs so it never reads half a
file. On a Slurm failure it exits 3 (cluster_tools.exits) and leaves the previous
file, whose timestamp then shows how stale it is. The alerts read that series, not the
file's mtime, so they hold whatever the file is called. Python 3.9 or newer, standard
library only.
"""

import contextlib
import os
import re
import sys
import time

from . import gres_topology, quota, site, slurm, vocab
from .cli import run_main
from .exits import CANNOT_RUN
from .files import write_atomic
from .prom import series


# Reasons Slurm or the health check sets by itself (Slurm 26.05: slurmctld's and slurmd's
# own strings; NHC heads its notes "NHC: "): nobody decided the node should be out.
FAULT = re.compile(
    r"NHC\b|Not responding|Node unexpectedly rebooted|reboot timed out|batch job complete failure|Kill task failed"
    r"|Prolog error|Epilog error|Duplicate jobid|Low (RealMemory|TmpDisk|CPUs|socket)|.*count reported lower"
)
# Flags of a node Slurm itself is rebooting, powering or holding for a maintenance
# reservation (scontrol reboot, as the rolling updates do; a window; the GPU diagnostics).
PLANNED = {"REBOOT_REQUESTED", "REBOOT_ISSUED", "MAINTENANCE", "POWERING_DOWN", "POWERED_DOWN", "POWERING_UP"}
REASON_LENGTH = 80


def out_kind(state, reason):
    """Why a node that is down or drained is out: "planned" (PLANNED), "diag" (failed GPU
    diagnostics, GpuDiagFailed's), "down", "fault" (FAULT), or "hand": someone drained
    it. None for a node in service."""
    flags = {f.upper() for f in state}
    down = vocab.node_base(state) in ("down", "error", "fail", "unknown")
    if not down and not vocab.node_drain(state):
        return None
    if flags & PLANNED:
        return "planned"
    reason = vocab.node_reason(reason)
    if reason.startswith("gpu-diag: "):
        return "diag"
    return "down" if down else "fault" if FAULT.match(reason) else "hand"


# The age past which the data is stale when no --max-age is given: five runs of the
# default one-minute timer.
MAX_AGE = 300


def nvml_order(gres_conf):
    """Whether slurmd numbers each node's GPUs in NVML's order, from GRES_CONF's text:
    with AutoDetect=nvml for every node its last sort is by the links NVML gives each GPU
    (gres_gpu.c _sort_gpu_by_links_order), else by device file. A node line with an
    AutoDetect of its own leaves the order unknown, so False."""
    found = False
    for line in (gres_conf or "").splitlines():
        line = line.partition("#")[0]
        kind = re.search(r"(?i)\bAutoDetect\s*=\s*(\S+)", line)
        if kind and re.search(r"(?i)\bNodeName\s*=", line):
            return False
        if kind:
            found = kind[1].lower() == "nvml"
    return found


def read_gres_conf():
    """The text of the gres.conf Slurm reads here, "" without one."""
    try:
        with open(gres_topology.gres_conf(gres_topology.SLURM_DIR), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def policy_since(folder=None):
    """When the sizes jobs get last changed: the later of slurm.conf's and the submit
    policy's writing, 0 without either. A job from before has what held then, right or
    wrong, until it ends."""
    folder = folder or gres_topology.SLURM_DIR
    times = [0]
    for name in ("slurm.conf", "job_submit.lua"):
        with contextlib.suppress(OSError):
            times.append(os.stat(os.path.join(folder, name)).st_mtime)
    return max(times)


def off_default(jobs_data, nodes_data, partitions, config, policy, since=0):
    """The slurm_job_off_default series of the jobs, where the submit POLICY (site.info's
    submit_policy) sizes them by the partitions' defaults; PARTITIONS: `scontrol show
    partition -o`. One submitted before SINCE is of an earlier policy, and is told so: left
    out, a job a faulty policy sized was seen no more once the fault was mended. So is one
    that was requeued: Slurm gives it a new submit time then, and keeps the size it was
    submitted with where the policy sets it (two threads a core; measured, 26.05.6 and
    26.11.1), so an old job a preemption started anew blamed the policy of today. What that
    does wrong shows at a job that never was."""
    lines = [
        "# HELP slurm_job_off_default The share of its default CPUs or memory a job has, where not all of it.",
        "# TYPE slurm_job_off_default gauge",
    ]
    rules = {
        "gpu_jobs": bool(policy.get("gpu_jobs_use_defaults")),
        "cpu_jobs": bool(policy.get("cpu_jobs_use_default_memory")),
    }
    defaults = slurm.partition_defaults(partitions)
    for job in jobs_data["jobs"]:
        of = "earlier" if slurm.of_before(job, since) else "current"
        for what, share in slurm.off_default(job, defaults, nodes_data, config, **rules).items():
            lines.append(
                series("slurm_job_off_default", {**job_labels(job), "what": what, "policy": of}, share)
            )
    return "\n".join(lines) + "\n"


def job_labels(job):
    """The labels of a series of one job."""
    return {
        "user": job["user_name"], "account": job.get("account") or "", "partition": job.get("partition") or "",
        "qos": job.get("qos") or "", "job_id": slurm.job_label(job),
    }  # fmt: skip


def textfile(jobs_data, nodes_data, now=None, max_age=MAX_AGE, gres_conf="", partitions=()):
    """The metrics for a `scontrol -d --json show jobs` and a `show nodes` reply, read
    at NOW (default: the current time), stale once MAX_AGE seconds old; GRES_CONF is
    gres.conf's text, PARTITIONS the records of a `show partitions` reply
    (slurm.job_unrunnable)."""
    lines = [
        "# HELP slurm_metrics_updated_timestamp_seconds When this data was read from Slurm.",
        "# TYPE slurm_metrics_updated_timestamp_seconds gauge",
        series("slurm_metrics_updated_timestamp_seconds", {}, int(time.time() if now is None else now)),
        "# HELP slurm_metrics_max_age_seconds How old this data may grow before it is stale.",
        "# TYPE slurm_metrics_max_age_seconds gauge",
        series("slurm_metrics_max_age_seconds", {}, int(max_age)),
        "# HELP slurm_gpu_allocated 1 for each GPU a job holds.",
        "# TYPE slurm_gpu_allocated gauge",
    ]
    for job in jobs_data["jobs"]:
        if not vocab.job_holds(job["job_state"]):
            continue
        gpus, types = slurm.job_gpus(job)
        for host, index in gpus:
            labels = {
                "node": host, "gpu": index, "gpu_type": types[(host, index)], "user": job["user_name"],
                "account": job.get("account") or "", "partition": job.get("partition") or "",
                "qos": job.get("qos") or "", "job_id": slurm.job_label(job),
            }  # fmt: skip
            lines.append(series("slurm_gpu_allocated", labels, 1))
    lines += [
        "# HELP slurm_job_unrunnable Since when a job Slurm judged never to run waits (its submit time).",
        "# TYPE slurm_job_unrunnable gauge",
    ]
    for job in jobs_data["jobs"]:
        if slurm.job_unrunnable(job, partitions):
            lines.append(
                series("slurm_job_unrunnable", job_labels(job), int(slurm.num(job.get("submit_time")) or 0))
            )
    waiting = [w for w in map(slurm.job_waiting, jobs_data["jobs"]) if w]
    for name, what, value in (
        ("slurm_waiting_jobs", "Jobs waiting, each task of an array one.", sum(w[0] for w in waiting)),
        ("slurm_waiting_gpus", "GPUs the waiting jobs ask for.", sum(w[1] for w in waiting)),
    ):
        lines += [f"# HELP {name} {what}", f"# TYPE {name} gauge", series(name, {}, value)]
    lines += [
        "# HELP slurm_gpu_configured GPUs configured on a node, by type.",
        "# TYPE slurm_gpu_configured gauge",
    ]
    for node in nodes_data["nodes"]:
        for gtype, count in sorted(slurm.node_gpus(node.get("gres")).items()):
            lines.append(series("slurm_gpu_configured", {"node": node["name"], "gpu_type": gtype}, count))
    lines += [
        "# HELP slurm_gpu_nvml_order 1 when Slurm's GPU indexes on the node are NVML's, 0 when not known to be.",
        "# TYPE slurm_gpu_nvml_order gauge",
    ]
    ordered = int(nvml_order(gres_conf))
    for node in nodes_data["nodes"]:
        if slurm.node_gpus(node.get("gres")):
            lines.append(series("slurm_gpu_nvml_order", {"node": node["name"]}, ordered))
    lines += [
        "# HELP slurm_node_out_since_seconds Since when a node is down or drained, with Slurm's reason.",
        "# TYPE slurm_node_out_since_seconds gauge",
    ]
    # The reason is free text: a label only here, where a series lasts as long as the outage.
    for node in nodes_data["nodes"]:
        reason = node.get("reason") or ""
        kind = out_kind(node["state"], reason)
        if kind:
            labels = {"node": node["name"], "kind": kind, "reason": reason[:REASON_LENGTH]}
            since = slurm.num(node.get("reason_changed_at")) or 0
            lines.append(series("slurm_node_out_since_seconds", labels, int(since)))
    for name, help_text, value in (
        ("slurm_node_state", "Slurm's base state of a node, 1 for the current one.", None),
        ("slurm_node_drain", "1 when the node's drain flag is set.", vocab.node_drain),
        ("slurm_node_schedulable", "1 when a new job can start on the node.", vocab.node_schedulable),
    ):
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
        for node in nodes_data["nodes"]:
            if value is None:
                lines.append(series(name, {"node": node["name"], "state": vocab.node_base(node["state"])}, 1))
            else:
                lines.append(series(name, {"node": node["name"]}, int(value(node["state"]))))
    return "\n".join(lines) + "\n"


USAGE = "usage: metrics [--max-age SECONDS] PATH  (a node_exporter textfile, e.g. .../slurm-gpu.prom)"


# What of the accounting database the site declares: its word there, and sacctmgr's for it.
DECLARED = (("qos", "qos", "Name"), ("accounts", "account", "Account"), ("clusters", "cluster", "Cluster"))


def undeclared(declared, run=slurm.run):
    """slurm_accounting_undeclared{kind,name}: each QoS, account and cluster of the
    accounting database that the site's files do not declare (DECLARED, the site's facts):
    Slurm's own QoS come back, one made by hand, or one a deploy keeps while a job uses it.
    Nothing where the database does not answer, which has an alert of its own, or where no
    file declares them."""
    if not declared:
        return ""
    lines = [
        "# HELP slurm_accounting_undeclared 1 for a QoS, account or cluster in Slurm's accounting that no file declares.",
        "# TYPE slurm_accounting_undeclared gauge",
    ]
    try:
        for key, kind, column in DECLARED:
            names = run("sacctmgr", "-nP", "show", kind, f"format={column}").split()
            for name in sorted(set(names) - set(declared.get(key) or names)):
                lines.append(series("slurm_accounting_undeclared", {"kind": kind, "name": name}, 1))
    except slurm.Error:
        return ""
    return "\n".join(lines) + "\n"


def user_teams(load=slurm.load):
    """slurm_user_teams{user,teams}: whose GPU quota each person's jobs count against. Nothing
    on a cluster without teams, or where the database does not answer (an alert of its own)."""
    try:
        assoc = load("associations")
        teams = quota.Teams(assoc, load("qos"), None)
    except (slurm.Error, slurm.SchemaError):
        return ""
    people = sorted({a["user"] for a in assoc["associations"] if a.get("user") and teams.of(a["user"])})
    if not people:
        return ""
    lines = [
        "# HELP slurm_user_teams 1 for each person whose jobs count against a team's GPU quota.",
        "# TYPE slurm_user_teams gauge",
        *(series("slurm_user_teams", {"user": u, "teams": ", ".join(teams.of(u))}, 1) for u in people),
    ]
    return "\n".join(lines) + "\n"


def measured(max_age):
    """The whole file, from what Slurm says now."""
    jobs, nodes = slurm.load("jobs_detail"), slurm.load("nodes")
    over = any(job.get("state_reason") in vocab.OVER_CPU_LIMIT for job in jobs["jobs"])
    limits = slurm.load("partitions")["partitions"] if over else ()
    text = textfile(jobs, nodes, max_age=max_age, gres_conf=read_gres_conf(), partitions=limits)
    text += undeclared(site.info().get("accounting")) + user_teams()
    policy = site.info().get("submit_policy") or {}
    if not (policy.get("gpu_jobs_use_defaults") or policy.get("cpu_jobs_use_default_memory")):
        return text  # people size their jobs themselves
    partitions = slurm.run("scontrol", "--all", "show", "partition", "-o")
    return text + off_default(jobs, nodes, partitions, slurm.load("config"), policy, policy_since())


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    max_age = MAX_AGE
    if argv[:1] == ["--max-age"]:
        if len(argv) < 2 or not argv[1].isdigit() or int(argv[1]) <= 0:
            print(USAGE, file=sys.stderr)
            return CANNOT_RUN
        max_age, argv = int(argv[1]), argv[2:]
    if len(argv) != 1 or argv[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN
    return run_main("metrics", lambda: write_atomic(argv[0], measured(max_age)))


if __name__ == "__main__":
    sys.exit(main())
