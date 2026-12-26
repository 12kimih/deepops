"""disk_quota: per-user and per-directory (project) disk quotas, and their usage as metrics.

    disk-quota CONFIG.json apply [--check]   set them up; --check prints the steps only
    disk-quota CONFIG.json remove [--check]  undo it: limits, quotas, the quota file
    disk-quota CONFIG.json metrics           usage and limits (textfile)
    disk-quota CONFIG.json scan              the folders worth cleaning (textfile, weekly)
    disk-quota CONFIG.json serve             the bot's requests about the temporary
                                             increases (cluster_tools.disk_increase)

Each step is printed as it is taken (or would be, with --check), one line each. A limit
that cannot be set is said, and the rest are set all the same: one person's refusal leaves
nobody else without theirs. The run ends with 1 then. What later steps stand on (NEEDED: a
count, the quotas on or off) ends the run where it fails. CONFIG
"-" is read from standard input (a preview of a configuration not written yet):

    {"filesystems": {"/": {},
                     "/home": {"alice": {"block_hard": "8T", "from": 1796742000}}},
     "release": ["alice", "bob"],
     "warn_fraction": 0.9, "inodes_per_tib": 3000000,
     "projects": {"/home/shared/datasets": {"filesystem": "/home", "id": 101,
                                            "block_hard": "16T", "owners": ["alice"]}},
     "textfile": "/run/prometheus/disk-quota.prom"}

A project's owners (optional) answer for its tree: exported as
disk_quota_project_owner{filesystem, project, owner}, so they are told when it passes a
level (cluster_tools.disk_report); they set no limit.

Each filesystem has its own people's limits ({} counts only). One in "unreported" (a
guard on a host's own disk, not a place people keep data) is limited and counted as any
other, and exported as such (disk_quota_filesystem_reported 0), so the daily disk report
leaves it out (cluster_tools.disk_report.shown). Every name in release
that a filesystem does not limit has whatever limit it had there lifted (the roster:
someone left, or limited no longer).

The tool sets and lifts the limits of the people it is given (a filesystem's limits and
release) and of no one else. Any other account that holds a limit of its own there (a
service's or a vendor's account, one the site leaves alone, a uid no roster names) keeps
it as the filesystem holds it, never set nor lifted here (on Storage Scale never given
mmsetquota or mmedquota -d). Each run names them once, "not a person, left as it is",
on a line per filesystem and as disk_quota_left_as_is{filesystem,user} 1, which no alert
reads.

scan walks each filesystem of "scan" ({filesystem: [base glob, ...]}, e.g. each home and
each collaboration folder; a base inside another is walked once, as itself) and writes
the scan_top folders most worth cleaning, unused past stale_days, to scan_textfile
(cluster_tools.cleanup), at low priority: a home server's walk takes hours, so it runs
weekly. On a filesystem whose user quotas this tool counts (in "filesystems"), the same
walk adds up each limited person's allocated blocks and inodes (hard links once) and
compares them with what the kernel's accounting says (repquota, read before and after
the walk): a count of the kernel outside what it said at the two ends, by more than the
walk can explain, is accounting gone wrong, which the counts made by quotacheck on a
live filesystem can be (quotacheck(8): "unwise to run quotacheck on a live filesystem as
actual usage may change during the scan"), and which no unmount is needed to see:

  disk_quota_scan_used_bytes{filesystem,user}, disk_quota_scan_used_inodes{filesystem,user}
  disk_quota_accounting_drift_bytes{filesystem,user}, disk_quota_accounting_drift_inodes{filesystem,user}
      the walk's count minus the nearest of the kernel's two (0 between them); negative:
      the kernel counts more than the walk found
  disk_quota_scan_complete{filesystem}     0 when the walk stopped at scan_max_entries
                                           (then no count or drift is exported)

The drift is the walk's and the kernel's view of the same files, both of allocated
blocks (st_blocks, and the blocks the quota code charges), so files outside the bases
(none of a person's at the top of a home filesystem) and changes the two kernel reads
miss (a file written and removed during the walk) are its only other sources; the alert
(roles/prometheus rules disk-quota.yml, DiskQuotaAccountingDrift) allows for them.

A limit is its hard limits: block_hard, and inode_hard, or else block_hard's TiB times
inodes_per_tib (0: none) to two significant figures, so the file count follows the space
as a figure people can read (48G at 5000000 a TiB: 230000, not 234375). The hard limit is the
only one the kernel enforces: a write past it fails (EDQUOT) on the filesystem itself;
an NFS client caches writes and learns of the failure when it writes them back, at a
later write, at fsync or at close (nfs(5): flushing at close "gives the NFS client an
opportunity to report write errors to the application via the return code from
close(2)"), so a program that does not check those loses data. Each has its warn level,
warn_fraction of it, never sent to the kernel (its soft limit stays 0, so there is no
grace period that turns into a refusal later); it is exported with the usage, for the
alerts and the people's notices.

A limit with "from" (Unix time) is announced until then: exported with its levels and
its date (disk_quota_limit_from_timestamp_seconds), so the notices, `usage storage` and the
alerts tell people now, and set in the kernel only from that time. The metrics run
(every few minutes) sets each limit that has come due itself, on a filesystem whose
quotas are on; no deploy is needed on the day.

A person's limit may carry an exception ("exception": {"factor", "from", "until"}, Unix
times; the roster's disk_quota_exceptions, plugins/filter/people.py): from "from" until
"until" their hard limits there are "factor" times as large, set by the metrics run on
both days with no deploy. It is exported while configured, expired or not, so `usage
storage` shows it with its end and an alert names one past its end for the roster to
drop:

  disk_quota_exception_factor{filesystem,user}
  disk_quota_exception_from_timestamp_seconds{filesystem,user}
  disk_quota_exception_until_timestamp_seconds{filesystem,user}

With "increase" ({"filesystem", "state", "rule"}) people ask for a temporary larger limit
on that filesystem themselves, and the rule gives it (cluster_tools.disk_increase): the
metrics run does its round and adds what is held to each person's own limit, the files
with the space. The kernel has it with that run, or at once after the bot's request:

  disk_quota_increase_bytes{filesystem,user}
  disk_quota_increase_until_timestamp_seconds{filesystem,user}   once its end is told

On IBM Storage Scale (GPFS) a filesystem's user quotas are the file system's own,
enforced by the file system for every node that mounts it: the tool reads them with
mmrepquota and sets them with mmsetquota, on a node of the storage cluster that may run
its administration commands (root, and a remote shell to every node of the cluster
without a password: IBM's mmsetquota). It never turns quotas on (mmchfs -Q is the
storage cluster's administrators'): a file system whose user quotas are not enforced, or
whose user quotas are per fileset (--perfileset-quota), is refused, saying so, and only
a file system's own mount point is taken (a user's quota there is the whole file
system's). The hard limit is rounded up to the file system's block size, as Storage Scale
rounds it. A limit lifted (the person left the roster or is limited there no longer, or
the tool removed) goes back to the file system's default quota (mmedquota -d), which
its administrators set.

User quotas are on ext4 and XFS. An ext4 filesystem with its quota feature (tune2fs -O
quota) needs usrquota in its mount options; one without it keeps journaled quota files
(usrjquota=aquota.user,jqfmt=vfsv1, created by quotacheck), which can be turned on while
it is mounted. XFS keeps quotas in its metadata, on from the mount with usrquota
(uquota): XFS turns them on only at mount time, never on a remount, so adding the option
means unmounting it once. Project quotas (a directory tree's total) are on ext4 with the project
feature and prjquota, or on XFS with prjquota (pquota). The mount options are not this
tool's to write: /etc/fstab has one writer (roles/host_baseline,
host_baseline_mount_options), which also remounts, so a filesystem mounted without them
is refused, saying which to add. Accounts with no entry in limits (root, system
accounts) are never limited, and a limit they hold stays (left as it is, above).

Python 3.9 or newer, standard library only.
"""

