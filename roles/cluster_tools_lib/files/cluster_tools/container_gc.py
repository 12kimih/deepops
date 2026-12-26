"""container_gc: remove users' container image stores from a node's local disk.

    container-storage-gc CONFIG.json [--dry-run]

Rootless podman (rootless_storage_path in storage.conf) and enroot (ENROOT_CACHE_PATH
in enroot.conf and enroot.conf.d) keep one store per user on local disk, and nothing
else ever shrinks them. Each store's path is read from the tool's own configuration,
so this follows whatever the roles wrote there. A user's whole store is removed when:

  left      the uid is one the roster records as left (status: left), left_uids in the
            config; a uid the roster does not have (a local administrator, a service
            account) never counts as left
  unused    nothing in it was read or written for unused_days (cluster_tools.cleanup's
            access clock), judged only where the store's filesystem records reads
            (cleanup.clock_known: not on a noatime mount); elsewhere no store goes as
            unused (container_storage_gc_clock_known, alerted)
  full      the filesystem is above max_used_percent: idle stores go, least recently
            used first, until it is below (on report, each counted off the fill by the
            space it holds, so report counts what enforce would remove)

never while the uid runs one of the store's busy programs, by its kernel name, the name
it was started by or the script an interpreter runs (checked again just before each
removal). What a store holds is moved into a trash directory first, then deleted
without crossing a mount. The directory itself stays, always: its parent may be one only
root may write to, where the user cannot make it again, and Pyxis's job epilog needs
enroot's at every job end (a missing one drains the node). Only the directory of a user
who left goes too, and not while they still run anything on the node (a last job). Only
a real directory owned by the uid its name carries is touched.
The config's mode (cluster_tools.enforcement) says whether it removes: enforce does;
report works out the same and logs what it would remove, and removes nothing (the
unit is left out to turn it off). The run's result is written as node_exporter
textfile metrics:

  container_storage_gc_last_success_timestamp_seconds
  container_storage_gc_removed{store,reason}   stores removed by this run (enforce)
  container_storage_gc_due{store,reason}       stores this run would remove (report)
  container_storage_gc_enforced                1 on enforce, 0 on report
  container_storage_gc_busy{store}             stores spared because they were in use
  container_storage_gc_clock_known{store}      0 when the store's filesystem records no
                                               reads, so none goes as unused
  container_storage_gc_used_ratio{store}       the store filesystem's use after the run

The containers dockerd holds outside Slurm are cluster_tools.host_evidence's, every minute.

Runs as root from a daily timer. Python 3.9 or newer, standard library only.
"""

import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

from . import cleanup, config, enforcement, proc, procfs, shares
from .cli import run_main
from .container_conf import enroot_value, podman_value
from .exits import CANNOT_RUN
from .files import held_open, read_textfile, rename_seen, write_textfile
from .prom import series

UID_TOKENS = ("$(id -u)", "${UID}", "$UID")
REMOVE_TIMEOUT = 3600
# The entries held() looks at in one store: past it the size is short, so report counts
# no more than enforce would remove.
HELD_BUDGET = 10_000_000
TRASH_PREFIX = ".gc-"


def log(msg):
    print(f"container-storage-gc: {msg}", file=sys.stderr)


def pattern(template):
    """(parent, regex) for a per-user path whose last component carries the uid, or None
    when it is not one (no uid, the uid above the last component, other variables)."""
    if not template or not template.startswith("/"):
        return None
    parent, name = os.path.split(template.rstrip("/"))
    if "$" in parent:
        return None
    for token in UID_TOKENS:
        if token in name:
            before, _, after = name.partition(token)
            if "$" in before + after:
                return None
            return parent, re.compile(re.escape(before) + r"([0-9]+)" + re.escape(after) + r"\Z")
    return None


def store_template(store):
    if store["kind"] == "podman":
        return podman_value(store["config"])
    if store["kind"] == "enroot":
        return enroot_value(store["config"], store.get("key", "ENROOT_CACHE_PATH"))
    raise ValueError(f"unknown store kind {store['kind']}")


