#!/usr/bin/env python3
"""The cluster_tools package as one release: built once on the controller, unpacked
and switched to on each host (roles/cluster_tools_lib, tasks/release.yml).

    release.py build OUT_DIR MODULE...       the archive; prints {"path", "hash"}. A MODULE
                                             is a path (into cluster_tools) or
                                             cluster_bot/NAME=PATH (into that program)
    release.py unpack ARCHIVE RELEASE_DIR    RELEASE_DIR/cluster_tools and the programs, compiled
    release.py adopt LIVE PROGRAM_DIR        PROGRAM_DIR, a program's own copy from before it
                                             was in the release, follows LIVE from now on
    release.py preflight RELEASE_DIR UNIT_DIR...   start each importing program's code and
                                             config from RELEASE_DIR; exit 1 names those that fail
    release.py rust RELEASE_DIR PROGRAM...   RELEASE_DIR/rust/PROGRAM, for these programs alone:
                                             the binary put there as cluster-tools.given, refused
                                             where it was judged against another release
                                             (rust/SWITCH.md)
    release.py given RELEASE_DIR PROGRAM...  exit 0 where `rust` would change nothing
    release.py switch LIVE RELEASE_DIR KEEP  LIVE -> RELEASE_DIR/cluster_tools, atomically
    release.py consumers UNIT_DIR...         the services that import the package
    release.py stale LIVE < SHOW             of those, the active ones on an older package
    release.py restart SECONDS UNIT...       restart each UNIT; exit 1 unless all stay up that long

Copying the package's modules one by one cost every run minutes on nine hosts even
when nothing changed (ARA 285: 3m28s for the config check's copy, 2m14s for the
install). One archive is one checksum compared per host, and one transfer when the
package changed.

build is deterministic: the same modules give the same bytes (sorted names, fixed
owner, mode and time, gzip without a timestamp), so its hash names the release.
unpack writes beside the release and renames it into place, so a half-unpacked
release is never one; the bytecode is compiled there by the host's python, as the
commands' users cannot write it into a root-owned tree. switch replaces LIVE (the
first time a real directory, then a symbolic link) in one renameat2(RENAME_EXCHANGE):
a command importing the package at that instant finds the old or the new one, never
none. It then removes every release in its directory but the new one and KEEP, the
one LIVE held before, for a rollback. Python 3.9 or newer, standard library only.

A program that imports the package and is not one of its modules (the Slack bot) is in
the same release, beside the package, and found through the link cluster_bot beside LIVE
(to cluster_tools/../cluster_bot, which the kernel resolves through LIVE): the one switch
moves both. Apart, a switch left the bot's old program on the new package, which
refused its calls, and the bot was down until its own playbook ran (2026-12-07).

stale names each service that imports the package and has run since before LIVE last
switched: a long-running process keeps the modules it loaded, and would load the rest
from the new release, and a oneshot unit that stays active (RemainAfterExit) stands for
what the older package set on the host. A service says it imports the package in its own unit file
(X-Imports-Cluster-Tools=yes, which systemd ignores; consumers finds them), so no list of
them is kept apart, and whichever play switched the package, the next run of the
release restarts them. SHOW is what `systemctl show --timestamp=unix -p
Id,ActiveState,ActiveEnterTimestamp UNIT...` prints for them (tasks/release.yml asks).
"""

import compileall
import ctypes
import gzip
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tarfile
import time

PACKAGE = "cluster_tools"
PROGRAMS = ("cluster_bot",)
RUST, GIVEN = "cluster-tools", "cluster-tools.given"  # the one binary, beside the package
CONSUMER = "X-Imports-Cluster-Tools=yes"
AT_FDCWD = -100
RENAME_EXCHANGE = 2


def archive(modules):
    """The release archive's bytes for MODULES (paths), and its hash."""
    raw = io.BytesIO()
    files = {}
    for module in modules:
        name, _, path = module.rpartition("=")
        files[name or f"{PACKAGE}/{os.path.basename(path)}"] = path
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted({PACKAGE, *(n.split("/")[0] for n in files)}):
            top = tarfile.TarInfo(name)
            top.type, top.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(top)
        for name, path in sorted(files.items()):
            with open(path, "rb") as f:
                data = f.read()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    data = gzip.compress(raw.getvalue(), compresslevel=9, mtime=0)
    return data, hashlib.sha256(data).hexdigest()[:16]


def build(out_dir, modules):
    data, digest = archive(modules)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{PACKAGE}-{digest}.tar.gz")
    if not os.path.exists(path):
        tmp = f"{path}.{os.getpid()}"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    print(json.dumps({"path": path, "hash": digest}))
    return 0


def unpack(archive_path, release_dir):
    if os.path.isdir(os.path.join(release_dir, PACKAGE)):
        return 0
    tmp = f"{release_dir}.unpacking"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    with tarfile.open(archive_path) as tar:
        members = tar.getmembers()
        if any(m.name.split("/")[0] not in (PACKAGE, *PROGRAMS) or ".." in m.name.split("/")
               or not (m.isfile() or m.isdir()) for m in members):  # fmt: skip
            raise SystemExit(f"release.py: {archive_path} holds more than the package")
        # The data filter where Python has it (3.12, and the 3.9+ security releases).
        extra = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
        tar.extractall(tmp, members=members, **extra)
    if not compileall.compile_dir(tmp, quiet=1):
        raise SystemExit(f"release.py: {archive_path} does not compile")
    os.rename(tmp, release_dir)
    return 0


