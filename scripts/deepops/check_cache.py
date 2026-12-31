#!/usr/bin/env python3
"""scripts/check.sh's step cache: a step whose inputs are what they were when it passed
is not run again.

    check_cache.py plan STATE      before the run: "NAME<NUL>COMMAND<NUL>" pairs on stdin
                                   (check.sh's steps, in their order); one word a step on
                                   stdout, in that order: cached (its inputs match a pass:
                                   not run), trace (run under the tracer, recorded when it
                                   passes) or plain (run as it is, never recorded). STATE
                                   (a directory of the run's own) keeps what record needs.
                                   The notes a cached step's pass printed (warning: and
                                   summary: lines) are written to <STATE>/notes/<index>.
    check_cache.py record STATE INDEX TRACE STARTED
                                   after step INDEX passed: its inputs, read from TRACE
                                   (the tracer's log), kept as a pass; TRACE.etc holds the
                                   names of /etc before it (SAME_NAMES); STARTED is when it
                                   began (seconds since the epoch). Its log, beside
                                   STATE, gives the notes. Prints "not kept: <why>" when
                                   it cannot be kept.
    check_cache.py publish STATE   at the run's end, however it ends: what it recorded, where
                                   every host finds it
    check_cache.py tracer          the tracer's command line, one argument a line (empty
                                   when there is none: nothing is cached)

The inputs of a step are what it read, as the kernel saw it: strace follows the step and
every process it starts (Python, ansible-playbook and its workers, git, lua, go,
shellcheck alike, nothing to declare) and logs each file it opened, looked up (also the
ones that were not there), executed or listed. What it read is kept by what it is:

  in the checked tree   a tracked file by its blob id in the index (the tree is not
                        hashed: the hook's copy is the index), an untracked one by what
                        stood there when the run began, a directory by its names
  the site config       (DEEPOPS_CONFIG_DIR, and the tree's config/): by content, since a
                        hook's copy of it is a fresh checkout every time
  git's own files       the index by every entry it holds (git ls-files -s), HEAD, refs
                        and config by content; objects are content-addressed: none. HEAD
                        read only to find the repository (git ls-files): that it is one.
                        The index read only by a git ls-files of names: its answer
  a submodule           by its commit, where its checkout holds just that
  /proc and /sys        by content; the mount table without the mounts containers and
                        login sessions come and go with (VOLATILE_MOUNTS), memory and
                        CPUs without what they do at the moment (PROC_STEADY), the
                        counters and the other processes not at all (PROC_LIVE): the
                        host a moment later, as the clock is, and every step that
                        gathers Ansible's facts reads them. The run's own control group
                        under one name, whichever login session it is
  the scratch root      nothing: other runs' throwaway directories, the check slots,
                        this cache (a step's own scratch is the run's, left out too)
  the environment       .venv, wherever the run has it (a worktree's link, or the
                        repository's for a commit hook's tree, UV_PROJECT_ENVIRONMENT):
                        one place, each file as any other
  everything else       collections, the interpreters, /etc, the home directory: by type,
                        mode and owner, and a file on this host's own disk by content
                        (Digests: hashed once a host), for another host has the same one
                        under another inode and time; one on shared storage (SHARED_FS), the
                        same file on every host, by size, modification time and inode; a
                        listed directory by its names
  the kernel            its release, for every step (host_key); the host's name and its
                        addresses for one that starts a program to say them (TELLS); that
                        it has an address in a family, for one that looks a name up
  which host it is      its name, addresses, board and the like (IDENTITY) by content, until
                        the step has passed on two hosts: then a pass of any host is good
                        where they alone differ

and the step itself by its command and its environment (both with the run's own paths
taken out, so a hook's throwaway tree and a push's are the same tree), the check's own
runner (check.sh, tests/lib/host_guard.py, this file) and the user. A pass is kept under
all of that; a later run whose step finds every input as it was reports it cached and
does not run it. A failed step is never kept, and neither is one that

  - reached the network, or a service on this host it did not start itself (a socket
    outside its own temporary directory): what answered is no file
  - wrote a file it had read before (what it read is gone), or found one of its inputs
    changed while it ran
  - named a relative path from a directory the trace does not show
  - is in UNCACHED below, with its reason

A pass is good until the next midnight in this host's zone or in the zone the unit tests
run in (tests/lib/strict_unittest.py ZONE): a conformance requirement past its date, a
certificate a test makes for "today", anything that reads the clock passes today and may
fail tomorrow, and the trace does not show the clock being read. So the first run of each
day runs every step again, but for the steps that judge text alone (TIMELESS: the
linters), whose passes stay until their inputs change. UTC's midnight ends no pass: it
falls in the working day of a host far from it and ran everything a second time; a step
that reads UTC's date may be a few hours behind it here, and CI, which caches nothing, is
not.

What it cannot see: an environment variable in VOLATILE_ENV that changes a step's result
(the check's own switches, and what check.sh gives no step); how many CPUs and how much
memory a step was given (check.sh tells each the same: one CPU's worth); the host's name
asked by a program of no name in TELLS (each shell and Ansible ask uname(2) as they start,
whatever they do with it: a step that hung on it would hang on where it runs); the
modification time of a file on this host's own disk, whose content is judged; a file read
through a descriptor the step inherited (none: steps start with stdin at /dev/null); the
modification time of a tracked file (a hook's tree is a fresh checkout, every time new);
a tool that caches its results outside the step's inputs and is wrong about it (Python's
bytecode, Go's build cache, ruff's and the tools' own caches are left out as inputs:
CACHE_DIRS, CACHE_NAMES);
a file read through io_uring (no tool the check runs uses it), and the clock.

plan says in one line why the steps that run have no pass to take, by how many: another day,
another check.sh, a variable that differs, an input by its name. CHECK_CACHE_WHY=1 has it say
that of each step (Why).

The passes are kept beside the clone's git objects (store_dir), so for every checkout of it
on every host that sees them, and a step proved in one batch job is proved in the next,
wherever that runs: a file a run (Store), private, without the passes of another day once
there are many, and past MAX_BYTES without the least recently used. Hosts that differ in
what a step read have a pass each. The digests of a host's own files stay on the host
(cache_dir). CHECK_NO_CACHE=1 runs every step; CI (the CI variable set) never reads or writes it, so CI is the uncached backstop.
Python 3.9 or newer, standard library only.
"""

import collections
import concurrent.futures
import datetime
import errno
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
# A change to what an entry means changes this: every pass kept before is then unknown.
FORMAT = 7
# Each format's packs are in a directory of their own: another version of this file, in some
# other worktree, neither reads them whole to be told that it cannot, nor, as those before
# did, removes them with its own once there are many (a check of the same commit
# ten minutes later found no pass of the first).
VERSION = f"v{FORMAT}"
# The steps never cached, by a regular expression on the name, with the reason.
UNCACHED = {
    r"^unit tests \(tests/(check-cache|test-scope)/": "they run steps under strace, which a traced process cannot",
}
# The steps whose result no clock changes, by a regular expression on the name: their
# passes outlive the day.
TIMELESS = re.compile(
    r"^(ansible-lint \(|yamllint$|ruff( |$)|style is normalized$|role templates parse as Jinja$)"
)
# The environment that is the terminal's, the session's or the check's own switch, not
# the step's input: the same step from a commit hook, by hand and from scripts/push.sh is
# one step. The check's own paths are taken out of every other value (normalize).
VOLATILE_ENV = re.compile(
    r"^(PWD|OLDPWD|SHLVL|_|TERM|TERM_.*|COLORTERM|COLUMNS|LINES|DISPLAY|WINDOWID|TMUX.*|STY|"
    r"SSH_.*|XDG_SESSION_.*|XDG_RUNTIME_DIR|DBUS_SESSION_BUS_ADDRESS|MAIL|MOTD_SHOWN|LS_COLORS|"
    # Beside XDG_RUNTIME_DIR: a job's own podman state, another path in each job (roles/slurm).
    r"CONTAINERS_CONF_OVERRIDE|"
    r"HIST.*|PS[1-4]|PROMPT_COMMAND|GPG_TTY|LESS.*|PAGER|EDITOR|VISUAL|GIT_EDITOR|"
    r"BASH_FUNC_.*|which_declare|CLAUDE.*|CLAUDECODE|OTEL_.*|PRE_COMMIT.*|CHECK_.*|"
    r"DEEPOPS_CHECK_.*|VIRTUAL_ENV|VIRTUAL_ENV_PROMPT|UV_RUN_RECURSION_DEPTH|"
    r"CI)$"
)
# Caches a tool keeps by its own keys, never a step's input, by the variable that names
# each: bytecode, what Go built, and what go.sum, uv.lock and the like name by digest.
CACHE_DIRS = (
    "PYTHONPYCACHEPREFIX",
    "GOCACHE",
    "GOMODCACHE",
    "UV_CACHE_DIR",
    "PIP_CACHE_DIR",
    "PRE_COMMIT_HOME",
)
# The same, by the name of a directory wherever it is: Python's bytecode beside its
# sources, ruff's cache in the tree it checks (keyed by each file's content and settings).
CACHE_NAMES = ("__pycache__", ".ruff_cache")
CACHE_PART = re.compile(r"/(" + "|".join(re.escape(n) for n in CACHE_NAMES) + r")(/|$)")
# Files on this host a program refreshes by its own clock, whatever a step asked: sssd's
# memory cache of users and groups (rewritten every few minutes; its answers are the
# directory's, as NAME_SERVICES' are), dnf's metadata and locks for an ordinary account,
# Go's telemetry counters, the shared memory file of rpm's database (made again by every
# query; the database itself is an input), and the journal every program writes to. Each kept thirty-odd steps from being kept, run after run.
HOST_CACHES = re.compile(
    r"^(/(run|var)/log/journal/|/var/lib/sss/mc/|/var/tmp/dnf-[^/]+(/|$)|/.+/\.config/go/telemetry(/|$)"
    r"|/.+/rpmdb\.sqlite-shm$)"
)
# Bytes the packs of the store may take; past them the least recently used passes go. A
# pack holds some UNPACKED times what it takes.
MAX_BYTES = 256 << 20
UNPACKED = 8
# Another version's packs stay this long after they were written.
OLD_DAYS = 2
# Packs, one a run, that a run may find before it makes one of them all.
MAX_PACKS = 16
# Runners (runner_key) whose passes stay: a branch's that changes check.sh, main's, another's.
RUNNERS = 6
# In the clone's git directory, what a digest names.
KEPT_THERE = ("deepops-check-cache", "deepops-images", "deepops-pre-commit")
# A pass found good is said to be in use once it was last so this long ago.
USED_SECONDS = 6 * 3600
# What a step read stays known this long after it last ran, for reach.
READS_DAYS = 14
# Passes kept for one step (one command in one environment): one per tree state it
# passed on lately (a branch and its rebase, a hook and a push), on each kind of host.
PER_STEP = 12
# What strace logs: every call that names a file (opened, looked up, executed, made or
# removed), a directory listed, the working directory changed, a process started, a
# socket reached, and the ports of its own sockets (bound, or given: port 0). The calls
# that name a file are strace's %file less getcwd, which names none and was one call in
# five of ansible-lint's; "?" lets strace pass over a call this architecture lacks.
FILE_CALLS = (
    "open openat openat2 creat stat lstat newfstatat fstatat64 stat64 lstat64 statx access faccessat "
    "faccessat2 readlink readlinkat execve execveat chdir mkdir mkdirat rmdir unlink unlinkat rename "
    "renameat renameat2 link linkat symlink symlinkat chmod fchmodat fchmodat2 chown lchown fchownat "
    "truncate utime utimes utimensat futimesat mknod mknodat statfs statfs64 getxattr lgetxattr "
    "setxattr lsetxattr listxattr llistxattr removexattr lremovexattr getxattrat setxattrat "
    "listxattrat removexattrat mount umount2 pivot_root chroot swapon swapoff acct quotactl "
    "inotify_add_watch fanotify_mark name_to_handle_at uselib"
).split()
TRACE_CALLS = ",".join(
    ["?" + c for c in FILE_CALLS]
    + [
        "getdents",
        "getdents64",
        "fchdir",
        "socket",
        "clone",
        "clone3",
        "fork",
        "vfork",
        "connect",
        "bind",
        "getsockname",
    ]
)
# What a process's /proc directory shows of the host rather than of the process: the
# mounts, the network, its control group (its CPU and memory limits).
HOST_PROC = {"mounts", "mountinfo", "mountstats", "net", "cgroup"}
# Name services: a socket every lookup of a user or a group may reach, whose answer is the
# host's directory, as stable as /etc/passwd.
NAME_SERVICES = re.compile(
    r"^(/var/lib/sss/pipes/|/run/nscd/|/var/run/nscd/|/run/systemd/userdb/|/dev/log$|/run/systemd/journal/)"
)


