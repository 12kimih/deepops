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
                                   (the tracer's log), kept as a pass; STARTED is when it
                                   began (seconds since the epoch). Its log, beside
                                   STATE, gives the notes. Prints "not kept: <why>" when
                                   it cannot be kept.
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
                        one place, each file by size, modification time and inode
  everything else       collections, the interpreters, /etc, the home directory:
                        by type, size, modification time and inode; a listed directory by
                        its names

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
(those are the terminal's and the session's, and the check's own switches); a file read
through a descriptor the step inherited (none: steps start with stdin at /dev/null); the
modification time of a tracked file (a hook's tree is a fresh checkout, every time new);
a tool that caches its results outside the step's inputs and is wrong about it (Python's
bytecode, Go's build cache, ruff's and the tools' own caches are left out as inputs:
CACHE_DIRS, CACHE_NAMES);
a file read through io_uring (no tool the check runs uses it), and the clock.

CHECK_CACHE_WHY=1 has plan say, for each step with a pass that is not cached, where its
inputs changed.

The cache is the account's, under the scratch root (scripts/deepops/scratch.sh), private,
for every clone and worktree on this host: passes from the day before go at the next
run, and past MAX_BYTES the least recently used go first. CHECK_NO_CACHE=1 runs every
step; CI (the CI variable set) never reads or writes it, so CI is the uncached backstop.
Python 3.9 or newer, standard library only.
"""

import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import shutil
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
FORMAT = 3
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
# one step. PATH is no input either: every program a step looked up along it is (an
# absent one too). The check's own paths are taken out of every other value (normalize).
VOLATILE_ENV = re.compile(
    r"^(PATH|PWD|OLDPWD|SHLVL|_|TERM|TERM_.*|COLORTERM|COLUMNS|LINES|DISPLAY|WINDOWID|TMUX.*|STY|"
    r"SSH_.*|XDG_SESSION_.*|XDG_RUNTIME_DIR|DBUS_SESSION_BUS_ADDRESS|MAIL|MOTD_SHOWN|LS_COLORS|"
    r"HIST.*|PS[1-4]|PROMPT_COMMAND|GPG_TTY|LESS.*|PAGER|EDITOR|VISUAL|GIT_EDITOR|"
    r"BASH_FUNC_.*|which_declare|CLAUDE.*|CLAUDECODE|OTEL_.*|PRE_COMMIT.*|CHECK_.*|"
    r"DEEPOPS_CHECK_.*|VIRTUAL_ENV|VIRTUAL_ENV_PROMPT|UV_PROJECT_ENVIRONMENT|UV_RUN_RECURSION_DEPTH|"
    r"CI)$"
)
# Caches a tool keeps by its own keys, never a step's input: bytecode, Go's build cache.
CACHE_DIRS = ("PYTHONPYCACHEPREFIX", "GOCACHE")
# The same, by the name of a directory wherever it is: Python's bytecode beside its
# sources, ruff's cache in the tree it checks (keyed by each file's content and settings).
CACHE_NAMES = ("__pycache__", ".ruff_cache")
CACHE_PART = re.compile(r"/(" + "|".join(re.escape(n) for n in CACHE_NAMES) + r")(/|$)")
# Files on this host a program refreshes by its own clock, whatever a step asked: sssd's
# memory cache of users and groups (rewritten every few minutes; its answers are the
# directory's, as NAME_SERVICES' are), dnf's metadata and locks for an ordinary account,
# Go's telemetry counters, the shared memory file of rpm's database (made again by every
# query; the database itself is an input). Each kept thirty-odd steps from being kept, run after run.
HOST_CACHES = re.compile(
    r"^(/var/lib/sss/mc/|/var/tmp/dnf-[^/]+(/|$)|/.+/\.config/go/telemetry(/|$)"
    r"|/.+/rpmdb\.sqlite-shm$)"
)
# Bytes kept at most; past them the least recently used passes go.
MAX_BYTES = 1 << 30
# Passes kept for one step (one command in one environment): one per tree state it
# passed on lately (a branch and its rebase, a hook and a push).
PER_STEP = 4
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
        self.reached = []  # (family, address, port, ok, errno) of each connect
        self.routed = set()  # the address families whose routes it asked for (_socket)
        self.problems = []
        self.argv = {}  # pid -> the arguments of the program it runs
        self.cwd = {}  # pid -> the directory that program started in
        # A git index's or HEAD's path -> each program that read it: (arguments, directory).
        self.readers = {}

    def look(self, path, ok, read=False):
        if path not in self.first:
            self.first[path] = "ok" if ok else "absent"
        if read and ok and path not in self.written:
            self.read.add(path)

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
        if text.startswith(("+++", "---")):
            continue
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
        # Not a program started (its arguments are kept for its process) nor an index or a
        # HEAD read (who read it decides what of it counts: index_kinds, head_kind).
        if (
            name not in MOVES
            and name != "execve"
            and '/index"' not in args
            and '/HEAD"' not in args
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
                t.listed.add(path)
                t.look(path, True)
        return
    if name in ("connect", "bind", "getsockname"):
        _socket(t, name, args, ok, errno)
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
    if name in ("open", "openat", "openat2", "creat"):
        write = name == "creat" or any(f in args for f in OPEN_WRITE)
        if ok and paths[0].endswith(("/index", "/HEAD")):
            t.readers.setdefault(paths[0], set()).add((tuple(t.argv.get(pid) or ()), t.cwd.get(pid)))
        if not write:
            t.look(paths[0], ok or errno not in ("ENOENT", "ENOTDIR"), read=True)
            if ok and ret_path and ret_path != paths[0]:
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
            t.look(source, ok or errno not in ("ENOENT", "ENOTDIR"))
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


def _socket(t, name, args, ok, errno):
    m = SOCKADDR.search(args)
    if not m:
        return
    family, abstract, path, port, v4, v6 = m.groups()
    if name in ("bind", "getsockname"):
        if port and ok:
            t.ports.add(int(port))
        return
    if family == "AF_UNIX":
        t.reached.append(("unix", (abstract or "") + unescape(path or ""), None, ok, errno))
    elif family in ("AF_INET", "AF_INET6") and port == "0" and (ok or errno in NO_ROUTE):
        # getaddrinfo(3) orders a name's addresses by the source address the kernel would
        # use for each: it connects a datagram socket to port 0, which sends nothing and
        # reads the host's addresses and routes.
        t.routed.add(family)
    elif family in ("AF_INET", "AF_INET6"):
        t.reached.append(("inet", v4 or v6 or "", int(port) if port else None, ok, errno))
    elif family not in ("AF_NETLINK", "AF_UNSPEC"):
        t.reached.append((family, "", None, ok, errno))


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
        commits=None, index_copy=None,
    ):  # fmt: skip
        self.tree = tree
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
                index[p] = "-" if not os.path.lexists(full) else _meta(full, "s")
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
            "commits": self.commits, "index_copy": self.index_copy,
        }  # fmt: skip

    @classmethod
    def from_json(cls, d):
        return cls(d["tree"], d["logs"], d["configs"], d["cache_dirs"], [tuple(x) for x in d["gitdirs"]],
                   d["index"], d["gitlinks"], d["untracked"], d.get("index_raw", ""), d.get("at", 0), d.get("commits"), d.get("index_copy"))  # fmt: skip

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
            if _under(path, OWN_CGROUP):
                path = OWN + path[len(OWN_CGROUP) :]
            return ("P", path)
        for label, top in self.gitdirs:
            if _under(path, top):
                rest = path[len(top) + 1 :]
                parts = rest.split("/")
                if "objects" in parts or parts[-1] in ("gitdir", "commondir"):
                    return None
                if parts[0] == "modules" and self.gitlinks == set(self.commits):
                    return None  # the submodules', judged by their commits
                return (label, rest)
        for label, top in self.configs.items():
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
            return _content(os.path.join(top, rest), kind)
        if label == "V":
            if not rest and kind == "s":
                return "d"  # the environment itself: what is read in it counts
            full = os.path.join(self.venv, rest) if self.venv else rest
            return _content(full, kind) if kind == "l" else _meta(full, kind)
        if label == "P":
            if rest == "/proc" and kind == "l":
                return "n:"  # the processes of the moment
            return _content(OWN_CGROUP + rest[len(OWN) :] if _under(rest, OWN) else rest, kind)
        if kind == "l":
            return _content(rest, kind)
        return _meta(rest, kind)

    def _tree(self, rel, kind):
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
                        return f"L:{to}|" + _meta(to, kind)
                return _meta(full, kind)
            return "-"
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
                return "n:" + _sha("\0".join(sorted(os.listdir(path))).encode())
            except OSError:
                return "?"
        return "d"
    if stat.S_ISREG(st.st_mode) or path.startswith(("/proc/", "/sys/")):
        return _read(path)
    return "t:%o" % stat.S_IFMT(st.st_mode)


# Mounts that come and go with containers and login sessions: not the host's mount table
# as a step sees it (every program linked with libselinux reads the table at its start,
# looking for selinuxfs, and a container starting beside the check changed it).
VOLATILE_MOUNTS = re.compile(
    rb"^(/var/lib/docker/|/var/lib/containers/|/run/docker/|/run/containerd/|/run/netns/|/run/user/|/run/credentials/|/var/lib/kubelet/)"
)
# What the kernel counts and which processes run: never the same twice, and nothing a result
# may depend on. What PID 1 is, the host is.
PROC_LIVE = re.compile(
    r"^/proc/(uptime|stat|loadavg|vmstat|diskstats|interrupts|softirqs|schedstat|zoneinfo|buddyinfo"
    r"|slabinfo|locks|pressure|sys/fs/(file|inode|dentry)-\w+|sys/kernel/random/(uuid|entropy_avail)"
    r"|(self/)?net/(dev|snmp6?|netstat|sockstat6?|tcp6?|udp6?|unix|nf_conntrack)|(?!1(/(comm|cmdline|cgroup|environ|exe|root))?$)\d+)(/|$)"
)
# Of a file that tells both, the lines that tell the host and not the moment.
PROC_STEADY = {
    "/proc/meminfo": re.compile(rb"^(MemTotal|SwapTotal|Hugepagesize):"),
    "/proc/cpuinfo": re.compile(rb"^(?!cpu MHz|bogomips)"),
}
# The control group this run is in (cgroups(7), version 2): a login session's is named by the
# session, and every Python step reads it for the CPUs it may use.
OWN = "/sys/fs/cgroup/<this run's>"


def _own_cgroup():
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as f:
            own = [line.rstrip("\n")[3:] for line in f if line.startswith("0::/")]
    except OSError:
        own = []
    return "/sys/fs/cgroup" + own[0] if own and own[0] != "/" else OWN


OWN_CGROUP = _own_cgroup()
MOUNT_TABLES = re.compile(r"^/proc/(self|\d+)/(mounts|mountinfo)$|^/proc/mounts$")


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
            if not VOLATILE_MOUNTS.match(point + b"/"):
                kept.append(b" ".join(fields[2:] if info else fields))  # mountinfo: less the mount ids
        data = b"\n".join(kept)
    elif path in PROC_STEADY:
        data = b"\n".join(line for line in data.split(b"\n") if PROC_STEADY[path].match(line))
    elif path == "/proc/self/cgroup":
        data = data.replace(OWN_CGROUP.removeprefix("/sys/fs/cgroup").encode(), b"<this run's>")
    return "c:" + _sha(data)


def _meta(path, kind):
    try:
        st = os.lstat(path)
    except OSError:
        return "-"
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.stat(path)
            link = os.readlink(path)
        except OSError:
            return "L:" + os.readlink(path) + "|-"
        if os.path.realpath(path).startswith(("/proc/", "/sys/")):  # /etc/mtab: the host's, by content
            return "L:" + link + "|" + _read(path)
        return "L:" + link + "|" + _meta_of(target, kind)
    return _meta_of(st, kind)


def _meta_of(st, kind):
    if stat.S_ISDIR(st.st_mode):
        return f"d:{st.st_mtime_ns}:{st.st_ino}" if kind == "l" else "d"
    if stat.S_ISREG(st.st_mode):
        return f"f:{st.st_size}:{st.st_mtime_ns}:{st.st_ino}"
    return "t:%o" % stat.S_IFMT(st.st_mode)


def _mtime(state):
    """The modification time a state holds, in ns, or None."""
    parts = state.rpartition("|")[2].split(":")
    if parts[0] == "f" and len(parts) == 4:
        return int(parts[2])
    if parts[0] == "d" and len(parts) == 3:
        return int(parts[1])
    return None


# -- inputs from a trace -------------------------------------------------------------------


def _absent(state):
    """Whether STATE is nothing there (or a link to nothing)."""
    return state == "-" or state.endswith("|-")


def inputs(trace, places, started_ns, planned_ns=None, index_now=None):
    """([(label, rest, kind, state)], problems) of a step's TRACE: what it read and what
    each holds now, or the reasons it cannot be kept. PLANNED_NS: when the tree's state
    was taken (a file of the tree changed since was read as it was after); INDEX_NOW():
    the index's entries now, against the plan's (git rewrites the index to refresh it)."""
    problems = list(trace.problems)
    places._pids = frozenset(trace.pids)
    for family, address, port, ok, errno in trace.reached:
        if family == "unix":
            if address.startswith("/") and (
                _under(clean(address), places.logs) or NAME_SERVICES.match(address)
            ):
                continue
            if address.startswith("/") and not ok and errno in ("ENOENT", "ENOTDIR"):
                trace.look(clean(address), False)  # a socket that is not there: a path that is not
                continue
            problems.append(f"it reached the socket {address}")
        elif family == "inet":
            loopback = address.startswith("127.") or address in ("::1", "::ffff:127.0.0.1")
            if loopback and port in trace.ports:
                continue  # a server of its own
            problems.append(f"it reached {address} port {port}" + ("" if loopback else " (the network)"))
        else:
            problems.append(f"it reached a {family} socket")
    for family in trace.routed:
        trace.look(ROUTES[family], True)
    made = {path for path, first in trace.first.items() if first == "made"}

    def own(path):  # under a directory the step made
        head = path.rpartition("/")[0]
        while head:
            if head in made:
                return True
            head = head.rpartition("/")[0]
        return False

    found = {}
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
        if label in ("GT", "GTC") and rest == "index":
            kinds = index_kinds(trace, path, places)
        elif label.startswith("G") and rest == "HEAD":
            kinds = [head_kind(trace, path)]
        for kind in kinds:
            state = places.state(label, rest, kind)
            if first == "absent" and not _absent(state):
                problems.append(f"{path} appeared while it ran")
            if kind.startswith("q") and state == "?":
                problems.append("git does not answer again what it listed")
            found[(label, rest, kind)] = state
        if label == "T":
            # Named through a link in the tree: the link too (where it leads is an input).
            for link in _links_above(places, rest):
                found[("T", link, "s")] = places.state("T", link, "s")
    for path in trace.listed:
        p = places.place(path)
        if p is None or path in made or own(path):
            continue
        label, rest = p
        found[(label, rest, "l")] = places.state(label, rest, "l")
    floor = started_ns - 2_000_000_000
    for (label, rest, kind), state in found.items():
        if label in ("O", "V"):
            full = rest if label == "O" else os.path.join(places.venv, rest)
            m = _mtime(state if kind != "l" else _meta(full, "l"))
            if m is not None and m >= floor:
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


def _finds_repository(argv):
    """Whether ARGV is a git command that reads HEAD only to see that a repository is there:
    ls-files of names, or rev-parse of the repository's own paths."""
    if _names_only(argv):
        return True
    rest = _subcommand(argv)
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
    root = os.environ.get("DEEPOPS_SCRATCH_ROOT") or f"/tmp/repo-scratch-{os.getuid()}"
    return Path(root) / "check-cache"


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
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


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
    for top, name in sorted(swaps, key=lambda s: -len(s[0])):
        text = text.replace(top, name)
    return text


# check.sh's unit steps drop each GIT_* variable the run has: none of them reaches the
# step, and which there were (a commit hook's, an agent's GIT_EDITOR) is not the step's.
DROPS_GIT = re.compile(r"^env((?: -u GIT_\w+)+)(?= )")


def without_git(command):
    return DROPS_GIT.sub("env", command)


def environment_key(places):
    env = {k: normalize(v, places) for k, v in os.environ.items() if not VOLATILE_ENV.match(k)}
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
    blob = json.dumps([FORMAT, os.getuid(), command, sorted(env.items()), runner], sort_keys=True)
    return _sha(blob.encode())


def group(label, rest):
    """The chunk an input goes in: inputs that steps share go together, so each chunk is
    kept once and judged once a run (the interpreter's modules, a package's, a role's)."""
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
    """The chunks of the cache, loaded once and judged once a run."""

    def __init__(self, cache, places):
        self.cache = cache
        self.places = places
        self.digests = {}
        self.groups = {}

    def digest(self, name):
        """What the chunk NAME's inputs hold now, or None for a chunk gone or garbled."""
        if name not in self.digests:
            try:
                text = zlib.decompress((self.cache / "chunks" / name[:2] / name).read_bytes())
                paths = [tuple(p) for p in json.loads(text.decode("utf-8", "surrogateescape"))]
                state = self.places.state
                self.digests[name] = _chunk_digest(paths, [state(*p) for p in paths])
                self.groups[name] = group(*paths[0][:2])
            except (OSError, zlib.error, ValueError, TypeError, IndexError):
                self.digests[name] = None
        return self.digests[name]

    def group(self, name):
        return self.groups.get(name, "a chunk no longer kept")


def plan(state_dir, pairs, tree=".", now=None, why=None):
    """One word for each (name, command) of PAIRS: cached, trace or plain (above). TREE
    is the checked tree; STATE_DIR's parent is the run's scratch. WHY, a file, is told
    where the inputs of each step with a pass changed."""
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
    cache = cache_dir()
    _private(cache.parent)
    _private(cache)
    sweep(cache, today)
    judged = Chunks(cache, places)
    words, keys = [], []
    notes_dir = state_dir / "notes"
    notes_dir.mkdir(exist_ok=True)
    for i, (name, command) in enumerate(pairs):
        key = step_key(without_git(normalize(command, places)), env, runner)
        keys.append(key)
        if any(re.search(pattern, name) for pattern in UNCACHED):
            words.append("plain")
            continue
        words.append("trace")
        for candidate in _passes(cache, key):
            try:
                entry = json.loads(candidate.read_text())
            except (OSError, ValueError):
                continue
            if entry.get("days") != good_for(name, today):
                continue
            changed = [c for c, d in entry["chunks"].items() if judged.digest(c) != d]
            if changed:
                if why:
                    groups = sorted({judged.group(c) for c in changed})
                    print(
                        f"{name}: inputs changed in {', '.join(groups[:5])}"
                        + (" ..." if len(groups) > 5 else ""),
                        file=why,
                    )
                continue
            words[-1] = "cached"
            try:
                os.utime(candidate)  # recently used
            except OSError:
                pass
            (notes_dir / str(i)).write_text("".join(line + "\n" for line in entry.get("notes", [])))
            break
    (state_dir / "state.json").write_text(
        json.dumps({"places": places.to_json(), "keys": keys, "days": today, "names": [n for n, _ in pairs]})
    )
    return words


def _passes(cache, key):
    """The passes kept for the step KEY, the most recently used first."""
    try:
        found = [
            (p.stat().st_mtime, p)
            for p in (cache / "entries" / key[:2] / key).iterdir()
            if p.suffix == ".json"
        ]
    except OSError:
        return []
    return [p for _, p in sorted(found, reverse=True)]


def record(state_dir, index, trace_path, started, log_path=None):
    """Keep step INDEX's pass; the reasons it was not kept, or []."""
    state = json.loads((Path(state_dir) / "state.json").read_text())
    places = Places.from_json(state["places"])
    key = state["keys"][int(index)]
    with open(trace_path, encoding="utf-8", errors="surrogateescape") as f:
        trace = parse(f)
    items, problems = inputs(
        trace, places, int(float(started) * 1e9), places.at,
        lambda: _sha(_git(places.tree, "ls-files", "-s", "-z", check=False)),
    )  # fmt: skip
    if not trace.problems:
        _write_reads(cache_dir(), state["names"][int(index)], items, places.state("GT", "index", "n"))
    if problems:
        return problems
    if days() != state["days"]:
        return ["the day ended while it ran"]
    notes = []
    if log_path and os.path.exists(log_path):
        with open(log_path, encoding="utf-8", errors="replace") as f:
            notes = [line.rstrip("\n") for line in f if re.match(r"^(warning|summary): ", line)]
    cache = cache_dir()
    states = {(label, rest, kind): st for label, rest, kind, st in items}
    digests = {}
    for name, (text, paths) in chunks(items).items():
        target = cache / "chunks" / name[:2] / name
        if target.exists():
            os.utime(target)  # in use: the sweep's grace starts again
        else:
            _write(target, zlib.compress(text.encode("utf-8", "surrogateescape"), 6))
        digests[name] = _chunk_digest(paths, [states[p] for p in paths])
    name = state["names"][int(index)]
    entry = {"days": good_for(name, state["days"]), "chunks": digests, "notes": notes}
    entry_dir = cache / "entries" / key[:2] / key
    _write(entry_dir / (_entry_digest(digests) + ".json"), json.dumps(entry, sort_keys=True).encode())
    for old in _passes(cache, key)[PER_STEP:]:
        old.unlink(missing_ok=True)
    return []


# -- what each test read: the commit hook's selection (scripts/deepops/test_scope.py) --


# What a record holds for a read of the tree's git index (git ls-files: the tracked names).
INDEX = "\0index"


def _reads_path(cache, name):
    h = _sha(name.encode())
    return cache / "reads" / h[:2] / h


def _write_reads(cache, name, items, names=""):
    """Keep what step NAME read of the tree this run (passed or not kept), by name. NAMES:
    every name the tree's index held, as the state "n"."""
    reads = [[rest, kind, state] for label, rest, kind, state in items if label == "T"]
    # Of the tree's index: every entry ("s"), every name ("n"), or what git ls-files
    # answered ("q...").
    reads += sorted(
        [INDEX, kind, state]
        for label, rest, kind, state in items
        if label in ("GT", "GTC") and rest == "index"
    )
    _write(_reads_path(cache, name), json.dumps({"name": name, "names": names, "reads": reads}).encode())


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
    cache = cache_dir()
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
            record = json.loads(_reads_path(cache, name).read_text())
            records.append((record["reads"], record.get("names") == names_now))
        except (OSError, ValueError, KeyError):
            records.append(None)  # never traced here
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
            if rest == INDEX:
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


# A chunk no pass names stays this long: a run may be writing the pass that names it.
GRACE = 3600
# A record of what a test read stays this long after its last traced run.
READS_DAYS = 14


def sweep(cache, today, limit=MAX_BYTES, now=None):
    """Passes of another day go; past LIMIT bytes (passes and the chunks they name) the
    least recently used; then the chunks no pass names."""
    now = time.time() if now is None else now
    entries = []
    for f in (cache / "entries").glob("*/*/*.json"):
        try:
            st = f.stat()
            entry = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if entry.get("days") not in (today, ANY_DAY):
            f.unlink(missing_ok=True)
            continue
        entries.append((st.st_mtime, st.st_size, f, list(entry.get("chunks", {}))))
    sizes = {}
    for f in (cache / "chunks").glob("*/*"):
        try:
            sizes[f.name] = (f, f.stat())
        except OSError:
            continue
    users = {}
    for _, _, _, names in entries:
        for name in names:
            users[name] = users.get(name, 0) + 1
    total = sum(e[1] for e in entries) + sum(sizes[n][1].st_size for n in users if n in sizes)
    for _, size, f, names in sorted(entries, key=lambda e: e[0]):
        if total <= limit:
            break
        f.unlink(missing_ok=True)
        total -= size
        for name in names:
            users[name] -= 1
            if users[name] == 0 and name in sizes:
                total -= sizes[name][1].st_size
    for name, (f, st) in sizes.items():
        if users.get(name, 0) == 0 and now - st.st_mtime > GRACE:
            f.unlink(missing_ok=True)
    # What a test read: one record a step name, of its last traced run; a step that is
    # gone (renamed, split, removed) leaves its record to age out.
    for f in (cache / "reads").glob("*/*"):
        try:
            if now - f.stat().st_mtime > READS_DAYS * 86400:
                f.unlink(missing_ok=True)
        except OSError:
            continue


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("action", choices=("plan", "record", "tracer"))
    parser.add_argument("args", nargs="*")
    args = parser.parse_args(argv)
    wanted = {"plan": 1, "record": 4, "tracer": 0}[args.action]
    if len(args.args) != wanted:
        parser.error(f"{args.action} takes {wanted} arguments")
    if args.action == "tracer":
        print("\n".join(tracer() or []))
    elif args.action == "plan":
        data = sys.stdin.buffer.read().split(b"\0")
        pairs = [(os.fsdecode(data[i]), os.fsdecode(data[i + 1])) for i in range(0, len(data) - 1, 2)]
        try:
            words = plan(args.args[0], pairs, why=sys.stderr if os.environ.get("CHECK_CACHE_WHY") else None)
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            # No cache, never a failed check: every step runs, none is kept.
            print(f"check_cache.py: no step cache this run: {e}", file=sys.stderr)
            words = ["plain"] * len(pairs)
        print("\n".join(words))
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