def program_names(name, argv):
    """The names a process runs as: its kernel name (status Name, cut to 15 bytes), the
    name it was started by (argv[0]) and, for an interpreter, the script it runs: the
    first argument that is not an option. A script runs as its interpreter, so enroot
    (a bash script, `#! /usr/bin/env bash`) is `bash /usr/bin/enroot import ...` and
    its Name is bash. An argument taken for a script by mistake only spares a store."""
    names = {name or ""}
    if argv:
        names.add(os.path.basename(argv[0]))
        script = next((a for a in argv[1:] if not a.startswith("-")), None)
        if script:
            names.add(os.path.basename(script))
    return names


def processes(proc_root="/proc"):
    """{uid: {name, ...}} of every live process (a zombie holds nothing open), each
    process by its program_names()."""
    out = {}
    for entry in os.listdir(proc_root):
        if not entry.isdigit():
            continue
        status = procfs.read(Path(proc_root, entry, "status"))
        argv = [a for a in (procfs.read(Path(proc_root, entry, "cmdline")) or "").split("\0") if a]
        said, uid = procfs.fields(status), procfs.uid(status)
        if uid is not None and said.get("State", "").split()[:1] != ["Z"]:
            out.setdefault(uid, set()).update(program_names(said.get("Name"), argv))
    return out


def busy(uid, programs, procs):
    return any(c.startswith(tuple(programs)) for c in procs.get(uid, ()))


def last_used(path, clock=cleanup.ACCESS):
    """The newest use of PATH, its entries and theirs (no deeper: a store's lock files
    and databases sit there and change with every write), by CLOCK (cleanup.last_use
    and dir_use, the one definition every cleanup judges by): by the access clock a file
    counts when it was written or read, so an image only ever imported again (enroot
    reads its cached layers) is in use; a directory counts only when written, since
    anyone's listing of it sets its access time."""
    newest = 0.0
    level = [str(path)]
    for _ in range(3):
        nxt = []
        for p in level:
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                newest = max(newest, cleanup.dir_use(st, clock))
                try:
                    nxt.extend(os.path.join(p, e) for e in cleanup.names(p))
                except FileNotFoundError:  # gone meanwhile
                    continue
                except OSError:  # not known, so in use: what it holds may be newer
                    return time.time()
            else:
                newest = max(newest, cleanup.last_use(st, clock))
        level = nxt
    return newest


def holds_anything(path):
    try:
        return bool(cleanup.names(path))
    except OSError:
        return False


def used_ratio(path, freed=0):
    """The share of the filesystem PATH is on in use, as df counts it, less FREED bytes:
    what removals on report would have freed."""
    st = os.statvfs(path)
    used = st.f_blocks - st.f_bfree
    total = used + st.f_bavail
    return max(0.0, (used * st.f_frsize - freed) / (total * st.f_frsize)) if total else 0.0


def held(path):
    """The bytes the store PATH holds on its filesystem (allocated blocks, each inode once):
    what removing it frees, which report counts off the fill instead."""
    try:
        top = os.lstat(path)
    except OSError:
        return 0
    seen, total = set(), [top.st_blocks * 512]

    def count(_, st):
        if st.st_nlink > 1:
            if st.st_ino in seen:
                return
            seen.add(st.st_ino)
        total[0] += st.st_blocks * 512

    for name, st in cleanup.walk(cleanup.Disk, path, top.st_dev, set(), [HELD_BUDGET], count):
        count(name, st)
    return total[0]


