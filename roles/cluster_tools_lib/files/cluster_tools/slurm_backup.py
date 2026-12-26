"""slurm_backup: back up the Slurm controller's irreplaceable state, and prove it restores.

    slurm-backup backup CONFIG.json        daily: dump, archive, copy, prune, report
    slurm-backup restore-test CONFIG.json  monthly: load the newest dump into a scratch
                                           database and compare it with the live one
    slurm-backup publish CONFIG.json       at deploy: write the metrics for the configured destinations

What is backed up: the accounting database where this controller holds it (mariadb-dump,
one consistent snapshot with --single-transaction, compressed as it streams; database
empty on the other clusters' controllers of one shared slurmdbd), the StateSaveLocation tree
(queued jobs, reservations), the directories of other controller records the
configuration names (dirs: the energy ledger's days, cluster_tools.energy_ledger) and,
where a destination asks for it, the MUNGE key. A
SHA256SUMS file covers the set. Each destination keeps <daily> dated directories and
<weekly> more taken on the weekly day, under the producer's own folder
(<path>/slurm/daily/<date>, <path>/slurm/weekly/<date>; cluster_tools.ldap_backup's
under <path>/ldap): two producers given one path never replace or prune each other's
sets. A set is written under a hidden .partial name and renamed when complete, so every
dated directory is a whole set. A destination owned by another user (an NFS export with
root_squash) is written, listed, pruned and read back as that user.

Sets written before the producer folders, at <path>/daily and <path>/weekly, are moved
into the producer's folder by its next backup or restore test (adopt_earlier): only those
whose files are all the producer's own, so the other producer's stay for it to move.

Where the hosts keep the database together (roles/galera), a server that has just started
answers nothing until it caught up with the others: the dump waits for it (READY_WAIT). One
still cut off from most of the others then fails the dump: what it holds is behind, and
each of the others backs up the current one.

Every external step is bounded by step_timeout (seconds): a hung NFS destination fails
that destination, recorded as status 0, instead of blocking the run. Any failure,
including one before the first copy, still writes the metrics, so a stale or failed
backup raises an alert. The last success per destination, and of the restore test,
are node_exporter textfile metrics, kept in metrics_file (persistent; the textfile
directory is usually tmpfs) and copied into the textfile directory. Series of
destinations no longer configured are dropped. backup and restore-test hold one lock,
so they never overlap or interleave their metric updates. What a run puts in its work_dir
(whole dumps) goes with the run, a stopped one too, and what one left that was killed or
cut off by a reboot goes at the next (workspace).

Runs as root on the controller (mariadb root authenticates over the unix socket, so no
password is ever on a command line). Python 3.9 or newer, standard library only.
"""

import contextlib
import datetime as dt
import errno
import gzip
import hashlib
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import zlib
from pathlib import Path

from . import config, proc, shares
from .cleanup import mount_of, unescape_mount
from .exits import NoAnswer
from .files import StillHeld, alone, write_textfile
from .prom import key, parse, render

DB_FILE = "slurm_acct_db.sql.gz"
STATE_FILE = "statesave.tar.gz"
MUNGE_FILE = "munge.key"
DIRS_FILE = "dirs.tar.gz"
SUMS_FILE = "SHA256SUMS"
FILES = (DB_FILE, STATE_FILE, MUNGE_FILE, DIRS_FILE)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PARTIAL = re.compile(r"^\.\d{4}-\d{2}-\d{2}\.partial$")
PREFIX = "slurm_backup_"
# The folder of a destination this program's sets are kept in (cluster_tools.ldap_backup
# has its own): the dated names alone cannot tell whose a set is.
PRODUCER = "slurm"
STEP_TIMEOUT = 3600
# How long a backup or a restore test waits for the other: half an hour less than their units
# give them (slurm_backup_timeout, ldap-backup@.service), or systemd ended the run before it
# could say who has the lock.
LOCK_WAIT = 330 * 60
FSTAB = "/etc/fstab"
# What the directory of a run in work_dir begins with (workspace).
WORKSPACES = ("backup-", "restore-")
# How long a dump waits for a server that is catching up, and between two looks (seconds).
READY_WAIT, READY_EVERY = 1200, 10
KEEP = {"daily": 14, "weekly": 8}
# Failures one step can raise; each is reported, none ends the run without metrics.
# ValueError: a malformed answer (a count that is no number, a row of the wrong shape)
# fails the step and is recorded, never a traceback that skips the metrics.
# EOFError, zlib.error: a compressed file cut short, or damaged inside.
FAILURES = (
    NoAnswer,
    proc.CalledProcessError,
    proc.TimeoutExpired,
    OSError,
    tarfile.TarError,
    RuntimeError,
    ValueError,
    EOFError,
    zlib.error,
)


