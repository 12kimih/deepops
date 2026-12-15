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
  io_usage_job_storage_read_bytes_total, io_usage_job_storage_written_bytes_total
  {job_id, cgroup, user}
      What the same processes fetched from storage and dirtied for it: read_bytes, and
      write_bytes less cancelled_write_bytes, of /proc/<pid>/io. The kernel counts a read
      there where it misses the page cache and goes to a block device (submit_bio) or
      to an NFS server (the NFS client's read_folio, readahead and direct reads), mmap
      faults included, and a write where a page is first dirtied (any filesystem that
      writes back: local or NFS). A page cache hit, tmpfs, a pipe or a socket counts in
      rchar and wchar and not here: what a job read through the cache from its local
      /tmp says nothing of the NFS server.
  io_usage_job_local_read_bytes_total, io_usage_job_local_written_bytes_total
  {job_id, cgroup, user, device}
      The job cgroup's block I/O on each local disk (rbytes and wbytes of its io.stat),
      where Slurm enabled the io controller for job cgroups (cgroup.conf
      EnableExtraControllers): with the storage counts above, what of a job's storage
      I/O was not local. Without the controller there is no io.stat and no series.
  io_usage_login_read_bytes_total, io_usage_login_written_bytes_total,
  io_usage_login_read_ios_total, io_usage_login_written_ios_total {user, device}
      Each login's block I/O per disk (rbytes, wbytes, rios and wios of io.stat in the
      user's user-<uid>.slice): what people do on the node itself, outside jobs. A disk
      that saturates on seeks (a hard disk) is loaded by the count of I/Os as much as
      by their bytes: a scan of many small files moves few bytes and keeps it busy.
  io_usage_login_syscall_read_bytes_total, io_usage_login_syscall_written_bytes_total {user}
      The bytes of the read and write calls of each login's processes, counted as a
      job's are (rchar and wchar, under user-<uid>.slice): the only count a person's
      work on a network filesystem leaves on a login node, whose io.stat is the node's
      own disks.
  io_usage_login_cost_seconds_total {user, device}
      Where iocost is on for the disk (roles/io_fairness), the disk time the kernel
      charged the login (cost.usage of io.stat, microseconds of the disk's measured
      model): the same model the rules estimate with elsewhere, counted exactly.
  io_usage_service_read_bytes_total, io_usage_service_written_bytes_total,
  io_usage_service_read_ios_total, io_usage_service_written_ios_total {service, device}
      The same of each system service (system.slice/<name>.service) on the disks under
      the mounts named: the host's own work on a measured disk (a scan of every file, a
      backup), which no person's count holds. The NFS server's threads are in no
      service. A service that ended leaves no counts.
  io_usage_device_mount {device, mountpoint}
      Which local disk holds each of the mounts named (the measured exports, on the
      NFS server: the disk a login's io.stat names its I/O on, a partition's being its
      disk's). A mount with no block device of its own here (an NFS client's) has none.
  io_usage_scale_read_bytes_total, io_usage_scale_written_bytes_total,
  io_usage_scale_reads_total, io_usage_scale_writes_total, io_usage_scale_opens_total,
  io_usage_scale_closes_total, io_usage_scale_readdirs_total,
  io_usage_scale_inode_updates_total {filesystem}
      What this node's programs asked of each IBM Storage Scale (GPFS) filesystem since
      its daemon started, by its own monitor (mmpmon fs_io_s), as mountstats counts an
      NFS mount. GPFS does its I/O outside the kernel's accounting: read_bytes and
      write_bytes of /proc/<pid>/io stay 0 for it (measured, 5.2.3 on kernel 5.14), so
      a job's share is by its syscall counts. No series where no client is installed.
  io_usage_scale_waiters, io_usage_scale_longest_waiter_seconds
      The threads of this node's Storage Scale daemon waiting now, and how long the
      longest has waited (mmdiag --waiters): IBM's first sign of a filesystem keeping
      its clients waiting (a token, a disk, the network). Read-only, at the minute.
  io_usage_slice_pressure_seconds_total {slice, kind}
      How long tasks of each slice waited for I/O (io.pressure: some, full).

and io_usage_job_unmapped (the job cgroups counted with no job id: listpids failed or
did not list them), io_usage_job_local_unmeasured (the job cgroups with no io.stat) and
io_usage_last_success_timestamp_seconds. The state file keeps
each job's counter and id across runs. CONFIG: proc_root, cgroup_root, sys_root, slices
(cgroups, relative to cgroup_root, whose pressure is reported), textfile, state_file;
scontrol (the command, the Slurm install's; default: scontrol on PATH); mounts (the
measured mounts whose local disk is named; default none); mmpmon and mmdiag (default:
where Storage Scale installs them). Python 3.9 or newer, standard library only.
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
from .prom import label_value as label

