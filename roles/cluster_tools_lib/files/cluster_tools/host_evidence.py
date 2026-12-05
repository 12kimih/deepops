"""host_evidence: the facts of a host its alerts state and no exporter gives.

    host-evidence CONFIG.json

An alert states the facts of its moment (scripts/deepops/alert_evidence.py): who, what,
how much. Three of them no exporter here reports, so an administrator had to log in to
read them. Node_exporter textfile series, every minute:

  host_evidence_gpu_process_bytes{device,user,process}
      The GPU memory of the processes that hold a GPU and are in no Slurm job
      (nvidia-smi's compute processes whose /proc/<pid>/cgroup is no job's,
      cluster_tools.job_cgroup), summed per card, user and command. device is the
      card as Slurm names it (nvidia<minor number>), the label the GPU alerts carry.
      A job's own processes are not listed: Slurm's allocation says whose they are.
  host_evidence_user_memory_bytes{user,source}
      The memory each person holds that the kernel cannot drop: anonymous and shared
      memory (anon and shmem of memory.stat; the page cache is left out, the kernel
      frees it before anyone is killed), of their logins (source "login":
      user-<uid>.slice) and of their jobs (source "job": each job's cgroup, the user
      its processes run as).
  host_evidence_unit_failed_info{name,result,detail}  1
      Each failed systemd unit: systemd's Result (exit-code, signal, timeout,
      oom-kill, start-limit-hit, ...) and, in detail, the main process's exit status
      or signal with it ("exit-code, status 1").
  host_evidence_unit_stopped_info{name}  1
      Each unit the host starts at boot (a service, socket, timer or path among
      default.target's dependencies) that ran for STOPPED_AFTER seconds or more since
      boot and is now neither running nor failed: something stopped it. A package's
      script stopped the accounting database this way and no exporter said so
      (2026-12-05): node_exporter gives a unit's state, not that it is meant to run.
      Left out: a oneshot that does not stay active, a service a timer, path or
      socket starts, and what ran only briefly (a boot-time job).
  host_evidence_last_success_timestamp_seconds
      When this was measured.

A source that is not there is left out and never fails the run: a host without NVIDIA
GPUs has no nvidia-smi, cgroup v1 has no memory.stat of this layout. One that is there
and does not answer is said on stderr (the journal) and left out the same way, so one
hung nvidia-smi does not cost the other facts.

CONFIG: proc_root, cgroup_root, textfile, and the commands nvidia_smi and systemctl.
It reads and changes nothing. Python 3.9 or newer, standard library only.
"""

import os
import re
import shutil
import sys
import time
from collections import Counter

from . import config, job_cgroup, proc, prom
from .cli import run_main
from .exits import CANNOT_RUN
from .files import write_textfile

CONFIG_KEYS = {"proc_root": str, "cgroup_root": str, "textfile": str, "nvidia_smi": str, "systemctl": str}
USER_SLICE = re.compile(r"^user-(\d+)\.slice$")
# memory.stat's counts of what cannot be dropped under pressure.
HELD = ("anon", "shmem")
# How the main process of a unit ended (ExecMainCode: the CLD_* of waitid(2)).
ENDED = {"1": "status", "2": "signal", "3": "signal"}
TIMEOUT = 15
# The units systemd is asked for among a target's dependencies, as it lists them.
LISTED = re.compile(r"([A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(?:service|socket|timer|path))\s*$")
# How long a unit must have run for its stop to be one: a job of the boot runs seconds.
STOPPED_AFTER = 600
STOPPED = "Id,LoadState,ActiveState,Type,RemainAfterExit,TriggeredBy,ActiveEnterTimestampMonotonic,InactiveEnterTimestampMonotonic"


def load_config(path):
    """The config roles/host_evidence writes (cluster_tools.config)."""
    return config.require(path, CONFIG_KEYS)


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:  # a process or cgroup gone meanwhile
        return None


def name_of(uid):
    import pwd

    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def uid_of(status):
    """The real uid of /proc/<pid>/status, or None."""
    for line in (status or "").splitlines():
        if line.startswith("Uid:"):
            return int(line.split()[1])
    return None


def answer(argv, what):
    """ARGV's output, or None (said on stderr) when it fails or hangs."""
    try:
        return proc.run(argv, timeout=TIMEOUT, capture_output=True, text=True).stdout
    except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        print(f"host-evidence: {what}: {e}", file=sys.stderr)
        return None


def lines(text):
    return [line for line in (text or "").splitlines() if line.strip()]