# --- pure helpers (unit tested) ----------------------------------------------------


CONFIG_KEYS = {"database": str, "state_dir": str, "munge_key": str, "weekly_day": int, "textfile_dir": str,
               "textfile": str, "work_dir": str, "metrics_file": str, "step_timeout": int, "destinations": list}  # fmt: skip
CONFIG_OPTIONAL = {"restore_database": str, "dirs": list}


def load_config(path):
    """The config roles/slurm_backup writes (cluster_tools.config), and one the commands can
    run: every problem is named."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    problems = problems_in(cfg)
    if problems:
        raise config.ConfigError(f"{path}: {'; '.join(problems)}")
    return cfg


def problems_in(cfg):
    """What makes cfg unusable, as messages (empty when it is fine)."""
    out = []
    for name in ("state_dir", "metrics_file", "textfile_dir", "textfile", "work_dir"):
        if not str(cfg.get(name) or ""):
            out.append(f"{name} is not set")
    if int(cfg.get("weekly_day", 7)) not in range(1, 8):
        out.append("weekly_day must be 1 (Monday) to 7 (Sunday)")
    if int(cfg.get("step_timeout", STEP_TIMEOUT)) <= 0:
        out.append("step_timeout must be positive")
    dirs = cfg.get("dirs") or []
    if not all(isinstance(d, str) and d.startswith("/") for d in dirs):
        out.append("dirs must be absolute paths")
    elif len({Path(d).name for d in dirs}) != len(dirs):
        out.append("dirs must end in names of their own (each is archived by it)")
    return out + destination_problems(cfg.get("destinations") or [])


def destination_problems(dests):
    """What makes a list of destinations unusable (shared with cluster_tools.ldap_backup)."""
    out = []
    if not dests:
        out.append("no destinations")
    paths = [str(d.get("path", "")) for d in dests]
    for dest, path in zip(dests, paths):
        if not path.startswith("/"):
            out.append(f"destination {path!r}: path must be absolute")
        for kind, default in KEEP.items():
            n = dest.get(kind, default)
            if not isinstance(n, int) or isinstance(n, bool) or n < 1:
                # 0 would delete the set just written; a destination you do not want
                # is removed from the list instead.
                out.append(f"destination {path}: {kind} must be a whole number of at least 1")
    if len(set(paths)) != len(paths):
        out.append("a destination path is listed twice")
    return out


def to_remove(names, keep):
    """Names to delete from a daily or weekly directory: dated sets beyond the newest
    `keep`, oldest first, then partial sets an interrupted run left behind."""
    dated = sorted(n for n in names if DATE.match(n))
    return dated[: max(len(dated) - keep, 0)] + sorted(n for n in names if PARTIAL.match(n))


def series(name, prefix=PREFIX, /, **labels):
    """A metric key for this program's series (the prefix added; another program on
    this mechanism, cluster_tools.ldap_backup, passes its own)."""
    return key(prefix + name, **labels)


def stale(metric, destinations, prefix=PREFIX):
    """Whether a kept series belongs to a destination no longer configured."""
    labels = dict(metric[1])
    return (
        metric[0].startswith(prefix) and "destination" in labels and labels["destination"] not in destinations
    )


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- side effects --------------------------------------------------------------------


def run_as(owner, argv, timeout, **kwargs):
    """argv as `owner` (runuser) unless owner is root, within `timeout` seconds."""
    if owner not in (None, "", "root"):
        argv = ["runuser", "-u", owner, "--", *argv]
    return proc.run(argv, timeout=timeout, **kwargs)


@contextlib.contextmanager
def locked(cfg):
    """Hold the one lock backup and restore-test share (waits for the other, LOCK_WAIT)."""
    work = Path(cfg["work_dir"])
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = str(work / "lock")
    with alone(lock, "backup", LOCK_WAIT, lock_path=lock):
        yield work


@contextlib.contextmanager
def workspace(cfg, command):
    """An empty directory for the run of COMMAND (one of WORKSPACES), under the lock and gone
    after it. Those of earlier runs go first: under the lock no run has one, so each is of a
    run that was killed or cut off by a reboot, with a whole dump of the database in it."""

    def stays(_, path, why):
        print(f"{path}: left by an earlier run and not removed: {why[1]}", file=sys.stderr)

    with locked(cfg) as work:
        for left in work.iterdir():
            if left.name.startswith(WORKSPACES) and left.is_dir() and not left.is_symlink():
                shutil.rmtree(left, onerror=stays)
        with tempfile.TemporaryDirectory(prefix=f"{command}-", dir=work) as tmp:
            yield Path(tmp)


def publish(cfg, values=None, prefix=PREFIX):
    """Merge VALUES into the kept metrics (the other command's series stay, those of
    removed destinations go) and copy them into the textfile directory.

    Each destination, and the restore test, also gets the time it was first configured,
    kept from then on: the staleness alerts count from the last success or, while there
    is none (never run, or every run killed before it wrote a result), from that time
    (rules/backup.yml)."""
    kept = Path(cfg["metrics_file"])
    paths = {d["path"] for d in cfg["destinations"]}
    old = parse(kept.read_text()) if kept.exists() else {}
    merged = {k: v for k, v in old.items() if not stale(k, paths, prefix)}
    merged.update(values or {})
    now = int(dt.datetime.now().timestamp())
    for path in sorted(paths):
        merged.setdefault(series("destination_configured_timestamp_seconds", prefix, destination=path), now)
    merged.setdefault(series("restore_test_configured_timestamp_seconds", prefix), now)
    text = render(merged)
    write_textfile(str(Path(cfg["textfile_dir"]) / cfg["textfile"]), text, str(kept))
    return 0


def add_tree(tar, root):
    """Archive a directory a live daemon keeps rewriting: slurmctld replaces its state
    files by rename, so a file listed a moment ago may be gone; it is skipped, as GNU
    tar does, and its replacement is either archived or the next run's. One replaced a
    moment later is archived as it was opened (add_entry). A directory that
    cannot be read fails the archive: one left out without a word is a backup that lacks
    it and says it is whole."""

    def unread(error):
        if not isinstance(error, FileNotFoundError):
            raise error

    tar.add(root, arcname=root.name, recursive=False)
    # ROOT itself may be a link, the administrator's; os.fwalk() takes one for an empty tree. It
    # has been asked for its answer (build): shares.lands() stops where a path enters a share, and
    # a link there was taken for one again.
    real = os.path.realpath(root)
    for dirpath, dirnames, filenames, there in os.fwalk(real, onerror=unread):
        for name in sorted(dirnames + filenames):
            path = Path(dirpath) / name
            with contextlib.suppress(FileNotFoundError):
                add_entry(tar, path, there, str(root.name / path.relative_to(real)))


class Opened:
    """The descriptor FD as tarfile asks a file for its own: what is described is what is open."""

    def __init__(self, fd, name):
        self.fd, self.name = fd, str(name)

    def fileno(self):
        return self.fd


def add_entry(tar, path, there, arcname):
    """Archive the entry PATH, of the directory open as THERE, as ARCNAME: opened first, never
    through a link, and then described and read from that one descriptor. tar.add() describes
    the path and opens it after: a state file slurmctld replaced in between was cut to the
    size of the one before, or failed the archive when it was shorter, and a link its account
    put there was followed by root."""
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=there)
    except OSError as e:
        if e.errno not in (errno.ELOOP, errno.ENXIO):  # a link, a socket: they hold no bytes
            raise
        fd = os.open(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=there)
    try:
        info = tar.gettarinfo(arcname=arcname, fileobj=Opened(fd, path))
        if info is None:  # a socket, which an archive has no kind for
            return
        if info.isreg():
            with open(fd, "rb", closefd=False) as f:
                tar.addfile(info, f)
        else:
            tar.addfile(info)
    finally:
        os.close(fd)


def await_database(timeout, sleep=time.sleep, clock=time.monotonic):
    """Wait until the server here answers queries: at once for a lone one, once it caught
    up for one of a Galera cluster. Raises RuntimeError past READY_WAIT. Which it is, the
    setting wsrep_on says: a lone server of 12.3 has every wsrep status all the same,
    wsrep_ready OFF among them, and its backups waited for a cluster (2026-12-25)."""
    if "ON" not in mysql("SHOW GLOBAL VARIABLES LIKE 'wsrep_on'", timeout).split():
        return
    until = clock() + READY_WAIT
    while True:
        status = dict(
            line.split("\t", 1)
            for line in mysql("SHOW GLOBAL STATUS LIKE 'wsrep%'", timeout).splitlines()
            if "\t" in line
        )
        if status.get("wsrep_ready", "ON") == "ON":
            return
        if clock() >= until:
            raise RuntimeError(
                "the database server here is not in step with the cluster's others "
                f"(wsrep_cluster_status {status.get('wsrep_cluster_status')}, "
                f"{status.get('wsrep_local_state_comment')})"
            )
        sleep(READY_EVERY)


def build(cfg, staging, timeout):
    """Dump, archive and checksum into staging; return the file names. A source whose file
    server gives no answer fails the backup whole, before the dump, as one that cannot be read
    does: a set that lacks it and says it is whole is none."""
    # Several controllers keep their state on a share: each place read here is asked for its
    # answer before the first look at any, which would wait for a file server that is gone.
    shares.require(cfg["state_dir"], *(cfg.get("dirs") or []), *filter(None, [cfg.get("munge_key")]))
    files = []
    if cfg["database"]:
        await_database(timeout)
        dump = ["mariadb-dump", "--single-transaction", "--quick", "--routines", "--triggers", "--events"]
        with open(staging / DB_FILE, "wb") as out:
            try:
                # Compressed as it streams: no uncompressed copy of the database on disk.
                proc.run(
                    ["bash", "-o", "pipefail", "-c", '"$@" | gzip -c', "bash", *dump, cfg["database"]],
                    timeout=timeout,
                    stdout=out,
                )
            except proc.CalledProcessError as e:
                raise RuntimeError(f"mariadb-dump failed ({e.returncode})") from None
        files.append(DB_FILE)
    with tarfile.open(staging / STATE_FILE, "w:gz") as tar:
        add_tree(tar, Path(cfg["state_dir"]))
    files.append(STATE_FILE)
    dirs = [Path(d) for d in cfg.get("dirs") or [] if Path(d).is_dir()]
    if dirs:
        with tarfile.open(staging / DIRS_FILE, "w:gz") as tar:
            for d in dirs:
                add_tree(tar, d)
        files.append(DIRS_FILE)
    if cfg.get("munge_key") and Path(cfg["munge_key"]).exists():
        (staging / MUNGE_FILE).write_bytes(Path(cfg["munge_key"]).read_bytes())
        files.append(MUNGE_FILE)
    (staging / SUMS_FILE).write_text("".join(f"{sha256(staging / f)}  {f}\n" for f in files))
    return files


def weekly_since(now, weekday):
    """The last WEEKDAY (1 Monday to 7) up to NOW, YYYY-MM-DD: the day the week's set is
    due from."""
    return (now - dt.timedelta(days=(now.isoweekday() - weekday) % 7)).strftime("%Y-%m-%d")


def listing(owner, path, timeout):
    """The names in the directory PATH, read as OWNER; none where it does not exist."""
    return run_as(owner, ["sh", "-c", 'if [ -d "$1" ]; then ls -1A "$1"; fi', "sh", str(path)],
                  timeout, capture_output=True, text=True).stdout.split()  # fmt: skip


def mount_point(path, fstab):
    """The mount point FSTAB (its text) keeps PATH on: the longest above it, None when only
    the root file system's is."""
    points = [unescape_mount(line.split()[1]) for line in fstab.splitlines()
              if len(line.split()) > 1 and not line.lstrip().startswith("#")]  # fmt: skip
    above = [
        p for p in points if p.startswith("/") and p != "/" and f"{path}/".startswith(p.rstrip("/") + "/")
    ]
    return max(above, key=len, default=None)


