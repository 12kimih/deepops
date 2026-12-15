"""fs_rule: the filesystem rule's enforcer, on the measure of roles/fs_usage (what each
job and login asks of the network and parallel filesystems, by the kernel's VFS).

    holders(prom, minutes)                       -> [holder] held MINUTES in a row now
    login_process(uid, mountpoint, measure, ...) -> the login process to end, or None
    act(cfg, prom, state, now, run, ...)         -> ([line] what it did or would do, [failure])

Prometheus judges who holds a filesystem (source_mount:fs_share:heavy, roles/prometheus
rules fs-usage.yml): the largest source on it, at a share of its load or more, while its
clients are slow. The judgement is recorded whatever the modes here, so a site sets the
levels from what it recorded before anything acts on it. A source held MINUTES in a row
(fs_minutes) is ended:

  - a job: marked "fs-heavy" in its AdminComment, then cancelled (cluster_tools.ladder:
    the job's record is read first, a job that is someone else's now or that ended is
    left alone), and the journal says why;
  - a person's logins on a host: on the host this runs on (the report's io_login_host),
    the one of their login processes with a file on the filesystem (its working
    directory or an open file) that did the most of the measure the person held it by,
    over SAMPLE seconds: its bytes read and written through system calls (rchar,
    wchar) for bytes, its read and write calls (syscr, syscw) for metadata. The kernel
    counts no stat or readdir by process, so a process that only walks a tree weighs by
    the reads it does: an estimate, said as one. Never a session's leader nor what a
    session stands on (cluster_tools.login_procs keep). On another host nothing is
    ended, and the journal says so.

Each kind has its mode (cluster_tools.enforcement): fs_cancel_jobs, fs_end_processes. On
report, what it would end is in the journal once a source; off, nothing runs (the role
leaves its timer out). Python 3.9 or newer, standard library only.
"""

import os
import time

from . import enforcement, ladder, login_procs

RULE_ID = "fs-heavy"
# The seconds between the two samples of a person's login processes.
SAMPLE = 5
# How long a source's record of an end or a "would" is kept: one a run acted on is not
# acted on again while Prometheus' 15-minute mean still holds it.
KEEP = 6 * 3600


def holders(prom, minutes):
    """[{source, job_id, host, user, account, partition, mountpoint, share}] of every
    source Prometheus judged to hold a filesystem in each of the last MINUTES minutes."""
    expr = (f"source_mount:fs_share:heavy and "
            f"count_over_time(source_mount:fs_share:heavy[{int(minutes)}m:1m]) >= {int(minutes)}")  # fmt: skip
    out = []
    for item in prom.query(expr):
        labels = item.get("metric", {})
        out.append({
            "source": labels.get("source", ""),
            **{k: labels.get(k, "") for k in ("job_id", "host", "user", "account", "partition", "mountpoint")},
            "share": float(item["value"][1]),
        })  # fmt: skip
    return sorted(out, key=lambda h: (h["mountpoint"], -h["share"], key(h)))


def key(holder):
    """The source's id in the state: a job by its id, a person's logins by host and person."""
    if holder["source"] == "job":
        return f"job {holder['job_id']}"
    return f"login {holder['host']} {holder['user']} {holder['mountpoint']}"


def measure_of(prom, holder):
    """Which of its shares (bytes, meta) a login holder holds the filesystem by: the
    larger now, bytes where Prometheus has neither."""
    expr = ('source_mount_measure:fs_share:ratio5m{source="login", '
            f'host="{holder["host"]}", user="{holder["user"]}", mountpoint="{holder["mountpoint"]}"}}')  # fmt: skip
    found = {i["metric"].get("measure"): float(i["value"][1]) for i in prom.query(expr)}
    return "meta" if found.get("meta", 0) > found.get("bytes", 0) else "bytes"


def _counts(proc_root, pid):
    """(rchar + wchar, syscr + syscw) of PID, or None where /proc/<pid>/io cannot be read."""
    try:
        with open(os.path.join(proc_root, str(pid), "io")) as f:
            fields = dict(line.split(":", 1) for line in f if ":" in line)
        return (int(fields["rchar"]) + int(fields["wchar"]), int(fields["syscr"]) + int(fields["syscw"]))
    except (OSError, KeyError, ValueError):
        return None


