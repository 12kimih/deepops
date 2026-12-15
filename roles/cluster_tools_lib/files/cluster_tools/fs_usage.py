"""fs-usage: what each Slurm job, each login and each service on this host asks of its
network and parallel filesystems (NFS, IBM Storage Scale, Lustre, ...), by filesystem
and operation, measured in the kernel's VFS.

    fs-usage CONFIG.json            run the probe, write the textfile every print, until stopped
    fs-usage CONFIG.json --once N   run it N seconds and print the totals as JSON

It runs bpftrace on the role's program (roles/fs_usage files/fs-usage.bt), which counts,
for files on the filesystems of CONFIG filesystems (their types, as /proc/mounts names
them), each operation (read, write, open, close, getattr, readdir, lookup, create,
remove, rename, setattr, fsync) and the bytes read and written, keyed by the cgroup the
task runs in at a Slurm job's level, and the time each operation took on this host by
filesystem; it prints the totals every 30 seconds. Node_exporter textfile series:

  fs_usage_read_bytes_total, fs_usage_written_bytes_total,
  fs_usage_operations_total{op}
  {scope, cgroup, job_id, user, account, partition, mountpoint, fstype}
      scope job (cgroup the job's directory, job_id what Slurm says its processes' job
      is, "" while it does not; user its processes' owner; account and partition the
      job's, from squeue), login (a person's sessions on this host together: user only),
      system (a service: cgroup its unit) or other (cgroup its path; "" for a cgroup
      gone before it was seen). mountpoint the filesystem's mount (its root's, where it
      is mounted in several places), "" for one no longer mounted.
  fs_usage_operation_seconds_total{mountpoint, fstype, op}
      The time the operations took on this host, everyone's together: over their count,
      the mean wait, which grows while the filesystem keeps everyone waiting.

The counts are what processes ask of the filesystem: a read the client serves from its
cache counts as one the server answered, and io_uring, AIO and pages moved through mmap
are not seen. Every series is a counter that never goes back while this host is up:
the totals of a program that stopped are kept (CONFIG state_file) and added to the next
one's, which restarts whenever a map nears the program's bound on keys (MAX_KEYS: the
keys of jobs that ended stay in its maps until then). A job's, a login's or a service's
series stay GRACE seconds after its cgroup went, holding its final totals, then go.

And fs_usage_up (1 while the program prints), fs_usage_keys (keys in its fullest map),
fs_usage_restarts_total, fs_usage_last_success_timestamp_seconds. When the program
stops printing (stall_seconds) or exits, this exits non-zero (its unit restarts it) and
the textfile is removed: no series is better than a frozen one. Python 3.9 or newer,
standard library only.
"""

import json
import os
import pwd
import re
import signal
import sys
import time
from collections import Counter, defaultdict

from . import config, job_cgroup, proc
from .files import write_atomic, write_textfile
from .io_usage import listpids
from .nfsd_usage import kernel_device
from .prom import label_value as label

CONFIG_KEYS = {"bpftrace": str, "program": str, "textfile": str, "state_file": str, "filesystems": list}
CONFIG_OPTIONAL = {"cgroup_root": str, "proc_root": str, "mountinfo": str, "scontrol": str, "squeue": str,
                   "stall_seconds": int, "grace_seconds": int}  # fmt: skip
# The superblock magic of each filesystem type (s_magic, which `stat -f -c %t` shows):
# Linux include/uapi/linux/magic.h; gpfs and lustre their clients' own.
MAGIC = {
    "nfs": 0x6969,
    "nfs4": 0x6969,
    "gpfs": 0x47504653,
    "lustre": 0x0BD00BD0,
    "ceph": 0x00C36400,
    "cifs": 0xFF534D42,
    "smb3": 0xFE534D42,
    "9p": 0x01021997,
}
# The program compares a superblock's magic with its positional parameters $2 to $7.
MAGIC_SLOTS = 6
# The program's operations (its keys) and their names in the series.
OPS = {1: "read", 2: "write", 3: "open", 4: "close", 5: "getattr", 6: "readdir", 7: "lookup", 8: "create",
       9: "remove", 10: "rename", 11: "setattr", 12: "fsync"}  # fmt: skip
