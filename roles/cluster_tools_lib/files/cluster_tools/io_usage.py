"""io-usage: who does I/O on this node, by Slurm job and by login, every minute.

    io-usage CONFIG.json

Node_exporter textfile series:

  io_usage_job_read_bytes_total, io_usage_job_written_bytes_total,
  io_usage_job_read_syscalls_total, io_usage_job_written_syscalls_total {job_id, cgroup, user}
      Each running job's syscall I/O: rchar and wchar (and the calls, syscr and
      syscw: many small reads load a hard disk as few large ones do not) of /proc/<pid>/io summed over
      the processes under its job cgroup (cluster_tools.job_cgroup, from the cgroup
      structure: Slurm 26.05 names the directory by the job's SLUID, older Slurm
      job_<id>). cgroup is that directory; job_id is what Slurm says the processes'
      job is (scontrol listpids: node-local, from the slurmstepds), kept once known,
      and "" while it is not. A reaped child's counts move into its
      parent's (the kernel adds them at wait()), so tasks that already exited still
      count; a process that leaves taking its counts with it (its parent is not in
      the job: a step ending) is kept as counted, so the counter never goes back. rchar and wchar
      count every read and write call, page cache, pipes and sockets included: they
      rank jobs by how much they read and write, they are not bytes on a disk or on
      the NFS wire (node_exporter's mountstats counts those per mount).
  io_usage_login_read_bytes_total, io_usage_login_written_bytes_total,
  io_usage_login_read_ios_total, io_usage_login_written_ios_total {user, device}
      Each login's block I/O per disk (rbytes, wbytes, rios and wios of io.stat in the
      user's user-<uid>.slice): what people do on the node itself, outside jobs. A disk
      that saturates on seeks (a hard disk) is loaded by the count of I/Os as much as
      by their bytes: a scan of many small files moves few bytes and keeps it busy.
  io_usage_login_cost_seconds_total {user, device}
      Where iocost is on for the disk (roles/io_fairness), the disk time the kernel
      charged the login (cost.usage of io.stat, microseconds of the disk's measured
      model): the same model the rules estimate with elsewhere, counted exactly.
  io_usage_device_mount {device, mountpoint}
      Which local disk holds each of the mounts named (the measured exports, on the
      NFS server: the disk a login's io.stat names its I/O on, a partition's being its
      disk's). A mount with no block device of its own here (an NFS client's) has none.
  io_usage_slice_pressure_seconds_total {slice, kind}
      How long tasks of each slice waited for I/O (io.pressure: some, full).

and io_usage_job_unmapped (the job cgroups counted with no job id: listpids failed or
did not list them) and io_usage_last_success_timestamp_seconds. The state file keeps
each job's counter and id across runs. CONFIG: proc_root, cgroup_root, sys_root, slices
(cgroups, relative to cgroup_root, whose pressure is reported), textfile, state_file;
scontrol (the command, the Slurm install's; default: scontrol on PATH); mounts (the
measured mounts whose local disk is named; default none). Python 3.9 or
newer, standard library only.
"""

import json
import os
import pwd
import re
import sys
import time
from collections import Counter

from . import config, job_cgroup, proc
from .blockdev import device_name, whole_disk_of
from .files import write_atomic, write_textfile

CONFIG_KEYS = {"proc_root": str, "cgroup_root": str, "sys_root": str, "slices": list, "textfile": str,
               "state_file": str}  # fmt: skip
# mounts: added 2026-12-01; a config written before names none.
CONFIG_OPTIONAL = {"scontrol": str, "mounts": list}
# listpids asks each slurmstepd on the node over its socket; one that hangs must not
# take the run (TimeoutStartSec=50s) with it.
LISTPIDS_TIMEOUT = 15
USER_SLICE = re.compile(r"^user-(\d+)\.slice$")
# /proc/<pid>/io's counts a job sums, in the order a process's entry keeps them, around
# its parent's pid: [rchar, wchar, ppid, syscr, syscw] (the order of a state file of before
# 2026-12-01, which kept the first three).
PROC_IO = ("rchar", "wchar", "syscr", "syscw")
PPID = 2
# Each count a job reports, and where a process's entry holds it.
COUNTS = ("read", "written", "read_calls", "written_calls")
AT = (0, 1, 3, 4)


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if not all(isinstance(s, str) and s for s in cfg["slices"]):
        raise config.ConfigError(f"{path}: slices must be cgroup paths")
    return cfg


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:  # a process or cgroup gone meanwhile
        return None