CONFIG_KEYS = {"proc_root": str, "cgroup_root": str, "sys_root": str, "slices": list, "textfile": str,
               "state_file": str}  # fmt: skip
# mounts: added 2026-12-01; a config written before names none.
CONFIG_OPTIONAL = {"scontrol": str, "mounts": list, "mmpmon": str, "mmdiag": str}
# listpids asks each slurmstepd on the node over its socket; one that hangs must not
# take the run (TimeoutStartSec=50s) with it.
LISTPIDS_TIMEOUT = 15
USER_SLICE = re.compile(r"^user-(\d+)\.slice$")
LOGIN = re.compile(r"^0::/user\.slice/(user-\d+\.slice)(?:/|$)", re.M)
MMPMON = "/usr/lpp/mmfs/bin/mmpmon"
MMPMON_TIMEOUT = 10
MMDIAG = "/usr/lpp/mmfs/bin/mmdiag"
# fs_io_s's fields (Administration Guide, "Display I/O statistics per mounted file
# system"), and the series each is.
SCALE = (("_br_", "read_bytes", "Bytes read"), ("_bw_", "written_bytes", "Bytes written"),
         ("_rdc_", "reads", "Read requests"), ("_wc_", "writes", "Write requests"),
         ("_oc_", "opens", "Files opened"), ("_cc_", "closes", "Files closed"),
         ("_dir_", "readdirs", "Directory reads"), ("_iu_", "inode_updates", "Inode updates"))  # fmt: skip
# /proc/<pid>/io's counts a job sums, in the order a process's entry keeps them, around
# its parent's pid: [rchar, wchar, ppid, syscr, syscw, read_bytes, write_bytes less
# cancelled_write_bytes] (a state file of before 2026-12-01 kept the first three, one of
# before the storage counts the first five: what it lacks counts from 0).
PROC_IO = ("rchar", "wchar", "syscr", "syscw", "read_bytes")
PPID = 2
# Each count a job reports, and where a process's entry holds it.
COUNTS = ("read", "written", "read_calls", "written_calls", "storage_read", "storage_written")
AT = (0, 1, 3, 4, 5, 6)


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
    """(job cgroup or login slice, key, ppid, uid, [rchar, wchar, syscr, syscw, read_bytes, written], the
    job's directory under the cgroup v2 root or None) of PID, or None when it is in neither
    or gone. WRITTEN is write_bytes less cancelled_write_bytes (a page dirtied, then
    truncated or deleted before it was written back, never reached a disk). A key is
    "pid:start time", so a reused pid is another process."""
    text = read(os.path.join(proc_root, pid, "cgroup"))
    kind, cgroups = job_cgroup.classify(text)
    login = LOGIN.search(text or "") if kind == "none" else None
    if kind != "job" and not login:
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
    written = max(int(fields.get("write_bytes", 0)) - int(fields.get("cancelled_write_bytes", 0)), 0)
    counts = [int(fields.get(k, 0)) for k in PROC_IO] + [written]
    return login[1] if login else cgroups[0], f"{pid}:{start}", ppid, uid, counts, job_cgroup.job_path(text)


def processes(proc_root):
    """{job cgroup or login slice: {"procs": {key: [rchar, wchar, ppid, syscr, syscw, read_bytes, written]},
    "uid", "path"}}: its live processes, its user (a slice's by its name; a job's the most
    common uid among them other than root, whose is slurmstepd), and the job's directory under the cgroup v2 root (None
    on cgroup v1)."""
    out, uids = {}, {}
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        row = process(proc_root, pid)
        if row is None:
            continue
        job, key, ppid, uid, (rchar, wchar, syscr, syscw, storage_read, storage_written), path = row
        entry = out.setdefault(job, {"procs": {}, "path": None})
        entry["procs"][key] = [rchar, wchar, ppid, syscr, syscw, storage_read, storage_written]
        entry["path"] = entry["path"] or path
        uids.setdefault(job, Counter())[uid] += 1
    for job, counts in uids.items():
        login = USER_SLICE.match(job)
        out[job]["uid"] = int(login[1]) if login else job_cgroup.owner(counts)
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
    they are kept as lost. A child reaped between the read of its parent and its own is in
    neither for that run, and a parent that ignores SIGCHLD never gets its children's
    counts: the figure then stays where it was until the sum passes it, since Prometheus
    reads a drop as a restart from 0 and counts the job's whole total again. STATE ({job:
    {"procs", "lost", "said"}}) is updated; jobs gone leave it."""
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
        said = prev.get("said") or {}
        out[job] = {name: max(sum(p[at] for p in seen["procs"].values()) + lost[i], said.get(name, 0))
                    for i, (name, at) in enumerate(zip(COUNTS, AT))}  # fmt: skip
        state[job] = {"procs": seen["procs"], "lost": lost, "said": dict(out[job])}
        out[job]["uid"] = seen["uid"]
    for job in set(state) - set(now):
        del state[job]
    return out


# io.stat's keys a login row keeps, in its order: bytes and I/Os each way, and the
# disk time iocost charged (cost.usage, microseconds; only while iocost is on for the
# disk, blk-iocost's ioc_pd_stat).
LOGIN_KEYS = ("rbytes", "wbytes", "rios", "wios", "cost.usage")


def io_stat(text, sys_root):
    """[(device name, {key: value})] of an io.stat's TEXT, with the LOGIN_KEYS it shows."""
    rows = []
    for line in (text or "").splitlines():
        device, *pairs = line.split()
        values = dict(pair.split("=", 1) for pair in pairs if "=" in pair)
        kept = {k: int(values[k]) for k in LOGIN_KEYS if values.get(k, "").isdigit()}
        rows.append((device_name(sys_root, device), kept))
    return rows