def tracer():
    """strace's command line to trace a step (its log file appended), or None."""
    strace = shutil.which("strace")
    if not strace:
        return None
    try:
        probe = subprocess.run(
            [strace, "-f", "-qq", "--seccomp-bpf", "-o", "/dev/null", "true"], capture_output=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if probe.returncode != 0:
        return None
    # -y: every descriptor (AT_FDCWD too) as its path; -s: execve's arguments whole.
    return [strace, "-f", "-qq", "--seccomp-bpf", "-y", "-s", "256", "-e", "signal=none",
            "-e", f"trace={TRACE_CALLS}", "-o"]  # fmt: skip


# -- the trace -------------------------------------------------------------------------

STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
ELIDED = re.compile(r'"\.\.\.|, \.\.\.\]')
DIRFD = re.compile(r"(AT_FDCWD|-?\d+)(?:<((?:[^>\\]|\\.)*)>)?, ")
FD = re.compile(r"^(-?\d+)<((?:[^>\\]|\\.)*)>")
ESCAPE = re.compile(rb"\\(x[0-9a-fA-F]{2}|[0-7]{1,3}|.)")
SIMPLE = {
    b"n": b"\n",
    b"t": b"\t",
    b"r": b"\r",
    b"v": b"\v",
    b"f": b"\f",
    b"a": b"\a",
    b"b": b"\b",
    b"e": b"\x1b",
}


def unescape(text):
    """A string as strace prints it (C escapes), decoded."""
    if "\\" not in text:
        return text

    def one(m):
        s = m.group(1)
        if s[:1] == b"x" and len(s) == 3:
            return bytes([int(s[1:], 16)])
        if s[:1].isdigit():
            return bytes([int(s, 8) & 0xFF])
        return SIMPLE.get(s, s)

    return os.fsdecode(ESCAPE.sub(one, os.fsencode(text)))


def clean(path):
    """PATH without "//", "/./" or a trailing "/" (".." stays: the kernel resolves it
    through links, Places.place does too)."""
    if "//" in path or "/." in path or path.endswith("/"):
        parts = [p for p in path.split("/") if p not in ("", ".")]
        path = "/" + "/".join(parts)
    return path


# Calls whose path is relative to a directory descriptor, the first argument.
AT_CALLS = {
    "openat", "openat2", "newfstatat", "fstatat64", "statx", "faccessat", "faccessat2",
    "readlinkat", "mkdirat", "mknodat", "unlinkat", "fchownat", "fchmodat", "fchmodat2",
    "utimensat", "futimesat", "execveat", "name_to_handle_at", "renameat", "renameat2",
    "linkat", "symlinkat", "getxattrat", "listxattrat", "setxattrat", "removexattrat",
}  # fmt: skip
# Calls that change what they name (made, removed, renamed onto, its data or metadata).
WRITES = {
    "mkdir", "mkdirat", "rmdir", "unlink", "unlinkat", "rename", "renameat", "renameat2",
    "link", "linkat", "symlink", "symlinkat", "truncate", "creat", "mknod", "mknodat",
    "chmod", "fchmodat", "fchmodat2", "chown", "lchown", "fchownat", "utime", "utimes",
    "utimensat", "futimesat", "setxattr", "lsetxattr", "removexattr", "lremovexattr",
    "setxattrat", "removexattrat",
}  # fmt: skip
# Calls that read what they name, not only look it up.
READS = {"execve", "execveat", "open", "openat", "openat2"}
# Calls naming two paths: (index of the source, of the target) among the strings; the
# source of a rename goes away (a write), of a link stays (a lookup).
TWO = {"rename": "w", "renameat": "w", "renameat2": "w", "link": "r", "linkat": "r"}
# A write that failed says the path was there, or that it was not.
FOUND = {"EEXIST", "ENOTEMPTY", "EISDIR", "EACCES", "EPERM", "EROFS", "EBUSY", "ETXTBSY"}
OPEN_WRITE = ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC")


class Trace:
    """What a step did, from its strace log: for each path (absolute, as named) how it
    was first met, whether it was read before it was written, whether it was written;
    the directories listed; the step's own processes; the sockets it reached and the
    ports it bound; and what the log could not say."""

    def __init__(self):
        self.first = {}  # path -> "ok" | "absent" | "made" (a write met it absent)
        self.read = set()  # paths read (opened to read, executed) before any write
        self.written = set()
        self.listed = set()  # directories read with getdents
        self.pids = set()
        self.ports = set()
        # (family, address, port, ok, errno, the program's arguments) of each connect.
        self.reached = []
        self.datagram = set()  # its sockets that send single messages (UDP), by inode
        self.handles = {}  # (pid, descriptor) -> the path opened (O_PATH) to be named by it
        self.routed = set()  # the address families whose routes it asked for (_socket)
        self.problems = []
        self.argv = {}  # pid -> the arguments of the program it runs
        self.cwd = {}  # pid -> the directory that program started in
        # A path in a git directory -> each program that asked for it: (arguments, directory).
        self.readers = {}
        self.links = {}  # a link the step made -> where it leads
        self.imports = set()  # (pid, descriptor) of a directory Python's import lists (by_name)
        self.imported = set()  # those directories

    def look(self, path, ok, read=False, through=0):
        if path not in self.first:
            self.first[path] = "ok" if ok else "absent"
        if read and ok and path not in self.written:
            self.read.add(path)
        if path in self.links and through < 8:  # a link of its own, no input, to what may be one
            self.look(self.links[path], ok, read, through + 1)

    def write(self, path, ok, errno):
        if ok:
            if path not in self.first:
                self.first[path] = "made"
            self.written.add(path)
        elif errno in FOUND:
            self.look(path, True)
        elif errno in ("ENOENT", "ENOTDIR"):
            self.look(path, False)


def _join(base, path):
    if path.startswith("/"):
        return clean(path)
    if base is None:
        return None
    return clean(base + "/" + path)


# Calls that move a process's working directory or start one: never skipped as repeats.
MOVES = ("chdir", "fchdir", "clone", "clone3", "fork", "vfork")


def parse(lines):
    """A Trace of `strace -f -y` output LINES."""
    t = Trace()
    cwd = {}  # pid -> its working directory, as last seen
    parent = {}  # pid -> the process that started it
    pending = {}  # pid -> the first half of a call left unfinished
    waiting = {}  # pid -> calls naming a relative path before its directory was known
    seen = set()  # calls met before that name only absolute or decorated paths
    for raw in lines:
        space = raw.find(" ")
        if space < 0 or not raw[:space].isdigit():
            continue
        pid = int(raw[:space])
        text = raw[space:].strip()
        if text.endswith("<unfinished ...>"):
            pending[pid] = text[: -len("<unfinished ...>")].rstrip()
            continue
        if text.startswith("<... "):
            head = pending.pop(pid, None)
            if head is None:
                t.problems.append(f"a resumed call never begun: {text[:100]}")
                continue
            text = head + text.split(" resumed>", 1)[1]
        if text in seen and t.cwd.get(pid, "") is not None:
            # The same call again, on the same paths: it says nothing new (what a path
            # was first, and whether it was read before written, are both settled).
            continue
        if text.startswith(("+++", "---")) or text.endswith("<detached ...>"):
            continue  # a signal, an end; a process the step left behind, which outlived it
        t.pids.add(pid)
        open_paren = text.find("(")
        result_at = text.rfind(" = ")
        close = result_at
        while close > 0 and text[close - 1] == " ":
            close -= 1
        if open_paren < 0 or result_at < 0 or text[close - 1] != ")":
            if text.endswith(" = ?") or "= ? <unavailable>" in text:
                continue  # the process ended inside the call
            t.problems.append(f"an unread trace line: {text[:120]}")
            continue
        name, args, result = text[:open_paren], text[open_paren + 1 : close - 1], text[result_at + 3 :]
        # Not a program started (its arguments are kept for its process) nor what is git's (who
        # asked decides what of it counts: git_questions, index_kinds, head_kind).
        if (
            name not in MOVES
            and name != "execve"
            and "/.git" not in args
            and "O_PATH" not in args
            and '/."' not in args
            and (args.startswith(('"/', "AT_FDCWD<")) or (args[:1].isdigit() and "<" in args[:12]))
        ):
            seen.add(text)
        ret, _, rest = result.partition(" ")
        ret_path = None
        if "<" in ret:
            ret, _, ret_path = ret.partition("<")
            ret_path = unescape(ret_path[:-1]) if ret_path.endswith(">") else None
        ok = ret != "?" and not ret.startswith("-")
        errno = rest.split(" ", 1)[0] if not ok and rest else None
        _call(t, pid, name, args, ok, ret, ret_path, errno, cwd, parent, waiting)
    for pid, calls in waiting.items():
        if calls:
            t.problems.append(f"a relative path from a directory the trace does not show (process {pid})")
    return t


def _base(pid, cwd, parent):
    seen = set()
    while pid is not None and pid not in seen:
        if pid in cwd:
            return cwd[pid]
        seen.add(pid)
        pid = parent.get(pid)
    return None


def _call(t, pid, name, args, ok, ret, ret_path, errno, cwd, parent, waiting):
    if name in ("clone", "clone3", "fork", "vfork"):
        if ok and ret.isdigit():
            child = int(ret)
            parent[child] = pid
            here = _base(pid, cwd, parent)
            if here is not None and child not in cwd:
                cwd[child] = here
            for call in waiting.pop(child, []):
                _call(t, child, *call, cwd, parent, waiting)
        return
    if name in ("getdents", "getdents64", "fchdir"):
        fd = FD.match(args)
        if fd and ok:
            path = clean(unescape(fd.group(2)))
            if name == "fchdir":
                cwd[pid] = path
            else:
                (t.imported if (pid, fd.group(1)) in t.imports else t.listed).add(path)
                t.look(path, True)
        return
    if name == "socket":
        if ok and "SOCK_DGRAM" in args and ret_path:
            t.datagram.add(ret_path)
        return
    if name in ("connect", "bind", "getsockname"):
        leader, seen = pid, set()
        while leader not in t.argv and leader in parent and leader not in seen:
            seen.add(leader)  # a thread, or a child that runs no program of its own
            leader = parent[leader]
        _socket(t, pid, name, args, ok, errno, t.argv.get(leader))
        return
    # Each path named, with the directory it is relative to: (directory, string).
    named = []
    if name in AT_CALLS:
        found = list(STRING.finditer(args))
        # The strings that are paths, each after its directory: both of a rename or a
        # link, the last of symlinkat (its first is the link's text), else the first
        # (readlinkat's second is what the link holds).
        if name in TWO:
            found = [found[0], found[-1]] if len(found) >= 2 else []
        else:
            found = found[-1:] if name == "symlinkat" else found[:1]
        for m in found:
            d = None
            for d in DIRFD.finditer(args, 0, m.start()):
                pass
            if d is None or d.end() != m.start():
                t.problems.append(f"{name} with no directory for its path: {args[:100]}")
                return
            base = unescape(d.group(2)) if d.group(2) is not None else None
            if d.group(1) == "AT_FDCWD":
                if base is not None:
                    cwd[pid] = clean(base)
                    # A program whose start is logged before the call that started its
                    # process returned: the loader's first look says where it began.
                    if pid in t.cwd and t.cwd[pid] is None:
                        t.cwd[pid] = cwd[pid]
                else:
                    base = _base(pid, cwd, parent)
            named.append((base, unescape(m.group(1))))
    else:
        strings = [unescape(s) for s in STRING.findall(args)]
        if name == "execve":
            if ok:
                # "...": strace left out arguments, or the end of one.
                t.argv[pid] = strings[1:] + (["..."] if ELIDED.search(args) else [])
                t.cwd[pid] = _base(pid, cwd, parent)
                for path in told(strings[1:]):
                    t.look(path, True, read=True)
            strings = strings[:1]
        elif name == "symlink":
            strings = strings[1:2]
        elif name not in TWO:
            strings = strings[:1]
        here = _base(pid, cwd, parent)
        named = [(here, s) for s in strings]
    if not named:
        return
    if (
        name in ("statx", "newfstatat", "fstatat64", "faccessat2", "fchownat", "utimensat")
        and named[0][1] == ""
    ):
        return  # the descriptor itself (AT_EMPTY_PATH), opened before
    paths = [_join(base, s) for base, s in named]
    if any(p is None for p in paths):
        waiting.setdefault(pid, []).append((name, args, ok, ret, ret_path, errno))
        return
    if name == "chdir":
        if ok:
            cwd[pid] = paths[0]
        else:
            t.look(paths[0], False)
        return
    for path in paths:
        if "/.git" in path:
            t.readers.setdefault(path, set()).add((tuple(t.argv.get(pid) or ()), t.cwd.get(pid)))
    if name in ("symlink", "symlinkat") and ok:
        leads = unescape(STRING.search(args).group(1))
        t.links[paths[0]] = _join(paths[0].rpartition("/")[0], leads)
    if name in ("open", "openat", "openat2", "creat"):
        t.imports.discard((pid, ret))
        write = name == "creat" or any(f in args for f in OPEN_WRITE)
        if not write:
            if ok and named[0][1].endswith("/.") and "O_DIRECTORY" in args:
                t.imports.add((pid, ret))
            t.look(paths[0], ok or errno not in ("ENOENT", "ENOTDIR"), read=True)
            if ok and ret_path and "O_PATH" in args:
                t.handles[pid, ret] = clean(ret_path)
            if ok and ret_path and ret_path != paths[0] and ret_path.startswith("/"):  # not pipe:[7]
                t.look(clean(ret_path), True, read=True)  # where the links led
            return
        if (
            ok
            and paths[0] not in t.first
            and "O_EXCL" not in args
            and "O_TRUNC" not in args
            and "O_RDWR" in args
        ):
            # Opened to read and write, maybe made now: what it held may have been read.
            t.first[paths[0]] = "ok"
            t.read.add(paths[0])
        t.write(paths[0], ok, errno)
        return
    if name in TWO:
        source, target = paths[0], paths[-1]
        if TWO[name] == "w":
            t.write(source, ok, errno)
        else:
            t.look(source, ok or errno not in ("ENOENT", "ENOTDIR"), read=True)  # by another name
        t.write(target, ok, errno)
        return
    if name in WRITES:
        t.write(paths[0], ok, errno)
        return
    t.look(paths[0], ok or errno not in ("ENOENT", "ENOTDIR"), read=name in READS)


SOCKADDR = re.compile(
    r'sa_family=(AF_[A-Z0-9]+)(?:, sun_path=(@?)"((?:[^"\\]|\\.)*)")?'
    r'(?:, sin6?_port=htons\((\d+)\))?(?:.*?(?:inet_addr\("([^"]+)"\)|inet_pton\(AF_INET6, "([^"]+)"))?'
)


NO_ROUTE = ("ENETUNREACH", "EADDRNOTAVAIL")
# The host's addresses and routes as the kernel shows them, without the counters of
# /proc/net/route and ipv6_route.
ROUTES = {"AF_INET": "/proc/net/fib_trie", "AF_INET6": "/proc/net/if_inet6"}
# What a program tells of the host that no file it opens shows (it asks the kernel by a
# system call or a netlink socket): the file that holds the same.
NAME = "/proc/sys/kernel/hostname"
TELLS = {
    "hostname": [NAME], "hostnamectl": [NAME], "uname": [NAME], "ifconfig": list(ROUTES.values()),
    "ip": list(ROUTES.values()), "ss": list(ROUTES.values()), "nft": list(ROUTES.values()),
}  # fmt: skip
UNAME_NAME = re.compile(r"-\w*[an]|--(all|nodename)$")


def told(argv):
    """The files that hold what the program started with ARGV asks the kernel of the host."""
    name = os.path.basename(argv[0]) if argv else ""
    if name == "uname" and not any(UNAME_NAME.match(a) for a in argv[1:]):
        return []  # the kernel's release: every step's (host_key)
    if name == "ip" and list(argv[1:]) == ["link"]:
        return []  # Python's uuid, for a hardware address to make names nobody else has
    return TELLS.get(name, [])


HANDLE = re.compile(r"^/proc/self/fd/(\d+)(?=/|$)")


def _socket(t, pid, name, args, ok, errno, argv):
    m = SOCKADDR.search(args)
    if not m:
        return
    family, abstract, path, port, v4, v6 = m.groups()
    if name in ("bind", "getsockname"):
        if port and ok:
            t.ports.add(int(port))
        return
    argv = tuple(argv or ())
    if family == "AF_UNIX":
        path = unescape(path or "")
        # A socket named through a descriptor of its own or its directory's, the name being
        # too long.
        path = HANDLE.sub(lambda h: t.handles.get((pid, h[1]), h[0]), path)
        t.reached.append(("unix", (abstract or "") + path, None, ok, errno, argv))
    elif family in ("AF_INET", "AF_INET6"):
        fd = FD.match(args)
        datagram = bool(fd) and fd.group(2) in t.datagram
        if (port == "0" or datagram and (v4 or v6) in ("0.0.0.0", "::")) and (ok or errno in NO_ROUTE):
            # getaddrinfo(3) orders a name's addresses by the source address the kernel would
            # use for each: it connects a datagram socket to it, which sends nothing and
            # reads the host's addresses and routes.
            t.routed.add(family)
        else:
            t.reached.append(("udp" if datagram else "tcp", v4 or v6 or "", int(port or 0), ok, errno, argv))
    elif family not in ("AF_NETLINK", "AF_UNSPEC"):
        t.reached.append((family, "", None, ok, errno, argv))


# -- what each input is now --------------------------------------------------------------


def _git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, check=check).stdout