import csv
import io
import json
import os
import pwd
import re
import stat
import sys
import time
from functools import partial
from pathlib import Path

from . import cleanup, config, disk_increase, proc, shares, sizes, state, storage_scale
from .cli import run_main
from .exits import CANNOT_RUN, OK, CannotRun
from .files import matching, write_atomic, write_textfile
from .prom import key, render

MOUNTS = "/proc/self/mounts"
JOURNALED = ["usrjquota=aquota.user", "jqfmt=vfsv1"]
FEATURE = ["usrquota"]
# The mount options that turn XFS user quotas on (/proc/self/mounts says usrquota).
XFS_USER_OPTIONS = ("usrquota", "uquota", "quota", "uqnoenforce")
QUOTA_FILE = "aquota.user"
# The mount options that turn project quotas on, per filesystem type.
PROJECT_OPTIONS = {"ext4": ("prjquota",), "xfs": ("prjquota", "pquota", "pqnoenforce")}
_INODE_UNITS = {"": 1, "k": 10**3, "m": 10**6, "g": 10**9, "t": 10**12}
TIMEOUT = 600
# IBM Storage Scale: its file system type in the mount table, and where its
# administration commands are (gpfs.base).
GPFS = "gpfs"
MMFS_BIN = "/usr/lpp/mmfs/bin"
# The steps those after them stand on: limits on quotas that are not counted or not on hold
# nobody, and the quota file of quotas still on must stay.
NEEDED = ("quotacheck ", "quotaon ", "quotaoff ")
# The most users one mmsetquota or mmedquota names (a list on one command line).
GPFS_USERS_PER_COMMAND = 50
# quotacheck and chattr -R read every inode of a filesystem or tree: hours for hundreds
# of millions of files (a home server), so they get a day, at a low CPU priority. No I/O
# priority: mq-deadline and none read only its class, where best-effort is everyone's
# and idle gets the disk only when nothing else wants it, never on a busy NFS server.
SCAN_TIMEOUT = 86400
LOW = ["nice", "-n", "10"]


class Error(CannotRun):
    """A configuration or a host the tool refuses, said plainly."""


class DirectoryDown(Error):
    """The account database does not answer (sssd not up): no uid can be named."""


def kib(size):
    """SIZE ("16G", "512M", 1048576) in KiB, as setquota and repquota count blocks."""
    try:
        if str(size).strip().lower() in sizes.NONE - {"0"}:
            raise ValueError
        return sizes.parse(size, "quota") // sizes.KiB
    except ValueError:
        raise Error(f"{size!r} is not a size (a number of KiB, or with K, M, G or T)") from None


def inodes(count):
    m = re.fullmatch(r"\s*(\d+)\s*([kmgt]?)\s*", str(count))
    if not m:
        raise Error(f"{count!r} is not an inode count (a number, or with k, m, g or t)")
    return int(m.group(1)) * _INODE_UNITS[m.group(2)]


def figure(n, digits=2):
    """N to DIGITS significant figures, the nearest: a derived limit as people are told it."""
    return round(n, digits - len(str(n))) if n else 0


LIMIT_KEYS = ("block_hard", "inode_hard")
# Not a level: the time the kernel enforces a limit from (none: at once).
FROM = "from"
# Not a level: a temporary larger limit ({factor, from, until}, Unix times).
EXCEPTION = "exception"
# Not a level: what a temporary increase adds (cluster_tools.disk_increase.held).
INCREASE = "increase"
LEFT_AS_IS = "not a person, left as it is"
TIB_KIB = 1024**3


def exception_at(lim, now):
    """LIM's exception while it holds at NOW (from <= NOW < until), or None."""
    exc = lim.get(EXCEPTION)
    if exc and now is not None and int(exc["from"]) <= now < int(exc["until"]):
        return exc
    return None