def add_rust(release_dir, programs):
    """PROGRAMS of RELEASE_DIR in Rust: rust/PROGRAM, a link to the binary that a deploy put
    there as GIVEN. The binary says itself which release it was judged against, and starts on
    this host, or is refused: a release's name is the package's content, so the one switch of
    LIVE moves both sides, and a program without its link runs the Python."""
    given, path, links = (os.path.join(release_dir, name) for name in (GIVEN, RUST, "rust"))
    if programs:
        rc, out, err = proc_of(os.path.join(release_dir, PACKAGE)).outcome([given, "--version"], timeout=60)
        said = dict(line.split(" ", 1) for line in out.splitlines() if " " in line)
        release = os.path.basename(os.path.normpath(release_dir))
        if rc != 0 or said.get("python") != release:
            raise SystemExit(f"release.py: {given} was judged against release {said.get('python', 'unknown')}, "
                             f"not {release}{': ' + err if err else ''}")  # fmt: skip
        if not (os.path.exists(path) and os.path.samefile(given, path)):
            if os.path.lexists(f"{path}.new"):
                os.unlink(f"{path}.new")
            os.link(given, f"{path}.new")
            os.rename(f"{path}.new", path)  # one that runs keeps the file it was started from
    os.makedirs(links, mode=0o755, exist_ok=True)
    have = set(os.listdir(links))
    for name in have - set(programs):
        os.unlink(os.path.join(links, name))
    for name in set(programs) - have:
        os.symlink(os.path.join(os.pardir, RUST), os.path.join(links, name))
    return 0


def has_rust(release_dir, programs):
    """Whether RELEASE_DIR has PROGRAMS in Rust, those alone, by the binary a deploy put there."""
    given, path, links = (os.path.join(release_dir, name) for name in (GIVEN, RUST, "rust"))
    have = set(os.listdir(links)) if os.path.isdir(links) else set()
    same = os.path.exists(path) and os.path.exists(given) and os.path.samefile(given, path)
    return have == set(programs) and (same or not programs)


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(AT_FDCWD, os.fsencode(a), AT_FDCWD, os.fsencode(b), RENAME_EXCHANGE) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), b)


def switch(live, release_dir, keep):
    target = os.path.join(release_dir, PACKAGE)
    if not os.path.isdir(target):
        raise SystemExit(f"release.py: {target} is not unpacked")
    for name in PROGRAMS:
        link = os.path.join(os.path.dirname(live), name)
        if os.path.isdir(os.path.join(release_dir, name)) and not os.path.lexists(link):
            os.symlink(os.path.join(os.path.basename(live), os.pardir, name), link)
    new = f"{live}.switching"
    if os.path.lexists(new):
        os.unlink(new) if os.path.islink(new) else shutil.rmtree(new)
    os.symlink(target, new)
    if os.path.lexists(live):
        exchange(new, live)
        os.unlink(new) if os.path.islink(new) else shutil.rmtree(new)  # the previous one
    else:
        os.rename(new, live)
    releases = os.path.dirname(release_dir)
    wanted = {os.path.basename(release_dir), keep}
    for name in os.listdir(releases):
        digest = name[len(PACKAGE) + 1 : -len(".tar.gz")] if name.endswith(".tar.gz") else name
        if digest not in wanted:
            path = os.path.join(releases, name)
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)
    return 0


def adopt(live, program_dir):
    """PROGRAM_DIR becomes a link to the program in whatever release LIVE holds. Its own
    copy goes into the release that is live now, so that nothing changes yet and a
    rollback to that release finds the program that fits it."""
    if os.path.islink(program_dir) or not os.path.isdir(program_dir):
        return 0
    name = os.path.basename(program_dir)
    kept = os.path.join(os.path.dirname(os.path.realpath(live)), name)
    if os.path.islink(live) and not os.path.exists(kept):
        shutil.copytree(program_dir, kept)
    link = f"{program_dir}.adopting"
    if os.path.lexists(link):
        os.unlink(link)
    os.symlink(os.path.join(live, os.pardir, name), link)
    exchange(link, program_dir)
    shutil.rmtree(link)  # the copy, now under the link's name
    return 0


PREFLIGHT = (
    "import importlib, sys; sys.path.insert(0, sys.argv[1]); "
    "importlib.import_module(sys.argv[2]).preflight(sys.argv[3])"
)


def programs(unit_dirs):
    """{unit: [python, module, config]} of the consumers that run a program of PROGRAMS
    (ExecStart=PYTHON -m MODULE CONFIG)."""
    out = {}
    for unit in consumers(unit_dirs):
        path = next(p for p in (os.path.join(d, unit) for d in unit_dirs) if os.path.isfile(p))
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                words = line.strip().removeprefix("ExecStart=").split()
                if line.startswith("ExecStart=") and len(words) == 4 and words[1] == "-m":
                    if words[2].split(".")[0] in PROGRAMS:
                        out[unit] = [words[0], words[2], words[3]]
    return out