def mounted(path, timeout, fstab=FSTAB, mountinfo=None):
    """Have what PATH is kept on mounted, or raise: on the bare mount point the set would land
    on the local disk and count as a backup. Asked for each destination, never in the
    unit (RequiresMountsFor=): one file server that was off cancelled the run whole, the
    other destination's copy with it. The mount table is read, no stat, and a mounted one is
    asked for its answer (shares.require): each step after this has step_timeout, an hour of
    waiting for a file server that is gone, and the later destinations' with it. A host
    without an fstab (a container; systemd takes a missing one as empty too) has no mount to
    wait for: every backup there failed."""
    table = ""
    with contextlib.suppress(FileNotFoundError):
        table = Path(fstab).read_text()
    point = mount_point(path, table)
    if point is None or (mount_of(point, mountinfo) or [None])[0] == point:
        shares.require(path)
        return
    unit = proc.run(["systemd-escape", "--path", "--suffix=mount", point], timeout=timeout,
                    capture_output=True, text=True).stdout.strip()  # fmt: skip
    proc.run(["systemctl", "start", unit], timeout=timeout)
    if (mount_of(point, mountinfo) or [None])[0] != point:
        raise RuntimeError(f"{point} is not mounted")
    shares.require(path)


def adopt_earlier(dest, producer, allowed, timeout):
    """Move PRODUCER's sets from where every producer wrote them before each had its own
    folder (DEST's daily and weekly) into its folder: a dated set where that folder has
    none of its date, else removed (a newer one of that day is there), and a partial one
    removed. A set is PRODUCER's when every file in it but its SHA256SUMS is one of
    ALLOWED, the names it writes (the producers' names differ); any other is left for its
    own producer. A folder left empty goes. The sets moved, by kind."""
    owner = dest.get("owner", "root")
    root = Path(dest["path"])
    moved = {}
    for kind in KEEP:
        old, new = root / kind, root / producer / kind
        mine = []
        for name in listing(owner, old, timeout):
            if DATE.match(name) or PARTIAL.match(name):
                inside = set(listing(owner, old / name, timeout)) - {SUMS_FILE}
                if inside and inside <= set(allowed):
                    mine.append(name)
        if not mine:
            continue
        run_as(owner, ["mkdir", "-p", "-m", "0700", str(root / producer), str(new)], timeout)
        there = set(listing(owner, new, timeout))
        for name in mine:
            if DATE.match(name) and name not in there:
                run_as(owner, ["mv", "-T", "--", str(old / name), str(new / name)], timeout)
                moved.setdefault(kind, []).append(name)
            else:
                run_as(owner, ["rm", "-rf", "--", str(old / name)], timeout)
        # Empty now unless another producer's sets are still in it.
        run_as(owner, ["sh", "-c", 'rm -d -- "$1" 2>/dev/null || :', "sh", str(old)], timeout)
    return moved