def _sample(uid, device, proc_root):
    """{key: (pid, comm, counts)} of UID's login processes with a file on DEVICE."""
    out = {}
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        row = login_procs.describe(proc_root, pid)
        if not row or row["uid"] != uid or row["slice_uid"] != uid or row["ended"] or row["keep"]:
            continue
        if not login_procs.has_file_on(proc_root, pid, device):
            continue
        counts = _counts(proc_root, pid)
        if counts is not None:
            out[row["key"]] = (row["pid"], row["comm"], counts)
    return out


def login_process(uid, mountpoint, measure, proc_root="/proc", sample=SAMPLE, sleep=time.sleep):
    """{key, pid, comm, moved} of UID's login process with a file on MOUNTPOINT that did
    the most of MEASURE (bytes: rchar + wchar; meta: syscr + syscw) over SAMPLE seconds,
    or None where none did any."""
    try:
        device = os.stat(mountpoint).st_dev
    except OSError:
        return None
    before = _sample(uid, device, proc_root)
    sleep(sample)
    after = _sample(uid, device, proc_root)
    which = 0 if measure == "bytes" else 1
    best = None
    for k, (pid, comm, counts) in after.items():
        if k not in before:
            continue
        moved = counts[which] - before[k][2][which]
        if moved > 0 and (best is None or moved > best["moved"]):
            best = {"key": k, "pid": pid, "comm": comm, "moved": moved}
    return best


def _forget(record, now):
    return {k: v for k, v in record.items() if isinstance(v, dict) and now - v.get("t", 0) < KEEP}


def act(cfg, prom, state, now, run, *, here="", preview=False, uid_of=None, find=login_process):
    """Act on every source held fs_minutes (holders) by the modes in CFG (fs_cancel_jobs,
    fs_end_processes; enforcement.SETTINGS), the run's own STATE ({"done", "would"}:
    updated) at NOW. RUN is cluster_tools.slurm.run. HERE: this host's name among
    Prometheus' series (a login is ended only there). PREVIEW: nothing is ended or
    recorded. UID_OF(user) -> uid. ([line] for the journal, [what failed]): every
    source is tried whatever failed before it."""
    import pwd

    uid_of = uid_of or (lambda user: pwd.getpwnam(user).pw_uid)
    done, would = _forget(state.get("done") or {}, now), _forget(state.get("would") or {}, now)
    lines, failures = [], []
    for h in holders(prom, cfg["fs_minutes"]):
        k, share = key(h), f"{h['share']:.0%}"
        if k in done:
            continue
        job = h["source"] == "job"
        mode = cfg["fs_cancel_jobs" if job else "fs_end_processes"]
        if mode == enforcement.OFF:
            continue
        if job:
            what = f"job {h['job_id']} of {h['user']}"
            target = h["job_id"]
        else:
            if not here or h["host"] != here:
                lines.append(f"{h['user']}'s logins on {h['host']} hold {h['mountpoint']} ({share}): "
                             "not ended, they are on another host")  # fmt: skip
                continue
            try:
                uid = uid_of(h["user"])
            except KeyError:
                continue
            proc = find(uid, h["mountpoint"], measure_of(prom, h))
            if proc is None:
                lines.append(f"{h['user']}'s logins on {h['host']} hold {h['mountpoint']} ({share}): "
                             "no process of theirs there did any I/O in the sample")  # fmt: skip
                continue
            what = f"process {proc['pid']} ({proc['comm']}) of {h['user']} on {h['host']}"
            target = proc
        why = f"{RULE_ID}: {share} of {h['mountpoint']} while it was slow, {cfg['fs_minutes']} minutes"
        if preview or not enforcement.acts(mode):
            if k not in would:
                lines.append(f"would end {what} ({why})")
                if not preview:
                    would[k] = {"t": int(now), "what": what, "why": why}
            continue
        if job:
            ended = ladder.cancel(target, RULE_ID, failures, run, user=h["user"])
        else:
            try:
                ended = login_procs.end(target["key"], uid)
                if not ended:
                    failures.append(f"ending {what}: still there after SIGKILL")
            except OSError as e:
                failures.append(f"ending {what}: {e}")
                ended = False
        if ended:
            done[k] = {"t": int(now), "what": what, "why": why}
            lines.append(f"ended {what} ({why})")
    if not preview:
        state["done"], state["would"] = done, would
    return lines, failures