DIRECTIONS = {1: "read", 2: "written"}
# The program's max_map_keys, and the share of it past which it is started again.
MAX_KEYS = 8192
RESTART_AT = 0.75
# The level of a Slurm job's directory in the cgroup tree (a child of slurmstepd's scope
# under system.slice) where no slurmstepd scope is found to say.
LEVEL = 3
LABELS = ("scope", "cgroup", "job_id", "user", "account", "partition", "mountpoint", "fstype")
END = re.compile(r"^fs-usage end \d+$")
ROW = re.compile(r"^@(ops|bytes|ns)\[(\d+), (\d+)(?:, (\d+))?\]: (\d+)$")
LOGIN = re.compile(r"^user\.slice/user-(\d+)\.slice(?:/|$)")
SERVICE = re.compile(r"^system\.slice/([^/]+)")
# The program prints every 30 seconds; three missed prints and it is stuck.
STALL = 90
# How long the series of a cgroup that went stay, with its final totals.
GRACE = 600
SQUEUE_TIMEOUT = 15


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    unknown = [f for f in cfg["filesystems"] if f not in MAGIC]
    if unknown or not cfg["filesystems"]:
        raise config.ConfigError(
            f"{path}: filesystems are types of {', '.join(sorted(MAGIC))}, not {unknown}"
        )
    if len(magics(cfg["filesystems"])) > MAGIC_SLOTS:
        raise config.ConfigError(f"{path}: the program watches at most {MAGIC_SLOTS} kinds of filesystem")
    return cfg


def magics(filesystems):
    """The distinct superblock magics of FILESYSTEMS, in their order."""
    return list(dict.fromkeys(MAGIC[f] for f in filesystems))


def level(cgroup_root):
    """The level of a Slurm job's directory: one under the slurmstepd scope (job_cgroup.SCOPE)
    found within the first three levels of the tree, else LEVEL."""
    for depth in range(1, 4):
        for path in _dirs(cgroup_root, depth):
            if job_cgroup.SCOPE.match(os.path.basename(path)):
                return depth + 1
    return LEVEL


def _dirs(root, depth):
    """The directories DEPTH levels under ROOT, as paths relative to it."""
    found = [""]
    for _ in range(depth):
        below = []
        for rel in found:
            try:
                with os.scandir(os.path.join(root, rel)) as it:
                    below += [os.path.join(rel, e.name) for e in it if e.is_dir(follow_symlinks=False)]
            except OSError:
                continue
        found = below
    return found


def cgroups(root):
    """{cgroup id: path relative to ROOT} of every cgroup (a directory's inode number is
    its cgroup's id, the kernfs node's id the program keys by)."""
    out, todo = {}, [""]
    while todo:
        rel = todo.pop()
        try:
            with os.scandir(os.path.join(root, rel)) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        path = os.path.join(rel, e.name)
                        out[e.inode()] = path
                        todo.append(path)
        except OSError:
            continue
    return out


def mounts(mountinfo, filesystems):
    """{"MAJ:MIN": (mountpoint, fstype)} of each watched filesystem mounted here: where it
    is mounted in several places (bind mounts), the mount of its root, else the first."""
    out = {}
    try:
        with open(mountinfo) as f:
            lines = f.readlines()
    except OSError:
        return out
    for line in lines:
        head, _, tail = line.partition(" - ")
        fields, rest = head.split(), tail.split()
        if len(fields) < 5 or not rest or rest[0] not in filesystems:
            continue
        dev, root, point = fields[2], fields[3], fields[4].replace("\\040", " ")
        if dev not in out or (root == "/" and out[dev][2] != "/"):
            out[dev] = (point, rest[0], root)
    return {dev: (point, fstype) for dev, (point, fstype, _) in out.items()}


def parse(lines):
    """{"ops": {(cgroup id, dev, op): n}, "bytes": {(cgroup id, dev, direction): n},
    "ns": {(dev, op): n}} of one print of the program."""
    out = {"ops": {}, "bytes": {}, "ns": {}}
    for line in lines:
        m = ROW.match(line.strip())
        if not m:
            continue
        name, a, b, c, value = m[1], int(m[2]), int(m[3]), m[4], int(m[5])
        if name == "ns" and c is None:
            out["ns"][(a, b)] = value
        elif name != "ns" and c is not None:
            out[name][(a, b, int(c))] = value
    return out


def prints(lines):
    """Each print of the program (its LINES up to an end marker) as it comes."""
    block = []
    for line in lines:
        if END.match(line.strip()):
            yield block
            block = []
        else:
            block.append(line)


