#!/usr/bin/env python3
"""Snapshot a Slurm cluster's accounting and configuration, prove an upgrade or a move
lost none of it, and draft deepops' config from it.

  uv run scripts/deepops/slurm_snapshot.py export DIR
  uv run scripts/deepops/slurm_snapshot.py compare OLD NEW [--json] [--ignore-field FIELD ...]
  uv run scripts/deepops/slurm_snapshot.py config SNAPSHOT --passwd FILE [--group FILE] --out DIR [--json]

export: read-only, as whoever runs it (PrivateData=none lets any user read all of it):
the versions and `scontrol show config`; partitions, nodes and reservations (`scontrol
show ... -o`); every sacctmgr entity in the form it takes, with explicit format lists and
the header kept, so each file says what its columns are; `sshare -a -l -P`; `sacctmgr dump`
where allowed; the Slurm config files this host can read; and every job and step with
every field `sacct -e` lists, asked month by month. A query refused for want of privilege
is recorded in PRIVILEGED, not a failure. It fails (exit 1, STATUS says why) when an
entity every cluster has (cluster, account, user, assoc, qos, tres) has no rows, or a job
`sacct -X` knows is in no file of the export. DIR is new, mode 0700, every file 0600, with
SHA256SUMS. Run it niced on a production cluster: `nice -n 19 uv run ...`.

compare: after an upgrade or a move, OLD and NEW two exports. Every association, user,
account, QoS (with its limits), TRES and cluster of OLD must be in NEW with the same
values; every job and step of OLD must be in NEW with the same fields, except those a
new release legitimately changes (below); sshare usage is reported (it decays), never a
failure. Exit 0: nothing lost; 1: a loss; 2: a snapshot is incomplete or damaged.
--ignore-field accepts a job field the operator has checked changes for a reason of its
own (named in the report).

config: drafts of deepops config from a snapshot, into a new directory: the Slurm
accounting file (files/slurm/accounting.yml, the schema roles/slurm's slurm_accounting
module reads), the people roster (people.yml: each login of UID >= 1000 in the passwd
FILE with an association or a home, its own group's gid where that is not its UID, as
`people.py import` drafts it, with the group FILE, `getent group`, to tell an own group
from a shared one), and the Slurm settings (group_vars/slurm-cluster.yml,
host_vars/<node>.yml). Each draft ends with what deepops has no setting for ("Not
expressed"), so nothing is dropped in silence; NOT-EXPRESSED.txt lists all of it, with the
sacctmgr commands the accounting module would still run against the snapshot's database.
The roster must pass `people.py check`. The drafts are a start to review, not a config.
"""

import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import plugin_modules  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

# --- export --------------------------------------------------------------------------

# Lessons already paid for, each by an export that passed while it was not whole:
# - sacctmgr exits 0 on an option or a format field it does not take ("Unknown field
#   'lft'", "invalid keyword"): it prints the error and no rows. So each entity is asked
#   in the form that entity takes, and a result counts by its rows, never its exit code.
# - `lft` is not an association format field (an assoc's tree position is ParentName).
# - `sacctmgr show event all` is invalid: events are asked once for event=cluster and
#   once for event=node, each its own file.
# - `sacctmgr show runawayjobs` offers to change the database (and does so under -i):
#   it is never run here.
# - In a shell, `cmd | head` under `set -o pipefail` kills cmd with SIGPIPE (exit 141),
#   and so does `head -1 files | grep -m1 X`: any reader that stops early fails a pipe
#   whose status counts, and `set -e` then ends the export without a word. Here every
#   command's whole output is read; nothing is piped.
# - slurmdbd is asked for jobs one month at a time: one query for the whole history
#   holds the daemon (and its database) for minutes, and can exceed its message size.
# - Fields hold free text: a submit line holds "|" and newlines, so a record is not a
#   line and "|" is not a safe separator. sacct is asked with the ASCII unit separator
#   as delimiter (its --delimiter, for -P), and records are read by field count.
SACCT_DELIMITER = "\x1f"
JOBS_A_QUESTION = 1000  # job ids in one sacct -j: far under the kernel's 128 KiB an argument
LEGACY_DELIMITER = "|"


def _spec_fields():
    """The accounting table (plugins/module_utils/slurm_accounting_spec.py FIELDS)."""
    return plugin_modules.load(
        "plugins/module_utils/slurm_accounting_spec.py", "slurm_snapshot_accounting_spec"
    )


# Every QoS and association setting deepops' accounting file can state (its one table),
# besides what names a row: what a draft reads, so a setting the table gains is exported.
_SPEC = _spec_fields()
ASSOC_FORMAT = ",".join(
    ["Cluster", "Account", "User", "Partition", "ParentName"]
    + [f.name for f in _SPEC.fields(_SPEC.ASSOC)]
    + ["Comment", "ID"]
)
QOS_FORMAT = ",".join(["Name", "ID"] + [f.name for f in _SPEC.fields(_SPEC.QOS)])
# (file name, sacctmgr arguments, whether every cluster has rows of it). -P without -n:
# the header stays, so a file says what its columns are and survives a format change.
SACCTMGR = [
    (
        "cluster",
        ["show", "cluster", "format=Cluster,ControlHost,ControlPort,RPC,Share,QOS,DefaultQOS,Features,"
         "FedState,Federation,Flags,NodeCount,NodeNames,TRES"],
        True,
    ),
    (
        "account",
        ["show", "account", "withassoc", "format=Account,Descr,Org,Cluster,ParentName,User,Partition,Share,"
         "Priority,QOS,DefaultQOS,GrpTRES,GrpJobs,GrpSubmit,GrpWall,MaxTRES,MaxJobs,MaxSubmit,MaxWall"],
        True,
    ),
    (
        "user",
        ["show", "user", "withassoc", "format=User,DefaultAccount,DefaultWCKey,AdminLevel,Cluster,Account,"
         "Partition,Share,Priority,QOS,DefaultQOS,GrpTRES,MaxTRES,MaxJobs,MaxSubmit,MaxWall"],
        True,
    ),
    ("assoc", ["show", "assoc", f"format={ASSOC_FORMAT}"], True),
    # wopl: each association's own values, not those it inherits (what the accounting
    # module reads, and what a draft must declare).
    ("assoc-own", ["show", "assoc", "wopl", f"format={ASSOC_FORMAT}"], True),
    ("qos", ["show", "qos", f"format={QOS_FORMAT}"], True),
    ("tres", ["show", "tres", "format=Type,Name,ID"], True),
    (
        "event-cluster",
        ["show", "event", "start=2000-01-01", "event=cluster",
         "format=Cluster,ClusterNodes,Start,End,Duration,Event,EventRaw,Reason,State,StateRaw,TRES,User"],
        False,
    ),
    (
        "event-node",
        ["show", "event", "start=2000-01-01", "event=node",
         "format=Cluster,NodeName,Start,End,Duration,Event,EventRaw,Reason,State,StateRaw,TRES,User"],
        False,
    ),
    ("problem", ["show", "problem", "format=Cluster,Account,User,Problem"], False),
    ("wckey", ["show", "wckey", "format=Name,Cluster,User,ID"], False),
    ("federation", ["show", "federation", "format=Federation,Cluster,Features,FedState,ID,Flags"], False),
    (
        "resource",
        ["show", "resource", "withclusters",
         "format=Name,Server,Type,Count,LastConsumed,Allocated,ServerType,Flags,Cluster,Allowed"],
        False,
    ),
]  # fmt: skip
MUST_HAVE = [name for name, _, must in SACCTMGR if must]
PRIVILEGE = re.compile(r"privilege|permission denied|AdminLevel|not allowed|Access denied", re.I)
# Where a host keeps the files slurmctld serves to a configless client (slurmd's and
# sackd's cache), besides the directory SLURM_CONF names.
CONF_CACHE = Path("/run/slurm/conf")
CONF_FILES_MAX = 16 * 1024 * 1024