def _sha(data):
    return hashlib.sha256(data).hexdigest()[:32]


def _checked_out(path):
    """The commit the submodule checkout at PATH holds, or None when it holds anything else
    (a change, an untracked file) or is none."""
    if not os.path.exists(os.path.join(path, ".git")):
        return None
    git = ("--no-optional-locks", "-C", path)
    changed = subprocess.run(["git", *git, "status", "--porcelain"], capture_output=True, check=False)
    head = subprocess.run(
        ["git", *git, "rev-parse", "HEAD"], capture_output=True, text=True, errors="replace", check=False
    )
    return None if changed.returncode or changed.stdout or head.returncode else head.stdout.strip()


class Places:
    """Where a run's paths belong: the checked tree, the site configs, the git
    directories, the run's own scratch, the tools' caches; and the tree as the index
    holds it."""

    def __init__(
        self, tree, logs, configs, cache_dirs, gitdirs, index, gitlinks, untracked, index_raw="", at=0,
        commits=None, index_copy=None, known=None,
    ):  # fmt: skip
        self.tree = tree
        # The file that says what the passes' inputs outside the tree held as the run began.
        self.known = known
        self._known = None
        self.index_copy = index_copy  # the tree's index file as the run began, copied
        self.index_raw = index_raw  # git ls-files -s of the tree, hashed: what record compares
        self.at = at  # when the tree's state was taken (ns)
        self.logs = logs
        self.configs = configs  # label -> real path
        self.cache_dirs = cache_dirs
        self.gitdirs = gitdirs  # [(label, path)], longest first
        self.index = index  # relative path -> blob id ("-" when deleted in the worktree)
        self.gitlinks = set(gitlinks)
        self.commits = commits or {}  # submodule -> the commit its checkout holds, unchanged
        self.untracked = set(untracked)
        self.scratch = os.path.realpath(cache_dir().parent)
        # The Python environment under each name a step meets it by: the tree's .venv and
        # the one uv was told to use.
        named = os.environ.get("UV_PROJECT_ENVIRONMENT")
        self.venvs = [p for p in (os.path.join(tree, ".venv"), named and os.path.abspath(named)) if p]
        self.venv = next((os.path.realpath(p) for p in self.venvs if os.path.isdir(p)), None)
        self.dirs = set()
        for rel in self.index:
            parts = rel.split("/")
            for i in range(1, len(parts)):
                self.dirs.add("/".join(parts[:i]))
        self.children = {}
        for rel in list(self.index) + list(self.untracked):
            head, _, name = rel.rpartition("/")
            self.children.setdefault(head, set()).add(name)
        for d in self.dirs:
            head, _, name = d.rpartition("/")
            self.children.setdefault(head, set()).add(name)
        self.memo = {}
        self.wrappers = wrappers()
        self.numbered = _numbered_mounts()

    @classmethod
    def of(cls, tree, logs):
        tree = os.path.realpath(tree)
        configs = {}
        named = os.environ.get("DEEPOPS_CONFIG_DIR")
        if named and named != "none" and os.path.isdir(named):
            configs["E"] = os.path.realpath(named)
        if os.path.isdir(os.path.join(tree, "config")):
            configs.setdefault("K", os.path.realpath(os.path.join(tree, "config")))
            if configs.get("E") == configs["K"]:
                del configs["K"]
        caches = [os.path.realpath(os.environ[n]) for n in CACHE_DIRS if os.environ.get(n)]
        gitdirs = []
        for label, top in [("T", tree)] + [(k, v) for k, v in configs.items()]:
            out = _git(
                top,
                "rev-parse",
                "--path-format=absolute",
                "--git-dir",
                "--git-common-dir",
                "--show-toplevel",
                check=False,
            )
            parts = os.fsdecode(out).split("\n")
            if len(parts) >= 3 and parts[2] and os.path.realpath(parts[2]) == top:
                gitdirs.append(("G" + label, os.path.realpath(parts[0])))
                if os.path.realpath(parts[1]) != os.path.realpath(parts[0]):
                    gitdirs.append(("G" + label + "C", os.path.realpath(parts[1])))
        gitdirs.sort(key=lambda lp: -len(lp[1]))
        at = time.time_ns()
        index, gitlinks = {}, []
        listing = _git(tree, "ls-files", "-s", "-z")
        for entry in listing.split(b"\0"):
            if not entry:
                continue
            meta, _, path = entry.partition(b"\t")
            mode, blob, _stage = meta.split(b" ")
            rel = os.fsdecode(path)
            if mode == b"160000":
                gitlinks.append(rel)
            index[rel] = f"{mode.decode()}:{blob.decode()}"  # the mode: a script's x bit
        # A tracked file that differs in the worktree (a full check of a working tree):
        # by what is there. A submodule is judged where it is (gitlinks); a hook's tree
        # has a link to the clone's in its place.
        changed = [
            os.fsdecode(p)
            for p in _git(tree, "diff-files", "--name-only", "-z").split(b"\0")
            if p and os.fsdecode(p) not in gitlinks
        ]
        present = []
        for p in changed:
            full = os.path.join(tree, p)
            if os.path.islink(full):
                index[p] = "120000:L:" + os.readlink(full)
            elif os.path.isfile(full):
                present.append(p)
            else:
                index[p] = "-" if not os.path.lexists(full) else _meta(full)
        if present:
            done = subprocess.run(
                ["git", "-C", tree, "hash-object", "--no-filters", "--stdin-paths"],
                input=b"\n".join(os.fsencode(p) for p in present), capture_output=True, check=True,
            )  # fmt: skip
            for p, blob in zip(present, done.stdout.decode().split()):
                mode = "100755" if os.access(os.path.join(tree, p), os.X_OK) else "100644"
                index[p] = f"{mode}:{blob}"
        untracked = [
            os.fsdecode(p).rstrip("/")
            for p in _git(tree, "ls-files", "-z", "--others", "--directory").split(b"\0")
            if p and not CACHE_PART.search("/" + os.fsdecode(p))
        ]
        return cls(
            tree,
            os.path.realpath(logs),
            configs,
            caches,
            gitdirs,
            index,
            gitlinks,
            untracked,
            _sha(listing),
            at,
            {rel: commit for rel in gitlinks if (commit := _checked_out(os.path.join(tree, rel)))},
        )

    def to_json(self):
        return {
            "tree": self.tree, "logs": self.logs, "configs": self.configs, "cache_dirs": self.cache_dirs,
            "gitdirs": self.gitdirs, "index": self.index, "gitlinks": sorted(self.gitlinks),
            "untracked": sorted(self.untracked), "index_raw": self.index_raw, "at": self.at,
            "commits": self.commits, "index_copy": self.index_copy, "known": self.known,
        }  # fmt: skip

    @classmethod
    def from_json(cls, d):
        return cls(d["tree"], d["logs"], d["configs"], d["cache_dirs"], [tuple(x) for x in d["gitdirs"]],
                   d["index"], d["gitlinks"], d["untracked"], d.get("index_raw", ""), d.get("at", 0), d.get("commits"), d.get("index_copy"), d.get("known"))  # fmt: skip

    def before(self, label, rest, kind):
        """What an input outside the tree held as the run began, or None when no pass named it."""
        if self._known is None:
            self._known = {}
            if self.known and os.path.exists(self.known):
                self._known = {tuple(k): v for k, v in _load(Path(self.known).read_bytes())}
        return self._known.get((label, rest, kind))

    # Where a path is.
    def place(self, path):
        """(label, rest) of an absolute path, or None when it is no input (the run's
        own scratch, a tool's cache, a device, the step's own processes, git's
        content-addressed objects, a directory every run has)."""
        if "/.." in path:
            path = os.path.realpath(path)  # ".." goes up from where links led, as the kernel's
        if CACHE_PART.search(path) or path.endswith((".pyc", ".pyo")):
            return None
        if path.startswith("/dev/") or path == "/dev" or HOST_CACHES.match(path):
            return None
        if _under(path, self.logs):
            return None
        if any(_under(path, d) for d in self.wrappers):
            return None  # what it stands for is met as it runs it
        for c in self.cache_dirs:
            if _under(path, c):
                return None
        if path.startswith(("/proc/", "/sys/")) or path in ("/proc", "/sys"):
            parts = path.split("/")
            if len(parts) > 2 and (
                parts[2] in ("self", "thread-self") or (parts[2].isdigit() and int(parts[2]) in self._pids)
            ):
                if len(parts) > 3 and parts[3] in HOST_PROC:  # the host's, seen through the process
                    path = "/".join(["", "proc", "self", *parts[3:]])
                else:
                    return None  # the step's own processes
            if PROC_LIVE.match(path):
                return None
            above, _, name = path.rpartition("/")
            if name in CPU_QUOTA and _under(OWN_CGROUP, above):
                return None
            if _under(path, OWN_CGROUP):
                path = OWN + path[len(OWN_CGROUP) :]
            return ("P", path)
        for label, top in self.gitdirs:
            if _under(path, top):
                rest = path[len(top) + 1 :]
                parts = rest.split("/")
                # What the checks keep there goes by its digest too: this store, the images.
                if "objects" in parts or parts[-1] in ("gitdir", "commondir") or parts[0] in KEPT_THERE:
                    return None
                if parts[0] == "modules" and self.gitlinks == set(self.commits):
                    return None  # the submodules', judged by their commits
                return (label, rest)
        for label, top in self.configs.items():
            if path == os.path.join(top, ".git"):
                return None  # a worktree's pointer to its git directory
            if _under(path, top):
                return (label, path[len(top) + 1 :])
        # The tree's config/, a link to one of them, by the same names as that one.
        link = os.path.join(self.tree, "config")
        if path != link and _under(path, link):
            for label, top in self.configs.items():
                if os.path.realpath(link) == top:
                    return (label, path[len(link) + 1 :])
        # In it, one place by any name; whether the tree itself has a .venv is the tree's.
        if self.venv and path != os.path.join(self.tree, ".venv"):
            for top in (*self.venvs, self.venv):
                if _under(path, top):
                    return ("V", path[len(top) + 1 :])
        if _under(path, self.tree):
            rest = path[len(self.tree) + 1 :]
            if rest == ".git" or rest.startswith(".git/"):
                return None  # a worktree's pointer to its git directory
            return ("T", rest)
        # The scratch root: other runs' directories, the check slots, this cache, the
        # tools' caches (scratch.sh local_caches). A step's own scratch is the run's.
        if self.scratch and _under(path, self.scratch):
            return None
        if any(_under(path, top) for top in self.numbered) or CONTAINER_MOUNTS.match(
            os.fsencode(path) + b"/"
        ):
            return None  # what a step meets as it looks at each mount
        # A directory above the tree, the scratch or a config: there by construction.
        for top in [self.tree, self.logs, *self.configs.values()]:
            if _under(top, path):
                return None
        return ("O", path)

    _pids = frozenset()

    # What a place holds now.
    def state(self, label, rest, kind):
        key = (label, rest, kind)
        if key not in self.memo:
            self.memo[key] = self._state(label, rest, kind)
        return self.memo[key]

    def _state(self, label, rest, kind):
        if kind == "a":
            return self._answer(*json.loads(rest))
        if kind == "e":
            return self._there(label, rest)
        if label == "T":
            return self._tree(rest, kind)
        if label in self.configs:
            return _content(os.path.join(self.configs[label], rest), kind)
        if label.startswith("G"):
            top = dict(self.gitdirs).get(label)
            if top is None:
                return "?"
            if rest == "index":
                return self._index(label, kind)
            if kind == "v":
                return _head(os.path.join(top, rest))
            if rest == "config" and kind == "s":
                return _git_config(os.path.join(top, rest))
            return _content(os.path.join(top, rest), kind)
        if label == "V":
            if not rest and kind == "s":
                return "d"  # the environment itself: what is read in it counts
            full = os.path.join(self.venv, rest) if self.venv else rest
            return _content(full, kind) if kind == "l" else _meta(full)
        if label == "N":
            return _port(*rest.split(" "))
        if label == "S":
            return _service(*json.loads(rest))
        if label == "P":
            if rest == "/proc" and kind == "l":
                return "n:"  # the processes of the moment
            if kind == "r":
                return _routes(rest)
            return _content(OWN_CGROUP + rest[len(OWN) :] if _under(rest, OWN) else rest, kind)
        if kind == "l":
            return _content(rest, kind)
        return _meta(rest)

    def _answer(self, where, words):
        """What git says now to WORDS, asked in the directory WHERE: of the tree, or a whole path."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
        if self.index_copy and not os.path.isabs(where):
            env["GIT_INDEX_FILE"] = self.index_copy
        words = [w.replace(TREE, self.tree) for w in words]
        try:
            done = subprocess.run(
                ["git", "--no-optional-locks", *words], cwd=os.path.join(self.tree, where), env=env,
                stdin=subprocess.DEVNULL, capture_output=True, check=False,
            )  # fmt: skip
        except OSError:  # the directory is gone
            return "a:-"
        said = done.stdout.replace(os.fsencode(self.tree), TREE.encode())
        return f"a:{done.returncode}:{_sha(said)}"

    def _there(self, label, rest):
        """What a look at a path says: nothing there, what kind of thing and its mode."""
        if label == "T" and not self._outside_index(rest):
            entry = self.index.get(rest)
            if entry and entry[:6] in ("100644", "100755"):
                return "e:" + entry[:6]
            return self._tree(rest, "s")  # a link by where it leads
        if _under(rest, OWN):
            rest = OWN_CGROUP + rest[len(OWN) :]
        full = {"T": self.tree, "O": "", "P": ""}.get(label, self.configs.get(label, ""))
        full = os.path.join(full, rest) if full else rest
        if label == "T" and self._tree(rest, "s").startswith(("m:", "L:", "-")):
            return self._tree(rest, "s")
        try:
            st = os.lstat(full)
        except OSError:
            return "-"
        if stat.S_ISLNK(st.st_mode):
            return "L:" + _leads(full) + ("" if os.path.exists(full) else "|-")
        if stat.S_ISDIR(st.st_mode):
            return "d"
        return f"e:{st.st_mode:o}:{st.st_uid}:{st.st_gid}:{'some' if st.st_size else 'empty'}"

    def modules(self, where, name):
        """What of the tree's directory WHERE Python could import as NAME, or (.dist-info) would
        take for an installed package's metadata."""
        if name == ".dist-info":
            return sorted(n for n in self.children.get(where, ()) if n.lower().endswith(PACKAGES))
        return sorted(
            n
            for n in self.children.get(where, ())
            if n == name or n.partition(".")[0] == name and n.endswith(MODULES)
        )

    def _tree(self, rel, kind):
        if kind == "m":
            where, _, name = rel.rpartition("/")
            return "i:" + "/".join(self.modules(where, name[len(IMPORT) :]))
        full = os.path.join(self.tree, rel)
        for top, commit in self.commits.items():
            if _under(rel, top):
                # Each checkout of it has files of its own times, and a hook's tree has a
                # link to the clone's: the same commit holds the same.
                return "m:" + commit if os.path.lexists(full) else "-"
        if self._outside_index(rel):
            # Untracked (what stood there when the run began, or nothing) or a submodule's.
            if (
                rel in self.untracked
                or rel in self.gitlinks
                or self._under_any(rel, self.untracked)
                or self._under_any(rel, self.gitlinks)
            ):
                if os.path.islink(full):
                    # A link to the site config: a hook's leads to a throwaway checkout.
                    to = os.path.realpath(full)
                    for label, top in self.configs.items():
                        if to == top:
                            return f"L:<{label}>"
                    # Where it leads, not its text: a hook's tree links to the
                    # checkout's own link to the clone's collections.
                    if os.path.exists(full):
                        return f"L:{to}|" + (_content(to, kind) if kind == "l" else _meta(to))
                return _content(full, kind) if kind == "l" else _meta(full)
            return "-"
        if kind == "t":  # a directory with all in it, which a container was given
            inside = [(k, v) for k, v in sorted(self.index.items()) if _under(k, rel)]
            return "t:" + _sha(json.dumps(inside).encode())
        if rel in self.index:
            return "b:" + self.index[rel]
        if kind == "l":  # a directory of the tree: its names, tracked and untracked
            names = sorted(n for n in self.children.get(rel, ()) if n not in CACHE_NAMES)
            return "n:" + _sha("\0".join(names).encode()) if os.path.isdir(full) else "-"
        return "d" if os.path.isdir(full) else "-"

    def _outside_index(self, rel):
        """Whether REL is no tracked file nor a directory of tracked files."""
        if rel in self.gitlinks or self._under_any(rel, self.gitlinks):
            return True
        return rel not in self.index and rel not in self.dirs and rel != ""

    @staticmethod
    def _under_any(rel, tops):
        parts = rel.split("/")
        return any("/".join(parts[:i]) in tops for i in range(1, len(parts)))

    def listed(self, kind, index=None):
        """What git answers now to the listing KIND (_listing), from INDEX, by default the
        copy of the tree's index the run began with; None when it cannot."""
        place, specs = json.loads(kind[1:])
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
        env["GIT_INDEX_FILE"] = index or self.index_copy or os.path.join(dict(self.gitdirs)["GT"], "index")
        done = subprocess.run(
            ["git", "ls-files", "-z", "--full-name", "--", *specs],
            cwd=os.path.join(self.tree, place), env=env, capture_output=True, check=False,
        )  # fmt: skip
        return None if done.returncode else done.stdout

    def _index(self, label, kind="s"):
        if label in ("GT", "GTC"):
            if kind.startswith("q"):  # the names a git ls-files listed (_listing)
                names = self.listed(kind)
                return "?" if names is None else "i:" + _sha(names)
            if kind == "n":  # its names alone (index_kinds)
                return "i:" + _sha("\0".join(sorted(self.index)).encode())
            return "i:" + _sha("\0".join(f"{k}={v}" for k, v in sorted(self.index.items())).encode())
        top = self.configs.get(label[1:2])
        if top is None:
            return "?"
        return "i:" + _sha(_git(top, "ls-files", "-s", "-z", check=False))