def deliver(dest, staging, files, day, since, timeout, producer, allowed):
    """Write DAY's set to DEST, under PRODUCER's folder: the daily one, and the weekly one
    when DAY is the day it is due from (SINCE, weekly_since) or the newest is older than
    that: a host down on that day makes it on its next run. PRODUCER's sets from before
    its folder (ALLOWED, the names it writes) are moved into it first. Every caller names
    both: a default would put a second producer's sets in the first one's folder."""
    owner = dest.get("owner", "root")
    wanted = [f for f in files if f != MUNGE_FILE or dest.get("munge_key")]
    sums = "".join(
        line + "\n" for line in (staging / SUMS_FILE).read_text().splitlines() if line.split()[-1] in wanted
    )
    write = ["sh", "-c", 'umask 077 && cat > "$1"', "sh"]
    mounted(dest["path"], timeout)
    adopt_earlier(dest, producer, allowed, timeout)
    root = Path(dest["path"]) / producer
    have = listing(owner, root / "weekly", timeout)
    weekly = day == since or (max((n for n in have if DATE.match(n)), default=since) < since)
    for kind in ["daily"] + (["weekly"] if weekly else []):
        base = root / kind
        partial, final = base / f".{day}.partial", base / day
        run_as(owner, ["rm", "-rf", "--", str(partial)], timeout)
        run_as(owner, ["mkdir", "-p", "-m", "0700", str(root), str(base), str(partial)], timeout)
        for f in wanted:
            with open(staging / f, "rb") as src:
                run_as(owner, [*write, str(partial / f)], timeout, stdin=src)
        run_as(owner, [*write, str(partial / SUMS_FILE)], timeout, input=sums.encode())
        # Complete: it takes the dated name (a rerun the same day replaces that set).
        run_as(owner, ["rm", "-rf", "--", str(final)], timeout)
        run_as(owner, ["mv", "-T", "--", str(partial), str(final)], timeout)
        # Listed as the owner: on a root_squash export root cannot read the 0700 directory.
        names = run_as(
            owner, ["ls", "-1A", str(base)], timeout, capture_output=True, text=True
        ).stdout.split()
        for old in to_remove(names, dest.get(kind, KEEP[kind])):
            run_as(owner, ["rm", "-rf", "--", str(base / old)], timeout)
    return sum((staging / f).stat().st_size for f in wanted)