def subprocess_runner(argv):
    """(exit code, stdout, stderr) of ARGV, bytes kept as they are (surrogateescape)."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="surrogateescape", check=False)
    except OSError as e:
        return 127, "", f"{argv[0]}: {e}\n"
    return done.returncode, done.stdout, done.stderr


class Export:
    """One export into DIRECTORY, every command through RUN (argv -> rc, out, err)."""

    def __init__(self, directory, run=subprocess_runner, conf_dirs=None, pause=1.0, today=None):
        self.dir = Path(directory)
        self.run = run
        self.conf_dirs = conf_dirs
        self.pause = pause
        self.today = today or datetime.now().date()
        self.privileged = []
        self.problems = []

    def write(self, rel, text):
        path = self.dir / rel
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)

    def command(self, rel, argv, err_rel=None):
        """ARGV's output into REL (and its stderr into ERR_REL); its (rc, out, err). A
        refusal for want of privilege is recorded, never raised."""
        rc, out, err = self.run(argv)
        self.write(rel, out)
        if err_rel:
            self.write(err_rel, err)
        if PRIVILEGE.search(err) or (rc != 0 and not out.strip()):
            self.privileged.append(
                f"{' '.join(argv)}: {err.strip().splitlines()[-1] if err.strip() else f'exit {rc}'}"
            )
        return rc, out, err

    def versions(self):
        lines = []
        for argv in (["sinfo", "--version"], ["scontrol", "--version"], ["sacctmgr", "--version"],
                     ["sacct", "--version"], ["sshare", "--version"]):  # fmt: skip
            rc, out, err = self.run(argv)
            lines.append(f"{' '.join(argv)}: {(out or err).strip()}")
        self.write("versions.txt", "\n".join(lines) + "\n")
        rc, config, err = self.command("scontrol-config.txt", ["scontrol", "show", "config"])
        if not config.strip():
            self.problems.append(f"scontrol show config printed nothing: {err.strip()}")
        return config

    def scontrol(self):
        for kind, rel in (
            ("partition", "partitions.txt"),
            ("node", "nodes.txt"),
            ("reservation", "reservations.txt"),
        ):
            # --all: hidden partitions and those closed to the caller's groups too.
            self.command(rel, ["scontrol", "--all", "show", kind, "-o"], rel.replace(".txt", ".err"))

    def sacctmgr(self, cluster):
        rows = {}
        for name, args, must in SACCTMGR:
            rc, out, err = self.command(
                f"sacctmgr-{name}.txt", ["sacctmgr", "-P", *args], f"sacctmgr-{name}.err"
            )
            # The first line is the header; rows are what follows. sacctmgr's exit code
            # says nothing (above), so an entity is judged by its rows.
            rows[name] = max(0, len([line for line in out.splitlines() if line.strip()]) - 1)
            if must and rows[name] == 0:
                self.problems.append(
                    f"sacctmgr {' '.join(args[:2])}: no rows ({err.strip() or 'nothing printed'})"
                )
        if cluster:
            dump = self.dir / "sacctmgr-dump.cfg"
            rc, out, err = self.run(["sacctmgr", "-n", "dump", cluster, f"file={dump}"])
            self.write("sacctmgr-dump.log", out + err)
            if dump.exists():
                os.chmod(dump, 0o600)
            else:
                self.privileged.append(f"sacctmgr dump {cluster}: {(err or out).strip() or f'exit {rc}'}")
        rc, out, err = self.command("sshare.txt", ["sshare", "-a", "-l", "-P"], "sshare.err")
        return rows

    def conf_files(self, config):
        """Copy every Slurm config file this host can read: the directory SLURM_CONF
        names and the configless cache. One it cannot read is recorded."""
        dirs = self.conf_dirs
        if dirs is None:
            conf = scontrol_values(config).get("slurm_conf") or "/etc/slurm/slurm.conf"
            dirs = {"etc": Path(conf).parent, "cache": CONF_CACHE}
        copied = 0
        for label, base in sorted(dirs.items()):
            base = Path(base)
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                rel = Path("conf") / label / path.relative_to(base)
                if path.is_symlink() or not path.is_file():
                    continue
                if not os.access(path, os.R_OK):
                    self.privileged.append(f"{path}: not readable")
                    continue
                if path.stat().st_size > CONF_FILES_MAX:
                    self.privileged.append(f"{path}: not copied, over {CONF_FILES_MAX >> 20} MiB")
                    continue
                target = self.dir / rel
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with (
                    open(path, "rb") as src,
                    os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as dst,
                ):
                    shutil.copyfileobj(src, dst)
                copied += 1
        return copied

    def jobs(self):
        """Every job and step, month by month from the first submit; then the coverage
        check. Returns (jobs found, jobs expected, missing ids)."""
        rc, out, err = self.run(["sacct", "-e"])
        fields = out.split()
        if not fields:
            self.problems.append(f"sacct -e listed no fields: {err.strip()}")
            return 0, 0, []
        self.write("sacct/fields.txt", ",".join(fields) + "\n")
        # Every job id slurmdbd knows (job records alone, -X), with its submit time: the
        # coverage to check the months against, and the first month to ask for.
        rc, out, err = self.run(
            ["sacct", "-a", "-X", "-n", "-P", "-S", "2000-01-01", "-E", "now", "-o", "jobidraw,submit"]
        )
        expected, first = set(), None
        for line in out.splitlines():
            jid, _, submit = line.partition("|")
            if jid.strip():
                expected.add(jid.strip())
            if re.match(r"\d{4}-\d\d", submit) and (first is None or submit < first):
                first = submit
        if rc != 0:  # with some printed too: what the months are held against is then a part
            self.problems.append(
                f"sacct -X stopped after {len(expected)} jobs: {err.strip() or f'exit {rc}'}"
            )
        self.write("sacct/jobids-expected.txt", "".join(f"{j}\n" for j in sorted(expected, key=job_order)))
        month = date(int(first[:4]), int(first[5:7]), 1) if first else self.today.replace(day=1)
        found = set()

        def ask(name, when):
            """The job records sacct has of WHEN (its options), written as NAME's file."""
            argv = [
                "sacct", "-a", "-D", "-P", f"--delimiter={SACCT_DELIMITER}", "--noconvert",
                *when, "-o", ",".join(fields),
            ]  # fmt: skip
            rc, out, err = self.command(f"sacct/{name}.psv", argv, f"sacct/{name}.err")
            if rc != 0:
                self.problems.append(f"sacct {name}: exit {rc}: {err.strip()}")
            header, records = sacct_records(out, SACCT_DELIMITER)
            idx = header.index("JobIDRaw") if "JobIDRaw" in header else None
            for fields_of, raw in records:
                if fields_of is None:
                    self.problems.append(f"sacct {name}: a record of {len(raw)} characters does not parse")
                elif idx is not None and "." not in fields_of[idx]:
                    found.add(fields_of[idx])

        while month <= self.today:
            following = date(month.year + month.month // 12, month.month % 12 + 1, 1)
            ask(
                f"{month:%Y-%m}", ["-S", f"{month:%Y-%m-%d}T00:00:00", "-E", f"{following:%Y-%m-%d}T00:00:00"]
            )
            month = following
            if self.pause and month <= self.today:
                time.sleep(self.pause)
        # A job cancelled before its --begin, with the turn of a month between the two, is in no
        # month: sacct's window wants it eligible before the window's end and ended after its
        # start. Such jobs are asked for by name, which takes no window.
        between = sorted(expected - found, key=job_order)
        for i in range(0, len(between), JOBS_A_QUESTION):
            ask(f"no-month-{i // JOBS_A_QUESTION + 1}", ["-j", ",".join(between[i : i + JOBS_A_QUESTION])])
        self.write("sacct/jobids.txt", "".join(f"{j}\n" for j in sorted(found, key=job_order)))
        missing = sorted(expected - found, key=job_order)
        self.write(
            "COVERAGE", f"jobs: {len(expected)} expected, {len(found)} exported, {len(missing)} missing\n"
        )
        if missing:
            self.write("sacct/jobids-missing.txt", "".join(f"{j}\n" for j in missing))
            self.problems.append(f"{len(missing)} job(s) sacct -X knows are in no file of the export")
        return len(found), len(expected), missing

    def checksums(self):
        lines = []
        for path in sorted(p for p in self.dir.rglob("*") if p.is_file() and p.name != "SHA256SUMS"):
            lines.append(f"{sha256(path)}  ./{path.relative_to(self.dir)}\n")
        self.write("SHA256SUMS", "".join(lines))


def job_order(jid):
    head = re.match(r"\d+", jid)
    return (int(head.group()) if head else 0, jid)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def scontrol_values(text):
    """{key (lower-case): value} of `scontrol show config`."""
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and " " not in key.strip():
            out[key.strip().lower()] = value.strip()
    return out


def export(directory, run=subprocess_runner, conf_dirs=None, pause=1.0, today=None):
    """Export into DIRECTORY (new); (ok, summary)."""
    directory = Path(directory)
    if directory.exists() and any(directory.iterdir()):
        raise SystemExit(f"{directory}: exists and is not empty; an export goes into a new directory")
    old = os.umask(0o077)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        ex = Export(directory, run, conf_dirs, pause, today)
        started = datetime.now(timezone.utc)
        config = ex.versions()
        cluster = scontrol_values(config).get("clustername", "")
        ex.scontrol()
        rows = ex.sacctmgr(cluster)
        copied = ex.conf_files(config)
        found, expected, missing = ex.jobs()
        meta = {
            "tool": "scripts/deepops/slurm_snapshot.py",
            "started": started.isoformat(timespec="seconds"),
            "ended": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "uid": os.getuid(),
            "cluster": cluster,
            "time_zone": local_zone(),
            "sacct_delimiter": SACCT_DELIMITER,
            "rows": rows,
            "jobs": {"exported": found, "expected": expected, "missing": len(missing)},
            "conf_files": copied,
        }
        ex.write("META.json", json.dumps(meta, indent=2, sort_keys=True) + "\n")
        ex.write("PRIVILEGED", "".join(f"{line}\n" for line in ex.privileged))
        ex.write("STATUS", "ok\n" if not ex.problems else "".join(f"{p}\n" for p in ex.problems))
        ex.checksums()
    finally:
        os.umask(old)
    return not ex.problems, {**meta, "problems": ex.problems, "privileged": len(ex.privileged)}


def local_zone():
    """The IANA name of this host's time zone (sacct prints local times), or its offset."""
    if os.environ.get("TZ"):
        return os.environ["TZ"].lstrip(":")
    try:
        target = os.readlink("/etc/localtime")
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return time.strftime("%z")


# --- reading a snapshot ----------------------------------------------------------------

# Typed job fields, for telling which free-text field holds a stray delimiter.
TYPED = {
    "JobIDRaw": r"\d+(\+\d+)?(\.[\w+-]+)?",
    "UID": r"\d*",
    "GID": r"\d*",
    "ElapsedRaw": r"\d*",
    "CPUTimeRAW": r"\d*",
    "DBIndex": r"\d*",
    "AssocID": r"\d*",
    "NNodes": r"\d*",
    "Submit": r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d|Unknown|None)?",
    "Start": r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d|Unknown|None)?",
    "End": r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d|Unknown|None)?",
}
FREE_TEXT = ["SubmitLine", "Comment", "AdminComment", "SystemComment", "JobName", "WorkDir", "Constraints",
             "Extra", "Container", "Reason", "Licenses", "Reservation", "FailedNode"]  # fmt: skip