# What a branch follows is written in git's config each time one is made: no step's input,
# for the branch checked out is none.
BRANCHES = re.compile(rb'^\[branch "[^\n]*\n(?:[ \t][^\n]*\n?)*', re.M)


def _git_config(path):
    try:
        with open(path, "rb") as f:
            return "c:" + _sha(BRANCHES.sub(b"", f.read()))
    except OSError:
        return "-"


# What git accepts as a repository's HEAD (setup.c, validate_headref).
VALID_HEAD = re.compile(rb"ref:\s*refs/|[0-9a-f]{40}")


def _head(path):
    """Whether the git HEAD at PATH is one that makes its directory a repository."""
    try:
        with open(path, "rb") as f:
            return "v:" + ("yes" if VALID_HEAD.match(f.read()) else "no")
    except OSError:
        return "-"


def _under(path, top):
    return path == top or path.startswith(top.rstrip("/") + "/")


def _content(path, kind):
    try:
        st = os.lstat(path)
    except OSError:
        return "-"
    if stat.S_ISLNK(st.st_mode):
        try:
            return "L:" + os.readlink(path) + ("" if os.path.exists(path) else "|-")
        except OSError:
            return "?"
    if stat.S_ISDIR(st.st_mode):
        if kind == "l":
            try:
                return names_state(os.listdir(path))
            except OSError:
                return "?"
        return "d"
    if stat.S_ISREG(st.st_mode) or path.startswith(("/proc/", "/sys/")):
        return _read(path)
    return "t:%o" % stat.S_IFMT(st.st_mode)


# Mounts that come and go with containers and login sessions: not the host's mount table
# as a step sees it (every program linked with libselinux reads the table at its start,
# looking for selinuxfs, and a container starting beside the check changed it).
CONTAINER_MOUNTS = re.compile(
    rb"^(/var/lib/docker/|/var/lib/containers/|/run/docker/|/run/containerd/|(/var)?/run/netns/|(/var)?/run/docker/netns/"
    rb"|/run/credentials/|/var/lib/kubelet/)"
)
VOLATILE_MOUNTS = re.compile(
    CONTAINER_MOUNTS.pattern
    + rb"|^(/[^/]+)+/\d+/"  # named by a number: a person's (/run/user), a batch job's own (slurmd's private /tmp)
)


# Of a mount's options, what the kernel or systemd worked out at the boot.
COUNTED = re.compile(rb"\b(nr_inodes|size|pipe_ino|fd|pgrp)=\w+,?")
# Of the directory a mount shows (mountinfo), a part named by a number: a batch job's own.
NUMBERED = re.compile(rb"(/\.?)\d+(?=/|$)")


def _numbered_mounts():
    """The mounted directories named by a number (VOLATILE_MOUNTS): another job's or another
    person's, which a step meets as it looks at each mount."""
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="surrogateescape") as f:
            points = [line.split(" ")[1] for line in f]
    except (OSError, IndexError):
        return []
    return [p for p in points if re.search(r"/\d+(/|$)", p) and not p.startswith(("/proc", "/sys"))]


# What the kernel counts and which processes run: never the same twice, and nothing a result
# may depend on. What PID 1 is, the host is.
PROC_LIVE = re.compile(
    r"^/proc/(uptime|stat|loadavg|vmstat|diskstats|interrupts|softirqs|schedstat|zoneinfo|buddyinfo"
    r"|slabinfo|locks|pressure|sys/fs/(file|inode|dentry)-\w+|sys/kernel/random/(uuid|boot_id|entropy_avail)"
    r"|(self/)?net/(dev|snmp6?|netstat|sockstat6?|tcp6?|udp6?|unix|nf_conntrack)|(?!1(/(comm|cmdline|cgroup|environ|exe|root))?$)\d+)(/|$)"
)
# Of a file that tells both, the lines that tell the host and not the moment.
PROC_STEADY = {
    "/proc/meminfo": re.compile(rb"^(MemTotal|SwapTotal|Hugepagesize):"),  # to the GiB (_read)
    "/proc/cpuinfo": re.compile(rb"^(?!cpu MHz|bogomips)"),
}
# The control group this run is in (cgroups(7), version 2): a login session's is named by the
# session, and every Python step reads it for the CPUs it may use.
OWN = "/sys/fs/cgroup/<this run's>"
# How many CPUs that group and those above it may use, which every program with threads of
# its own asks as it starts (Rust's and Go's runtimes): a run's share of a host, no input.
CPU_QUOTA = ("cpu.max", "cgroup.controllers", "cpu.cfs_quota_us", "cpu.cfs_period_us")


def _own_cgroup():
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as f:
            own = [line.rstrip("\n")[3:] for line in f if line.startswith("0::/")]
    except OSError:
        own = []
    return "/sys/fs/cgroup" + own[0] if own and own[0] != "/" else OWN


OWN_CGROUP = _own_cgroup()
MOUNT_TABLES = re.compile(r"^/proc/(self|\d+)/(mounts|mountinfo)$|^/proc/mounts$")