def backup(cfg):
    now = dt.datetime.now()
    stamp = int(now.timestamp())
    day = now.strftime("%Y-%m-%d")
    since = weekly_since(now, int(cfg.get("weekly_day", 7)))
    timeout = int(cfg.get("step_timeout", STEP_TIMEOUT))
    values = {series("last_run_timestamp_seconds"): stamp}
    failed = False
    with workspace(cfg, "backup") as staging:
        try:
            files = build(cfg, staging, timeout)
        except FAILURES as exc:
            print(f"building the backup: {exc}", file=sys.stderr)
            files = None
        for dest in cfg["destinations"]:
            where = {"destination": dest["path"]}
            try:
                if files is None:
                    raise RuntimeError("nothing to copy: building the backup failed")
                size = deliver(dest, staging, files, day, since, timeout, PRODUCER, FILES)
                values[series("last_success_timestamp_seconds", **where)] = stamp
                values[series("last_size_bytes", **where)] = size
                values[series("last_status", **where)] = 1
            except FAILURES as exc:
                if files is not None:
                    print(f"{dest['path']}: {exc}", file=sys.stderr)
                values[series("last_status", **where)] = 0
                failed = True
        publish(cfg, values)
    return 1 if failed else 0


# What this host's server does here stays its own: in a Galera cluster (roles/galera) every
# host tests its own copy, and a scratch database replicated would meet the others'.
LOCAL = "--init-command=SET SESSION wsrep_on=OFF"