def sacct_records(text, delimiter):
    """(header, records) of sacct -P output TEXT: each record (fields or None, raw text).
    A record ends when it has the header's number of fields: a newline inside a field
    continues it. One with more fields (the delimiter inside a field, only possible with
    "|") is resolved to the free-text field that leaves every typed field well formed,
    else None."""
    lines = text.split("\n")
    header = lines[0].split(delimiter) if lines and lines[0] else []
    n = len(header)
    checks = [(header.index(k), re.compile(v)) for k, v in TYPED.items() if k in header]
    free = [header.index(k) for k in FREE_TEXT if k in header]

    def well_formed(fields):
        return all(check.fullmatch(fields[i]) for i, check in checks)

    def resolve(fields):
        extra = len(fields) - n
        for p in free:
            merged = fields[:p] + [delimiter.join(fields[p : p + extra + 1])] + fields[p + extra + 1 :]
            if well_formed(merged):
                return merged
        return None

    def records():
        buf = None
        for line in lines[1:]:
            buf = line if buf is None else f"{buf}\n{line}"
            count = buf.count(delimiter) + 1
            if count < n:
                continue
            fields = buf.split(delimiter)
            yield (fields if count == n else resolve(fields)), buf
            buf = None
        if buf is not None and buf.strip():
            yield None, buf

    return header, records()


def table(path):
    """(header, rows as dicts) of a sacctmgr -P (or sshare -P) file with its header; ([], [])
    when it is missing or empty. A row with more fields than the header (a "|" in a
    description) keeps the extra in its last column."""
    if not path.is_file():
        return [], []
    lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    if not lines:
        return [], []
    header = lines[0].split("|")
    rows = []
    for line in lines[1:]:
        fields = line.split("|", len(header) - 1)
        rows.append(dict(zip(header, fields + [""] * (len(header) - len(fields)))))
    return header, rows


def snapshot_state(directory):
    """Problems that make DIRECTORY unfit to compare: incomplete, or damaged."""
    d = Path(directory)
    problems = []
    status = d / "STATUS"
    coverage = d / "COVERAGE"
    if status.is_file():
        if status.read_text().strip() != "ok":
            problems.append(f"{d}: STATUS: {status.read_text().strip()}")
    elif not coverage.is_file():
        problems.append(f"{d}: no STATUS or COVERAGE: the export did not finish")
    if coverage.is_file() and not re.search(r"\b0 missing", coverage.read_text()):
        problems.append(f"{d}: COVERAGE: {coverage.read_text().strip()}")
    sums = d / "SHA256SUMS"
    if not sums.is_file():
        problems.append(f"{d}: no SHA256SUMS")
    else:
        for line in sums.read_text().splitlines():
            digest, _, rel = line.partition("  ")
            path = d / rel
            if not path.is_file():
                problems.append(f"{d}: {rel}: listed in SHA256SUMS, missing")
            elif sha256(path) != digest:
                problems.append(f"{d}: {rel}: does not match SHA256SUMS")
    return problems


def meta(directory):
    path = Path(directory) / "META.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def not_read(directory):
    """What the export of DIRECTORY could not read (its PRIVILEGED), one line each."""
    path = Path(directory) / "PRIVILEGED"
    return path.read_text(errors="replace").splitlines() if path.is_file() else []


def job_files(directory):
    return sorted((Path(directory) / "sacct").glob("*.psv"))


# --- compare ---------------------------------------------------------------------------

# The key of each entity's rows (columns both sides print), and the columns that change
# for a reason of their own, each with it. A column one side lacks is reported, not
# compared: a format list or a release that names it differently.
ENTITY_KEYS = {
    "cluster": ["Cluster"],
    "account": ["Account", "Cluster", "User", "Partition"],
    "user": ["User", "Cluster", "Account", "Partition"],
    "assoc": ["Cluster", "Account", "User", "Partition"],
    "assoc-own": ["Cluster", "Account", "User", "Partition"],
    "qos": ["Name"],
    "tres": ["Type", "Name"],
    "wckey": None,  # the whole row
    "federation": None,
    "resource": None,
}
ENTITY_IGNORED = {
    "cluster": {
        "ControlHost": "the controller registers its own address; a move puts it elsewhere",
        "ControlPort": "the controller's port, registered at its start",
        "RPC": "the controller's protocol version: an upgrade raises it",
        # slurmdb_setup_cluster_flags (src/common/slurmdb_defs.c), sent on each
        # registration (clusteracct_storage_p_register_ctld).
        "Flags": "the controller's build options, registered at its start (MultipleSlurmd: built "
        "with --enable-multiple-slurmd): another build changes them",
        "TRES": "the resources of the nodes registered now, not a record",
        "NodeCount": "the nodes registered now",
        "NodeName": "the nodes registered now",
    },
    "resource": {
        "Allocated": "licenses in use now",
        "LastConsumed": "licenses in use now",
    },
}
# Job fields compared only when their records were final in OLD. A record not final
# then (pending, running, requeued, suspended) has gone on since: only who and where
# it is must stay (IDENTITY), and it is found by its id alone (a requeue starts a new
# record under the same id).
TERMINAL = {"COMPLETED", "CANCELLED", "FAILED", "TIMEOUT", "NODE_FAIL", "PREEMPTED", "OUT_OF_MEMORY",
            "BOOT_FAIL", "DEADLINE", "REVOKED"}  # fmt: skip
IDENTITY = ("JobIDRaw", "Cluster", "UID")
# Names sacct resolves when asked, from the querying host's name service (sacct(1):
# User, Group; the record holds UID and GID): a directory move may resolve them
# differently. With UID and GID the same, a different name is reported, not a loss.
RESOLVED = {"User": "UID", "Group": "GID"}
# Times sacct prints in the querying host's zone; compared in one zone when the two
# exports were taken in different ones.
TIME_FIELDS = ("Submit", "Eligible", "Start", "End")
# Fields a release legitimately changes are not listed by name: a field only one side's
# `sacct -e` lists (added or retired by a release, sacct(1) of each version) is not
# compared and is named in the report; a field whose meaning a release changes shows as
# one field differing on many jobs, which --ignore-field accepts once it is understood
# (SchedMD's RELEASE_NOTES of each release say which).


def _exit_code_before_25_11(value):
    """ExitCode as sacct before 25.11 shows it: a code of 128 or more less 128."""
    code, sep, signal = value.partition(":")
    return f"{int(code) - 128}{sep}{signal}" if code.isdigit() and int(code) >= 128 else value


def _canceller_before_26_11(value):
    """State as sacct before 26.11 shows it: "CANCELLED by" the canceller's uid, not the
    name. A name this host does not know stays as it is, and so differs."""
    word, sep, name = value.partition(" by ")
    try:
        return f"{word}{sep}{pwd.getpwnam(name).pw_uid}" if sep and not name.isdigit() else value
    except KeyError:
        return value


# What a release changed in how sacct shows a value the database keeps as it was: from
# that release on, NEW's value is shown as OLD's sacct would show it, and compared so,
# each named in the report. OLD's own text cannot be moved forward where the older
# display lost what the newer keeps (both 7 and 135 showed as 7).
SACCT_DISPLAY = (
    # CHANGELOG/slurm-25.11.md: "Don't subtract 128 from sacct returned exit codes for the
    # codes above 128"; 25.05.9's src/sacct/print.c subtracted it from 128 too
    # (tmp_int >= 128). DerivedExitCode was never shown less 128.
    ((25, 11), "ExitCode", _exit_code_before_25_11),
    # CHANGELOG/slurm-26.11.md: 'Store the name of the user that cancelled a job or step
    # instead of the uid, so sacct shows "CANCELLED by <user>"' (the conversion rewrites
    # the older records too).
    ((26, 11), "State", _canceller_before_26_11),
)


def sacct_version(directory):
    """The (major, minor) of the sacct that exported DIRECTORY (versions.txt), or None."""
    path = Path(directory) / "versions.txt"
    text = path.read_text(errors="replace") if path.is_file() else ""
    found = re.search(r"^sacct --version: slurm (\d+)\.(\d+)", text, re.M)
    return (int(found[1]), int(found[2])) if found else None


def sacct_display(old, new):
    """The display changes between OLD's and NEW's sacct: [(release, field, function)]."""
    a, b = sacct_version(old), sacct_version(new)
    if a is None or b is None:
        return []
    return [(since, field, show) for since, field, show in SACCT_DISPLAY if a < since <= b]