def name_of(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def process(proc_root, pid):
    """(job cgroup, key, ppid, uid, [rchar, wchar, syscr, syscw]) of PID, or None when it is in no job or
    gone. A key is "pid:start time", so a reused pid is another process."""
    kind, cgroups = job_cgroup.classify(read(os.path.join(proc_root, pid, "cgroup")))
    if kind != "job":
        return None
    io, status = read(os.path.join(proc_root, pid, "io")), read(os.path.join(proc_root, pid, "status"))
    stat = read(os.path.join(proc_root, pid, "stat"))
    if io is None or status is None or stat is None:
        return None
    fields = dict(line.split(":", 1) for line in io.splitlines() if ":" in line)
    status_fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    uid = int(status_fields.get("Uid", "0").split()[0])
    ppid = status_fields.get("PPid", "0").strip()
    start = stat.rsplit(")", 1)[-1].split()[19]  # field 22, after the command's parentheses
    return cgroups[0], f"{pid}:{start}", ppid, uid, [int(fields.get(k, 0)) for k in PROC_IO]


def jobs(proc_root):
    """{job cgroup: {"procs": {key: [rchar, wchar, ppid, syscr, syscw]}, "uid"}}: the job's live
    processes, and its user, the most common uid among them other than root (root's:
    slurmstepd)."""
    out, uids = {}, {}
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        row = process(proc_root, pid)
        if row is None:
            continue
        job, key, ppid, uid, (rchar, wchar, syscr, syscw) = row
        out.setdefault(job, {"procs": {}})["procs"][key] = [rchar, wchar, ppid, syscr, syscw]
        uids.setdefault(job, Counter())[uid] += 1
    for job, counts in uids.items():
        people = [uid for uid, _ in counts.most_common() if uid != 0]
        out[job]["uid"] = people[0] if people else 0
    return out


def listpids(scontrol):
    """{pid: job id} of every process Slurm tracks on this node (scontrol listpids, its
    PID and JOBID columns), or None when scontrol fails: said on stderr."""
    rc, out, err = proc.outcome([scontrol, "listpids"], timeout=LISTPIDS_TIMEOUT)
    lines = out.splitlines()
    header = lines[0].split() if lines else []
    if rc != 0 or "PID" not in header or "JOBID" not in header:
        why = (err.splitlines() or [f"exit {rc}, no PID JOBID header"])[-1]
        print(f"io-usage: {scontrol} listpids: {why}; job ids unknown", file=sys.stderr)
        return None
    pid_at, job_at = header.index("PID"), header.index("JOBID")
    out = {}
    for line in lines[1:]:
        cols = line.split()
        if len(cols) == len(header) and cols[pid_at].isdigit() and cols[job_at] not in ("", "-"):
            out[cols[pid_at]] = cols[job_at]
    return out


def job_ids(now, pids, state):
    """{job cgroup: job id}: the id Slurm gives most of its processes (PIDS, listpids),
    else the one STATE kept for it, else ""."""
    out = {}
    for cgroup, seen in now.items():
        ids = Counter(pids.get(key.split(":")[0]) for key in seen["procs"]) if pids else Counter()
        ids.pop(None, None)
        known = ids.most_common(1)[0][0] if ids else state.get(cgroup, {}).get("job_id", "")
        out[cgroup] = known
    return out


def carry(now, state):
    """{job: {"read", "written", "uid"}}: counters that never go back. A process gone since
    the last run whose parent is still one of the job's processes was reaped into it (the
    parent's counts now hold its own); one whose parent is not took its counts away, so
    they are kept as lost. STATE ({job: {"procs", "lost"}}) is updated; jobs gone leave it."""
    out = {}
    for job, seen in now.items():
        prev = state.get(job, {"procs": {}})
        # A state written before 2026-12-01 kept bytes only: its calls start at 0.
        lost = (list(prev.get("lost") or []) + [0] * len(COUNTS))[: len(COUNTS)]
        live_pids = {key.split(":")[0] for key in seen["procs"]}
        for key, kept in prev.get("procs", {}).items():
            if key not in seen["procs"] and kept[PPID] not in live_pids:
                for i, at in enumerate(AT):
                    lost[i] += kept[at] if at < len(kept) else 0
        out[job] = {name: sum(p[at] for p in seen["procs"].values()) + lost[i]
                    for i, (name, at) in enumerate(zip(COUNTS, AT))}  # fmt: skip
        out[job]["uid"] = seen["uid"]
        state[job] = {"procs": seen["procs"], "lost": lost}
    for job in set(state) - set(now):
        del state[job]
    return out


# io.stat's keys a login row keeps, in its order: bytes and I/Os each way, and the
# disk time iocost charged (cost.usage, microseconds; only while iocost is on for the
# disk, blk-iocost's ioc_pd_stat).
LOGIN_KEYS = ("rbytes", "wbytes", "rios", "wios", "cost.usage")


def logins(cgroup_root, sys_root):
    """[(user, device name, {key: value})] from each user-<uid>.slice's io.stat, with the
    LOGIN_KEYS it shows (cost.usage only where iocost is on)."""
    rows = []
    base = os.path.join(cgroup_root, "user.slice")
    for entry in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        match = USER_SLICE.match(entry)
        stat = read(os.path.join(base, entry, "io.stat")) if match else None
        for line in (stat or "").splitlines():
            device, *pairs = line.split()
            values = dict(pair.split("=", 1) for pair in pairs if "=" in pair)
            kept = {k: int(values[k]) for k in LOGIN_KEYS if values.get(k, "").isdigit()}
            rows.append((name_of(int(match[1])), device_name(sys_root, device), kept))
    return rows


def device_mounts(mounts, sys_root):
    """[(device name, mount)]: the whole disk under each of MOUNTS that has one here."""
    rows = []
    for mount in mounts:
        try:
            disk = whole_disk_of(mount, sys_root)
        except OSError:  # not mounted here
            continue
        if disk:
            rows.append((device_name(sys_root, disk), mount))
    return rows


def pressure(cgroup_root, slices):
    """[(slice, kind, seconds)] from each slice's io.pressure totals (microseconds)."""
    rows = []
    for name in slices:
        text = read(os.path.join(cgroup_root, name, "io.pressure")) or ""
        for line in text.splitlines():
            kind, *pairs = line.split()
            total = dict(pair.split("=", 1) for pair in pairs if "=" in pair).get("total")
            if total is not None:
                rows.append((name, kind, int(total) / 1e6))
    return rows


# (metric, io.stat key, help, scale): a login's counters, one family each.
LOGIN_FAMILIES = (
    (
        "io_usage_login_read_bytes_total",
        "rbytes",
        "Bytes the login's processes read from the disk (io.stat).",
        1,
    ),
    (
        "io_usage_login_written_bytes_total",
        "wbytes",
        "Bytes the login's processes wrote to the disk (io.stat).",
        1,
    ),
    ("io_usage_login_read_ios_total", "rios", "Reads the login's processes issued to the disk (io.stat).", 1),
    (
        "io_usage_login_written_ios_total",
        "wios",
        "Writes the login's processes issued to the disk (io.stat).",
        1,
    ),
    (
        "io_usage_login_cost_seconds_total",
        "cost.usage",
        "Disk time iocost charged the login, by the disk's measured model (io.stat cost.usage).",
        1e-6,
    ),
)


def label(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def textfile(job_rows, login_rows, pressure_rows, now, ids=None, mount_rows=()):
    out, ids = [], ids or {}

    def family(name, kind, text, rows):
        out.extend([f"# HELP {name} {text}", f"# TYPE {name} {kind}"])
        for labels, value in rows:
            body = ",".join(f'{k}="{label(v)}"' for k, v in labels.items())
            out.append(f"{name}{{{body}}} {value}")

    for side, verb in (("read", "read"), ("written", "written")):
        family(f"io_usage_job_{side}_bytes_total", "counter",
               f"Bytes the job's processes {verb} through system calls (rchar/wchar; page cache and pipes included).",
               [({"job_id": ids.get(job, ""), "cgroup": job, "user": name_of(v["uid"])}, v[side])
                for job, v in sorted(job_rows.items())])  # fmt: skip
    for side, counter in (("read", "syscr"), ("written", "syscw")):
        family(f"io_usage_job_{side}_syscalls_total", "counter",
               f"The job's processes' {side.replace('written', 'write')} system calls ({counter}): with the bytes, how small its I/Os are.",
               [({"job_id": ids.get(job, ""), "cgroup": job, "user": name_of(v["uid"])}, v[f"{side}_calls"])
                for job, v in sorted(job_rows.items())])  # fmt: skip
    family("io_usage_job_unmapped", "gauge", "Job cgroups counted whose job id Slurm did not give (scontrol listpids).",
           [({}, sum(1 for job in job_rows if not ids.get(job)))])  # fmt: skip
    for name, key, text, scale in LOGIN_FAMILIES:
        family(name, "counter", text,
               [({"user": u, "device": d}, v[key] * scale) for u, d, v in login_rows if key in v])  # fmt: skip
    family("io_usage_device_mount", "gauge", "The local disk under a measured mount (1).",
           [({"device": d, "mountpoint": m}, 1) for d, m in mount_rows])  # fmt: skip
    family("io_usage_slice_pressure_seconds_total", "counter", "Time the slice's tasks waited for I/O (io.pressure).",
           [({"slice": s, "kind": k}, v) for s, k, v in pressure_rows])  # fmt: skip
    family(
        "io_usage_last_success_timestamp_seconds", "gauge", "When io-usage last counted.", [({}, int(now))]
    )
    return "\n".join(out) + "\n"


def run(cfg, now=None):
    now = time.time() if now is None else now
    try:
        with open(cfg["state_file"]) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    live = jobs(cfg["proc_root"])
    pids = listpids(cfg.get("scontrol", "scontrol")) if live else {}  # no job here: no Slurm to ask
    ids = job_ids(live, pids, state)
    counted = carry(live, state)
    for cgroup, job_id in ids.items():
        state[cgroup]["job_id"] = job_id
    text = textfile(counted, logins(cfg["cgroup_root"], cfg["sys_root"]), pressure(cfg["cgroup_root"], cfg["slices"]),
                    now, ids, device_mounts(cfg.get("mounts", []), cfg["sys_root"]))  # fmt: skip
    os.makedirs(os.path.dirname(os.path.abspath(cfg["state_file"])), exist_ok=True)
    write_atomic(cfg["state_file"], json.dumps(state), mode=0o600)
    write_textfile(cfg["textfile"], text)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[0])
    except config.ConfigError as e:
        print(f"io-usage: {e}", file=sys.stderr)
        return 2
    return run(cfg)


if __name__ == "__main__":
    sys.exit(main())