def mysql(sql, timeout, database=None):
    argv = (
        ["mariadb", LOCAL, "--batch", "--skip-column-names"] + ([database] if database else []) + ["-e", sql]
    )
    return proc.run(argv, timeout=timeout, capture_output=True, text=True).stdout


def counts(database, timeout):
    rows = mysql(
        "SELECT table_name, table_rows FROM information_schema.tables "
        f"WHERE table_schema = '{database}' AND table_type = 'BASE TABLE'",
        timeout,
    )
    out = {}
    for line in rows.splitlines():
        name, n = line.split("\t")
        out[name] = (
            int(mysql(f"SELECT COUNT(*) FROM `{name}`", timeout, database).strip() or 0) if n != "NULL" else 0
        )
    return out


def fetch_newest(dest, into, timeout, producer, required=(DB_FILE, STATE_FILE), allowed=FILES):
    """Copy the first destination's newest daily set of PRODUCER into `into`, read as its
    owner (a root_squash export included); return its path there and what is wrong with
    it. REQUIRED are the files a set must list, ALLOWED every name it may. Its sets from
    before its folder are moved into it first, so a test before the next backup finds
    them."""
    owner = dest.get("owner", "root")
    mounted(dest["path"], timeout)
    adopt_earlier(dest, producer, allowed, timeout)
    daily = Path(dest["path"]) / producer / "daily"
    names = run_as(owner, ["ls", "-1A", str(daily)], timeout, capture_output=True, text=True).stdout.split()
    dated = sorted(n for n in names if DATE.match(n))
    if not dated:
        raise RuntimeError(f"{daily}: no backup to test")
    newest = daily / dated[-1]
    sums = run_as(owner, ["cat", str(newest / SUMS_FILE)], timeout, capture_output=True, text=True).stdout
    listed, problems = {}, []
    for line in sums.splitlines():
        fields = line.split(None, 1)
        if len(fields) == 2:
            listed[fields[1]] = fields[0]
        elif fields:  # written where another account can write: report, never trust
            problems.append(f"{SUMS_FILE}: malformed line {line[:80]!r}")
    problems += [f"{name}: not in {SUMS_FILE}" for name in required if name not in listed]
    # Only the names this program writes: the file is read from a destination another
    # account can write, and a name is a path root writes to here.
    problems += [f"{SUMS_FILE}: unexpected entry {name!r}" for name in listed if name not in allowed]
    if problems:
        return newest, problems
    for name, digest in listed.items():
        with open(into / name, "wb") as out:
            run_as(owner, ["cat", str(newest / name)], timeout, stdout=out)
        if sha256(into / name) != digest:
            problems.append(f"{name}: checksum mismatch")
    return newest, problems