def record_key(rec):
    """A job record's key: its raw id and database index. -D lists every record of a
    requeued job under the same id, each with its own index; slurmdbd's conversion at an
    upgrade keeps the index (the job table's primary key)."""
    return (rec.get("JobIDRaw", ""), rec.get("DBIndex", ""))


def final(rec):
    state = (rec.get("State") or "").split(" ")[0]
    return state in TERMINAL and rec.get("End") not in ("", "Unknown", "None")


def zone_converter(old_zone, new_zone):
    """A function moving OLD's local time text into NEW's zone, or None when the same."""
    if not old_zone or not new_zone or old_zone == new_zone:
        return None
    try:
        from zoneinfo import ZoneInfo

        src, dst = ZoneInfo(old_zone), ZoneInfo(new_zone)
    except Exception:  # an offset, or a zone this host lacks: compare the text as it is
        return None

    def convert(text):
        try:
            return (
                datetime.fromisoformat(text).replace(tzinfo=src).astimezone(dst).strftime("%Y-%m-%dT%H:%M:%S")
            )
        except ValueError:
            return text

    return convert


def read_jobs(directory, columns, convert=None, wanted=None, display=()):
    """Every job record of DIRECTORY: {key: (final, hard digest, soft digest, identity
    digest)} over COLUMNS, the later month's record where one appears twice; with WANTED
    (a set of keys), {key: {column: value}} of those alone. Also (unparsed, ids).
    DISPLAY (sacct_display) shows each named field as the older sacct would."""
    delimiter = meta(directory).get("sacct_delimiter", LEGACY_DELIMITER)
    out, unparsed, ids = {}, 0, {}
    soft = [c for c in RESOLVED if c in columns]
    hard = [c for c in columns if c not in soft]
    for path in job_files(directory):
        header, records = sacct_records(path.read_text(encoding="utf-8", errors="surrogateescape"), delimiter)
        index = {c: i for i, c in enumerate(header)}
        for fields, raw in records:
            if fields is None:
                unparsed += 1
                continue
            rec = {c: fields[i] for c, i in index.items()}
            if convert:
                for c in TIME_FIELDS:
                    if c in rec:
                        rec[c] = convert(rec[c])
            for _, field, show in display:
                if field in rec:
                    rec[field] = show(rec[field])
            key = record_key(rec)
            if wanted is not None:
                if key in wanted:
                    out[key] = {c: rec.get(c) for c in columns}
                continue
            out[key] = (
                final(rec),
                digest(rec.get(c) for c in hard),
                digest(rec.get(c) for c in soft),
                digest(rec.get(c) for c in IDENTITY),
            )
            ids.setdefault(rec.get("JobIDRaw", ""), set()).add(out[key][3])
    return out, unparsed, ids


def digest(values):
    h = hashlib.blake2b(digest_size=16)
    for v in values:
        h.update(("\0" if v is None else v).encode("utf-8", "surrogateescape") + b"\x1e")
    return h.digest()


def headers(directory):
    found = []
    for path in job_files(directory):
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            first = f.readline().rstrip("\n")
        delimiter = meta(directory).get("sacct_delimiter", LEGACY_DELIMITER)
        for c in first.split(delimiter):
            if c and c not in found:
                found.append(c)
    return found


def compare_entities(old, new):
    report = {}
    for name, keys in ENTITY_KEYS.items():
        oh, orows = table(Path(old) / f"sacctmgr-{name}.txt")
        if not orows:
            continue
        nh, nrows = table(Path(new) / f"sacctmgr-{name}.txt")
        ignored = ENTITY_IGNORED.get(name, {})
        common = [c for c in oh if c in nh and c not in ignored]
        key_cols = [c for c in (keys or common) if c in common]
        entry = {
            "old": len(orows),
            "new": len(nrows),
            "missing": [],
            "changed": [],
            "not_compared": sorted(set(oh) - set(nh)),
            "ignored": {c: why for c, why in ignored.items() if c in oh},
        }
        index = {}
        for r in nrows:
            index.setdefault(tuple(r.get(c, "") for c in key_cols), r)
        for r in orows:
            key = tuple(r.get(c, "") for c in key_cols)
            other = index.get(key)
            label = "/".join(v for v in key if v) or "(root)"
            if other is None:
                entry["missing"].append(label)
                continue
            diff = [c for c in common if r.get(c, "") != other.get(c, "")]
            if diff:
                entry["changed"].append({"row": label, "columns": diff})
        report[name] = entry
    return report


def compare_sshare(old, new):
    _, orows = table(Path(old) / "sshare.txt")
    _, nrows = table(Path(new) / "sshare.txt")
    if not orows:
        return {}

    def key(r):
        return ((r.get("Account") or "").strip(), (r.get("User") or "").strip())

    index = {key(r): r for r in nrows}
    out = {"rows": len(orows), "missing": 0, "decayed": 0, "unchanged": 0, "grown": 0}
    for r in orows:
        other = index.get(key(r))
        if other is None:
            out["missing"] += 1
            continue
        try:
            a, b = float(r.get("RawUsage") or 0), float(other.get("RawUsage") or 0)
        except ValueError:
            continue
        out["decayed" if b < a else "grown" if b > a else "unchanged"] += 1
    return out


def compare(old, new, ignore_fields=()):
    """The report of OLD against NEW (two export directories)."""
    problems = snapshot_state(old) + snapshot_state(new)
    if problems:
        return {"ok": False, "incomplete": problems}
    entities = compare_entities(old, new)
    old_cols, new_cols = headers(old), headers(new)
    ignore = set(ignore_fields)
    columns = [c for c in old_cols if c in new_cols and c not in ignore]
    convert = zone_converter(meta(old).get("time_zone"), meta(new).get("time_zone"))
    display = sacct_display(old, new)
    old_jobs, old_unparsed, _ = read_jobs(old, columns, convert)
    new_jobs, new_unparsed, new_ids = read_jobs(new, columns, display=display)
    missing, changed, renamed = [], [], 0
    for key, (fin, hard, soft, ident) in old_jobs.items():
        if not fin:
            if ident not in new_ids.get(key[0], ()):
                missing.append(key)
            continue
        other = new_jobs.get(key)
        if other is None:
            missing.append(key)
        elif other[1] != hard:
            changed.append(key)
        elif other[2] != soft:
            renamed += 1
    by_field = {}
    if changed:
        wanted = set(changed)
        a, _, _ = read_jobs(old, columns, convert, wanted)
        b, _, _ = read_jobs(new, columns, None, wanted, display)
        for key in changed:
            for c in columns:
                if c not in RESOLVED and a[key].get(c) != b[key].get(c):
                    by_field[c] = by_field.get(c, 0) + 1
    old_ids = {k[0] for k in old_jobs if "." not in k[0]}
    new_only = {k[0] for k in new_jobs if "." not in k[0]} - old_ids
    entity_loss = any(e["missing"] or e["changed"] for e in entities.values())
    jobs = {
        "old_records": len(old_jobs),
        "new_records": len(new_jobs),
        "old_jobs": len(old_ids),
        "new_jobs_since": len(new_only),
        "missing": len(missing),
        "changed": len(changed),
        "changed_by_field": dict(sorted(by_field.items())),
        "names_resolved_differently": renamed,
        "unparsed": {"old": old_unparsed, "new": new_unparsed},
        "fields_not_compared": {
            "only_old": [c for c in old_cols if c not in new_cols],
            "only_new": [c for c in new_cols if c not in old_cols],
            "ignored": sorted(ignore),
        },
        "time_zones_converted": convert is not None,
        "shown_as_old": [f"{field} (sacct {'.'.join(map(str, since))})" for since, field, _ in display],
        "examples": {
            "missing": ["{}@{}".format(*k) for k in sorted(missing, key=lambda k: job_order(k[0]))[:20]],
            "changed": ["{}@{}".format(*k) for k in sorted(changed, key=lambda k: job_order(k[0]))[:20]],
        },
    }
    ok = not (entity_loss or missing or changed or old_unparsed)
    return {"ok": ok, "entities": entities, "jobs": jobs, "sshare": compare_sshare(old, new),
            "not_read": {"old": not_read(old), "new": not_read(new)}}  # fmt: skip