def stores_found(parent, regex, uid_min):
    """[(uid, path)] of the per-user directories under PARENT."""
    found = []
    try:
        names = os.listdir(parent)
    except OSError:
        return found
    for name in names:
        m = regex.match(name)
        if not m:
            continue
        uid = int(m.group(1))
        path = os.path.join(parent, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if uid < uid_min or not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:  # a link is none
            continue
        found.append((uid, path))
    return sorted(found)


def empty(path, uid, trash):
    """Move what UID's directory PATH holds into TRASH. PATH is held open and never
    followed as a link, so nobody can put another directory in its place meanwhile."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != uid:
            raise OSError(f"no longer uid {uid}'s")
        for name in os.listdir(fd):
            os.rename(name, os.path.join(trash, name), src_dir_fd=fd)
    finally:
        os.close(fd)


def remove(path, uid, left, dry_run, mode=enforcement.ENFORCE):
    """Move what UID's store PATH holds (PATH itself too when they LEFT) into a fresh
    trash directory beside it, then delete the trash. The trash is made by mkdtemp: ours
    (this uid, mode 0700) under a name no one can guess, so a user who writes to the
    parent cannot take or block it. Whether the store went; a failure is logged and the
    run goes on with the next store. Refused unless MODE is enforce."""
    if dry_run:
        return True
    enforcement.require(mode, f"remove {path}")
    parent = os.path.dirname(path)
    try:
        trash = tempfile.mkdtemp(prefix=TRASH_PREFIX, dir=parent)
    except OSError as e:
        log(f"could not remove {path}: {e}")
        return False
    moved = True
    try:
        if left:
            with held_open(path) as seen:
                if seen.st_uid != uid or not rename_seen(path, os.path.join(trash, "store"), seen):
                    raise OSError(f"no longer uid {uid}'s")
        else:
            empty(path, uid, trash)
    except OSError as e:
        log(f"could not remove {path}: {e}")
        moved = False
    return remove_trash(trash) and moved


def leftover_trash(parent):
    """The trash directories an interrupted run left in PARENT: only ours (this uid,
    mode 0700), never one a user made under the same prefix."""
    try:
        names = os.listdir(parent)
    except OSError:
        return []
    out = []
    for name in sorted(names):
        path = os.path.join(parent, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if (
            name.startswith(TRASH_PREFIX)
            and stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.geteuid()
            and stat.S_IMODE(st.st_mode) == 0o700
        ):
            out.append(path)
    return out


def remove_trash(trash):
    try:
        proc.run(["rm", "-rf", "--one-file-system", "--", trash], timeout=REMOVE_TIMEOUT)
    except (proc.CalledProcessError, proc.TimeoutExpired) as e:
        log(f"could not remove all of {trash}: {e}")
        return False
    return True


def run(cfg, dry_run=False, now=None, proc_root="/proc", clock_known=cleanup.clock_known):
    """Collect every store in CFG; returns the metric lines and whether all went well."""
    now = time.time() if now is None else now
    left_uids = set(cfg.get("left_uids") or ())
    unused = float(cfg["unused_days"]) * 86400
    limit = float(cfg["max_used_percent"]) / 100
    uid_min = int(cfg.get("uid_min", 1000))
    procs = processes(proc_root)
    mode = cfg.get("mode", enforcement.ENFORCE)
    look = dry_run or not enforcement.acts(mode)  # works it out, removes nothing
    verb = "would remove" if look else "removing"
    lines, ok = [], True
    for store in cfg["stores"]:
        name, programs = store["name"], store["busy"]
        found = pattern(store_template(store))
        if not found:
            log(f"{name}: no per-user path in {store['config']}; skipped")
            continue
        parent, regex = found
        if not shares.answers(parent):  # the other stores are still cleaned
            log(f"{name}: {parent} is on a share that does not answer; skipped")
            ok = False
            continue
        there = shares.is_dir(parent)
        for leftover in () if look else leftover_trash(parent):
            remove_trash(leftover)
        removed = {"left": 0, "unused": 0, "full": 0}
        spared, freed = 0, 0  # freed: on report, what the removals counted would have freed
        idle = []
        # Unused is judged by reads too; where the filesystem records none it is not
        # judged at all (the full disk's order then goes by writes alone).
        known, how = clock_known(parent, cleanup.ACCESS) if there else (True, "")
        clock = cleanup.ACCESS if known else cleanup.MODIFICATION
        if not known:
            log(f"{name}: no store is removed as unused: {how}")
        for uid, path in stores_found(parent, regex, uid_min):
            if busy(uid, programs, procs):
                spared += 1
                continue
            reason = None
            if uid in left_uids:
                reason = "left"
            elif not holds_anything(path):
                continue
            elif known and now - last_used(path, clock) > unused:
                reason = "unused"
            if reason is None:
                idle.append((last_used(path, clock), uid, path))
                continue
            left, procs_now = reason == "left", processes(proc_root)
            if busy(uid, programs, procs_now) or (left and uid in procs_now):
                spared += 1
                continue
            log(f"{name}: {verb} {path} ({reason})")
            if remove(path, uid, left, look, mode):
                removed[reason] += 1
                freed += held(path) if look else 0
            else:
                ok = False
        for _, uid, path in sorted(idle):
            if used_ratio(parent, freed) <= limit:
                break
            if busy(uid, programs, processes(proc_root)):
                spared += 1
                continue
            log(f"{name}: {verb} {path} (filesystem above {cfg['max_used_percent']}%)")
            if remove(path, uid, False, look, mode):
                removed["full"] += 1
                freed += held(path) if look else 0
            else:
                ok = False
        counted = "container_storage_gc_removed" if enforcement.acts(mode) else "container_storage_gc_due"
        for reason, count in sorted(removed.items()):
            lines.append(series(counted, {"store": name, "reason": reason}, count))
        lines.append(series("container_storage_gc_busy", {"store": name}, spared))
        lines.append(series("container_storage_gc_clock_known", {"store": name}, int(known)))
        if there:
            lines.append(
                series("container_storage_gc_used_ratio", {"store": name}, round(used_ratio(parent), 4))
            )
    lines.append(series("container_storage_gc_enforced", {}, int(enforcement.acts(mode))))
    return lines, ok


def textfile(lines, ok, now):
    out = list(lines)
    if ok:
        out.append(f"container_storage_gc_last_success_timestamp_seconds {int(now)}")
    return "".join(line + "\n" for line in sorted(out))


CONFIG_KEYS = {"textfile": str, "unused_days": int, "max_used_percent": int, "stores": list}
# textfile_kept: the kept copy that survives a reboot; without it (a config written
# before it existed) none is written, as before. mode: cluster_tools.enforcement MODES,
# enforce when absent (a config written before it). left_uids: the UIDs the roster
# records as left; without it (a config written before it) no store goes for that.
CONFIG_OPTIONAL = {"uid_min": int, "textfile_kept": str, "mode": str, "left_uids": list}
# active_uids: every UID from uid_min not in it counted as left, so local administrators
# and service accounts lost their stores daily; left_uids names the left alone.
# docker: the containers outside Slurm, counted and stopped every minute by
# cluster_tools.host_evidence since.
CONFIG_RETIRED = {"active_uids": "2026-12-10", "docker": "2026-12-13"}


def load_config(path):
    """The config roles/container_storage_gc writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if not all(isinstance(uid, int) and not isinstance(uid, bool) for uid in cfg.get("left_uids", [])):
        raise config.ConfigError(f"{path}: left_uids is a list of UIDs (numbers)")
    cfg["mode"] = enforcement.mode(cfg.get("mode", enforcement.ENFORCE), "mode", path)
    return cfg


def main(argv=None):
    argv = sys.argv if argv is None else argv
    if len(argv) not in (2, 3) or (len(argv) == 3 and argv[2] != "--dry-run"):
        print("usage: container-storage-gc CONFIG.json [--dry-run]", file=sys.stderr)
        return CANNOT_RUN
    dry_run = len(argv) == 3

    def body():
        cfg = load_config(argv[1])
        now = time.time()
        keep = cfg.get("textfile_kept", "")
        old = read_textfile(cfg["textfile"], keep) if cfg.get("textfile") else ""
        lines, ok = run(cfg, dry_run, now)
        if not dry_run and cfg.get("textfile"):
            if ok:
                write_textfile(cfg["textfile"], textfile(lines, ok, now), keep)
            else:  # keep the last success: the staleness alert then fires
                kept = [
                    line for line in old.splitlines() if line.startswith("container_storage_gc_last_success")
                ]
                write_textfile(cfg["textfile"], "".join(line + "\n" for line in sorted(lines + kept)), keep)
        return 0 if ok else 1

    return run_main("container-storage-gc", body)


if __name__ == "__main__":
    sys.exit(main())