def levels(name, lim, cfg, now=None, block_kib=1):
    """(block_warn, block_hard, inode_warn, inode_hard) of LIM in KiB and inodes at NOW:
    the hard limits, the inodes from the blocks where LIM names none (cfg's
    inodes_per_tib, to two significant figures), each times the factor of an exception
    holding at NOW, and grown by an increase (the files in step), the space rounded up to BLOCK_KIB (a Storage Scale file system's block
    size); each warn level cfg's warn_fraction of its hard limit."""
    unknown = sorted(set(lim) - set(LIMIT_KEYS) - {FROM, EXCEPTION, INCREASE})
    if unknown:
        raise Error(
            f"{name}: {', '.join(unknown)}: a limit is {' and '.join(LIMIT_KEYS)};"
            " each warn level is warn_fraction of its hard limit"
        )
    block = kib(lim.get("block_hard", 0))
    count = (
        inodes(lim["inode_hard"])
        if "inode_hard" in lim
        else figure(block * int(cfg["inodes_per_tib"]) // TIB_KIB)
    )
    exc = exception_at(lim, now)
    if exc:
        block, count = int(block * float(exc["factor"])), int(count * float(exc["factor"]))
    if lim.get(INCREASE) and block:
        more = block + int(lim[INCREASE]["bytes"]) // 1024
        block, count = more, count * more // block
    block = -(-block // block_kib) * block_kib
    fraction = float(cfg["warn_fraction"])
    return int(block * fraction), block, int(count * fraction), count


def wanted(limits, cfg, now=None, block_kib=1):
    """{user: (block_warn, block_hard, inode_warn, inode_hard)}, announced or enforced,
    as they are at NOW (an exception holding then)."""
    return {user: levels(user, lim, cfg, now, block_kib) for user, lim in (limits or {}).items()}


def starts(lim):
    """When LIM's kernel limits start (Unix time; 0 at once)."""
    return int(lim.get(FROM) or 0)


def due(limits, now):
    """Of LIMITS ({user: limit}), those the kernel holds at NOW."""
    return {user: lim for user, lim in (limits or {}).items() if starts(lim) <= now}


def kernel(values):
    """What the kernel gets of (warn, hard, warn, hard): the hard limits, soft 0."""
    return 0, values[1], 0, values[3]


def _unescape(field):
    """A mount table field: spaces and tabs are written as octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def mounts(text):
    """{mount point: (device, fstype, [options])} from /proc/self/mounts; the last of
    several mounts on one point is the one in use."""
    out = {}
    for line in text.split("\n"):  # cut as the kernel writes it (path_placement.rows)
        fields = line.split(" ")
        if len(fields) >= 4:
            out[_unescape(fields[1])] = (_unescape(fields[0]), fields[2], fields[3].split(","))
    return out


def has_feature(tune2fs_output):
    """Whether tune2fs -l reports ext4's quota feature."""
    for line in tune2fs_output.splitlines():
        if line.startswith("Filesystem features:"):
            return "quota" in line.split(":", 1)[1].split()
    return False


# The columns of repquota -O csv this tool reads (repquota needs root: not captured here).
REPORT_COLUMNS = (
    "BlockUsed",
    "BlockSoftLimit",
    "BlockHardLimit",
    "FileUsed",
    "FileSoftLimit",
    "FileHardLimit",
)


def report(text):
    """{name: (block_used, block_soft, block_hard, inode_used, inode_soft, inode_hard)}
    from repquota -u|-P -v -O csv (blocks in KiB); a name repquota cannot resolve (a
    project without /etc/projid) comes as its number."""
    out = {}
    reader = csv.DictReader(io.StringIO(text))
    # A column repquota no longer prints is an Error, never a 0: a limit read as none
    # would be set again every run and shown as no limit (the audit of 2026-12-06).
    missing = [c for c in REPORT_COLUMNS if c not in (reader.fieldnames or [])]
    if text.strip() and missing:
        raise Error(f"repquota -O csv printed no {', '.join(missing)} column: {(reader.fieldnames or [])!r}")
    for row in reader:
        name = (row.get("User") or row.get("Project") or row.get("Name") or "").lstrip("#")
        if not name:
            continue
        if None in row.values() or not all(row[col] for col in REPORT_COLUMNS):
            raise Error(f"repquota -O csv printed a row cut short: {name}")  # no 0 either
        out[name] = tuple(int(row[col]) for col in REPORT_COLUMNS)
    return out


def known_logins(cfg):
    """The logins CFG limits anywhere or names as a project's owner: people with an
    account, so a lookup of one tells whether the account database answers at all."""
    limited = {login for limits in (cfg.get("filesystems") or {}).values() for login in limits}
    return limited | {o for proj in (cfg.get("projects") or {}).values() for o in proj.get("owners") or []}


def user_report(host, mount, known=()):
    """report() of MOUNT's user quotas, keyed by login. repquota asked for numbers (-n)
    and each uid named here (Host.owner, one getpwuid each): repquota's own naming
    enumerates the passwd database in one pass (its default --cache), which a
    directory served by SSSD (enumerate off, the default) answers with the local
    accounts only, so every directory user came out as a bare number, unmatched by the
    roster and by the limits (2026-11-24, after the LDAP cutover). A uid no account
    has keeps its number, but only while the database answers for the people KNOWN
    (known_logins): when none of them is found either, it is down (sssd not up yet at
    boot), and DirectoryDown is raised rather than every directory user reported under
    a number, which dropped their levels from the metrics and judged their limits
    against a report missing them. A login is never all digits
    (plugins/filter/logins.py), so a number is a uid not named."""
    device, fstype, _ = mounts(host.read(MOUNTS)).get(mount, ("", "", []))
    if fstype == GPFS:
        rows = {uid: row for uid, (row, _) in gpfs_rows(host, device).items()}
    else:
        rows = report(host.run(["repquota", "-u", "-v", "-n", "-O", "csv", mount]))
    return _named(host, mount, rows, known)


def _named(host, mount, rows, known):
    """ROWS ({uid or name: value}) keyed by login, as user_report says."""
    out = {host.owner(int(uid)) if uid.isdigit() else uid: row for uid, row in rows.items()}
    unnamed = sorted((name for name in out if name.isdigit()), key=int)
    if unnamed and known and not any(host.has_login(login) for login in sorted(known)):
        more = " ..." if len(unnamed) > 5 else ""
        raise DirectoryDown(
            f"{mount}: no account found for uid {', '.join(unnamed[:5])}{more} nor for"
            f" {', '.join(sorted(known)[:3])}: the account database does not answer (sssd?);"
            " nothing reported under a number, the next run tries again"
        )
    return out


# IBM Storage Scale (GPFS): its file system's own quotas, read and set with its commands.


def mm(command):
    """The path of IBM's administration command COMMAND."""
    return f"{MMFS_BIN}/{command}"


def gpfs_attributes(host, device):
    """{fieldName: data} of DEVICE's quota settings, block size and mount point (mmlsfs)."""
    text = host.run([mm("mmlsfs"), device, "-Q", "--perfileset-quota", "-B", "-T", "-Y"])
    try:
        return storage_scale.filesystem_attributes(text)
    except ValueError as e:
        raise Error(f"mmlsfs {device}: {e}") from None


def gpfs_ready(host, mount, device):
    """The block size of DEVICE (mounted at MOUNT) in KiB, or Error saying why its user
    quotas cannot be set here: not enforced, per fileset, or MOUNT not its own mount point."""
    attrs = gpfs_attributes(host, device)
    enforced = attrs.get("quotasEnforced", "")
    if "user" not in enforced.split(";"):
        raise Error(
            f"{mount} ({device}): user quotas are not enforced (mmlsfs -Q: {enforced or 'none'});"
            f" the storage cluster's administrators turn them on (mmchfs {device} -Q yes), never this tool"
        )
    if attrs.get("perfilesetQuotas", "no") != "no":
        raise Error(
            f"{mount} ({device}): user quotas are per fileset (--perfileset-quota);"
            " this tool sets a user's limit for the whole file system only"
        )
    own = attrs.get("defaultMountPoint", "")
    if own and own != mount:
        raise Error(
            f"{mount} is not {device}'s mount point {own}: a user's quota there is the whole"
            f" file system's; list {own} instead"
        )
    return max(1, int(attrs.get("blockSize") or 1024) // 1024)


def gpfs_rows(host, device):
    """{uid: ((block_used, block_soft, block_hard, inode_used, inode_soft, inode_hard),
    remarks)} of DEVICE's user quotas (mmrepquota, numbers: -n), blocks in KiB; a usage
    Storage Scale reports below 0 (its figures from several nodes not yet joined) as 0."""
    text = host.run([mm("mmrepquota"), "-u", "-n", "-Y", device])
    try:
        rows = storage_scale.user_quotas(text)
    except ValueError as e:
        raise Error(f"mmrepquota {device}: {e}") from None
    return {
        uid: (
            (max(0, r["blockUsage"]), r["blockQuota"], r["blockLimit"],
             max(0, r["filesUsage"]), r["filesQuota"], r["filesLimit"]),
            r["remarks"],
        )
        for uid, r in rows.items()
    }  # fmt: skip


def held(host, mount, cfg):
    """{login: (limits, own)} of MOUNT's user quotas: own when the account holds a limit
    of its own there (on Storage Scale an explicit entry, IBM's entryType e, even of no
    limit; elsewhere any limit), not the file system's default or none."""
    device, fstype, _ = mounts(host.read(MOUNTS)).get(mount, ("", "", []))
    if fstype == GPFS:
        return _explicit(host, mount, device, cfg)
    return {
        login: (row, any(_limits_of(row)))
        for login, row in user_report(host, mount, known_logins(cfg)).items()
    }


def managed(cfg, mount):
    """The logins whose limits the tool sets or lifts on MOUNT: the people it is given."""
    return set((cfg.get("filesystems") or {}).get(mount) or {}) | set(cfg.get("release") or [])


def left_as_is(have, cfg, mount):
    """The logins of HAVE (held()) with a limit of their own on MOUNT that the tool
    leaves as it is: not a person it is given (a service's or a vendor's account, one
    the site leaves alone, a uid no roster names), numbers last."""
    mine = managed(cfg, mount)
    names = [login for login, (_, own) in have.items() if own and login not in mine]
    return sorted(names, key=lambda n: (n.isdigit(), int(n) if n.isdigit() else 0, n))


def left_as_is_line(mount, logins):
    return f"{mount}: {LEFT_AS_IS}: {', '.join(logins)}"


def _chunks(names):
    names = sorted(names)
    return [names[i : i + GPFS_USERS_PER_COMMAND] for i in range(0, len(names), GPFS_USERS_PER_COMMAND)]


def gpfs_default_steps(host, device, users):
    """[(description, action)] that give USERS back DEVICE's default quota (mmedquota -d)."""
    steps = []
    for chunk in _chunks(users):
        argv = [mm("mmedquota"), "-d", "-u", *chunk, device]
        steps.append((" ".join(argv), lambda a=argv: host.run(a)))
    return steps


def _explicit(host, mount, device, cfg):
    """{login: (limits, explicit)} of DEVICE's user quotas: explicit when set for that
    user (IBM's entryType e), not the file system's default."""
    named = _named(host, mount, gpfs_rows(host, device), known_logins(cfg))
    return {login: (row, remarks == "e") for login, (row, remarks) in named.items()}


def gpfs_limit_steps(host, mount, device, cfg, now):
    """[(description, action)] that set every user's hard limits due at NOW on the
    Storage Scale file system DEVICE (soft 0, the hard limits rounded up to its block
    size, users with the same limits in one mmsetquota), and give a released user whose
    limit was set back the file system's default."""
    block_kib = gpfs_ready(host, mount, device)
    want = wanted(due(cfg["filesystems"][mount], now), cfg, now, block_kib)
    have = _explicit(host, mount, device, cfg)
    # mmsetquota refuses the whole list (EINVAL) for one name the file system cannot
    # resolve yet: an account made moments ago. Such a person waits for the next run
    # instead of holding back everyone else's limits.
    unknown = sorted(u for u in want if not host.has_login(u))
    want = {u: v for u, v in want.items() if u not in unknown}
    by_limits = {}
    for user, values in sorted(want.items()):
        if user not in have or _limits_of(have[user][0]) != kernel(values):
            by_limits.setdefault(kernel(values), []).append(user)
    steps = []
    for (_, block, _, files), users in sorted(by_limits.items()):
        for chunk in _chunks(users):
            argv = [mm("mmsetquota"), device, "--user", ",".join(chunk),
                    "--block", f"0:{block}K" if block else "0:0", "--files", f"0:{files}"]  # fmt: skip
            steps.append((" ".join(argv), lambda a=argv: host.run(a)))
    released = [
        u for u in set(cfg.get("release") or []) - set(want)
        if u in have and have[u][1] and any(_limits_of(have[u][0]))
    ]  # fmt: skip
    waiting = (
        [(f"{mount}: {len(unknown)} without an account here yet, set on a later run", lambda: None)]
        if unknown else []
    )  # fmt: skip
    return waiting + steps + gpfs_default_steps(host, device, released)


class Host:
    """The commands and files the tool reads and changes: replaced in the tests."""

    def read(self, path):
        """PATH's text: a mount a person named with a byte that is no UTF-8 ends no run."""
        return Path(path).read_bytes().decode("utf-8", "surrogateescape")

    def exists(self, path):
        return shares.exists(path)

    def space(self, mount):
        """(size, used) in bytes of the filesystem at MOUNT."""
        st = os.statvfs(mount)
        return st.f_blocks * st.f_frsize, (st.f_blocks - st.f_bfree) * st.f_frsize

    def run(self, argv, check=True, timeout=TIMEOUT):
        return proc.run(argv, timeout=timeout, capture_output=True, text=True, check=check).stdout

    def scan(self, argv):
        """ARGV, a command that reads a whole filesystem or tree: low priority, a day."""
        return self.run(LOW + list(argv), timeout=SCAN_TIMEOUT)

    def xfs_quota(self, mount, cmd):
        return self.run(["xfs_quota", "-x", "-c", cmd, mount])

    def xfs_project(self, mount, path, pid):
        """Make PATH's tree project PID. xfs_quota cuts its command at every space, quoted or
        not, so PATH goes to it as a line of a projects file of our own (projects(5))."""
        proc.run(["xfs_quota", "-x", "-D", "/dev/stdin", "-c", f"project -s {pid}", mount],
                 input=f"{pid}:{path}\n", timeout=TIMEOUT, capture_output=True, text=True)  # fmt: skip

    def remove(self, path):
        os.unlink(path)

    def lstat(self, path):
        return os.lstat(path)

    def scandir(self, path):
        return cleanup.scandir(path)

    def glob(self, pattern):
        """The directories PATTERN names, no link; one that is a share of its own and silent
        is none of the filesystem scanned."""
        look = shares.Look()
        return [
            p for p in matching(pattern) if not look.silent(p) and not os.path.islink(p) and look.is_dir(p)
        ]

    def owner(self, uid):
        try:
            return pwd.getpwuid(uid).pw_name
        except KeyError:
            return str(uid)

    def has_login(self, login):
        try:
            pwd.getpwnam(login)
        except KeyError:
            return False
        return True


def _limits_of(entry):
    return entry[1], entry[2], entry[4], entry[5]


def _mounted(host, mount):
    table = mounts(host.read(MOUNTS))
    if mount not in table:
        raise Error(f"{mount} is not mounted")
    return table[mount]


def _refuse_options(mount, options):
    raise Error(
        f"{mount} is mounted without {options}: add it to its entry in"
        f" host_baseline_mount_options and run playbooks/generic/host-baseline.yml"
        f" (it sets /etc/fstab and remounts), then run this again"
    )


def quota_options(feature):
    """The mount options per-user quotas need: usrquota with ext4's quota feature,
    journaled quota files without it."""
    return FEATURE if feature else JOURNALED


def filesystem_steps(host, mount, cfg):
    """[(description, action)] that turn MOUNT's per-user quotas on, in order."""
    device, fstype, live = _mounted(host, mount)
    if fstype == GPFS:
        # The storage cluster's own, on or off there: refused here when off.
        gpfs_ready(host, mount, device)
        return []
    if fstype == "xfs":
        # On from the mount itself: nothing to create or turn on.
        if not set(live) & set(XFS_USER_OPTIONS):
            _refuse_options(mount, "usrquota")
        return []
    if fstype != "ext4":
        raise Error(f"{mount} is {fstype}; user quotas are set on ext4, xfs and gpfs")
    feature = has_feature(host.run(["tune2fs", "-l", device]))
    options = quota_options(feature)
    if not all(o in live for o in options):
        _refuse_options(mount, ",".join(options))
    steps = []
    off = not re.search(r"\bis on\b", host.run(["quotaon", "-pu", mount], check=False))
    # Journaled quota files are kept current only while quotas are on: whatever was
    # written while they were off is not in them, an old count included (a quotacheck
    # finished hours before the quotaon, 2026-11-23). So every turning on counts afresh
    # first; with ext4's quota feature the kernel keeps the counts itself.
    if not feature and off:
        check = ["quotacheck", "-cum", mount]
        steps.append((" ".join(check), lambda: host.scan(check)))
    # quotaon on a filesystem whose quotas are on already fails: asked only when off.
    if off:
        on = ["quotaon", "-u", mount]
        steps.append((" ".join(on), lambda: host.run(on)))
    return steps


def limit_steps(host, mount, cfg, now, fresh=False):
    """[(description, action)] that set every user's hard limits due at NOW on MOUNT
    (soft 0); an announced one not yet due is none in the kernel."""
    device, fstype, _ = _mounted(host, mount)
    if fstype == GPFS:
        return gpfs_limit_steps(host, mount, device, cfg, now)
    want = wanted(due(cfg["filesystems"][mount], now), cfg, now)
    have = {} if fresh else user_report(host, mount, known_logins(cfg))
    steps = []
    for user, values in sorted(want.items()):
        if user not in have or _limits_of(have[user]) != kernel(values):
            argv = ["setquota", "-u", user] + [str(v) for v in kernel(values)] + [mount]
            steps.append((" ".join(argv), lambda a=argv: host.run(a)))
    for user in sorted(set(cfg.get("release") or []) - set(want)):
        if user in have and any(_limits_of(have[user])):
            argv = ["setquota", "-u", user, "0", "0", "0", "0", mount]
            steps.append((" ".join(argv), lambda a=argv: host.run(a)))
    return steps


# Project quotas: the deploy-time projects.


def require_project_quota(host, mount):
    """MOUNT's filesystem type, or Error unless it is mounted with project quotas."""
    _, fstype, live = _mounted(host, mount)
    if fstype not in PROJECT_OPTIONS:
        raise Error(f"{mount} is {fstype}; project quotas are set on ext4 and xfs")
    if not set(live) & set(PROJECT_OPTIONS[fstype]):
        _refuse_options(mount, "prjquota")
    return fstype


def project_of(host, path):
    """The project id PATH carries (lsattr -p reads it on ext4 and xfs)."""
    out = host.run(["lsattr", "-pd", path])
    m = re.match(r"\s*(\d+)\s", out)
    return int(m.group(1)) if m else None


def project_set(host, mount, path, pid):
    """Make PATH's tree project PID, new files there inheriting it."""
    if require_project_quota(host, mount) == "xfs":
        host.xfs_project(mount, path, pid)
    else:
        host.scan(["chattr", "-R", "-p", str(pid), "+P", path])


def project_limit(host, mount, pid, hard_bytes, warn_bytes=0):
    """Project PID's hard limit (bytes; 0 none). The warn level never reaches the kernel:
    it is the caller's to export (warn_bytes is accepted for one signature)."""
    del warn_bytes
    hard = -(-int(hard_bytes) // 1024)  # whole KiB, rounded up
    if require_project_quota(host, mount) == "xfs":
        host.xfs_quota(mount, f"limit -p bsoft=0 bhard={hard}k {pid}")
    else:
        host.run(["setquota", "-P", str(pid), "0", str(hard), "0", "0", mount])


def _project_report(host, mount, fstype, pid):
    """(block_used, block_soft, block_hard) of project PID in KiB."""
    if fstype == "xfs":
        # A line is the device, then used, soft and hard in KiB. A device name longer
        # than its column ends its line and the figures follow on the next (xfs_quota
        # quota.c: `if (count > 20) fprintf(fp, "\n%19s", " ")`): joined back here, or
        # the next line's own fields would be read one place off.
        device = None
        for line in host.xfs_quota(mount, f"quota -p -N -b {pid}").splitlines():
            fields = line.split()
            if len(fields) == 1 and not fields[0].isdigit():
                device = fields[0]
                continue
            if device and fields and fields[0].isdigit():
                fields = [device, *fields]
            device = None
            if len(fields) >= 4 and not fields[0].isdigit() and all(f.isdigit() for f in fields[1:4]):
                return int(fields[1]), int(fields[2]), int(fields[3])
        return 0, 0, 0
    row = report(host.run(["repquota", "-P", "-v", "-n", "-O", "csv", mount])).get(str(pid))
    return (row[0], row[1], row[2]) if row else (0, 0, 0)


def project_used(host, mount, pid):
    """Bytes project PID uses."""
    fstype = require_project_quota(host, mount)
    return _project_report(host, mount, fstype, pid)[0] * 1024


def _project_limits(proj):
    """A project's limit: the space alone (its files are not counted per project)."""
    return {k: v for k, v in proj.items() if k not in ("filesystem", "id", "owners")}


def project_owners(projects, paths):
    """The owners of the trees PATHS of one project id together (each tree's owners in
    PROJECTS): the people who answer for it and are told when it passes a level."""
    return sorted({login for path in paths for login in projects[path].get("owners") or []})


def project_groups(cfg):
    """{(filesystem, id): [path, ...]}: a project id may cover several trees (one budget
    for them together, ext4 and XFS count by id); each tree of one id names the same
    limit, or the configuration is refused."""
    groups, limits = {}, {}
    for path, proj in sorted((cfg.get("projects") or {}).items()):
        group = (proj["filesystem"], int(proj["id"]))
        groups.setdefault(group, []).append(path)
        limit = _project_limits(proj)
        if limits.setdefault(group, limit) != limit:
            raise Error(
                f"project {group[1]} on {group[0]}: its trees name different limits ({', '.join(groups[group])})"
            )
    return groups


def project_steps(host, cfg):
    """[(description, action)] that make each configured project's trees and limit."""
    steps = []
    on_checked = set()
    limited = set()
    project_groups(cfg)  # refuses one id with two limits
    for path, proj in sorted((cfg.get("projects") or {}).items()):
        mount, pid = proj["filesystem"], int(proj["id"])
        warn, hard, _, _ = levels(path, _project_limits(proj), cfg)
        fstype = require_project_quota(host, mount)
        if fstype == "ext4" and mount not in on_checked:
            on_checked.add(mount)
            if not re.search(r"\bis on\b", host.run(["quotaon", "-pP", mount], check=False)):
                on = ["quotaon", "-P", mount]
                steps.append((" ".join(on), lambda a=on: host.run(a)))
        if project_of(host, path) != pid:
            steps.append(
                (f"make {path} project {pid}", lambda m=mount, p=path, i=pid: project_set(host, m, p, i))
            )
        if (mount, pid) not in limited and _project_report(host, mount, fstype, pid)[1:] != (0, hard):
            limited.add((mount, pid))
            steps.append(
                (
                    f"limit project {pid} ({path}) to {hard} KiB",
                    lambda m=mount, i=pid, h=hard * 1024, w=warn * 1024: project_limit(host, m, i, h, w),
                )
            )
    return steps


def remove_steps(host, mount, cfg):
    """[(description, action)] that take MOUNT's user quotas away: the limits, the
    quotas and the quota file. The mount options are host_baseline_mount_options' to
    drop: with them left, the next boot turns quotas on again."""
    steps = []
    device, fstype, _ = _mounted(host, mount)
    if fstype == GPFS:
        # The file system's quotas stay on (its administrators'); each limit this tool set
        # goes back to its default.
        have = _explicit(host, mount, device, cfg)
        users = set(cfg["filesystems"][mount]) | set(cfg.get("release") or [])
        return gpfs_default_steps(
            host, device, [u for u in users if u in have and have[u][1] and any(_limits_of(have[u][0]))]
        )
    if fstype == "xfs":
        # Its quotas go with the mount option; the limits are lifted here.
        have = user_report(host, mount, known_logins(cfg))
        for user in sorted(set(cfg["filesystems"][mount]) | set(cfg.get("release") or [])):
            if user in have and any(_limits_of(have[user])):
                argv = ["setquota", "-u", user, "0", "0", "0", "0", mount]
                steps.append((" ".join(argv), lambda a=argv: host.run(a)))
        return steps
    if re.search(r"\bis on\b", host.run(["quotaon", "-pu", mount], check=False)):
        have = user_report(host, mount, known_logins(cfg))
        for user in sorted(set(cfg["filesystems"][mount]) | set(cfg.get("release") or [])):
            if user in have and any(_limits_of(have[user])):
                argv = ["setquota", "-u", user, "0", "0", "0", "0", mount]
                steps.append((" ".join(argv), lambda a=argv: host.run(a)))
        off = ["quotaoff", "-u", mount]
        steps.append((" ".join(off), lambda: host.run(off)))
    quota_file = os.path.join(mount, QUOTA_FILE)
    if host.exists(quota_file):
        steps.append((f"remove {quota_file}", lambda: host.remove(quota_file)))
    return steps


def remove_project_steps(host, cfg):
    """Each configured project's limit lifted; its tree and data stay."""
    steps = []
    for path, proj in sorted((cfg.get("projects") or {}).items()):
        mount, pid = proj["filesystem"], int(proj["id"])
        try:
            fstype = require_project_quota(host, mount)
        except Error:
            continue  # quotas already off there: no limit left to lift
        if any(_project_report(host, mount, fstype, pid)[1:]):
            steps.append(
                (
                    f"lift the limit of project {pid} ({path})",
                    lambda m=mount, i=pid: project_limit(host, m, i, 0),
                )
            )
    return steps


def metrics(host, cfg, now):
    """Usage and limits, as textfile metrics: each configured limit's levels (announced
    or enforced) and, while the kernel does not hold it yet, the time it starts; a hard
    limit the configuration does not name, as the kernel holds it."""
    return render(measure(host, cfg, now)[0])


def measure(host, cfg, now):
    """metrics' {series: value}, and {filesystem: the logins left as they are there}
    (left_as_is), from one read of each filesystem's quotas."""
    values, left = {}, {}
    for mount, limits in (cfg.get("filesystems") or {}).items():
        device, fstype, _ = _mounted(host, mount)
        want = wanted(limits, cfg, now, gpfs_ready(host, mount, device) if fstype == GPFS else 1)
        for user, lim in sorted((limits or {}).items()):
            exc = lim.get(EXCEPTION)
            if exc:
                labels = {"filesystem": mount, "user": user}
                values[key("disk_quota_exception_factor", **labels)] = float(exc["factor"])
                values[key("disk_quota_exception_from_timestamp_seconds", **labels)] = int(exc["from"])
                values[key("disk_quota_exception_until_timestamp_seconds", **labels)] = int(exc["until"])
        for user, lim in sorted((limits or {}).items()):
            if lim.get(INCREASE):
                more, labels = lim[INCREASE], {"filesystem": mount, "user": user}
                values[key("disk_quota_increase_bytes", **labels)] = int(more["bytes"])
                if more["ends"]:
                    values[key("disk_quota_increase_until_timestamp_seconds", **labels)] = int(more["ends"])
        have = held(host, mount, cfg)
        for user in left_as_is(have, cfg, mount):
            values[key("disk_quota_left_as_is", filesystem=mount, user=user)] = 1
            left.setdefault(mount, []).append(user)
        for user, ((bu, _, kbh, iu, _, kih), _) in have.items():
            labels = {"filesystem": mount, "user": user}
            values[key("disk_quota_used_bytes", **labels)] = bu * 1024
            values[key("disk_quota_used_inodes", **labels)] = iu
            bw, bh, iw, ih = want.get(user, (0, kbh, 0, kih))
            if user in want and (kbh, kih) != (bh, ih):
                # Announced, or due and not set yet: when the kernel holds it.
                values[key("disk_quota_limit_from_timestamp_seconds", **labels)] = starts(limits[user])
            for kind, b, i in (("warn", bw, iw), ("hard", bh, ih)):
                if b:
                    values[key("disk_quota_limit_bytes", kind=kind, **labels)] = b * 1024
                if i:
                    values[key("disk_quota_limit_inodes", kind=kind, **labels)] = i
    projects = cfg.get("projects") or {}
    for (mount, pid), paths in sorted(project_groups(cfg).items()):
        used, _, hard = _project_report(host, mount, require_project_quota(host, mount), pid)
        warn = levels(paths[0], _project_limits(projects[paths[0]]), cfg)[0]
        # One series per id: its trees together ("a, b"), never one per tree (each would
        # show the id's whole use).
        labels = {"filesystem": mount, "project": ", ".join(paths), "project_id": str(pid)}
        values[key("disk_quota_project_used_bytes", **labels)] = used * 1024
        for owner in project_owners(projects, paths):
            values[
                key("disk_quota_project_owner", filesystem=mount, project=labels["project"], owner=owner)
            ] = 1
        for kind, b in (("warn", warn), ("hard", hard)):
            if b:
                values[key("disk_quota_project_limit_bytes", kind=kind, **labels)] = b * 1024
    unreported = set(cfg.get("unreported") or [])
    for mount in cfg.get("filesystems") or {}:
        values[key("disk_quota_filesystem_reported", filesystem=mount)] = int(mount not in unreported)
    values[key("disk_quota_last_success_timestamp_seconds")] = int(now)
    return values, left


class Tally:
    """Each owner's allocated bytes and inodes as a walk finds them, a hard-linked inode
    once (the quota code charges an inode once, whatever its names)."""

    def __init__(self):
        self.bytes, self.inodes, self.linked = {}, {}, set()

    def add(self, st):
        if st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode):
            if (st.st_dev, st.st_ino) in self.linked:
                return
            self.linked.add((st.st_dev, st.st_ino))
        self.bytes[st.st_uid] = self.bytes.get(st.st_uid, 0) + st.st_blocks * 512
        self.inodes[st.st_uid] = self.inodes.get(st.st_uid, 0) + 1


def drift(found, before, after):
    """FOUND (the walk's count) minus the nearest of the kernel's counts BEFORE and AFTER
    it; 0 when it lies between them."""
    low, high = min(before, after), max(before, after)
    return found - low if found < low else found - high if found > high else 0


def accounting(filesystem, tally, owner, limited, before, after):
    """{key: value} of the walk's count of each LIMITED person against the kernel's
    (BEFORE and AFTER the walk: user_report, KiB and inodes)."""
    values, by_user = {}, {}
    for uid in set(tally.bytes):
        login = owner(uid)
        b, i = by_user.get(login, (0, 0))
        by_user[login] = (b + tally.bytes[uid], i + tally.inodes[uid])
    for login in sorted(limited):
        found_b, found_i = by_user.get(login, (0, 0))
        k0, k1 = before.get(login), after.get(login)
        if k0 is None or k1 is None:
            continue  # no quota record for them (nothing held): nothing to compare
        labels = {"filesystem": filesystem, "user": login}
        values[key("disk_quota_scan_used_bytes", **labels)] = found_b
        values[key("disk_quota_scan_used_inodes", **labels)] = found_i
        values[key("disk_quota_accounting_drift_bytes", **labels)] = drift(
            found_b, k0[0] * 1024, k1[0] * 1024
        )
        values[key("disk_quota_accounting_drift_inodes", **labels)] = drift(found_i, k0[3], k1[3])
    return values


def scan(host, cfg, now):
    """{key: value} of the folders worth cleaning on each filesystem of cfg's "scan", of
    each person's largest folders there and, where this tool counts its user quotas, of
    each limited person's count against the kernel's, from the one walk."""
    values = {}
    names = {}

    def owner(uid):
        if uid not in names:
            names[uid] = host.owner(uid)
        return names[uid]

    for filesystem, patterns in sorted((cfg.get("scan") or {}).items()):
        dev = host.lstat(filesystem).st_dev
        bases = [b for pattern in patterns for b in host.glob(pattern)]
        folders = cleanup.Folders(bases)
        budget = [int(cfg["scan_max_entries"])]
        limited = (cfg.get("filesystems") or {}).get(filesystem)
        before = None
        if limited:
            try:
                before = user_report(host, filesystem, known_logins(cfg))
            except (proc.CalledProcessError, proc.TimeoutExpired, OSError):
                limited = None  # its quotas are not on: nothing to compare with
            except DirectoryDown as e:  # the kernel's counts cannot be named now
                print(f"disk-quota: {e}", file=sys.stderr)
                limited = None
        tally = Tally()
        for base in bases:
            # A base inside another (a collaboration folder in the shared account's
            # home) is walked as itself, never twice.
            inner = {b for b in bases if b != base and b.startswith(base.rstrip("/") + "/")}
            try:
                tally.add(host.lstat(base))
            except OSError:
                continue
            for path, st in cleanup.walk(host, base, dev, inner, budget, dirs=lambda _, s: tally.add(s)):
                tally.add(st)
                folders.add(path, owner(st.st_uid), st.st_size, cleanup.last_use(st))
        complete = budget[0] > 0
        ranked = folders.ranked(now, int(cfg["stale_days"]), int(cfg["scan_top"]))
        values.update(cleanup.values(filesystem, ranked, now, folders.sized()))
        # The kept collaboration folders on it, from a whole walk only: one cut short
        # would miss their latest use and call them unused.
        for parent in cfg.get("scan_folders") or ():
            try:
                here = host.lstat(parent).st_dev == dev
            except OSError:
                continue
            if here and complete:
                values.update(
                    cleanup.project_values(filesystem, folders.under(parent), int(cfg["stale_days"]))
                )
        values[key("disk_quota_scan_complete", filesystem=filesystem)] = int(complete)
        if limited and before is not None and complete:
            try:
                after = user_report(host, filesystem, known_logins(cfg))
            except (proc.CalledProcessError, proc.TimeoutExpired, OSError):
                continue  # turned off during the walk: nothing to compare with
            except DirectoryDown as e:
                print(f"disk-quota: {e}", file=sys.stderr)
                continue
            values.update(accounting(filesystem, tally, owner, limited, before, after))
    return values


def left_as_is_lines(host, cfg):
    """One line per filesystem naming the accounts left as they are there (left_as_is).
    A filesystem whose quotas are not on yet holds no one's limit, and has no quota file
    to read: a preview of its first apply read one and failed (2026-12-20)."""
    out = []
    for mount in cfg.get("filesystems") or {}:
        if filesystem_steps(host, mount, cfg):
            continue
        logins = left_as_is(held(host, mount, cfg), cfg, mount)
        if logins:
            out.append(left_as_is_line(mount, logins))
    return out


def due_steps(host, cfg, now):
    """[(description, action)] that set the limits come due at NOW, on each filesystem
    whose quotas are on (the metrics run's): never a quotacheck or a quotaon, which are
    a deploy's. A filesystem not ready is left to it, and while limits are due there that
    is a step that fails with why: nobody is held to them."""

    def not_ready(why):
        raise Error(f"{why}: run playbooks/generic/disk-quota.yml")

    out = []
    for mount, limits in (cfg.get("filesystems") or {}).items():
        try:
            why = "its quotas are off" if filesystem_steps(host, mount, cfg) else ""
        except Error as e:
            why = str(e)
        if not why:
            out += limit_steps(host, mount, cfg, now)
        elif due(limits, now):
            out.append((f"set the limits due on {mount}", partial(not_ready, why)))
    return out


def with_increases(cfg, now):
    """CFG with what the temporary increases held at NOW add to each person's limit."""
    settings = cfg.get("increase")
    if not settings:
        return cfg
    doc = state.read(settings["state"], disk_increase.empty())
    mount, more = settings["filesystem"], disk_increase.held(doc, now)
    limits = {user: {**lim, **({INCREASE: more[user]} if user in more else {})}
              for user, lim in cfg["filesystems"][mount].items()}  # fmt: skip
    return {**cfg, "filesystems": {**cfg["filesystems"], mount: limits}}


def space(host, cfg, now):
    """What the increases' filesystem has now, as disk_increase.advance reads it: its size
    and use, and each person's use and own limit in bytes."""
    mount = cfg["increase"]["filesystem"]
    size, used = host.space(mount)
    people = {user: figures[0] * 1024 for user, (figures, _) in held(host, mount, cfg).items()}
    limits = {
        user: hard * 1024 for user, (_, hard, _, _) in wanted(cfg["filesystems"][mount], cfg, now).items()
    }
    return {"size": size, "used": used, "people": people, "limits": limits}


def increase_round(host, cfg, now):
    """The increases' round of the metrics run."""
    settings = cfg["increase"]
    with state.locked(settings["state"], disk_increase.empty(), who="disk-quota") as doc:
        disk_increase.advance(doc, now, settings["rule"], space(host, cfg, now))


def serve(host, cfg, original, now):
    """The answer to the bot's request ORIGINAL; what it changed is in the kernel after it."""
    if not cfg.get("increase"):
        raise Error("this host gives no increases (disk_quota_increase)")
    said = disk_increase.serve(cfg["increase"], original, now, partial(space, host, cfg, now))
    for _, action in due_steps(host, with_increases(cfg, now), now):
        action()
    return said


def steps_for(host, cfg, action, now):
    out = []
    if action == "remove":
        out += remove_project_steps(host, cfg)
        for mount in cfg.get("filesystems") or {}:
            out += remove_steps(host, mount, cfg)
        return out
    for mount in cfg.get("filesystems") or {}:
        fs = filesystem_steps(host, mount, cfg)
        out += fs
        # Quotas not on yet (they are turned on above): nothing can be read, and every
        # limit is set.
        out += limit_steps(host, mount, cfg, now, fresh=any(t.startswith("quotaon ") for t, _ in fs))
    return out + project_steps(host, cfg)


USAGE = "usage: disk-quota CONFIG.json apply|remove [--check] | metrics | scan | serve"

CONFIG_KEYS = {
    "filesystems": dict,
    "release": list,
    "projects": dict,
    "warn_fraction": float,
    "inodes_per_tib": int,
    "textfile": str,
    "scan": dict,
    "scan_textfile": str,
    "scan_top": int,
    "scan_max_entries": int,
    "stale_days": int,
}


# scan_textfile_kept: the scan's kept copy that survives a reboot; without it (a config
# written before it existed) none is written, as before.
# unreported: the filesystems the daily disk report leaves out; without it (a config
# written before it existed) every one is reported, as before.
# scan_folders: the directories whose folders are collaboration folders the cluster keeps
# (the shared space's projects): each one's last use is exported from the scan
# (cluster_tools.cleanup project_values); none without it.
# increase: the temporary increases people ask for themselves (cluster_tools.disk_increase),
# {filesystem, state, rule}; none without it.
CONFIG_OPTIONAL = {"scan_textfile_kept": str, "unreported": list, "scan_folders": list, "increase": dict}
INCREASE_KEYS = {"filesystem": str, "state": str, "rule": dict}


def take_steps(steps, check):
    """Say each of STEPS and, unless CHECK, take it: whether all of them were."""
    whole = True
    for text, action in steps:
        print(text)
        if check:
            continue
        try:
            action()
        except Exception as e:  # noqa: BLE001 - the others' limits still follow
            print(f"disk-quota: {text}: {e}", file=sys.stderr)
            if text.startswith(NEEDED):
                return False
            whole = False
    return whole


def load_config(path):
    """The config roles/disk_quota writes (cluster_tools.config); "-" reads it from stdin."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if cfg.get("increase"):
        disk_increase.check(cfg["increase"], INCREASE_KEYS, cfg["filesystems"], path)
    return cfg


def main(argv=None):
    argv = sys.argv if argv is None else argv
    args = argv[1:]
    check = args[2:] == ["--check"]
    if not (len(args) == 2 or (check and len(args) == 3)) or args[1] not in (
        "apply",
        "remove",
        "metrics",
        "scan",
        "serve",
    ):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN
    if check and args[1] in ("metrics", "scan", "serve"):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(args[0])
        others = [p["filesystem"] for p in (cfg.get("projects") or {}).values()]
        shares.require(*(cfg.get("filesystems") or {}), *others, *(cfg.get("scan") or {}))
        host = Host()
        if args[1] == "serve":
            print(json.dumps(serve(host, cfg, os.environ.get("SSH_ORIGINAL_COMMAND"), time.time())))
            return OK
        refused = 0
        if args[1] == "metrics" and cfg.get("increase"):
            try:
                increase_round(host, cfg, time.time())
            except Exception as e:  # noqa: BLE001 - the limits and the usage still follow
                print(f"disk-quota: the increases' round: {e}", file=sys.stderr)
                refused += 1
        cfg = with_increases(cfg, time.time())
        if args[1] == "metrics":
            for text, action in due_steps(host, cfg, time.time()):
                print(text)
                try:
                    action()
                except Exception as e:  # noqa: BLE001 - the usage is still written
                    print(f"disk-quota: {text}: {e}", file=sys.stderr)
                    refused += 1
            if cfg.get("textfile"):
                values, left = measure(host, cfg, time.time())
                write_atomic(cfg["textfile"], render(values))
                for mount, logins in left.items():
                    print(left_as_is_line(mount, logins))
            # A limit not set fails the unit, which an alert names (HostSystemdUnitFailed).
            return 1 if refused else OK
        if args[1] == "scan":
            if cfg.get("scan"):
                write_textfile(
                    cfg["scan_textfile"],
                    render(scan(host, cfg, time.time())),
                    cfg.get("scan_textfile_kept", ""),
                )
            return OK
        whole = take_steps(steps_for(host, cfg, args[1], time.time()), check)
        if args[1] == "apply":
            for line in left_as_is_lines(host, cfg):
                print(line)
        return OK if whole else 1

    return run_main("disk-quota", body)