def print_compare(report):
    if report.get("incomplete"):
        for p in report["incomplete"]:
            print(f"incomplete: {p}")
        return
    for name, e in report["entities"].items():
        state = "ok" if not (e["missing"] or e["changed"]) else "LOSS"
        print(f"{name}: {e['old']} rows in OLD, {e['new']} in NEW: {len(e['missing'])} missing, "
              f"{len(e['changed'])} changed: {state}")  # fmt: skip
        for label in e["missing"][:20]:
            print(f"  missing: {label}")
        for c in e["changed"][:20]:
            print(f"  changed: {c['row']}: {', '.join(c['columns'])}")
        if e["not_compared"]:
            print(f"  only in OLD's columns, not compared: {', '.join(e['not_compared'])}")
    j = report["jobs"]
    print(f"jobs: {j['old_jobs']} jobs ({j['old_records']} records with steps) in OLD; "
          f"{j['missing']} records missing, {j['changed']} changed; {j['new_jobs_since']} jobs only in NEW")  # fmt: skip
    for field, n in j["changed_by_field"].items():
        print(f"  changed: {field} in {n} records")
    for kind in ("missing", "changed"):
        if j["examples"][kind]:
            print(f"  {kind} (first {len(j['examples'][kind])}): {' '.join(j['examples'][kind])}")
    if j["names_resolved_differently"]:
        print(
            f"  user or group names resolved differently (same UID and GID): {j['names_resolved_differently']}"
        )
    if j["unparsed"]["old"] or j["unparsed"]["new"]:
        print(f"  records that do not parse: {j['unparsed']['old']} in OLD, {j['unparsed']['new']} in NEW")
    nc = j["fields_not_compared"]
    for kind, label in (("only_old", "fields only OLD lists"), ("only_new", "fields only NEW lists"),
                        ("ignored", "fields ignored (--ignore-field)")):  # fmt: skip
        if nc[kind]:
            print(f"  {label}, not compared: {', '.join(nc[kind])}")
    if j["shown_as_old"]:
        print(f"  NEW shown as OLD's sacct shows it (a release's display): {', '.join(j['shown_as_old'])}")
    s = report["sshare"]
    if s:
        print(f"sshare: {s['rows']} rows; {s['missing']} missing; usage decayed {s['decayed']}, "
              f"unchanged {s['unchanged']}, grown {s['grown']} (reported, never a loss)")  # fmt: skip
    unread = [(side, line) for side, lines in report["not_read"].items() for line in lines]
    for side, line in unread:
        print(f"not read in {side.upper()}, so not compared: {line}")
    said = "nothing lost" + (" of what both could read" if unread else "")
    print(f"result: {said}" if report["ok"] else "result: LOSS")


# --- config drafts -----------------------------------------------------------------------


_load = plugin_modules.load


def accounting_module():
    """roles/slurm's slurm_accounting module, its module_utils importable as Ansible
    ships them (ansible.module_utils.<name>), so its own parsing and planning are used."""
    plugin_modules.register_module_utils()
    return _load("roles/slurm/library/slurm_accounting.py", "slurm_accounting")


def psv(rows, columns):
    """ROWS as the module's sacctmgr -nP text, COLUMNS (header names, None for none) in order."""
    return "\n".join("|".join((r.get(c) or "") if c else "" for c in columns) for r in rows)


class Database(NamedTuple):
    """The accounting database of one cluster as a snapshot holds it (Draft.current)."""

    qos_rows: list  # sacctmgr's QoS rows, {column header: value}
    assoc_rows: list  # the cluster's association rows without a partition
    qos: dict  # as the module reads them: current_qos
    accounts: dict  # current_assocs' accounts
    users: dict  # current_assocs' users, {user: {account: association}}
    defaults: dict  # {user: their default account}