def _routes(path):
    """Whether the host has an address of its own (not loopback, not of one link alone) in
    the family whose file in ROUTES is PATH: what orders the addresses of a name."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except OSError:
        return "-"
    if path == ROUTES["AF_INET6"]:  # address, index, prefix length, scope, flags, name
        return "r:" + ("yes" if any(line.split()[3:4] == ["00"] for line in lines) else "no")
    local = [lines[i - 1].split()[-1] for i, line in enumerate(lines) if "/32 host LOCAL" in line]
    return "r:" + ("yes" if any(not a.startswith("127.") for a in local) else "no")


def _read(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return "?"
    if MOUNT_TABLES.match(os.path.realpath(path)) or MOUNT_TABLES.match(path):
        info = "mountinfo" in path
        kept = []
        for line in data.split(b"\n"):
            fields = line.split(b" ")
            if len(fields) < 2:
                continue
            point = fields[4] if info and len(fields) > 4 else fields[1]
            if VOLATILE_MOUNTS.match(point + b"/"):
                continue
            if info:  # less the mount's and its parent's ids, and an unnamed device's number
                fields = [
                    NUMBERED.sub(rb"\1<n>", f)
                    for f in (fields[2] if fields[2][:2] != b"0:" else b"0:", *fields[3:])
                ]
            kept.append(COUNTED.sub(b"", b" ".join(fields)))
        data = b"\n".join(sorted(kept))  # shared disks mount in any order
    elif path in PROC_STEADY:
        data = b"\n".join(line for line in data.split(b"\n") if PROC_STEADY[path].match(line))
        # Hosts of one make have a few kilobytes more or less, as the kernel took its own.
        data = re.sub(rb"(\d{6,}) kB", lambda m: b"%d GiB" % round(int(m[1]) / (1 << 20)), data)
    elif path == "/proc/self/cgroup":
        data = data.replace(OWN_CGROUP.removeprefix("/sys/fs/cgroup").encode(), b"<this run's>")
    return "c:" + _sha(data)


# File systems every host of a clone sees alike: a file there is one inode, one
# modification time. On any other a file is each host's own, though its content is not.
SHARED_FS = re.compile(r"^(nfs4?|cifs|smb3|lustre|beegfs|ceph|gpfs|afs|9p|fuse\..*)$")


def _shared_devices():
    """The device numbers of the shared file systems mounted here (proc(5), mountinfo)."""
    found = set()
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                fields = line.split(" ")
                if SHARED_FS.match(fields[fields.index("-") + 1]):
                    major, _, minor = fields[2].partition(":")
                    found.add(os.makedev(int(major), int(minor)))
    except (OSError, ValueError, IndexError):
        pass
    return found


class Digests:
    """The content of this host's own files, hashed once for each state of a file (its
    inode, size, modification and change times): kept on the scratch root, for the runs
    of this host."""

    def __init__(self):
        self.shared = _shared_devices()
        self.new = {}
        self.memo = {}
        self.db = None

    def _open(self):
        if self.db is None:
            root = cache_dir()
            _private(root.parent)
            _private(root)
            self.db = sqlite3.connect(root / "digests.db", timeout=30)
            self.db.execute("CREATE TABLE IF NOT EXISTS files (file TEXT PRIMARY KEY, digest TEXT)")
        return self.db

    def of(self, path, st):
        file = f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
        if file not in self.memo:
            try:
                row = self._open().execute("SELECT digest FROM files WHERE file = ?", (file,)).fetchone()
            except (OSError, sqlite3.Error):
                row = None
            self.memo[file] = row[0] if row else self._hash(path, file)
        return self.memo[file]

    def _hash(self, path, file):
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as f:
                while block := f.read(1 << 20):
                    digest.update(block)
        except OSError:
            return ""
        self.new[file] = digest.hexdigest()[:32]
        return self.new[file]

    def save(self):
        """Keep what was hashed; a cache that cannot be written is hashed again."""
        if self.new:
            try:
                with self._open() as db:
                    db.executemany("INSERT OR REPLACE INTO files VALUES (?, ?)", self.new.items())
            except (OSError, sqlite3.Error):
                pass
            self.new = {}


DIGESTS = None


def digests():
    global DIGESTS
    if DIGESTS is None:
        DIGESTS = Digests()
    return DIGESTS


def _leads(link):
    """Where LINK leads; what the kernel says where that is not this account's to know
    (/proc/1/root)."""
    try:
        return os.readlink(link)
    except OSError as e:
        return errno.errorcode.get(e.errno, "?")


def _meta(path):
    try:
        st = os.lstat(path)
    except OSError:
        return "-"
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.stat(path)
            link = os.readlink(path)
        except OSError:
            return "L:" + _leads(path) + "|-"
        if os.path.realpath(path).startswith(("/proc/", "/sys/")):  # /etc/mtab: the host's, by content
            return "L:" + link + "|" + _read(path)
        return "L:" + link + "|" + _meta_of(path, target)
    return _meta_of(path, st)


def _meta_of(path, st):
    if stat.S_ISDIR(st.st_mode):
        return "d"
    own = f"{stat.S_IMODE(st.st_mode):o}:{st.st_uid}:{st.st_gid}"
    if stat.S_ISREG(st.st_mode):
        if st.st_dev in digests().shared:
            return f"f:{own}:{st.st_size}:{st.st_mtime_ns}:{st.st_ino}"
        # One this account cannot read tells a step no more than that it is there (a list of
        # who may log in, which every job on the host rewrites).
        return f"h:{own}:{digests().of(path, st) or ('unread' if st.st_size else 'empty')}"
    return f"t:{stat.S_IFMT(st.st_mode):o}:{own}"


def _changed_at(path):
    """The latest the file or directory PATH leads to may have changed, in ns, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        return None
    if not st.st_size and os.path.realpath(path).startswith(("/proc/", "/sys/")):
        return None  # /etc/mtab: the kernel's, its time is when it is looked at
    if st.st_dev in digests().shared:
        return st.st_mtime_ns + 2_000_000_000  # by its server's clock
    # Its change time too (a new mode, another file renamed onto it), by this host's clock,
    # as fine as the kernel's tick.
    return max(st.st_mtime_ns, st.st_ctime_ns) + 20_000_000


# -- inputs from a trace -------------------------------------------------------------------


def _port(family, address, port):
    """Whether something answers at a port of the loopback: "closed" or "open"."""
    kind = socket.SOCK_STREAM if family == "tcp" else socket.SOCK_DGRAM
    try:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, kind) as s:
            s.settimeout(0.2)
            s.connect((address, int(port)))
            if family == "udp":  # an empty message, and whether the kernel says nobody took it
                s.send(b"")
                s.recv(1)
    except ConnectionRefusedError:
        return "closed"
    except OSError:
        pass
    return "open"


# Commands that ask a service of the host, by what they ask: a pass is judged by asking
# again. A unit by what a step may tell it by, not its counters and times; the container
# engine by its version, for an image named by its digest is the same on any.
UNIT_ASKS = {"show", "is-active", "is-enabled", "is-failed"}
UNIT_FLAGS = {"--quiet", "-q", "--property", "--value", "--no-pager", "-l", "--full"}
UNIT_SAYS = "LoadState,ActiveState,SubState,UnitFileState,Type,FragmentPath"
# What a step asks of containers of its own (tests/lib/containers.py lets it ask no other).
OWN_CONTAINERS = {
    "version",
    "info",
    "ps",
    "network",
    "exec",
    "logs",
    "port",
    "stop",
    "kill",
    "rm",
    "container",
}
PINNED = re.compile(r"@sha256:[0-9a-f]{64}$")
MOUNTED = re.compile(r"(?:^|,)(?:src|source)=([^,]*)")


def service_questions(argv, places, own=lambda path: False):
    """What the program started with ARGV asked of a service of this host, as inputs, or None
    when it is not known what its answer hangs on. OWN(path): whether the step made it."""
    name = os.path.basename(argv[0]) if argv else ""
    words = [a for a in argv[1:] if not a.startswith("-")]
    if not words or argv[-1] == "...":  # the trace cut it short
        return None
    if name == "systemctl":
        flags = {a.partition("=")[0] for a in argv[1:] if a.startswith("-")}
        if words == ["list-unit-files"]:  # what is installed: the same words again
            return [("S", json.dumps(["ask", list(argv)]), "s")]
        if len(words) < 2 or words[0] not in UNIT_ASKS or not flags <= UNIT_FLAGS:
            return None
        return [("S", json.dumps(["unit", argv[0], unit]), "s") for unit in words[1:]]
    if name != "docker":
        return None
    questions = [("S", json.dumps(["docker", argv[0]]), "s")]
    if words[0] in OWN_CONTAINERS:
        return questions
    if words[0] in ("load", "tag", "save"):  # tests/lib/containers.py, by the digest
        return questions
    if (words[0] == "pull" or words[:2] == ["image", "inspect"]) and PINNED.search(argv[-1]):
        return questions  # the same image wherever it is
    if words[0] not in ("run", "create") or not any(PINNED.search(a) for a in argv):
        return None
    if any(a in ("-v", "--volume", "--env-file") or a.startswith(("--volume=", "--env-file=")) for a in argv):
        return None
    # What a container reads of a directory it was given nobody sees: all in it counts.
    for source in (m[1] for a in argv for m in [MOUNTED.search(a)] if m):
        place = None if own(clean(source)) else places.place(source)
        if place is not None and place[0] != "T":
            return None
        if place is not None:  # else the step's own scratch
            questions.append((*place, "t"))
    return questions


def _service(what, about, *more):
    """The answer now to a question of service_questions."""
    if what == "ask":
        ask = about
    elif what == "unit":
        ask = [about, "show", f"--property={UNIT_SAYS}", *more]
    else:
        ask = [about, "version", "--format", "{{.Server.Version}}"]
    # The steps' environment names a daemon that is nowhere (tests/lib/host_guard.py), and
    # beside it the real one, which their containers' helper asks: so does this.
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "CONTAINER_HOST")}
    if os.environ.get("DEEPOPS_REAL_DOCKER_HOST"):
        env["DOCKER_HOST"] = os.environ["DEEPOPS_REAL_DOCKER_HOST"]
    try:
        done = subprocess.run(ask, env=env, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return "?"
    return "a:" + _sha(done.stdout) if done.returncode == 0 else "?"


def _absent(state):
    """Whether STATE is nothing there (or a link to nothing)."""
    return state == "-" or state.endswith("|-")


# A listing of this directory is as it was where its names are the same before the step and
# after it, whatever was written there meanwhile. The one directory so judged: a deploy writes
# in /etc for minutes, each file under a name of the moment first, and the two hundred steps
# that list it (Ansible looks for the distribution's release there) lost their passes to it. What
# this cannot see is a name that came and went while the step ran and that changed what it did. Of
# every other directory a change is a change.
SAME_NAMES = "/etc"


def names_state(names):
    """What a listing of NAMES counts as."""
    return "n:" + _sha("\0".join(sorted(names)).encode("utf-8", "surrogateescape"))


def inputs(trace, places, started_ns, planned_ns=None, index_now=None, names=None):
    """([(label, rest, kind, state)], problems) of a step's TRACE: what it read and what
    each holds now, or the reasons it cannot be kept. PLANNED_NS: when the tree's state
    was taken (a file of the tree changed since was read as it was after); INDEX_NOW():
    the index's entries now, against the plan's (git rewrites the index to refresh it);
    NAMES: SAME_NAMES's as the step began."""
    problems = list(trace.problems)
    places._pids = frozenset(trace.pids)
    made = {path for path, first in trace.first.items() if first == "made"}

    def own(path):  # under a directory the step made
        head = path.rpartition("/")[0]
        while head:
            if head in made:
                return True
            head = head.rpartition("/")[0]
        return False

    asked = set()  # what services of the host were asked, as inputs
    for family, address, port, ok, why, argv in trace.reached:
        if family == "unix":
            if address.startswith("/") and (
                _under(clean(address), places.logs) or NAME_SERVICES.match(address)
            ):
                continue
            if address.startswith("/") and not ok and why in ("ENOENT", "ENOTDIR"):
                trace.look(clean(address), False)  # a socket that is not there: a path that is not
                continue
            questions = service_questions(argv, places, lambda path: path in made or own(path))
            if questions is None:
                problems.append(f"it reached the socket {address}")
            else:
                asked.update(questions)
        elif family in ("tcp", "udp"):
            loopback = address.startswith("127.") or address in ("::1", "::ffff:127.0.0.1")
            if loopback and port in trace.ports:
                continue  # a server of its own
            question = ("N", f"{family} {address} {port}", "s")
            if loopback and places.state(*question) == "closed":
                asked.add(question)  # nobody there: it was refused
                continue
            problems.append(f"it reached {address} port {port}" + ("" if loopback else " (the network)"))
        else:
            problems.append(f"it reached a {family} socket")
    asked.update(("P", ROUTES[f], "r") for f in trace.routed)
    questions, answered = git_questions(trace, places)
    asked.update(questions)
    found = {question: places.state(*question) for question in asked}
    problems += [f"no answer again to: {rest}" for (_, rest, _), state in found.items() if state == "?"]
    for path, first in trace.first.items():
        p = places.place(path)
        if p is None or own(path):
            continue
        label, rest = p
        if path in trace.written:
            if label.startswith("G") and rest == "index" and index_now and index_now() == places.index_raw:
                continue  # rewritten with the same entries: git refreshing what it knows of files
            if label == "T" and rest in places.index:
                problems.append(f"it changed the tracked file {rest}")
            elif first in ("absent", "made"):
                found[(label, rest, "s")] = "-"  # it was not there before
            elif path in trace.read:
                problems.append(f"it changed {path} after reading it")
            # else only looked up, then written: its output, no input
            continue
        kinds = ["s"]
        if path in answered:
            continue  # by the answers of git (git_questions)
        if rest.rpartition("/")[2].startswith(IMPORT) and label == "T":
            kinds = ["m"]
        elif path not in trace.read and only_looked(label, rest):
            kinds = ["e"]
        elif label in ("GT", "GTC") and rest == "index":
            kinds = index_kinds(trace, path, places)
        elif label.startswith("G") and rest == "HEAD":
            kinds = [head_kind(trace, path)]
        for kind in kinds:
            state = places.state(label, rest, kind)
            if first == "absent" and kind != "m" and not _absent(state):
                problems.append(f"{path} appeared while it ran")
            if kind.startswith("q") and state == "?":
                problems.append("git does not answer again what it listed")
            found[(label, rest, kind)] = state
        if label == "T":
            # Named through a link in the tree: the link too (where it leads is an input).
            for link in _links_above(places, rest):
                found[("T", link, "s")] = places.state("T", link, "s")
    for path in trace.listed | trace.imported:
        p = places.place(path)
        if p is None or path in made or own(path):
            continue
        label, rest = p
        if path not in trace.listed and label == "T" and rest in places.dirs | {""}:
            continue  # by the names asked for (IMPORT)
        found[(label, rest, "l")] = places.state(label, rest, "l")
    for (label, rest, kind), state in found.items():
        if label in ("O", "V"):
            full = rest if label == "O" else os.path.join(places.venv, rest)
            if kind == "e" or state == "d" or _absent(state) or (_changed_at(full) or 0) < started_ns:
                continue
            if (rest, kind) == (SAME_NAMES, "l") and names is not None and names_state(names) == state:
                continue
            # As it was when the run began: a file written anew with what it held, or a
            # directory with such a file, renamed onto the old one.
            if places.before(label, rest, kind) != state:
                problems.append(f"{rest} changed while it ran")
        elif label == "T" and planned_ns and kind == "s" and state not in ("-", "d"):
            try:
                st = os.lstat(os.path.join(places.tree, rest))
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode) and st.st_mtime_ns > planned_ns:
                problems.append(f"{rest} changed while it ran")
    return sorted((label, rest, kind, state) for (label, rest, kind), state in found.items()), problems