def gpu_processes(nvidia_smi, proc_root):
    """{(device, user, command): bytes} of the GPU processes in no Slurm job, or {} where
    NVIDIA_SMI is not installed or does not answer."""
    if not (os.path.isabs(nvidia_smi) and os.access(nvidia_smi, os.X_OK)) and not shutil.which(nvidia_smi):
        return {}
    cards = answer([nvidia_smi, "--query-gpu=uuid,minor_number", "--format=csv,noheader"], "nvidia-smi")
    apps = answer(
        [nvidia_smi, "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
        "nvidia-smi",
    )
    if cards is None or apps is None:
        return {}
    device = {}
    for line in lines(cards):
        uuid, _, minor = (part.strip() for part in line.partition(","))
        if minor.isdigit():
            device[uuid] = f"nvidia{minor}"
    out = Counter()
    for line in lines(apps):
        uuid, pid, used = (part.strip() for part in (line.split(",") + ["", ""])[:3])
        if uuid not in device or not pid.isdigit():
            continue
        base = os.path.join(proc_root, pid)
        kind, _ = job_cgroup.classify(read(os.path.join(base, "cgroup")))
        uid = uid_of(read(os.path.join(base, "status")))
        if kind in ("job", "bad") or uid is None:  # a job's own, or gone meanwhile
            continue
        command = (read(os.path.join(base, "comm")) or "").strip()
        # nvidia-smi gives MiB, or "[N/A]" where the driver cannot tell (some containers).
        out[(device[uuid], name_of(uid), command)] += int(used) * 2**20 if used.isdigit() else 0
    return dict(out)


def held(cgroup):
    """The bytes of CGROUP (a directory) the kernel cannot drop, or None without a
    memory.stat of the cgroup v2 layout."""
    stat = read(os.path.join(cgroup, "memory.stat"))
    if stat is None:
        return None
    fields = dict(line.split()[:2] for line in stat.splitlines() if len(line.split()) >= 2)
    if not all(fields.get(k, "").isdigit() for k in HELD):
        return None
    return sum(int(fields[k]) for k in HELD)


def login_memory(cgroup_root):
    """{user: bytes} of each user-<uid>.slice."""
    out, base = {}, os.path.join(cgroup_root, "user.slice")
    for entry in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        match = USER_SLICE.match(entry)
        size = held(os.path.join(base, entry)) if match else None
        if size is not None:
            out[name_of(int(match[1]))] = size
    return out


def job_memory(proc_root, cgroup_root):
    """{user: bytes} of the Slurm jobs here, each job's cgroup counted once and given to
    the user its processes run as (job_cgroup.owner)."""
    uids = {}
    for pid in os.listdir(proc_root) if os.path.isdir(proc_root) else []:
        if not pid.isdigit():
            continue
        path = job_cgroup.job_path(read(os.path.join(proc_root, pid, "cgroup")))
        uid = uid_of(read(os.path.join(proc_root, pid, "status"))) if path else None
        if uid is not None:
            uids.setdefault(path, Counter())[uid] += 1
    out = Counter()
    for path, counts in sorted(uids.items()):
        size = held(os.path.join(cgroup_root, path.lstrip("/")))
        if size is not None:
            out[name_of(job_cgroup.owner(counts))] += size
    return dict(out)


def failed_units(systemctl):
    """{unit: (result, detail)} of the failed units, or {} where SYSTEMCTL does not
    answer."""
    listed = answer(
        [systemctl, "list-units", "--state=failed", "--all", "--plain", "--no-legend"], "systemctl"
    )
    names = [line.split()[0] for line in lines(listed)]
    if not names:
        return {}
    shown = answer([systemctl, "show", "--property=Id,Result,ExecMainCode,ExecMainStatus", "--", *names],
                   "systemctl show")  # fmt: skip
    out = {}
    for block in (shown or "").split("\n\n"):  # one block a unit, a blank line between
        unit = dict(line.partition("=")[::2] for line in lines(block))
        if not unit.get("Id"):
            continue
        result = unit.get("Result", "")
        how = ENDED.get(unit.get("ExecMainCode", ""))
        out[unit["Id"]] = (result, f"{result}, {how} {unit['ExecMainStatus']}" if how else result)
    return out


def stopped_units(systemctl):
    """The units the host starts at boot that ran and were stopped (see the module's
    text), or [] where SYSTEMCTL does not answer."""
    listed = answer([systemctl, "list-dependencies", "--plain", "--all", "--no-pager", "default.target"],
                    "systemctl list-dependencies")  # fmt: skip
    names = sorted({found.group(1) for found in map(LISTED.search, lines(listed)) if found})
    if not names:
        return []
    shown = answer([systemctl, "show", "--no-pager", f"--property={STOPPED}", "--", *names], "systemctl show")
    out = []
    for block in (shown or "").split("\n\n"):
        unit = dict(line.partition("=")[::2] for line in lines(block))
        name = unit.get("Id", "")
        if unit.get("LoadState") != "loaded" or unit.get("ActiveState") != "inactive":
            continue
        try:  # microseconds since boot; 0 for never
            began, ended = (
                int(unit["ActiveEnterTimestampMonotonic"]),
                int(unit["InactiveEnterTimestampMonotonic"]),
            )
        except (KeyError, ValueError):
            continue
        if not began or ended - began < STOPPED_AFTER * 1_000_000:
            continue
        if name.endswith(".service") and (
            unit.get("TriggeredBy")
            or (unit.get("Type") == "oneshot" and unit.get("RemainAfterExit") != "yes")
        ):
            continue
        out.append(name)
    return out


def collect(cfg, now=None):
    """{series: value} of this host."""
    values = {}
    for (device, user, command), size in gpu_processes(cfg["nvidia_smi"], cfg["proc_root"]).items():
        values[prom.key("host_evidence_gpu_process_bytes", device=device, user=user, process=command)] = size
    for source, table in (("login", login_memory(cfg["cgroup_root"])),
                          ("job", job_memory(cfg["proc_root"], cfg["cgroup_root"]))):  # fmt: skip
        for user, size in table.items():
            values[prom.key("host_evidence_user_memory_bytes", user=user, source=source)] = size
    for name, (result, detail) in failed_units(cfg["systemctl"]).items():
        # "name" as node_exporter's unit series have it (prom.key takes the series' name first)
        labels = {"name": name, "result": result, "detail": detail}
        values[("host_evidence_unit_failed_info", tuple(sorted(labels.items())))] = 1
    for name in stopped_units(cfg["systemctl"]):
        values[("host_evidence_unit_stopped_info", (("name", name),))] = 1
    values[prom.key("host_evidence_last_success_timestamp_seconds")] = int(
        time.time() if now is None else now
    )
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: host-evidence CONFIG.json", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        write_textfile(cfg["textfile"], prom.render(collect(cfg)))

    return run_main("host-evidence", body)


if __name__ == "__main__":
    sys.exit(main())