def user_of(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _pids(root, path):
    """The processes in the cgroup PATH (under ROOT) and every cgroup below it."""
    pids = []
    for here, _, files in os.walk(os.path.join(root, path)):
        if "cgroup.procs" in files:
            try:
                with open(os.path.join(here, "cgroup.procs")) as f:
                    pids += f.read().split()
            except OSError:
                continue
    return pids


def _uid(proc_root, pid):
    try:
        with open(os.path.join(proc_root, pid, "status")) as f:
            for line in f:
                if line.startswith("Uid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def squeue(command, job_ids):
    """{job id: (account, partition)} of JOB_IDS as squeue says, {} where it fails (said
    on stderr)."""
    if not job_ids:
        return {}
    rc, out, err = proc.outcome([command, "--noheader", f"--jobs={','.join(sorted(job_ids))}",
                                 "--format=%A|%a|%P"], timeout=SQUEUE_TIMEOUT)  # fmt: skip
    if rc != 0:
        print(
            f"fs-usage: {command}: {(err.splitlines() or [f'exit {rc}'])[-1]}; accounts unknown",
            file=sys.stderr,
        )
    found = {}
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3:
            found[parts[0]] = (parts[1], parts[2])
    return found


class Tally:
    """The totals of every source, kept across runs of the program: for each source's
    labels (LABELS less mountpoint and fstype, with them), what earlier runs counted
    (done) and what the running one prints (its keys mapped to a source the first time
    they are seen)."""

    def __init__(self, state=None):
        state = state or {}
        self.done = {k: v for k, v in (state.get("done") or {}).items() if isinstance(v, dict)}
        self.node = dict(state.get("node") or {})
        self.jobs = dict(state.get("jobs") or {})
        self.restarts = int(state.get("restarts", 0))
        self.keys, self.current, self.dropped, self.devs = {}, parse([]), set(), {}

    def state(self):
        return {"done": self.done, "node": self.node, "jobs": self.jobs, "restarts": self.restarts}

    def resolve(self, cg, paths, cfg, pids):
        """The source of the cgroup id CG: a dict of LABELS less mountpoint and fstype.
        PIDS: a function that gives Slurm's {pid: job id}, or None."""
        path = paths.get(cg)
        if path is None:
            return {"scope": "other", "cgroup": ""}
        kind, keys = job_cgroup.classify(f"0::/{path}\n")
        if kind == "job":
            job = self.jobs.setdefault(keys[0], {"job_id": "", "user": "", "account": "", "partition": ""})
            if not job["job_id"] or not job["user"]:
                own = _pids(cfg.get("cgroup_root", "/sys/fs/cgroup"), path)
                known = pids() or {}
                ids = Counter(known[p] for p in own if known.get(p))
                job["job_id"] = job["job_id"] or (ids.most_common(1)[0][0] if ids else "")
                uids = Counter(
                    u for u in (_uid(cfg.get("proc_root", "/proc"), p) for p in own) if u is not None
                )
                owner = job_cgroup.owner(uids) if uids else None
                job["user"] = job["user"] or (user_of(owner) if owner else "")
            return {"scope": "job", "cgroup": keys[0], **job}
        login = LOGIN.match(path)
        if login:
            return {"scope": "login", "cgroup": "", "user": user_of(int(login[1]))}
        service = SERVICE.match(path)
        if service:
            return {"scope": "system", "cgroup": service[1]}
        return {"scope": "other", "cgroup": path}

    def update(self, maps, paths, devs, cfg, ask_pids, now):
        """Take one print (MAPS) of the running program; PATHS the cgroups now, DEVS the
        watched mounts, ASK_PIDS what Slurm's listpids says (asked only when a job's id is
        not known yet: {pid: job id}, or None)."""
        self.current, self.devs = maps, devs
        live = set(paths)
        asked = []

        def pids():
            if not asked:
                asked.append(ask_pids())
            return asked[0]

        for cg, *_ in list(maps["ops"]) + list(maps["bytes"]):
            if cg not in self.keys:
                self.keys[cg] = self.resolve(cg, paths, cfg, pids)
        # A job whose id Slurm did not give yet, or whose account is not known: ask again.
        pending = {s["cgroup"] for cg, s in self.keys.items() if s["scope"] == "job" and cg in live
                   and not (s.get("job_id") and s.get("account"))}  # fmt: skip
        if pending:
            for cg, source in self.keys.items():
                if source["scope"] == "job" and source["cgroup"] in pending and not source.get("job_id"):
                    self.keys[cg] = self.resolve(cg, paths, cfg, pids)
            wanted = {self.jobs[k]["job_id"] for k in pending if self.jobs.get(k, {}).get("job_id")}
            got = squeue(cfg.get("squeue", "squeue"), wanted)
            for key in pending:
                job = self.jobs.get(key)
                if job and job["job_id"] in got:
                    job["account"], job["partition"] = got[job["job_id"]]
            for source in self.keys.values():
                if source["scope"] == "job" and source["cgroup"] in self.jobs:
                    source.update(self.jobs[source["cgroup"]])
        for cg, source in self.keys.items():
            if cg in live:
                source["seen"] = now
        self._expire(now, cfg.get("grace_seconds", GRACE))

    def _source_key(self, source, dev):
        mount, fstype = self.devs.get(kernel_device(dev), ("", ""))
        labels = {k: source.get(k, "") for k in LABELS[:6]}
        labels.update(mountpoint=mount, fstype=fstype)
        return json.dumps([labels[k] for k in LABELS])

    def totals(self):
        """{source key (the JSON list of its LABELS): {"ops": {op: n}, "bytes": {direction:
        n}, "seen": t}} done and running together."""
        out = {k: {"ops": dict(v.get("ops", {})), "bytes": dict(v.get("bytes", {})), "seen": v.get("seen", 0)}
               for k, v in self.done.items()}  # fmt: skip
        for kind, names in (("ops", OPS), ("bytes", DIRECTIONS)):
            for (cg, dev, what), value in self.current[kind].items():
                if cg in self.dropped or what not in names:
                    continue
                source = self.keys.get(cg, {"scope": "other", "cgroup": ""})
                row = out.setdefault(self._source_key(source, dev), {"ops": {}, "bytes": {}, "seen": 0})
                row[kind][names[what]] = row[kind].get(names[what], 0) + value
                row["seen"] = max(row["seen"], source.get("seen", 0))
        return out

    def node_totals(self):
        """{(mountpoint, fstype, op): seconds}, done and running together."""
        out = defaultdict(float)
        for key, value in self.node.items():
            mount, fstype, op = json.loads(key)
            out[(mount, fstype, op)] += value
        for (dev, op), value in self.current["ns"].items():
            if op in OPS:
                mount, fstype = self.devs.get(kernel_device(dev), ("", ""))
                out[(mount, fstype, OPS[op])] += value / 1e9
        return dict(out)

    def _expire(self, now, grace):
        """Drop the sources not seen for GRACE seconds: their keys' counts are no longer
        shown, the totals done of them go, and what is known of their jobs."""
        gone = {k for k, v in self.totals().items() if v["seen"] and now - v["seen"] > grace}
        if not gone:
            return
        for kind in ("ops", "bytes"):
            for cg, dev, _ in self.current[kind]:
                if cg not in self.dropped and self._source_key(self.keys.get(cg, {}), dev) in gone:
                    self.dropped.add(cg)
        for key in gone:
            self.done.pop(key, None)
        alive_jobs = {
            s["cgroup"] for cg, s in self.keys.items() if s["scope"] == "job" and cg not in self.dropped
        }
        self.jobs = {k: v for k, v in self.jobs.items() if k in alive_jobs}

    def end_run(self):
        """The program stopped: what it counted joins done, and the next run starts from 0."""
        self.done = self.totals()
        for key, value in self.node_totals().items():
            self.node[json.dumps(list(key))] = value
        self.keys, self.current, self.dropped = {}, parse([]), set()
        self.restarts += 1


def textfile(tally, now):
    out = []
    totals = tally.totals()

    def family(name, kind, text, rows):
        out.extend([f"# HELP {name} {text}", f"# TYPE {name} {kind}"])
        for labels, value in rows:
            body = ",".join(f'{k}="{label(v)}"' for k, v in labels.items())
            text = f"{value:.9g}" if isinstance(value, float) else str(value)
            out.append(f"{name}{{{body}}} {text}" if body else f"{name} {text}")

    rows = [(dict(zip(LABELS, json.loads(k))), v) for k, v in sorted(totals.items())]
    for direction in DIRECTIONS.values():
        family(f"fs_usage_{direction}_bytes_total", "counter",
               f"Bytes the source's processes {direction} on the filesystem (VFS).",
               [(labels, v["bytes"][direction]) for labels, v in rows if direction in v["bytes"]])  # fmt: skip
    family("fs_usage_operations_total", "counter", "Operations the source's processes asked of the filesystem (VFS).",
           [({**labels, "op": op}, v["ops"][op]) for labels, v in rows for op in OPS.values() if op in v["ops"]])  # fmt: skip
    family("fs_usage_operation_seconds_total", "counter", "Time the operations on the filesystem took on this host.",
           [({"mountpoint": m, "fstype": f, "op": op}, float(s)) for (m, f, op), s in sorted(tally.node_totals().items())])  # fmt: skip
    keys = max((len(m) for m in tally.current.values()), default=0)
    family("fs_usage_keys", "gauge", f"Keys in the program's fullest map (it restarts past {int(MAX_KEYS * RESTART_AT)}).",
           [({}, keys)])  # fmt: skip
    family("fs_usage_restarts_total", "counter", "Times the program was started again (a map near its bound, or it stopped).",
           [({}, tally.restarts)])  # fmt: skip
    family("fs_usage_up", "gauge", "Whether the filesystem probe prints.", [({}, 1)])
    family(
        "fs_usage_last_success_timestamp_seconds",
        "gauge",
        "When fs-usage last wrote its counts.",
        [({}, int(now))],
    )
    return "\n".join(out) + "\n"


def remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def save(cfg, tally):
    os.makedirs(os.path.dirname(os.path.abspath(cfg["state_file"])), exist_ok=True)
    write_atomic(cfg["state_file"], json.dumps(tally.state()), mode=0o600)


def run(cfg, once=None):
    """Run the program, writing the counts at every print, started again whenever a map
    nears its bound; ONCE: for that many seconds, printing the totals as JSON instead."""
    try:
        with open(cfg["state_file"]) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    tally = Tally(state if once is None else None)
    root = cfg.get("cgroup_root", "/sys/fs/cgroup")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    params = [str(level(root))] + [str(m) for m in magics(cfg["filesystems"])]
    argv = [cfg["bpftrace"], "-q", "-B", "line", cfg["program"], *params]
    started = time.time()
    try:
        while True:
            full = False
            try:
                with proc.stream(argv, silence=cfg.get("stall_seconds", STALL)) as (child, lines):
                    for block in prints(lines):
                        maps, now, paths = parse(block), time.time(), cgroups(root)
                        devs = mounts(cfg.get("mountinfo", "/proc/self/mountinfo"), cfg["filesystems"])
                        tally.update(
                            maps, paths, devs, cfg, lambda: listpids(cfg.get("scontrol", "scontrol")), now
                        )
                        if once is None:
                            write_textfile(cfg["textfile"], textfile(tally, now))
                            save(cfg, tally)
                        elif now - started >= once:
                            break
                        if max(len(m) for m in maps.values()) >= MAX_KEYS * RESTART_AT:
                            full = True
                            break
                    else:
                        print(f"fs-usage: bpftrace exited {child.wait()}", file=sys.stderr)
                        return 1
            except proc.TimeoutExpired as e:
                print(f"fs-usage: bpftrace printed nothing for {e.timeout} s: stopped", file=sys.stderr)
                return 1
            if not full:
                break
            print(
                f"fs-usage: a map holds {MAX_KEYS * RESTART_AT:.0f} keys or more: started again",
                file=sys.stderr,
            )
            tally.end_run()
    finally:
        if once is None:
            tally.end_run()
            save(cfg, tally)
            remove(cfg["textfile"])
    report = [{**dict(zip(LABELS, json.loads(k))), **v} for k, v in sorted(tally.totals().items())]
    node = [
        {"mountpoint": m, "fstype": f, "op": op, "seconds": s}
        for (m, f, op), s in sorted(tally.node_totals().items())
    ]
    print(json.dumps({"level": params[0], "magics": params[1:], "totals": report, "time": node}, indent=1))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (1, 3) or (len(argv) == 3 and (argv[1] != "--once" or not argv[2].isdigit())):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[0])
    except config.ConfigError as e:
        print(f"fs-usage: {e}", file=sys.stderr)
        return 2
    return run(cfg, once=int(argv[2]) if len(argv) == 3 else None)


if __name__ == "__main__":
    sys.exit(main())