class Draft:
    """The drafts of one snapshot, and what none of them expresses."""

    def __init__(self, snapshot, passwd_text, homes_exist=None, group_text=None):
        self.snap = Path(snapshot)
        self.passwd_text = passwd_text
        self.group_text = group_text
        self.homes_exist = homes_exist or (lambda path: os.path.isdir(path))
        self.not_expressed = {"accounting": [], "people": [], "slurm": []}
        self.notes = []
        self.acct = accounting_module()
        self.spec = self.acct.acct_spec  # the table, as the module reads it
        self.people = _load("plugins/filter/people.py", "people_filter")
        self.conf = _load("plugins/filter/slurm_conf.py", "slurm_conf_filter")
        from cluster_tools.slurm import hostlist  # on the path slurm_conf put it on

        self.hostlist = hostlist
        config = self.snap / "scontrol-config.txt"
        if not config.is_file():
            config = self.snap / "versions-and-config.txt"
        self.config = scontrol_values(config.read_text(errors="replace")) if config.is_file() else {}
        self.cluster = self.config.get("clustername", "")

    def miss(self, part, text):
        self.not_expressed[part].append(text)

    # (a) the accounting file -------------------------------------------------------

    def current(self):
        """The database as the accounting module reads it, from the snapshot's files: a
        Database."""
        _, qos = table(self.snap / "sacctmgr-qos.txt")
        _, own = table(self.snap / "sacctmgr-assoc-own.txt")
        if not own:
            _, own = table(self.snap / "sacctmgr-assoc.txt")
            self.notes.append(
                "the snapshot has no associations without their parents' limits (assoc-own): an inherited "
                "MaxSubmit or Priority reads as the association's own"
            )
        _, accounts = table(self.snap / "sacctmgr-account.txt")
        _, users = table(self.snap / "sacctmgr-user.txt")
        here = [r for r in own if r.get("Cluster", self.cluster) in (self.cluster, "")]
        for r in here:
            if r.get("Partition"):
                self.miss("accounting", f"association {r.get('User') or '(account)'}@{r['Account']} "
                          f"on partition {r['Partition']}: deepops declares associations without a partition")  # fmt: skip
        here = [r for r in here if not r.get("Partition")]
        s = self.spec
        cur_qos = self.acct.current_qos(psv(qos, ["Name"] + [f.header for f in s.fields(s.QOS)]))
        account_rows = {r["Account"]: r for r in accounts if not r.get("User")}
        cur_accounts, cur_users = self.acct.current_assocs(
            psv(here, ["Account", "User", "ParentName"] + [f.header for f in s.fields(s.ASSOC)]),
            psv(account_rows.values(), ["Account"] + [f.header for f in s.fields(s.ACCOUNT)]),
        )
        defaults = {
            r["User"]: r.get("Def Acct", "")
            for r in users
            if r.get("Cluster", self.cluster) in (self.cluster, "")
        }
        return Database(qos, here, cur_qos, cur_accounts, cur_users, defaults)

    def accounting(self):
        db = self.current()
        a, s = self.acct, self.spec
        spec = {"qos": {}, "accounts": {}}
        expressed_qos = {"Name", "ID"} | {f.header for f in s.fields(s.QOS)}
        for r in db.qos_rows:
            name = r["Name"]
            spec["qos"][name] = s.draft(s.fields(s.QOS), db.qos[name])
            for col, value in r.items():
                if col not in expressed_qos and value:
                    self.miss("accounting", f"qos {name}: {col}={value}")
        # Root exists in every cluster and is declared only to hold members (below).
        expressed_assoc = {"Cluster", "Account", "User", "Partition", "ParentName", "ID"}
        expressed_assoc |= {f.header for f in s.fields(s.ASSOC)}
        for r in db.assoc_rows:
            for col, value in r.items():
                if col not in expressed_assoc and value:
                    who = f"{r['User']}@{r['Account']}" if r.get("User") else f"account {r['Account']}"
                    self.miss("accounting", f"{who}: {col}={value}")
        for name, acc in sorted(db.accounts.items()):
            if name == a.ROOT:
                continue
            entry = {}
            if acc["parent"] and acc["parent"] != a.ROOT:
                entry["parent"] = acc["parent"]
            entry.update(s.draft(s.fields(s.ASSOC) + s.fields(s.ACCOUNT), acc))
            spec["accounts"][name] = entry
        return spec, db

    # (b) the roster ------------------------------------------------------------------

    def roster(self, spec, db):
        cur_users, defaults = db.users, db.defaults
        a = self.acct
        _, effective_rows = table(self.snap / "sacctmgr-assoc.txt")
        effective = {}
        for r in effective_rows:
            if r.get("Cluster", self.cluster) in (self.cluster, "") and not r.get("Partition"):
                effective[(r.get("User", ""), r["Account"])] = (
                    sorted(filter(None, r.get("QOS", "").split(","))),
                    r.get("Def QOS") or None,
                )
        passwd = {}
        for line in self.passwd_text.splitlines():
            parts = line.split(":")
            if len(parts) >= 7 and parts[2].isdigit():
                passwd[parts[0]] = {
                    "uid": int(parts[2]),
                    "gecos": parts[4],
                    "home": parts[5],
                    "shell": parts[6],
                }
        people, skipped, root_members = {}, 0, False
        # Each person's uid, own group, name and shell as `people.py import` drafts them
        # (plugins/filter/people.py draft_people): one reading of a passwd entry. Homes are
        # not compared: here a home only says whether the account is a person's.
        drafted = self.people.draft_people(
            self.passwd_text, self.group_text, self.people.UID_MIN, 2**32 - 2, home_root=None
        )
        for login, p in sorted(passwd.items(), key=lambda kv: kv[1]["uid"]):
            if p["uid"] < self.people.UID_MIN or p["uid"] in (65534, 4294967294):
                continue
            # slurmdbd keeps user names in lower case (unless PreserveCaseUser).
            known = login if login in cur_users else login.lower()
            assocs = dict(cur_users.get(known, {}))
            home = p["home"] not in ("", "/", "/nonexistent") and self.homes_exist(p["home"])
            if not assocs and not home:
                skipped += 1
                continue
            why = self.people.logins.problem(login)
            if why:
                self.miss(
                    "people",
                    f"login {login} (uid {p['uid']}, {len(assocs)} association(s)): not a login name the "
                    f"roster takes ({why}; plugins/filter/logins.py); its associations stay unmanaged",
                )
                continue
            if assocs and known != login:
                self.miss(
                    "people",
                    f"login {login} (uid {p['uid']}): slurmdbd holds it as {known}, lowered, a name no "
                    "login has; deepops keeps the case (PreserveCaseUser), so the deploy adds its "
                    f"associations as {login} and {known}'s stay unmanaged: revoke them after",
                )
            person = dict(drafted.people.get(login) or {"uid": p["uid"]})
            for note in drafted.about.get(login, []):
                self.miss("people", note)
            accounts = {}
            for acc, opts in sorted(assocs.items()):
                if acc == a.ROOT:
                    root_members = True
                # The association's own settings (as read with wopl); its QoS below.
                own = self.spec.draft(self.spec.fields(self.spec.ASSOC), opts, skip=("qos", "default_qos"))
                mine = effective.get((known, acc))
                theirs = effective.get(("", acc))
                if mine and theirs and mine[0] != theirs[0]:
                    own["qos"] = mine[0]
                if mine and theirs and mine[1] != theirs[1] and mine[1]:
                    own["default_qos"] = mine[1]
                accounts[acc] = own
            if accounts:
                person["accounts"] = accounts
                if len(accounts) > 1:
                    person["default_account"] = defaults.get(known) or sorted(accounts)[0]
            people[login] = person
        if root_members:
            spec["accounts"] = {a.ROOT: {}, **spec["accounts"]}
        lowered = {login.lower() for login in passwd} | set(passwd)
        missing = sorted(set(cur_users) - lowered - {a.ROOT})
        if missing:
            self.miss(
                "people",
                f"{len(missing)} Slurm user(s) with associations and no passwd entry: no UID to give them, so "
                "they are not in the roster; the accounting module reports their associations as unmanaged "
                f"(revoke them, or add each as status: left with the UID their jobs carry): {', '.join(missing)}",
            )
        system = sorted(u for u in set(cur_users) & set(passwd) if passwd[u]["uid"] < self.people.UID_MIN)
        for login in system:
            held = sorted(acc for acc in cur_users[login] if (login, acc) != (a.ROOT, a.ROOT))
            if held:
                self.miss(
                    "people",
                    f"{login}: UID below {self.people.UID_MIN}, not a person, with association(s) in "
                    f"{', '.join(held)}: they stay unmanaged",
                )
        self.skipped_logins = skipped
        return {"people": people}

    # checks with the repository's own rules ---------------------------------------------

    def verify(self, spec, roster, db):
        problems = self.people.check(roster)
        full = {**spec, "users": self.people.people_accounting(roster)}
        tracked = [t for t in self.config.get("accountingstoragetres", "").split(",") if t]
        errors = self.acct.check_tres_limits(full, tracked or None, False)
        cluster = self.cluster or "cluster"  # one name for every command, as the module's
        planned, unmanaged = self.acct.plan(full, db.qos, db.accounts, db.users, cluster)
        commands = self.acct.commands(planned, db.defaults, cluster)
        explicit, real = [], []
        for cmd in commands:
            (explicit if self.only_explicit(cmd) else real).append(" ".join(cmd))
        return problems, errors, real, explicit, unmanaged

    def only_explicit(self, cmd):
        """Whether CMD only sets on a member or an account the QoS (or default QoS) it already
        inherits: the module declares it on each, Slurm resolves an unset one from above."""
        if cmd[:2] not in (["modify", "user"], ["modify", "account"]) or "set" not in cmd:
            return False
        where = dict(x.split("=", 1) for x in cmd[3 : cmd.index("set")] if "=" in x)
        user, account = (where["name"], where.get("account")) if cmd[1] == "user" else ("", where["name"])
        sets = cmd[cmd.index("set") + 1 :]
        _, rows = table(self.snap / "sacctmgr-assoc.txt")
        for r in rows:
            if (r.get("User") or "") == user and r["Account"] == account and not r.get("Partition"):
                for item in sets:
                    key, _, value = item.partition("=")
                    if key == "qos" and sorted(value.split(",")) == sorted(
                        filter(None, r.get("QOS", "").split(","))
                    ):
                        continue
                    if key == "defaultqos" and value == r.get("Def QOS"):
                        continue
                    return False
                return True
        return False

    # (c) the Slurm settings -----------------------------------------------------------

    # Keys the role works out (roles/slurm/vars/main.yml _slurm_conf_computed), each with
    # the deepops setting it comes from, or None where the inventory decides.
    COMPUTED = {
        "ClusterName": "slurm_cluster_name",
        "SlurmctldPort": "slurm_slurmctld_port",
        "SlurmdPort": "slurm_slurmd_port",
        "AccountingStoragePort": "slurm_slurmdbd_port",
        "StateSaveLocation": "slurm_state_save_location",
        "SlurmUser": "slurm_username",
        "ReturnToService": "slurm_return_to_service",
        "RebootProgram": "slurm_reboot_program",
        "ResumeTimeout": "slurm_resume_timeout",
        "HealthCheckProgram": "slurm_health_check_program",
        "HealthCheckInterval": "slurm_health_check_interval",
        "JobSubmitPlugins": "slurm_job_submit_plugins",
        "SlurmctldHost": None,
        "AccountingStorageHost": None,
        "SlurmctldLogFile": None,
        "SlurmdLogFile": None,
        "PrologFlags": None,
        "NamespaceType": None,
        "TmpFS": None,
        "Prolog": None,
        "Epilog": None,
        "TaskProlog": None,
        "HealthCheckNodeState": None,
        "MailProg": None,
        "GresTypes": None,
        "AccountingStorageTRES": None,
    }

    # Paths the old packaging chose, which deepops' packages, units and files set for
    # themselves: carried over, they would point the daemons elsewhere.
    PACKAGING = {
        "SlurmctldPidFile": "the old packaging's path; deepops' units and slurm_conf_defaults set their own",
        "SlurmdPidFile": "the old packaging's path; deepops' units and slurm_conf_defaults set their own",
        "PlugStackConfig": "the old packaging's path; roles/slurm writes plugstack.conf where Slurm looks by default",
        "PluginDir": "the old packaging's path; the role refuses another than its packages'",
    }

    def conf_text(self, name):
        """The text of config file NAME the snapshot holds (the directory SLURM_CONF names
        first, then the configless cache), its continued lines joined and, in slurm.conf,
        each file it includes in its place; (None, None)."""
        for rel in (f"conf/etc/{name}", f"conf/cache/{name}", f"etc-slurm/{name}"):
            path = self.snap / rel
            if path.is_file():
                # slurm.conf(5): a line ending in "\\" continues on the next.
                text = re.sub(r"\\\n", " ", path.read_text(errors="replace"))
                if name == "slurm.conf":
                    text = self.included(text, path.parent, set())
                return text, rel
        return None, None

    # slurm.conf(5): 'If a line begins with the word "Include" followed by whitespace and
    # then a file name, that file will be included inline'; INCLUDE MODIFIERS: %c is the
    # cluster name, and a name that does not start with a slash is relative to the
    # directory holding slurm.conf.
    INCLUDE = re.compile(r"^include\s+(\S+)\s*$", re.I | re.M)

    def included(self, text, held, seen):
        """TEXT with each Include line replaced by the file it names, as the snapshot
        holds it in HELD (the copy of slurm.conf's directory); a file the snapshot does
        not hold is reported, never dropped in silence."""
        original = Path(self.config.get("slurm_conf") or "/etc/slurm/slurm.conf").parent

        def inline(m):
            name = m.group(1).replace("%c", self.cluster)
            path = Path(name)
            try:
                rel = path.relative_to(original) if path.is_absolute() else path
            except ValueError:
                rel = None
            copy = held / rel if rel is not None else None
            if copy is None or not copy.is_file() or copy in seen:
                why = (
                    "included twice"
                    if copy in seen
                    else "not in the snapshot (outside slurm.conf's directory?)"
                )
                self.miss("slurm", f"slurm.conf: Include {m.group(1)}: {why}: carry what it sets by hand")
                return ""
            body = re.sub(r"\\\n", " ", copy.read_text(errors="replace"))
            return self.included(body, held, seen | {copy})

        return self.INCLUDE.sub(inline, text)

    def role_defaults(self, role="slurm"):
        """The defaults a play of ROLE sees: its own over those of every role it depends on
        (meta/main.yml, depth first, as Ansible loads them). The role's alone missed the
        settings it reads from its dependencies (the ports, in slurm_paths), and the draft
        restated their defaults as the site's own."""
        import yaml_load

        merged, seen = {}, set()

        def load(name):
            if name in seen:
                return
            seen.add(name)
            meta = ROOT / "roles" / name / "meta" / "main.yml"
            deps = (yaml_load.load(meta.read_text()) or {}).get("dependencies") if meta.exists() else None
            for dep in deps or []:
                load(dep["role"] if isinstance(dep, dict) else dep)
            defaults = ROOT / "roles" / name / "defaults" / "main.yml"
            if defaults.exists():
                merged.update(yaml_load.load(defaults.read_text()) or {})

        load(role)
        return merged

    def same(self, conf, key, a, b):
        def norm(v):
            v = self.conf._value(v) if not isinstance(v, str) else v
            v = self.conf._normal(conf, key.lower(), v)
            return ",".join(sorted(x.strip().lower() for x in str(v).split(",")))

        return norm(a) == norm(b)

    def settings_of(self, conf, part, fields, where):
        """FIELDS ({key lower-case: value}) as settings Slurm spells, each checked against
        the parameters of deepops' Slurm; one it refuses is not expressed."""
        out = {}
        for key, value in fields.items():
            try:
                name = self.conf._key(conf, part, self.conf._spelt(conf, part, key))
            except self.conf.Error as e:
                self.miss("slurm", f"{where}: {self.conf._spelt(conf, part, key)}={value}: {e}")
                continue
            out[name] = typed(value)
        return out

    def slurm(self):
        defaults = self.role_defaults()
        group, hosts = {}, {}
        text, source = self.conf_text("slurm.conf")
        if self.cluster:
            group["slurm_cluster_name"] = self.cluster.lower()
        if text is None:
            self.miss("slurm", "no slurm.conf in the snapshot: global settings, nodes and partitions not drafted "
                      "(scontrol-config.txt, nodes.txt and partitions.txt hold what slurmctld runs with)")  # fmt: skip
            return group, hosts, None
        parsed = self.conf.slurm_conf_parse(text, "slurm.conf")
        conf, effects = {}, []
        for key, values in parsed["global"].items():
            spelt = self.conf._spelt("slurm.conf", "global", key)
            value = values if len(values) > 1 else values[0]
            if spelt in self.COMPUTED:
                var = self.COMPUTED[spelt]
                if var == "slurm_cluster_name":
                    continue
                if var and spelt not in ("JobSubmitPlugins",):
                    # A value equal to the setting's default states nothing; a default
                    # that is a template (worked out at deploy) is never taken as equal.
                    default = defaults.get(var)
                    plain = default is not None and "{{" not in str(default)
                    if plain and str(default).strip().lower() == str(value).strip().lower():
                        continue
                    group[var] = typed(value)
                elif var:
                    group[var] = value
                    if value != "lua":
                        self.miss(
                            "slurm",
                            f"JobSubmitPlugins={value}: deepops renders only lua (slurm_job_submit_template)",
                        )
                else:
                    self.miss(
                        "slurm", f"{spelt}={value}: the role works it out from the inventory and its settings"
                    )
                continue
            if spelt in self.PACKAGING:
                self.miss("slurm", f"{spelt}={value}: {self.PACKAGING[spelt]}")
                continue
            try:
                name = self.conf._key("slurm.conf", "global", spelt)
            except self.conf.Error as e:
                self.miss("slurm", f"slurm.conf: {spelt}={value}: {e}")
                continue
            # What deepops sets, or else Slurm's own default (the one table of them,
            # plugins/filter/slurm_conf.py DEFAULTS): a value equal to it states nothing.
            default = defaults["slurm_conf_defaults"].get(name)
            if default is None:
                default = self.conf.DEFAULTS["slurm.conf"].get(name.lower())
            if default is not None and self.same("slurm.conf", name, default, value):
                continue
            conf[name] = typed(value)
        for name, default in defaults["slurm_conf_defaults"].items():
            if name not in conf and name.lower() not in parsed["global"]:
                was = self.config.get(name.lower())
                effects.append(f"{name}: deepops sets {self.conf._value(default)}; the old file left it to Slurm "
                               f"(running: {was if was is not None else 'unknown'}); {name}: null keeps Slurm's default")  # fmt: skip
        params = conf.get("SlurmctldParameters")
        if params is not None and "enable_configless" not in str(params).split(","):
            conf["SlurmctldParameters"] = f"{params},enable_configless"
            self.notes.append(
                "SlurmctldParameters: enable_configless added (deepops' nodes fetch their config)"
            )
        if conf:
            group["slurm_conf"] = conf
        self.deepops_defaults = effects
        # Nodes: NodeName=DEFAULT under each line; fields every node shares go to the group.
        nodes, node_default = {}, {}
        for (part, name), fields in parsed["records"].items():
            fields = {k: v for k, v in fields.items() if k not in ("nodename", "partitionname")}
            if part == "node":
                if name == "DEFAULT":
                    node_default = fields
                else:
                    for host in name.split(","):
                        nodes[host] = {**node_default, **nodes.get(host, {}), **fields}
        settings = {h: self.settings_of("slurm.conf", "node", f, f"node {h}") for h, f in nodes.items()}
        for host, s in settings.items():
            # Sockets is the old spelling of Boards x SocketsPerBoard; the role measures
            # SocketsPerBoard, and a line with both is refused.
            if "Sockets" in s:
                s["SocketsPerBoard"] = int(s.pop("Sockets")) // int(s.get("Boards", 1))
            # CPUs, unset, is Boards x SocketsPerBoard x CoresPerSocket x ThreadsPerCore
            # (slurm.conf(5)); declared, the line keeps it as a baseline over the facts.
            parts = ("SocketsPerBoard", "CoresPerSocket", "ThreadsPerCore")
            if "CPUs" not in s and all(k in s for k in parts):
                s["CPUs"] = int(s.get("Boards", 1)) * s[parts[0]] * s[parts[1]] * s[parts[2]]
        if settings:
            shared = dict(next(iter(settings.values())))
            for s in settings.values():
                shared = {k: v for k, v in shared.items() if s.get(k) == v}
            # A node's measured fields stay its own: a policy holds what is policy.
            measured = {"CPUs", "Boards", "SocketsPerBoard", "Sockets", "CoresPerSocket", "ThreadsPerCore",
                        "RealMemory", "Gres", "TmpDisk", "NodeAddr", "NodeHostname"}  # fmt: skip
            shared = {k: v for k, v in shared.items() if k not in measured}
            # Null for deepops' own (slurm_node_policy_defaults) that a node here does not have.
            ours = defaults.get("slurm_node_policy_defaults") or {}
            # A patch's own key (slurm_patches), left out where the Slurm has none, needs none.
            patched = {
                k.lower()
                for keys in self.conf.PARAMETERS["patches"].values()
                for k in keys.get("slurm.conf", {}).get("node", ())
            }
            unset = {
                k: None
                for k in ours
                if k.lower() not in patched and not all(k in s for s in settings.values())
            }
            if shared or unset:
                group["slurm_node_policy"] = {**shared, **unset}
            for host, s in settings.items():
                own = {k: v for k, v in s.items() if k not in shared}
                if own:
                    hosts.setdefault(host, {})["slurm_node_conf"] = own
        partitions, pdefault = [], {}
        for (part, name), fields in parsed["records"].items():
            if part != "partition":
                continue
            s = self.settings_of("slurm.conf", "partition", fields, f"partition {name}")
            if "Nodes" in s:
                s["Nodes"] = self.hostlist(str(s["Nodes"]).split(","))
            if self.conf.twin_of(name) is not None:
                continue  # the role's own, for a partition's CPU jobs (slurm_cpu_partitions)
            if name == "DEFAULT":
                pdefault = {k: v for k, v in s.items() if k != "PartitionName"}
            else:
                partitions.append(s)
        # The site's layer over deepops' (slurm_partition_conf_defaults): what the live DEFAULT
        # line differs in, and null for a key of deepops' the live cluster does not have. A
        # default memory (DefMemPerCPU, GPU or Node) is had where any of the three is: the
        # role keeps the one the site gives (slurm_partition_settings).
        ours = defaults.get("slurm_partition_conf_defaults") or {}
        ours_folded = {k.lower(): v for k, v in ours.items()}
        trio = self.conf.DEFAULT_MEMORY

        def has(where, key):
            names = {str(k).lower() for k in where}  # DefCpuPerGPU, which Slurm's table has as DefCPUPerGPU
            return any(k.lower() in names for k in (trio if key in trio else (key,)))

        group["slurm_partition_conf"] = {
            **{k: None for k in ours if not has(pdefault, k) and not all(has(p, k) for p in partitions)},
            **{k: v for k, v in pdefault.items() if str(ours_folded.get(k.lower())) != str(v)},
        }
        group["slurm_partitions"] = partitions
        for conf_name, var, dvar in (("cgroup.conf", "slurm_cgroup_conf", "slurm_cgroup_conf_defaults"),
                                     ("gres.conf", "slurm_gres_conf", "slurm_gres_conf_defaults"),
                                     ("mpi.conf", "slurm_mpi_conf", "slurm_mpi_conf_defaults")):  # fmt: skip
            text2, _ = self.conf_text(conf_name)
            if text2 is None:
                continue
            p2 = self.conf.slurm_conf_parse(text2, conf_name)
            mine, present = {}, set()
            for key, values in p2["global"].items():
                spelt = self.conf._spelt(conf_name, "global", key)
                value = values if len(values) > 1 else values[0]
                try:
                    name = self.conf._key(conf_name, "global", spelt)
                except self.conf.Error as e:
                    self.miss("slurm", f"{conf_name}: {spelt}={value}: {e}")
                    continue
                present.add(name)
                default = defaults[dvar].get(name)
                if (
                    default is not None
                    and "{{" not in str(default)
                    and self.same(conf_name, name, default, value)
                ):
                    continue
                if name == "AutoDetect" and str(value).lower() == "nvml":
                    continue  # the role's default while slurm_manage_gpus
                mine[name] = typed(value)
            # null for a key of deepops' the live file does not have, as for the partitions:
            # the cluster keeps Slurm's default for it.
            mine.update({k: None for k in defaults[dvar] if k not in present})
            if mine:
                group[var] = mine
            for (part, key), fields in p2["records"].items():
                where = fields.pop("nodename", "")
                line = self.settings_of(
                    conf_name, "line", fields, f"gres.conf line {'/'.join(filter(None, key))}"
                )
                targets = where.split(",") if where else [h for h, f in nodes.items() if "gres" in f]
                for host in targets:
                    hosts.setdefault(host, {}).setdefault("slurm_gres", []).append(line)
        for name in ("topology.conf", "plugstack.conf", "job_submit.lua", "cli_filter.lua", "acct_gather.conf",
                     "oci.conf", "helpers.conf", "burst_buffer.conf", "knl_generic.conf", "mpi.conf"):  # fmt: skip
            if self.conf_text(name)[0] is not None:
                self.miss(
                    "slurm",
                    f"{name}: the role renders its own or none; carry what it does into settings or a role",
                )
        return group, hosts, source