def logins(cgroup_root, sys_root):
    """[(user, device name, {key: value})] from each user-<uid>.slice's io.stat, with the
    LOGIN_KEYS it shows (cost.usage only where iocost is on)."""
    rows = []
    base = os.path.join(cgroup_root, "user.slice")
    for entry in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        match = USER_SLICE.match(entry)
        stat = read(os.path.join(base, entry, "io.stat")) if match else None
        rows += [(name_of(int(match[1])), device, kept) for device, kept in io_stat(stat, sys_root)]
    return rows


def services(cgroup_root, sys_root, devices):
    """[(service, device name, {key: value})] from the io.stat of each service directly
    under system.slice, on DEVICES (names) only, as logins() reads a login's."""
    rows = []
    base = os.path.join(cgroup_root, "system.slice")
    for entry in sorted(os.listdir(base)) if devices and os.path.isdir(base) else []:
        stat = read(os.path.join(base, entry, "io.stat")) if entry.endswith(".service") else None
        rows += [(entry, device, kept) for device, kept in io_stat(stat, sys_root) if device in devices]
    return rows


def job_local(cgroup_root, sys_root, live):
    """{job cgroup: [(device name, rbytes, wbytes)] or None}: each job's block I/O on each
    disk, from its cgroup's io.stat (hierarchical in cgroup v2: its steps' included). None
    where the job has no io.stat (Slurm left the io controller off in job cgroups, or
    cgroup v1): what of its storage I/O was local is then not known."""
    out = {}
    for job, seen in live.items():
        stat = (
            read(os.path.join(cgroup_root, seen["path"].lstrip("/"), "io.stat")) if seen.get("path") else None
        )
        if stat is None:
            out[job] = None
            continue
        rows = []
        for line in stat.splitlines():
            device, *pairs = line.split()
            values = dict(pair.split("=", 1) for pair in pairs if "=" in pair)
            if values.get("rbytes", "").isdigit() and values.get("wbytes", "").isdigit():
                rows.append((device_name(sys_root, device), int(values["rbytes"]), int(values["wbytes"])))
        out[job] = rows
    return out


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


def scale(mmpmon):
    """[(filesystem, {field: value})] of each mounted Storage Scale filesystem, none
    where no client is installed; one that does not answer is said on stderr."""
    if not os.path.exists(mmpmon):
        return []
    rc, out, err = proc.outcome([mmpmon, "-p"], timeout=MMPMON_TIMEOUT, input="fs_io_s\n")
    rows = []
    for line in out.splitlines():
        words = line.split()
        if words[:1] != ["_fs_io_s_"]:
            continue
        values = dict(zip(words[1::2], words[2::2]))
        if values.get("_rc_") == "0" and "_fs_" in values:
            rows.append(
                (values["_fs_"], {f: int(values[f]) for f, _, _ in SCALE if values.get(f, "").isdigit()})
            )
    if rc or not rows:
        print(f"io-usage: mmpmon: {(err or out).strip()[:200] or 'no filesystem mounted'}", file=sys.stderr)
    return rows


def waiters(mmdiag):
    """(count, longest seconds) of the Storage Scale daemon's waiting threads now (mmdiag
    --waiters -Y, its waitTime), None where no client is installed or it does not
    answer (said on stderr)."""
    if not os.path.exists(mmdiag):
        return None
    rc, out, err = proc.outcome([mmdiag, "--waiters", "-Y"], timeout=MMPMON_TIMEOUT)
    at, times = None, []
    for line in out.splitlines():
        fields = line.split(":")
        if fields[:3] == ["mmdiag", "waiters", "HEADER"]:
            at = fields.index("waitTime") if "waitTime" in fields else None
        elif fields[:2] == ["mmdiag", "waiters"] and at is not None and len(fields) > at:
            try:
                times.append(float(fields[at]))
            except ValueError:
                continue
    if rc or at is None:
        print(f"io-usage: mmdiag --waiters: {(err or out).strip()[:200] or f'exit {rc}'}", file=sys.stderr)
        return None
    return len(times), max(times, default=0.0)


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