# What `git ls-files` may be given and still print only the names the index holds (and
# what it found in the tree, which the trace shows): no blob id, stage or flag of an entry.
LS_FILES_NAMES = {"-z", "--cached", "-c", "--full-name", "--error-unmatch", "--exclude-standard",
                  "-o", "--others", "--directory", "--no-empty-directory", "-i", "--ignored", "--"}  # fmt: skip
GIT_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}


def _subcommand(argv):
    """Of ARGV, a git command, its subcommand and what follows; [] for another program."""
    if not argv or os.path.basename(argv[0]) != "git":
        return []
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in GIT_GLOBAL_WITH_VALUE else 1
    return list(argv[i:])


def _names_only(argv):
    """Whether ARGV is a git ls-files that reads only the index's names."""
    rest = _subcommand(argv)
    if rest[:1] != ["ls-files"]:
        return False
    rest = rest[1:]
    flags = rest[: rest.index("--")] if "--" in rest else rest
    return all(a in LS_FILES_NAMES or not a.startswith("-") for a in flags) and not any(
        a.endswith("...") for a in argv
    )


# Commands of git whose whole answer is what they print and how they end: a step that ran one
# hangs on that, not on the commit or the index it is worked out from.
ANSWERS = {"check-ignore", "diff", "diff-files", "ls-files", "ls-tree", "merge-base", "rev-parse", "show", "status",
           "archive", "rev-list"}  # fmt: skip


def git_questions(trace, places):
    """(questions, paths): what a step asked git of the tree, as inputs to be asked again, and
    the paths in its git directories that nobody but those programs read."""
    asked = {}  # (arguments, directory) -> its questions, or None where they are not known
    paths, questions = set(), set()
    for path, askers in trace.readers.items():
        place = places.place(path)
        if place is None or place[0] not in ("GT", "GTC", "O") or path in trace.written:
            continue
        for asker in askers - asked.keys():
            asked[asker] = _questions(*asker, places)
        if all(asked[a] is not None for a in askers):
            paths.add(path)
            questions.update(*(asked[a] for a in askers))
    return questions, paths


def _questions(argv, cwd, places):
    """What ARGV, started in CWD, asked git of the tree, as inputs: a listing of names by its
    pathspecs (_listing), nothing where it only found the repository, and else its answer;
    None where it is no such command."""
    rest = _subcommand(argv)
    if not rest or argv[-1] == "..." or cwd is None:
        return None
    where, words = os.path.realpath(cwd), [a.replace(places.tree, TREE) for a in argv[1:]]
    if words[:1] == ["-C"] and words[1].startswith(TREE):
        where = places.tree + words[1][len(TREE) :]
        words = words[2:]
    if _under(where, places.tree):
        if _names_only(argv):
            return {("GT", "index", _listing(argv, cwd, places) or "n")}
        if _finds_repository(argv):
            return set()
    if rest[0] not in ANSWERS or "--batch" in rest or "--stdin" in rest:
        return None
    if any(a.startswith("/") for a in words) or words[:1] == ["-C"]:
        return None  # another place's
    if _under(where, places.tree):
        where = where[len(places.tree) + 1 :]
        if any(_under(where, link) for link in places.gitlinks):
            return None  # a submodule's own
    elif any(_under(where, top) for top in places.configs.values()):
        return None  # a run's own copy of the config, and another run's elsewhere
    # else a directory the tree has a link to (roles/galaxy), in the clone it lies in
    return {("GT", json.dumps([where, words]), "a")}


# In a question to git, where the tree is.
TREE = "<TREE>"


# A file only looked at, not opened, is an input by its being there, its kind and its mode:
# what a look says of it, but its size and times, which no step asks the checkout or the host
# for (of the site config the sources' digest does ask the size: its files count whole). Not one whose reader keeps what it made of it by its times (Python's bytecode, Go's,
# Rust's and ruff's caches, which are no inputs): that look is its reading.
KEPT_BY_TIME = (".py", ".pyi", ".pyc", ".so", ".go", ".mod", ".sum", ".rs", ".toml", ".lock", ".c", ".h")
# How the name of a module's file ends, which Python looks for.
MODULES = (".py", ".pyc", ".so")
# How the names end that importlib.metadata looks for.
PACKAGES = (".dist-info", ".egg-info", ".egg", "egg-info")
# Before a module's name, in the look by_name's finder makes for it.
IMPORT = "import:"


def only_looked(label, rest):
    return label in ("T", "O", "P") and not rest.endswith(KEPT_BY_TIME)


def index_kinds(trace, path, places):
    """How a step read the git index PATH: a listing (_listing) for each git ls-files of
    names that read it, so only the names each asked for count; "n", every name, where
    one's question cannot be asked again; "s", every entry, where another program read it
    (git diff --cached, ls-files -s: blob ids)."""
    readers = trace.readers.get(path, set())
    if not readers or not all(_names_only(argv) for argv, _ in readers):
        return ["s"]
    asked = {_listing(argv, cwd, places) for argv, cwd in readers}
    return ["n"] if None in asked else sorted(asked)


# Of LS_FILES_NAMES, the options that leave the listing what the pathspecs make it.
LISTING_SAME = {"-z", "--cached", "-c", "--full-name", "--"}


def _listing(argv, cwd, places):
    """The question a git ls-files of names asked of the tree's index, as a kind of input
    ("q" and, in JSON, the directory it was asked in and its pathspecs), or None for one
    that also looks at the worktree, or was asked from elsewhere."""
    place = cwd
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i] != "-C" or i + 1 >= len(argv) or place is None:
            return None
        place = _join(place, argv[i + 1])
        i += 2
    rest = list(argv[i + 1 :])
    at = rest.index("--") if "--" in rest else len(rest)
    flags = [a for a in rest[:at] if a.startswith("-")]
    specs = [a for a in rest[:at] if not a.startswith("-")] + rest[at + 1 :]
    if place is None or not set(flags) <= LISTING_SAME:
        return None
    place = os.path.realpath(place)
    if not _under(place, places.tree) or any(s.startswith("/") for s in specs):
        return None
    return "q" + json.dumps([place[len(places.tree) + 1 :], sorted(set(specs))])


# What `git rev-parse` prints of where the repository is, not of a commit.
REV_PARSE_PLACES = {"--show-toplevel", "--git-dir", "--absolute-git-dir", "--git-common-dir",
                    "--is-inside-work-tree", "--path-format=absolute"}  # fmt: skip


# What names one commit, or a file of one, whatever is checked out.
FIXED = re.compile(r"^[0-9a-f]{7,40}([\^~]\d*)*(:.*)?$")


def _finds_repository(argv):
    """Whether ARGV is a git command that reads HEAD only to see that a repository is there:
    ls-files of names, rev-parse of the repository's own paths, or what a commit named by
    its digest holds."""
    if _names_only(argv):
        return True
    rest = _subcommand(argv)
    if rest[:1] in (["archive"], ["ls-tree"], ["show"]) and argv[-1] != "...":
        asked = [a for a in rest[1 : rest.index("--") if "--" in rest else None] if not a.startswith("-")]
        return bool(asked) and all(map(FIXED.match, asked if rest[0] == "show" else asked[:1]))
    return rest[:1] == ["rev-parse"] and len(rest) > 1 and set(rest[1:]) <= REV_PARSE_PLACES


def head_kind(trace, path):
    """How a step read the git HEAD PATH: "v" when every process that opened it only looked
    for the repository (git takes a directory for one when its HEAD is a valid one), so
    the branch checked out, and its name, are no input; else "s", what it holds. A third
    of the steps list the tracked files and nothing else of git's: each ran again in
    every worktree, a commit hook's tree and a push's, whose branches are their own."""
    readers = trace.readers.get(path, set())
    return "v" if readers and all(_finds_repository(argv) for argv, _ in readers) else "s"


def _links_above(places, rel):
    parts = rel.split("/")
    out = []
    for i in range(1, len(parts)):
        sub = "/".join(parts[:i])
        if sub in places.index or sub in places.untracked:
            if os.path.islink(os.path.join(places.tree, sub)):
                out.append(sub)
    return out


# -- the cache ------------------------------------------------------------------------------


def cache_dir():
    """This host's own part: the digests of its files."""
    root = os.environ.get("DEEPOPS_SCRATCH_ROOT") or f"/tmp/repo-scratch-{os.getuid()}"
    return Path(root) / "check-cache"


def store_dir(tree="."):
    """The passes, for every checkout of the clone on every host that sees it: beside its
    git objects, or DEEPOPS_CHECK_CACHE."""
    named = os.environ.get("DEEPOPS_CHECK_CACHE")
    if named:
        return Path(named)
    common = _git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(os.fsdecode(common).rstrip("\n")) / "deepops-check-cache"


def _private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(f"{path}: not this account's own directory")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)