def typed(value):
    if isinstance(value, list):
        return [typed(v) for v in value]
    if (
        isinstance(value, str)
        and re.fullmatch(r"-?\d+", value)
        and not (value.startswith("0") and len(value) > 1)
    ):
        return int(value)
    return value


def dump_yaml(data):
    import yaml

    plain = _load("plugins/filter/people.py", "people_filter").plain_reads_as_text

    class Dumper(yaml.SafeDumper):
        """PyYAML quotes what its YAML 1.1 misreads; a login such as 1e3, a number to the
        roster editor's YAML 1.2, is quoted too (plugins/filter/people.py)."""

    def text(dumper, value):
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=None if plain(value) else "'")

    Dumper.add_representer(str, text)
    return yaml.dump(
        data, Dumper=Dumper, sort_keys=False, default_flow_style=False, allow_unicode=True, width=100
    )


def comment_block(title, lines):
    if not lines:
        return f"\n# {title}: nothing.\n"
    return f"\n# {title}:\n" + "".join(f"#   - {line}\n" for line in lines)


def config(snapshot, passwd_text, out, homes_exist=None, group_text=None):
    """Write the drafts of SNAPSHOT into OUT (new); the summary."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out}: exists and is not empty; the drafts go into a new directory")
    d = Draft(snapshot, passwd_text, homes_exist, group_text)
    spec, db = d.accounting()
    roster = d.roster(spec, db)
    group, hosts, source = d.slurm()
    problems, errors, real, explicit, unmanaged = d.verify(spec, roster, db)
    name = Path(snapshot).name
    old = os.umask(0o077)
    try:
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(out, 0o700)
        for sub in ("files/slurm", "group_vars", "host_vars"):
            (out / sub).mkdir(mode=0o700, parents=True, exist_ok=True)
        write = lambda rel, text: (out / rel).write_text(text)  # noqa: E731
        write(
            "files/slurm/accounting.yml",
            f"---\n# Drafted by scripts/deepops/slurm_snapshot.py config from {name}: QoS and the account\n"
            "# tree as the database holds them (roles/slurm library/slurm_accounting). Members come from\n"
            "# people.yml (slurm_accounting_users). Review before pointing slurm_accounting_file here.\n"
            + dump_yaml(spec)
            + comment_block(
                "Not expressed (deepops' accounting file has no key for these)", d.not_expressed["accounting"]
            ),
        )
        write(
            "people.yml",
            f"---\n# Drafted by scripts/deepops/slurm_snapshot.py config from {name} and a passwd file: each\n"
            "# login of UID >= 1000 with an association or a home. Add the site's roles, attributes and\n"
            "# member_keys; check with: uv run scripts/deepops/people.py check people.yml\n"
            + dump_yaml(roster)
            + comment_block("Not expressed", d.not_expressed["people"]),
        )
        group_text = dump_yaml(group) if group else ""
        group_text += (
            "# The accounting drafted beside this file, members from the roster.\n"
            'slurm_accounting_file: "{{ inventory_dir }}/files/slurm/accounting.yml"\n'
            'slurm_accounting_users: "{{ people_roster | people_accounting(hosts=slurm_cluster_hosts) }}"\n'
        )
        write(
            "group_vars/slurm-cluster.yml",
            f"---\n# Drafted by scripts/deepops/slurm_snapshot.py config from {name} ({source or 'no slurm.conf'}):\n"
            "# what the old files set that deepops' defaults would not (docs/slurm-cluster/slurm-conf.md).\n"
            "# Each node's line is in host_vars/<node>.yml; the inventory's names must be Slurm's.\n"
            + group_text
            + comment_block(
                "Not expressed (no deepops setting; carry them by hand or add one)", d.not_expressed["slurm"]
            )
            + comment_block(
                "Set by deepops where the old file left Slurm's default", getattr(d, "deepops_defaults", [])
            ),
        )
        for host, values in sorted(hosts.items()):
            write(f"host_vars/{host}.yml", f"---\n# Drafted from {name}: the node's own slurm.conf fields and gres.conf lines.\n"
                  + dump_yaml(values))  # fmt: skip
        lines = [f"Drafts of {name}: what deepops does not express, and what the drafts still change.", ""]
        for part in ("accounting", "people", "slurm"):
            lines.append(f"[{part}] not expressed: {len(d.not_expressed[part])}")
            lines += [f"  {x}" for x in d.not_expressed[part]]
        lines.append(
            f"[slurm] set by deepops where the old file left Slurm's default: {len(getattr(d, 'deepops_defaults', []))}"
        )
        lines += [f"  {x}" for x in getattr(d, "deepops_defaults", [])]
        lines.append(
            f"[accounting] commands the module would still run against the snapshot's database: {len(real)}"
        )
        lines += [f"  sacctmgr -i {c}" for c in real]
        lines.append(f"[accounting] commands that only make an inherited QoS explicit: {len(explicit)}")
        lines.append(f"[accounting] unmanaged (left alone): {json.dumps(unmanaged, sort_keys=True)}")
        lines.append(f"[accounting] QoS limit errors: {len(errors)}")
        lines += [f"  {x}" for x in errors]
        lines.append(f"[people] roster check problems: {len(problems)}")
        lines += [f"  {x}" for x in problems]
        lines += [f"[note] {x}" for x in d.notes]
        write("NOT-EXPRESSED.txt", "\n".join(lines) + "\n")
    finally:
        os.umask(old)
    return {
        "ok": not problems and not errors,
        "out": str(out),
        "roster_entries": len(roster["people"]),
        "roster_with_accounts": sum(1 for p in roster["people"].values() if p.get("accounts")),
        "passwd_logins_skipped": d.skipped_logins,
        "accounts": len([a for a in spec["accounts"] if a != "root"]),
        "qos": len(spec["qos"]),
        "partitions": len(group.get("slurm_partitions", [])),
        "nodes": len(hosts),
        "not_expressed": {k: len(v) for k, v in d.not_expressed.items()},
        "deepops_defaults_differ": len(getattr(d, "deepops_defaults", [])),
        "accounting_commands": len(real),
        "accounting_explicit_only": len(explicit),
        "unmanaged": {k: len(v) for k, v in unmanaged.items()},
        "roster_problems": problems,
        "qos_errors": errors,
    }


# --- command line ------------------------------------------------------------------------


def main(argv):
    parser = cli.parser(__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("export")
    p.add_argument("directory", type=Path)
    p.add_argument("--pause", type=float, default=1.0, help="seconds between two months' queries")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("compare")
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    p.add_argument("--json", action="store_true")
    p.add_argument("--ignore-field", action="append", default=[], metavar="FIELD")
    p = sub.add_parser("config")
    p.add_argument("snapshot", type=Path)
    p.add_argument("--passwd", type=Path, required=True)
    p.add_argument("--group", type=Path, help="getent group: tells each person's own group from a shared one")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "export":
        ok, summary = export(args.directory, pause=args.pause)
        if args.json:
            print(json.dumps(summary, indent=2, sort_keys=True))
        else:
            j = summary["jobs"]
            print(f"{args.directory}: {j['exported']} jobs exported, {j['expected']} expected, {j['missing']} missing; "
                  f"{summary['privileged']} queries needed privilege (PRIVILEGED)")  # fmt: skip
            for p in summary["problems"]:
                print(f"problem: {p}", file=sys.stderr)
        return 0 if ok else 1
    if args.command == "compare":
        report = compare(args.old, args.new, args.ignore_field)
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print_compare(report)
        if report.get("incomplete"):
            return 2
        return 0 if report["ok"] else 1
    group_text = args.group.read_text(errors="replace") if args.group else None
    summary = config(args.snapshot, args.passwd.read_text(errors="replace"), args.out, group_text=group_text)
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"{summary['out']}: {summary['roster_entries']} people ({summary['roster_with_accounts']} with "
              f"accounts), {summary['accounts']} accounts, {summary['qos']} QoS, {summary['partitions']} partitions, "
              f"{summary['nodes']} nodes; not expressed: {summary['not_expressed']}; the accounting module "
              f"would still run {summary['accounting_commands']} command(s) (NOT-EXPRESSED.txt)")  # fmt: skip
        for p in summary["roster_problems"] + summary["qos_errors"]:
            print(f"problem: {p}", file=sys.stderr)
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