def textfile(
    job_rows,
    login_rows,
    pressure_rows,
    now,
    ids=None,
    mount_rows=(),
    local=None,
    service_rows=(),
    scale_rows=(),
    scale_waiters=None,
):
    out, ids, local = [], ids or {}, local or {}
    slices = {key: v for key, v in job_rows.items() if USER_SLICE.match(key)}
    job_rows = {key: v for key, v in job_rows.items() if key not in slices}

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
    for side, verb in (
        ("read", "fetched from storage (read_bytes)"),
        ("written", "dirtied for storage (write_bytes less cancelled_write_bytes)"),
    ):
        family(f"io_usage_job_storage_{side}_bytes_total", "counter",
               f"Bytes the job's processes {verb}: page cache misses to a disk or an NFS server, not hits.",
               [({"job_id": ids.get(job, ""), "cgroup": job, "user": name_of(v["uid"])}, v[f"storage_{side}"])
                for job, v in sorted(job_rows.items())])  # fmt: skip
    for side, at in (("read", 1), ("written", 2)):
        family(f"io_usage_job_local_{side}_bytes_total", "counter",
               f"Bytes the job cgroup {side} on the local disk (io.stat {'rbytes' if at == 1 else 'wbytes'}).",
               [({"job_id": ids.get(job, ""), "cgroup": job, "user": name_of(job_rows[job]["uid"]), "device": row[0]},
                 row[at]) for job, rows in sorted(local.items()) if job in job_rows for row in rows or ()])  # fmt: skip
    family("io_usage_job_local_unmeasured", "gauge", "Job cgroups counted with no io.stat (the io controller off for jobs).",
           [({}, sum(1 for job in job_rows if local.get(job) is None))])  # fmt: skip
    family("io_usage_job_unmapped", "gauge", "Job cgroups counted whose job id Slurm did not give (scontrol listpids).",
           [({}, sum(1 for job in job_rows if not ids.get(job)))])  # fmt: skip
    for side in ("read", "written"):
        family(f"io_usage_login_syscall_{side}_bytes_total", "counter",
               f"Bytes the login's processes {side} through system calls (any filesystem, page cache and pipes included).",
               [({"user": name_of(v["uid"])}, v[side]) for _, v in sorted(slices.items())])  # fmt: skip
    for field, name, text in SCALE:
        family(f"io_usage_scale_{name}_total", "counter", f"{text} by this node on the Storage Scale filesystem.",
               [({"filesystem": fs}, v[field]) for fs, v in scale_rows if field in v])  # fmt: skip
    if scale_waiters is not None:
        family("io_usage_scale_waiters", "gauge", "Threads of the Storage Scale daemon waiting now (mmdiag --waiters).",
               [({}, scale_waiters[0])])  # fmt: skip
        family("io_usage_scale_longest_waiter_seconds", "gauge",
               "How long the longest-waiting thread of the Storage Scale daemon has waited (mmdiag --waiters).",
               [({}, scale_waiters[1])])  # fmt: skip
    for name, key, text, factor in LOGIN_FAMILIES:
        family(name, "counter", text,
               [({"user": u, "device": d}, v[key] * factor) for u, d, v in login_rows if key in v])  # fmt: skip
    for side, key in (
        ("read_bytes", "rbytes"),
        ("written_bytes", "wbytes"),
        ("read_ios", "rios"),
        ("written_ios", "wios"),
    ):
        family(f"io_usage_service_{side}_total", "counter",
               f"What a system service did on the disk under a measured mount (io.stat {key}).",
               [({"service": s, "device": d}, v[key]) for s, d, v in service_rows if key in v])  # fmt: skip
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
    live = processes(cfg["proc_root"])
    in_jobs = {key: seen for key, seen in live.items() if not USER_SLICE.match(key)}
    pids = listpids(cfg.get("scontrol", "scontrol")) if in_jobs else {}  # no job here: no Slurm to ask
    ids = job_ids(in_jobs, pids, state)
    counted = carry(live, state)
    for cgroup, job_id in ids.items():
        state[cgroup]["job_id"] = job_id
    mounts = device_mounts(cfg.get("mounts", []), cfg["sys_root"])
    text = textfile(counted, logins(cfg["cgroup_root"], cfg["sys_root"]), pressure(cfg["cgroup_root"], cfg["slices"]),
                    now, ids, mounts,
                    job_local(cfg["cgroup_root"], cfg["sys_root"], in_jobs),
                    services(cfg["cgroup_root"], cfg["sys_root"], {device for device, _ in mounts}),
                    scale(cfg.get("mmpmon", MMPMON)), waiters(cfg.get("mmdiag", MMDIAG)))  # fmt: skip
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