def _write(path, data):
    """DATA into PATH whole: a reader sees the old file or the new one, never half."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _dump(value):
    # A name may hold any byte but /: surrogates stand for those that are no UTF-8.
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogateescape")


def _load(data):
    return json.loads(data.decode("utf-8", "surrogateescape"))


class Store:
    """The passes on shared storage, in packs: one file a run, holding all it proved,
    written whole under a name no other run uses. So no lock is needed: a run reads every
    pack there is and adds its own. Past MAX_PACKS a run writes one pack of all that is
    still good and removes those it read; two that do so at once write the same twice, and
    a reader that finds a pack gone reads the directory again. A pack's name holds the
    digest of what it holds: one cut short, or damaged, is no pack.

    A pack: chunks {name: its paths, as JSON}, states {chunk digest: the states of
    its paths, but for the environment's}, pairs [[chunk, digest]], entries {id: entry}, used
    {id: when last found good}, hosts {step's name: the hosts it passed on, two at most, by
    their names' digests}. An entry: key, name, asked (what the key is made of, for Why), runner (the check's own, runner_key),
    days, chunks (which of the pairs: three hundred a step, most of them every step's),
    notes, names (the tree's tracked names, as the state "n"), made, kept (false: what a
    step read that may not be cached)."""

    def __init__(self, root):
        self.top = Path(root)
        self.root = self.top / VERSION
        self.packs, self.bytes = [], 0  # those read
        self.chunks, self.states, self.entries, self.used = {}, {}, {}, {}
        self.by_key, self.by_name, self.hosts = {}, {}, {}
        self.damaged = []

    def load(self):
        for _ in range(5):
            seen = sorted(self.root.glob("*.pack")) if self.root.is_dir() else []
            if all([self._read(p) for p in seen if p not in self.packs and p not in self.damaged]):
                break  # none went meanwhile
        for ident, entry in self.entries.items():
            self.by_key.setdefault(entry["key"], []).append(ident)
            last = self.by_name.get(entry["name"])
            if last is None or self.entries[last]["made"] < entry["made"]:
                self.by_name[entry["name"]] = ident
        return self

    def _read(self, path):
        try:
            data = path.read_bytes()
        except OSError:
            return False
        try:
            if _sha(data) != path.name.split(".")[0].rpartition("-")[2]:
                raise ValueError
            pack = _load(zlib.decompress(data))
            for entry in pack["entries"].values():
                entry["pairs"] = pack["pairs"]  # not looked up before it is asked for (named)
        except (ValueError, KeyError, zlib.error):
            self.damaged.append(path)  # its passes are unknown
            return True
        self.packs.append(path)
        self.bytes += len(data)
        self.chunks.update(pack["chunks"])
        self.states.update(pack["states"])
        self.entries.update(pack["entries"])
        for name, hosts in pack["hosts"].items():
            self.passed_on(name, hosts)
        for ident, when in pack["used"].items():
            self.used[ident] = max(when, self.used.get(ident, 0))
        return True

    def passed_on(self, name, hosts):
        known = self.hosts.setdefault(name, [])
        known += [h for h in hosts if h not in known][: 2 - len(known)]

    def anywhere(self, name):
        """Whether the step NAME has passed on two hosts, so does not hang on which it is."""
        return len(self.hosts.get(name, [])) > 1

    @staticmethod
    def named(entry):
        """{chunk: digest} of ENTRY."""
        if "pairs" not in entry:
            return entry["chunks"]
        return dict(entry["pairs"][i] for i in entry["chunks"])

    def last(self, ident):
        return max(self.used.get(ident, 0), self.entries[ident]["made"])

    def passes(self, key):
        """The passes kept for the step KEY, the most recently used first."""
        found = [i for i in self.by_key.get(key, []) if self.entries[i]["kept"]]
        return sorted(found, key=self.last, reverse=True)

    def write(self, entries, chunks, states, used, hosts):
        """One pack of these, when there is anything in them."""
        if not (entries or used or hosts):
            return
        _private(self.top)
        _private(self.root)
        at = {}  # each pair of a chunk and its digest -> its place among them
        packed_entries = {}
        for ident, entry in entries.items():
            places = [at.setdefault(pair, len(at)) for pair in self.named(entry).items()]
            packed_entries[ident] = {k: v for k, v in entry.items() if k != "pairs"} | {"chunks": places}
        named, digests_named = {name for name, _ in at}, {digest for _, digest in at}
        pack = {
            "entries": packed_entries, "used": used, "hosts": hosts, "pairs": list(at),
            "chunks": {k: v for k, v in chunks.items() if k in named},
            "states": {k: v for k, v in states.items() if k in digests_named},
        }  # fmt: skip
        data = zlib.compress(_dump(pack), 3)
        _write(self.root / f"{time.time_ns()}-{os.getpid()}-{_sha(data)}.pack", data)

    def add(self, entries, chunks, states, used, hosts):
        """What a run proved, as a pack of its own; what another pack holds is not said again."""
        self.write(
            entries,
            {k: v for k, v in chunks.items() if k not in self.chunks},
            {k: v for k, v in states.items() if k not in self.states},
            used,
            {n: h for n, h in hosts.items() if not self.anywhere(n)},
        )

    def tidy(self, today, limit=MAX_BYTES, now=None):
        """One pack for all, once there are many: without the passes of another day, those of
        a check's runner no longer in use (all but the RUNNERS last used), past PER_STEP of
        one step, and past LIMIT bytes the least recently used ones."""
        now = time.time() if now is None else now
        if len(self.packs) <= MAX_PACKS and self.bytes <= limit:
            return
        per_key, kept, size, sizes, runners = {}, {}, 0, {}, []
        newest = set(self.by_name.values())
        for ident in sorted(self.entries, key=self.last, reverse=True):
            entry = self.entries[ident]
            if entry["runner"] not in runners:
                runners.append(entry["runner"])
            good = entry["kept"] and entry["days"] in (today, ANY_DAY)
            good = good and entry["runner"] in runners[:RUNNERS]
            per_key[entry["key"]] = per_key.get(entry["key"], 0) + good
            # What a step read when it last ran says which change reaches it (reach).
            if ident in newest:
                good = good or now - entry["made"] < READS_DAYS * 86400
            elif per_key[entry["key"]] > PER_STEP:
                good = False
            if not good:
                continue
            new = {n: len(self.chunks.get(n, "")) for n in self.named(entry) if n not in sizes}
            sizes.update(new)
            size += 6 * len(entry["chunks"]) + sum(new.values())
            if kept and size > limit * UNPACKED:
                break
            kept[ident] = entry
        used = {i: w for i, w in self.used.items() if i in kept}
        self.write(kept, self.chunks, self.states, used, self.hosts)
        for path in self.packs:
            path.unlink(missing_ok=True)
        # What nobody has added to for days: the damaged, another version's, those of before
        # each had its directory.
        for path in [*self.damaged, *self.top.glob("*.pack"), *self.top.glob("v*/*.pack")]:
            try:
                own = path.parent == self.root and path not in self.damaged
                if not own and now - path.stat().st_mtime > OLD_DAYS * 86400:
                    path.unlink(missing_ok=True)
            except OSError:
                continue


def days(now=None):
    """The date now in each zone whose midnight ends a pass (this host's, the unit
    tests'): a pass is good while both are."""
    now = now if now is not None else time.time()
    out = [time.strftime("%Y-%m-%d", time.localtime(now))]
    tests = ROOT / "tests/lib/strict_unittest.py"
    zone = re.search(r'^ZONE = "([^"]+)"', tests.read_text(), re.M) if tests.exists() else None
    if zone:
        try:
            import zoneinfo

            out.append(datetime.datetime.fromtimestamp(now, zoneinfo.ZoneInfo(zone[1])).strftime("%Y-%m-%d"))
        except Exception:  # no zone data here: this host's day alone
            pass
    return "/".join(out)


# The day of a TIMELESS step's pass: none.
ANY_DAY = ""


def good_for(name, today):
    """What the pass of the step NAME is good for: TODAY, or any day."""
    return ANY_DAY if TIMELESS.match(name) else today


def normalize(text, places):
    """TEXT with the run's own paths (the tree, the scratch, the configs) as names."""
    swaps = [(places.logs, "<LOGS>"), (places.tree, "<TREE>")]
    swaps += [(top, f"<CONFIG-{label}>") for label, top in places.configs.items()]
    swaps += [(top, "<VENV>") for top in {*places.venvs, places.venv or places.logs} - {places.logs}]
    swaps += [(os.environ[n], f"<{n}>") for n in CACHE_DIRS if os.environ.get(n)]
    swaps += [(places.scratch, "<SCRATCH>")]
    for top, name in sorted(swaps, key=lambda s: -len(s[0])):
        text = text.replace(top, name)
    return text


# check.sh's unit steps drop each GIT_* variable the run has: none of them reaches the
# step, and which there were (a commit hook's, an agent's GIT_EDITOR) is not the step's.
DROPS_GIT = re.compile(r"^env((?: -u GIT_\w+)+)(?= )")


def without_git(command):
    return DROPS_GIT.sub("env", command)


def wrappers():
    """The directories of stand-ins for the system's commands check.sh keeps first in PATH."""
    return [d for d in os.environ.get("DEEPOPS_CHECK_WRAPPERS", "").split(":") if d]


def environment_key(places):
    env = {k: normalize(v, places) for k, v in os.environ.items() if not VOLATILE_ENV.match(k)}
    own = wrappers()
    if own and "PATH" in env:  # whose guard a step runs under is no matter of its result
        env["PATH"] = ":".join(d for d in os.environ["PATH"].split(":") if d not in own)
        env["PATH"] = normalize(env["PATH"], places)
    if "DEEPOPS_CONFIG_DIR" in os.environ and os.environ["DEEPOPS_CONFIG_DIR"] != "none":
        env["DEEPOPS_CONFIG_DIR"] = "<CONFIG>"
    return env


def runner_key(places):
    """The check's own runner: what every step runs under."""
    own = [
        "scripts/check.sh",
        "tests/lib/host_guard.py",
        "tests/lib/host_guard.sh",
        "scripts/deepops/check_cache.py",
    ]
    return [places.index.get(p, "-") for p in own]


def step_key(command, env, runner):
    blob = json.dumps([FORMAT, os.getuid(), host_key(), command, sorted(env.items()), runner], sort_keys=True)
    return _sha(blob.encode())


# What each host has a value of its own for, which no step can name: its name and addresses,
# its board's, what it was started with. Of these alone a pass made on another host may
# differ, once the step has passed on two (Store.anywhere): it has shown that it does not
# hang on them. Every test that gathers Ansible's facts reads them, a hundred and thirty.
IDENTITY = re.compile(
    r"^(/etc/(hostname|machine-id|issue|\.updated)$|/proc/cmdline$|/proc/sys/kernel/hostname$"
    r"|/proc/net/(fib_trie|if_inet6)$|/sys/(class|devices)/.*/(address|bridge_id)$"
    r"|/sys/(class|devices/virtual)/dmi/id/)"
)
WHICH_HOST = "which host"


def group(label, rest):
    """The chunk an input goes in: inputs that steps share go together, so each chunk is
    kept once and judged once a run (the interpreter's modules, a package's, a role's)."""
    if label in ("O", "P") and IDENTITY.match(rest):
        return WHICH_HOST
    parts = rest.split("/")
    if label in ("O", "V"):
        for marker in ("site-packages", "dist-packages"):
            if marker in parts:
                i = parts.index(marker)
                return label + "/".join(parts[: i + 2])
        for i in range(1, len(parts) - 1):
            if parts[i - 1] == "lib" and parts[i].startswith("python"):
                return label + "/".join(parts[: i + 2])
        return label + "/".join(parts[:4])
    return label + ":" + "/".join(parts[:2])


def chunks(items):
    """{chunk name: [(label, rest, kind)]} of ITEMS, named by what they list."""
    groups = {}
    for label, rest, kind, _ in items:
        groups.setdefault(group(label, rest), []).append((label, rest, kind))
    out = {}
    for paths in groups.values():
        text = json.dumps(paths, ensure_ascii=False, separators=(",", ":"))  # a name may hold any byte but /
        out[_sha(text.encode("utf-8", "surrogateescape"))] = (text, paths)
    return out


def _chunk_digest(paths, states):
    return _sha(json.dumps([paths, states], ensure_ascii=False).encode("utf-8", "surrogateescape"))


def _entry_digest(chunk_digests):
    return _sha("\n".join(f"{name} {d}" for name, d in sorted(chunk_digests.items())).encode())


class Chunks:
    """The chunks of the store, judged once a run."""

    def __init__(self, store, places):
        self.store = store
        self.places = places
        self.digests = {}
        self.groups = {}

    def digest(self, name):
        """What the chunk NAME's inputs hold now, or None for a chunk gone."""
        if name not in self.digests:
            try:
                paths = [tuple(p) for p in json.loads(self.store.chunks[name])]
                state = self.places.state
                self.digests[name] = _chunk_digest(paths, [state(*p) for p in paths])
                self.groups[name] = group(*paths[0][:2])
            except (KeyError, ValueError, TypeError, IndexError):
                self.digests[name] = None
        return self.digests[name]

    def group(self, name):
        return self.groups.get(name, "a chunk no longer kept")


def asked(command, env):
    """What a key is made of besides the runner, in digests, to tell one from another: a
    value may be a secret."""
    return {
        "command": _sha(command.encode())[:8],
        "kernel": _sha(json.dumps(host_key()).encode())[:8],
        "env": {name: _sha(value.encode("utf-8", "surrogateescape"))[:8] for name, value in env.items()},
    }


class Why:
    """Why a step has no pass to take, in a few words: what its last pass had otherwise."""

    WHERE = {"T": "", "E": "config/", "K": "config/", "V": ".venv/", "GT": "git's ", "GTC": "git's ", "GE": "the config's git ",
             "GEC": "the config's git ", "N": "port ", "S": "the answer to "}  # fmt: skip

    def __init__(self, store, judged):
        self.store, self.judged = store, judged
        self.last = {}  # step -> its last pass
        for ident, entry in store.entries.items():
            known = self.last.get(entry["name"])
            if entry["kept"] and (known is None or known["made"] < entry["made"]):
                self.last[entry["name"]] = entry

    def of(self, name, now, runner, today):
        entry = self.last.get(name)
        if entry is None:
            ident = self.store.by_name.get(name)
            return f"not kept: {self.store.entries[ident]['why']}" if ident else "no pass of it yet"
        if entry["runner"] != runner:
            return "another check.sh, host_guard or check_cache.py"
        then = entry["asked"]
        if then["command"] != now["command"]:
            return "another command"
        if then["kernel"] != now["kernel"]:
            return "another kernel"
        other = sorted(n for n in {*then["env"], *now["env"]} if then["env"].get(n) != now["env"].get(n))
        if other:
            return f"another {', '.join(other)}"
        if entry["days"] != good_for(name, today):
            return "its pass is of another day"
        return self.input(name, entry)

    def called(self, label, rest, kind):
        if kind == "a":
            return "git's answer to: git " + " ".join(json.loads(rest)[1])
        return self.WHERE.get(label, "") + (rest or "itself")

    def input(self, name, entry):
        """The inputs that hold something else now, by name: the first, and how many more."""
        found = []
        for chunk, digest in self.store.named(entry).items():
            if self.judged.digest(chunk) == digest:
                continue
            if self.judged.group(chunk) == WHICH_HOST and self.store.anywhere(name):
                continue
            paths = [tuple(p) for p in json.loads(self.store.chunks.get(chunk, "[]"))]
            states = json.loads(self.store.states.get(digest, "null")) or [None] * len(paths)
            differ = [p for p, was in zip(paths, states) if was and self.judged.places.state(*p) != was]
            if self.judged.group(chunk) == WHICH_HOST:
                found.append((1, WHICH_HOST))
            elif differ:
                found += [(0, self.called(*path)) for path in differ]
            else:
                found.append((2, f"something in {self.judged.group(chunk)}"))
        found = [said for _, said in sorted(set(found))]
        return (
            found[0] + (f" and {len(found) - 1} more" if len(found) > 1 else "") if found else "nothing now"
        )


def in_a_line(reasons):
    """REASONS (of each step that runs) counted, the commonest first."""
    counted = collections.Counter(re.sub(r" and \d+ more$", "", reason) for reason in reasons)
    first = counted.most_common(8)
    rest = sum(counted.values()) - sum(n for _, n in first)
    said = "; ".join(f"{n} {reason}" for reason, n in first) + (f"; {rest} for other reasons" if rest else "")
    return f"Not taken from the store ({len(reasons)} steps), and what is not as it was: {said}"


def host_key():
    """The kernel as any program may ask it (uname(2)); not the host's name, which only a
    step that starts a program to say it is judged by (TELLS), nor the CPUs and memory."""
    return [platform.system(), platform.release(), platform.version(), platform.machine()]


def plan(state_dir, pairs, tree=".", now=None, why=None):
    """One word for each (name, command) of PAIRS: cached, trace or plain (above). TREE
    is the checked tree; STATE_DIR's parent is the run's scratch. WHY, a file, is told why
    each step that runs has no pass to take; <STATE_DIR>/why says it in one line for all."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    logs = os.path.dirname(os.path.realpath(state_dir))
    places = Places.of(tree, logs)
    index = os.path.join(dict(places.gitdirs).get("GT", ""), "index")
    if os.path.exists(index):  # as places.index holds it, whatever is staged meanwhile
        places.index_copy = str(state_dir / "index")
        shutil.copyfile(index, places.index_copy)
    env = environment_key(places)
    runner = runner_key(places)
    today = days(now)
    store = Store(store_dir(tree)).load()
    judged = Chunks(store, places)
    words, keys, used, made_of = [], [], [], []
    notes_dir = state_dir / "notes"
    notes_dir.mkdir(exist_ok=True)
    for i, (name, command) in enumerate(pairs):
        command = without_git(normalize(command, places))
        key = step_key(command, env, runner)
        keys.append(key)
        made_of.append(asked(command, env))
        if any(re.search(pattern, name) for pattern in UNCACHED):
            words.append("plain")
            continue
        words.append("trace")
        for ident in store.passes(key):
            entry = store.entries[ident]
            if entry["days"] != good_for(name, today):
                continue
            changed = [c for c, d in store.named(entry).items() if judged.digest(c) != d]
            if store.anywhere(name):
                changed = [c for c in changed if judged.group(c) != WHICH_HOST]
            if changed:
                continue
            words[-1] = "cached"
            if time.time() - store.last(ident) > USED_SECONDS:
                used.append(ident)
            (notes_dir / str(i)).write_text("".join(line + "\n" for line in entry["notes"]))
            break
    asker, reasons = Why(store, judged), {}
    here = _sha(json.dumps(runner).encode())
    for (name, _), word, now_asked in zip(pairs, words, made_of):
        if word == "trace":
            reasons[name] = asker.of(name, now_asked, here, today)
    if reasons:
        (state_dir / "why").write_text(in_a_line(list(reasons.values())) + "\n")
    if why:
        print("".join(f"{name}: {reason}\n" for name, reason in reasons.items()), end="", file=why)
    # What /etc and /var hold now, also where no pass of this runner names it: on a host whose
    # /etc is written to all the time a step listing it is kept by its names being the same.
    for text in store.chunks.values():
        if text.startswith(('[["O","/etc', '[["O","/var')):
            for label, rest, kind in json.loads(text):
                places.state(label, rest, kind)
    places.known = str(state_dir / "known")
    _write(Path(places.known), _dump([[k, v] for k, v in places.memo.items() if k[0] in ("O", "V")]))
    digests().save()
    (state_dir / "state.json").write_bytes(
        _dump({"places": places.to_json(), "keys": keys, "days": today, "names": [n for n, _ in pairs],
               "used": used, "asked": made_of})
    )  # fmt: skip
    return words


def packed(items):
    """ITEMS (inputs) as a pass holds them: {chunk: digest}, {chunk: its text}, and {digest:
    the states, as text}, which reach compares path by path and Why names one by."""
    now = {(label, rest, kind): state for label, rest, kind, state in items}
    found, texts, states = {}, {}, {}
    for name, (text, paths) in chunks(items).items():
        held = [now[p] for p in paths]
        found[name], texts[name] = _chunk_digest(paths, held), text
        if paths[0][0] != "V":  # the environment's thousands of files, which change together
            states[found[name]] = json.dumps(held, ensure_ascii=False, separators=(",", ":"))
    return found, texts, states


def record(state_dir, index, trace_path, started, log_path=None):
    """Keep step INDEX's pass for publish; the reasons it was not kept, or []."""
    state_dir, index = Path(state_dir), int(index)
    state = _load((state_dir / "state.json").read_bytes())
    places = Places.from_json(state["places"])
    with open(trace_path, encoding="utf-8", errors="surrogateescape") as f:
        trace = parse(f)
    names, listed = None, Path(f"{trace_path}.etc")  # written by check.sh before the step
    if listed.exists():
        names = [os.path.basename(p) for p in os.fsdecode(listed.read_bytes()).split("\0") if p]
    items, problems = inputs(
        trace, places, int(float(started) * 1e9), places.at,
        lambda: _sha(_git(places.tree, "ls-files", "-s", "-z", check=False)), names,
    )  # fmt: skip
    if trace.problems:
        return problems
    if not problems and days() != state["days"]:
        problems = ["the day ended while it ran"]
    notes = []
    if log_path and os.path.exists(log_path):
        with open(log_path, encoding="utf-8", errors="replace") as f:
            notes = [line.rstrip("\n") for line in f if re.match(r"^(warning|summary): ", line)]
    found, texts, states = packed(items)
    for what, held in (("chunks", texts), ("states", states)):
        for which, text in held.items():
            if not (state_dir / what / which).exists():  # another step's too
                _write(state_dir / what / which, text.encode("utf-8", "surrogateescape"))
    digests().save()
    name = state["names"][index]
    entry = {
        "key": state["keys"][index], "asked": state["asked"][index], "why": (problems or [""])[0], "name": name, "runner": _sha(json.dumps(runner_key(places)).encode()), "days": good_for(name, state["days"]), "chunks": found,
        "notes": notes, "names": places.state("GT", "index", "n"), "made": time.time(), "kept": not problems,
    }  # fmt: skip
    _write(state_dir / "entries" / str(index), _dump(entry))
    return problems


def publish(state_dir):
    """What the run of STATE_DIR proved, on the shared storage; once a run, at its end."""
    state_dir = Path(state_dir)
    state = _load((state_dir / "state.json").read_bytes())
    entries = {}
    for path in (state_dir / "entries").glob("[0-9]*"):
        entry = _load(path.read_bytes())
        entries[f"{entry['key']}-{_entry_digest(entry['chunks'])}-{'' if entry['kept'] else 'un'}kept"] = (
            entry
        )
    if not entries and not state["used"]:
        return
    held = {
        what: {p.name: p.read_bytes().decode("utf-8", "surrogateescape") for p in (state_dir / what).glob("[!.]*")}
        for what in ("chunks", "states")
    }  # fmt: skip
    store = Store(store_dir(state["places"]["tree"])).load()
    here = [_sha(platform.node().encode())]
    hosts = {entry["name"]: here for entry in entries.values() if entry["kept"]}
    store.add(entries, held["chunks"], held["states"], dict.fromkeys(state["used"], time.time()), hosts)
    Store(store.root).load().tidy(state["days"])
    shutil.rmtree(state_dir / "entries", ignore_errors=True)


# -- what each test read: the commit hook's selection (scripts/deepops/test_scope.py) --


# What a record holds for a read of the tree's git index (git ls-files: the tracked names).
INDEX = "\0index"


def _reads(store, name):
    """What step NAME read of the tree when it last ran traced: [path, kind, state], with
    INDEX for the git index (every entry, "s"; every name, "n"; what git ls-files answered,
    "q..."), and every name the index held then, as the state "n"; or None."""
    ident = store.by_name.get(name)
    if ident is None:
        return None
    entry, reads = store.entries[ident], []
    for chunk, digest in store.named(entry).items():
        if digest not in store.states or not store.chunks[chunk].startswith(('[["T"', '[["G')):
            continue
        for (label, rest, kind), state in zip(
            json.loads(store.chunks[chunk]), json.loads(store.states[digest])
        ):
            if label == "T":
                reads.append([rest, kind, state])
            elif label in ("GT", "GTC") and rest == "index":
                reads.append([INDEX, kind, state])
            elif kind == "a":
                reads.append([rest, kind, state])
    return reads, entry["names"]


def reach(names, changed, base, tree=".", unknown=True):
    """For each step of NAMES, whether a change of the tree from commit BASE, whose paths
    are CHANGED, can change what it reads: when it never ran here traced, when what it
    read of the tree then is not what the tree holds now (it may read other files now),
    and when it read a changed file, looked up a path the change adds or removes, or
    listed a directory (or read git's index, the list of every tracked name) the change
    adds a name to or takes one from. Otherwise it reads the same in the tree as in
    BASE, and passes as it does there. Not seen: a test that takes a file's blob id from
    the index (git ls-files -s) without reading the file. UNKNOWN=False: a step never
    traced here, or traced on another tree, is reached only by what it read then."""
    with tempfile.TemporaryDirectory(prefix="reach-") as scratch:
        return _reach(names, changed, base, tree, unknown, scratch)


def _reach(names, changed, base, tree, unknown, scratch):
    places = Places.of(tree, tempfile.gettempdir())
    store = Store(store_dir(tree)).load()
    changed = sorted(set(c.rstrip("/") for c in changed if c))
    changed_set = set(changed)
    in_base = set()
    base_names = {
        os.fsdecode(n)
        for n in _git(tree, "ls-tree", "-r", "-z", "--name-only", base, check=False).split(b"\0")
        if n
    }
    for name in base_names:
        parts = name.split("/")
        in_base.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
    names_now = places.state("GT", "index", "n")
    names_moved = base_names != set(places.index)

    def differs(rel):  # there in one tree and not in the other
        return rel != "" and (rel in in_base) != os.path.lexists(os.path.join(places.tree, rel))

    base_index = os.path.join(scratch, "index")
    before = {}  # a listing -> what git answers to it in BASE

    def ask(kind):  # in both trees
        places.state("GT", "index", kind)
        names = places.listed(kind, base_index)
        before[kind] = "?" if names is None else "i:" + _sha(names)

    def under(rel):  # the changed paths in REL, as the name of REL's entry each is in
        prefix = rel + "/" if rel else ""
        return {
            (prefix + c[len(prefix) :].split("/")[0]) for c in changed if c.startswith(prefix) and c != rel
        }

    records = []
    for name in names:
        try:
            record = _reads(store, name)
        except (ValueError, KeyError):
            record = None
        records.append(record and (record[0], record[1] == names_now))  # None: never traced
    # The same names give the same listings: git is asked, a process each, only where a
    # name came or went since BASE or since the record (a thousand questions took 19 s of
    # every commit).
    questions = {
        kind
        for reads, same in filter(None, records)
        if names_moved or not same
        for rest, kind, _ in reads
        if rest == INDEX and kind.startswith("q")
    }
    if questions:
        env = {**os.environ, "GIT_INDEX_FILE": base_index}
        subprocess.run(
            ["git", "-C", places.tree, "read-tree", base], env=env, check=True, capture_output=True
        )
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(ask, sorted(questions)))

    out = []
    for record in records:
        if record is None:
            out.append(unknown)
            continue
        hit = False
        reads, same_names = record
        for rest, kind, state in reads:
            if kind in ("a", "e", "m"):  # an answer, a look, a name asked for: as it was, or not
                hit = places.state("GT" if kind == "a" else "T", rest, kind) != state
            elif rest == INDEX:
                # A name of those it listed, added or gone; or any change, for every entry read.
                if kind.startswith("q"):
                    if names_moved or not same_names:
                        now = places.state("GT", "index", kind)
                        hit = (unknown and now != state) or now != before[kind]
                else:
                    hit = bool(changed) if kind == "s" else any(differs(c) for c in changed)
            elif unknown and places.state("T", rest, kind) != state:
                hit = True  # read another tree: what it reads now is unknown
            elif kind == "l":
                hit = any(differs(entry) for entry in under(rest))
            elif state in ("-", "d"):
                hit = (rest in changed_set or bool(under(rest))) and differs(rest)
            else:
                hit = rest in changed_set
            if hit:
                break
        out.append(hit)
    return out


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("action", choices=("plan", "record", "publish", "tracer"))
    parser.add_argument("args", nargs="*")
    args = parser.parse_args(argv)
    wanted = {"plan": 1, "record": 4, "publish": 1, "tracer": 0}[args.action]
    if len(args.args) != wanted:
        parser.error(f"{args.action} takes {wanted} arguments")
    if args.action == "tracer":
        print("\n".join(tracer() or []))
    elif args.action == "plan":
        data = sys.stdin.buffer.read().split(b"\0")
        pairs = [(os.fsdecode(data[i]), os.fsdecode(data[i + 1])) for i in range(0, len(data) - 1, 2)]
        try:
            words = plan(args.args[0], pairs, why=sys.stderr if os.environ.get("CHECK_CACHE_WHY") else None)
            said = Path(args.args[0]) / "why"
            print(said.read_text() if said.exists() else "", end="", file=sys.stderr)
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            # No cache, never a failed check: every step runs, none is kept.
            print(f"check_cache.py: no step cache this run: {e}", file=sys.stderr)
            words = ["plain"] * len(pairs)
        print("\n".join(words))
    elif args.action == "publish":
        try:
            publish(args.args[0])
        except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as e:
            print(f"check_cache.py: the passes of this run are not kept: {e}", file=sys.stderr)
    else:
        state_dir, index, trace_path, started = args.args
        log = Path(state_dir).parent / str(index)
        try:
            problems = record(state_dir, index, trace_path, started, log)
        except (OSError, ValueError, KeyError, IndexError) as e:
            problems = [f"its trace could not be read: {e}"]
        if problems:
            more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
            print(f"not kept: {problems[0]}{more}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