def required(cfg):
    """The files every set of this controller lists: the dump only where it holds the
    database."""
    return (DB_FILE, STATE_FILE) if cfg["database"] else (STATE_FILE,)


def read_whole(path):
    """Read the gzip file at PATH to its end, where its own checksum is: tar stops at the last
    entry and skips what is in each, so an archive damaged inside listed its names and passed."""
    with gzip.open(path) as f:
        while f.read(1 << 20):
            pass


def restore(cfg, files, timeout):
    """Load the dump into a scratch database and compare it with live; the problems. A
    controller without the database has its state archive checked alone."""
    problems = []
    for name in (STATE_FILE, DIRS_FILE):
        if (files / name).exists():
            read_whole(files / name)
    with tarfile.open(files / STATE_FILE) as tar:
        if not tar.getnames():
            problems.append(f"{STATE_FILE}: empty")
    if not cfg["database"]:
        return problems
    scratch = cfg.get("restore_database", "slurm_backup_restore_test")
    mysql(f"DROP DATABASE IF EXISTS `{scratch}`; CREATE DATABASE `{scratch}`", timeout)
    try:
        with open(files / DB_FILE, "rb") as dump:
            proc.run(
                ["bash", "-o", "pipefail", "-c", 'gzip -dc | "$@"', "bash", "mariadb", LOCAL, scratch],
                timeout=timeout,
                stdin=dump,
            )
        live, restored = counts(cfg["database"], timeout), counts(scratch, timeout)
        for table, n in live.items():
            if table not in restored:
                problems.append(f"table {table} missing from the backup")
            elif restored[table] > n:
                problems.append(f"table {table}: backup has more rows ({restored[table]}) than live ({n})")
            elif n and not restored[table]:
                problems.append(f"table {table}: empty in the backup, {n} rows live")
    finally:
        mysql(f"DROP DATABASE IF EXISTS `{scratch}`", timeout)
    return problems


def restore_test(cfg):
    """Fetch the first destination's newest set, verify it, restore it, compare."""
    timeout = int(cfg.get("step_timeout", STEP_TIMEOUT))
    newest, problems = cfg["destinations"][0]["path"], []
    with workspace(cfg, "restore") as files:
        try:
            newest, problems = fetch_newest(cfg["destinations"][0], files, timeout, PRODUCER, required(cfg))
            if not problems:
                problems = restore(cfg, files, timeout)
        except FAILURES as exc:
            problems.append(str(exc))
        now = int(dt.datetime.now().timestamp())
        values = {
            series("restore_test_last_run_timestamp_seconds"): now,
            series("restore_test_status"): 0 if problems else 1,
        }
        if not problems:
            values[series("restore_test_last_success_timestamp_seconds")] = now
        publish(cfg, values)
    for p in problems:
        print(f"{newest}: {p}", file=sys.stderr)
    print(f"restore test of {newest}: {'FAILED' if problems else 'ok'}")
    return 1 if problems else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {"backup": backup, "restore-test": restore_test, "publish": publish}
    if len(argv) != 2 or argv[0] not in commands:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[1])
    except config.ConfigError as e:
        print(f"slurm-backup: {e}", file=sys.stderr)
        return 2
    try:
        with proc.unwound():
            return commands[argv[0]](cfg)
    except StillHeld as e:
        print(f"slurm-backup: {e}", file=sys.stderr)
        return e.status


if __name__ == "__main__":
    sys.exit(main())
