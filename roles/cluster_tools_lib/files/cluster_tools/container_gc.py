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

With docker in the config ({socket, label, mode, exempt_uids}), the containers the node's
dockerd holds that deepops did not start (no `label`, which roles/container_service sets)
are counted: they run outside Slurm, its limits and its cleanup. Where the site forbids
them (a computing node: mode enforce, cluster_tools.forbidden) a person's that still
runs unused_days after it was made is stopped, never removed: what it holds stays until
docker-prune.timer (roles/docker) removes what is stopped and old. One whose owner nobody
can tell, or an administrator's (exempt_uids), is counted alone.

  container_storage_gc_docker_unmanaged{state,user}        running or stopped
  container_storage_gc_docker_unmanaged_stale{state,user}  of those, created more than
                                                        unused_days ago
  container_storage_gc_unused_days                         that period, the figure a
                                                        person's notice states
  rule_ended_timestamp_seconds{rule="container-outside-slurm",user,process}
                                                        when a container (process: its
                                                        name) was stopped

user is the container's owner, the one who can stop it and is told (roles/prometheus
rules container-storage.yml): Docker records no creator, so it is the one person whose
home directory holds the container's bind mounts (owner()), "" when they name nobody
or more than one.

Runs as root from a daily timer. Python 3.9 or newer, standard library only.
"""

import http.client
import json
import os
import pwd
import re
import socket
import stat
import sys
import tempfile
import time
from pathlib import Path

from . import cleanup, config, enforcement, forbidden, proc, prom
from .cli import run_main
from .container_conf import enroot_value, podman_value
from .exits import CANNOT_RUN
from .files import read_textfile, write_textfile
from .prom import series

UID_TOKENS = ("$(id -u)", "${UID}", "$UID")
REMOVE_TIMEOUT = 3600
# The entries held() looks at in one store: past it the size is short, so report counts
# no more than enforce would remove.
HELD_BUDGET = 10_000_000
DOCKER_TIMEOUT = 30
# How long Docker gives a container to stop before it kills it (its own default).
STOP_GRACE = 10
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
        try:
            status = Path(proc_root, entry, "status").read_text()
        except OSError:
            continue
        try:
            argv = [
                a
                for a in Path(proc_root, entry, "cmdline").read_bytes().decode(errors="replace").split("\0")
                if a
            ]
        except OSError:
            argv = []
        name = uid = None
        zombie = False
        for line in status.splitlines():
            if line.startswith("Name:"):
                name = line.split(None, 1)[1] if len(line.split(None, 1)) > 1 else ""
            elif line.startswith("Uid:"):
                uid = int(line.split()[1])
            elif line.startswith("State:"):
                zombie = line.split()[1:2] == ["Z"]
        if uid is not None and not zombie:
            out.setdefault(uid, set()).update(program_names(name, argv))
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
                except OSError:
                    continue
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
        if uid < uid_min or not os.path.isdir(path) or os.path.islink(path) or st.st_uid != uid:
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
            os.rename(path, os.path.join(trash, "store"))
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


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP over a unix socket: the Docker Engine API on dockerd's own socket."""

    def __init__(self, path):
        super().__init__("localhost", timeout=DOCKER_TIMEOUT)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def docker_call(path, method, url):
    """(status, body) of the dockerd's answer at socket PATH to METHOD URL."""
    conn = _UnixHTTPConnection(path)
    try:
        conn.request(method, url)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def docker_containers(path):
    """Every container the dockerd at socket PATH holds (GET /containers/json?all=1), or
    None when no dockerd is there."""
    if not os.path.exists(path):
        return None
    status, body = docker_call(path, "GET", "/containers/json?all=1")
    if status != 200:
        raise OSError(f"{path}: the Docker API answered {status}")
    return json.loads(body)


def docker_stop(path, container):
    """Stop CONTAINER (its id) at the dockerd of PATH, as `docker stop` does (POST
    /containers/{id}/stop): whether it is stopped (204), was already (304) or is gone (404)."""
    status, _ = docker_call(path, "POST", f"/containers/{container}/stop?t={STOP_GRACE}")
    if status not in (204, 304, 404):
        raise OSError(f"{path}: the Docker API answered {status}")
    return True


def stop_stale(docker, containers, stale_before, homes, exempt=(), log=log):
    """Stop the containers of CONTAINERS the rule forbids, on DOCKER's mode: running,
    without DOCKER's label, made before STALE_BEFORE and a person's (owner(), but the
    logins of EXEMPT). The containers, the stopped ones' State now "exited", and the labels
    of those stopped."""
    found = []
    for container in containers:
        stale = container.get("State") == "running" and container.get("Created", 0) < stale_before
        user = (
            owner(container, homes)
            if stale and docker["label"] not in (container.get("Labels") or {})
            else ""
        )
        if user and user not in exempt:
            name = (container.get("Names") or [container["Id"][:12]])[0].lstrip("/")
            found.append({"id": container["Id"], "user": user, "process": name, "what": f"container {name}"})
    stopped, _ = forbidden.act(docker.get("mode", enforcement.REPORT), "container-outside-slurm", found,
                               lambda item: docker_stop(docker["socket"], item["id"]), log)  # fmt: skip
    gone = {i["id"] for i in stopped}
    return (
        [dict(c, State="exited") if c.get("Id") in gone else c for c in containers],
        [{"user": i["user"], "process": i["process"]} for i in stopped],
    )