def proc_of(package):
    """The proc module of PACKAGE (a cluster_tools directory), the one way the cluster's
    Python starts a process."""
    spec = importlib.util.spec_from_file_location("release_proc", os.path.join(package, "proc.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def preflight(release_dir, unit_dirs):
    """A line for each program that would not start from RELEASE_DIR with the interpreter
    and config the host has: its code imported, its config read (MODULE.preflight)."""
    problems = []
    proc = proc_of(os.path.join(release_dir, PACKAGE))
    for unit, (python, module, config) in sorted(programs(unit_dirs).items()):
        argv = [python, "-I", "-B", "-c", PREFLIGHT, release_dir, module, config]
        rc, _, err = proc.outcome(argv, timeout=120)
        if rc != 0:
            problems.append(f"{unit}: {(err.splitlines() or [f'exit status {rc}'])[-1]}")
    return problems


def state_of(proc, unit):
    _, out, _ = proc.outcome(
        ["systemctl", "show", "-p", "ActiveState", "-p", "MainPID", "--", unit], timeout=60
    )
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def restart(units, seconds):
    """Restart UNITS and watch them together for SECONDS from the last one's start: each up
    all along, as the same process. A service that fails after it started is restarted by
    systemd and looks active again and again. One watched after another took a play a
    minute for three services (2026-12-26)."""
    proc = proc_of(os.path.join(os.path.dirname(os.path.abspath(__file__)), PACKAGE))
    failed, first = [], {}
    for unit in units:
        proc.outcome(["systemctl", "reset-failed", "--", unit], timeout=60)
        if proc.outcome(["systemctl", "restart", "--", unit], timeout=300)[0] != 0:
            failed.append(f"{unit} did not start")
        else:
            first[unit] = state_of(proc, unit).get("MainPID")
    end = time.monotonic() + seconds
    while first:
        for unit, pid in list(first.items()):
            now = state_of(proc, unit)
            if now.get("ActiveState") != "active" or now.get("MainPID") != pid:
                failed.append(f"{unit} did not stay up ({now.get('ActiveState', 'unknown')})")
                del first[unit]
        if time.monotonic() >= end:
            break
        time.sleep(1)
    for line in failed:
        print(line, file=sys.stderr)
    return 1 if failed else 0


def consumers(unit_dirs):
    """The services whose unit file in UNIT_DIRS declares CONSUMER, by unit name."""
    found = set()
    for unit_dir in unit_dirs:
        try:
            names = os.listdir(unit_dir)
        except OSError:
            continue
        for name in names:
            path = os.path.join(unit_dir, name)
            if not name.endswith(".service") or not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                if any(line.strip() == CONSUMER for line in f):
                    found.add(name)
    return sorted(found)


def show_states(text):
    """{unit: (ActiveState, ActiveEnterTimestamp as a Unix time or None)} of TEXT, the
    blocks `systemctl show --timestamp=unix -p Id,ActiveState,ActiveEnterTimestamp`
    prints, one per unit, separated by blank lines."""
    out = {}
    for block in text.strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if props.get("Id"):
            since = props.get("ActiveEnterTimestamp", "").lstrip("@")
            out[props["Id"]] = (props.get("ActiveState", ""), int(since) if since.isdigit() else None)
    return out


def stale(live, states):
    """Of STATES (show_states()), the active units that entered that state before LIVE
    last switched; none before the package was ever published (a first run's preview)."""
    if not os.path.lexists(live):
        return []
    switched = os.lstat(live).st_mtime
    return sorted(
        u
        for u, (state, since) in states.items()
        if state == "active" and since is not None and since < switched
    )


def main(argv):
    if len(argv) >= 3 and argv[0] == "build":
        return build(argv[1], argv[2:])
    if len(argv) == 3 and argv[0] == "unpack":
        return unpack(argv[1], argv[2])
    if len(argv) >= 2 and argv[0] == "rust":
        return add_rust(argv[1], argv[2:])
    if len(argv) >= 2 and argv[0] == "given":
        return 0 if has_rust(argv[1], argv[2:]) else 1
    if len(argv) == 4 and argv[0] == "switch":
        return switch(argv[1], argv[2], argv[3])
    if len(argv) == 3 and argv[0] == "adopt":
        return adopt(argv[1], argv[2])
    if len(argv) >= 3 and argv[0] == "preflight":
        problems = preflight(argv[1], argv[2:])
        print("\n".join(problems), end="\n" if problems else "")
        return 1 if problems else 0
    if len(argv) >= 3 and argv[0] == "restart":
        return restart(argv[2:], int(argv[1]))
    if len(argv) >= 2 and argv[0] == "consumers":
        print("\n".join(consumers(argv[1:])))
        return 0
    if len(argv) == 2 and argv[0] == "stale":
        print("\n".join(stale(argv[1], show_states(sys.stdin.read()))))
        return 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