def homes(uid_min):
    """{home directory: login} of the people's accounts (uid UID_MIN and up)."""
    return {
        os.path.normpath(p.pw_dir): p.pw_name
        for p in pwd.getpwall()
        if p.pw_uid >= uid_min and p.pw_dir.startswith("/") and os.path.normpath(p.pw_dir) != "/"
    }


def login_of(uid):
    """UID's login, or the number where the account is not known."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def owner(container, homes):
    """CONTAINER's owner: the one login of HOMES ({home directory: login}) whose home
    holds its bind mounts, "" when none of them is under a home or they are under the
    homes of several people. Docker keeps no record of who made a container (everyone
    in its group speaks to one root daemon), so what it was given to work on names
    them."""
    found = set()
    for mount in container.get("Mounts") or []:
        if mount.get("Type") != "bind":
            continue
        source = os.path.normpath(mount.get("Source") or "")
        for home, login in homes.items():
            if source == home or source.startswith(home + "/"):
                found.add(login)
    return found.pop() if len(found) == 1 else ""


def unmanaged(containers, label, stale_before, homes=None):
    """The metric lines for CONTAINERS without LABEL: running or stopped, and how many
    of each were created before STALE_BEFORE (epoch seconds), by owner (owner(), with
    HOMES). The counts without an owner are always there, so their alert has a zero to
    return to."""
    counts = {(state, stale, ""): 0 for state in ("running", "stopped") for stale in (False, True)}
    for container in containers:
        if label in (container.get("Labels") or {}):
            continue
        state = "running" if container.get("State") == "running" else "stopped"
        user = owner(container, homes or {})
        for stale in (False, True) if container.get("Created", 0) < stale_before else (False,):
            counts[(state, stale, user)] = counts.get((state, stale, user), 0) + 1
    return [
        series("container_storage_gc_docker_unmanaged_stale" if stale else "container_storage_gc_docker_unmanaged",
               {"state": state, "user": user}, count)
        for (state, stale, user), count in sorted(counts.items())
    ]  # fmt: skip


def run(cfg, dry_run=False, now=None, proc_root="/proc", clock_known=cleanup.clock_known, kept=None):
    """Collect every store in CFG; returns the metric lines and whether all went well.
    KEPT: the series of the last textfile, whose stops stay for a while (forbidden.KEEP)."""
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
        for leftover in () if look else leftover_trash(parent):
            remove_trash(leftover)
        removed = {"left": 0, "unused": 0, "full": 0}
        spared, freed = 0, 0  # freed: on report, what the removals counted would have freed
        idle = []
        # Unused is judged by reads too; where the filesystem records none it is not
        # judged at all (the full disk's order then goes by writes alone).
        known, how = clock_known(parent, cleanup.ACCESS) if os.path.isdir(parent) else (True, "")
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
        if os.path.isdir(parent):
            lines.append(
                series("container_storage_gc_used_ratio", {"store": name}, round(used_ratio(parent), 4))
            )
    if cfg.get("docker"):
        try:
            containers = docker_containers(cfg["docker"]["socket"])
        except (OSError, ValueError) as e:  # dockerd down: no count, the cleanup still ran
            log(f"docker: {e}")
            containers = None
        if containers is not None:
            docker, owners = cfg["docker"], homes(uid_min)
            if dry_run:
                docker = dict(docker, mode=enforcement.REPORT)
            exempt = {login_of(uid) for uid in docker.get("exempt_uids", ())}
            containers, stopped = stop_stale(docker, containers, now - unused, owners, exempt)
            lines += unmanaged(containers, docker["label"], now - unused, owners)
            lines += prom.render(
                forbidden.ended_series("container-outside-slurm", stopped, kept or {}, now)
            ).splitlines()
            lines.append(series("container_storage_gc_unused_days", {}, cfg["unused_days"]))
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
CONFIG_OPTIONAL = {"uid_min": int, "docker": dict, "textfile_kept": str, "mode": str, "left_uids": list}
# active_uids: every UID from uid_min not in it counted as left, so local administrators
# and service accounts lost their stores daily; left_uids names the left alone.
CONFIG_RETIRED = {"active_uids": "2026-12-10"}
DOCKER_KEYS = {"socket": str, "label": str}
# mode: whether the containers the rule forbids are stopped (cluster_tools.enforcement);
# exempt_uids: the administrators, whose own never are.
DOCKER_OPTIONAL = {"mode": str, "exempt_uids": list}


def load_config(path):
    """The config roles/container_storage_gc writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if not all(isinstance(uid, int) and not isinstance(uid, bool) for uid in cfg.get("left_uids", [])):
        raise config.ConfigError(f"{path}: left_uids is a list of UIDs (numbers)")
    cfg["mode"] = enforcement.mode(cfg.get("mode", enforcement.ENFORCE), "mode", path)
    docker = cfg.get("docker")
    if docker is not None:
        known = {**DOCKER_KEYS, **DOCKER_OPTIONAL}
        if not (set(DOCKER_KEYS) <= set(docker) <= set(known)
                and all(isinstance(docker[k], known[k]) and (docker[k] or k in DOCKER_OPTIONAL) for k in docker)):  # fmt: skip
            raise config.ConfigError(f"{path}: docker takes {', '.join(DOCKER_KEYS)} (strings) and, optionally, "
                                     f"{', '.join(DOCKER_OPTIONAL)}")  # fmt: skip
        docker["mode"] = enforcement.mode(
            docker.get("mode", enforcement.REPORT), "docker mode", path, enforcement.SETTINGS
        )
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
        lines, ok = run(cfg, dry_run, now, kept=prom.parse(old))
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
