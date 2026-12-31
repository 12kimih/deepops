#!/usr/bin/env python3
"""The judge of the Rust port: the Python program and the Rust one on the same inputs.

    judge.py run [PROGRAM ...] [--binary PATH] [--jobs N]   each case of judge/cases, both programs
    judge.py self [PROGRAM ...]      the Python against itself: a case that differs is no case
    judge.py prove [PROGRAM ...]     copies of the Python, each broken in one place (BREAKS of
                                     a case file): each must be caught by a case
    judge.py probe [--binary PATH] [--seed N]   the shared functions on made-up values
                                                (judge/probe.py)
    judge.py probe --corpus DIRECTORY           the same on what a fuzzer came to (judge/corpus.py)

The cases with a filesystem that answers nothing (Host.dead, "dead" of a world) are left out and
named: whoever is stuck there holds the machine. --dead runs them, and them alone, and only in a
virtual machine, whose end is theirs (tests/lib/dead_mount.py).

run and self take --shift N, which makes the cases' made-up values from other seeds, and --zone
ZONE, in which the programs then run. What these find is a case to write down: no check runs them
(rust/tools/check.sh far).

One run of a program is compared whole: standard output, standard error, the exit status,
the files it leaves (names, bytes, modes, links) and the programs it started with their
arguments, all byte for byte. Both run in the same directory made anew, with only the
environment the case gives, so nothing of the host's is in the comparison.

Both see one clock, which stands still at NOW (judge/clock.c, built at the start with cc):
the case's files and what the programs say of the time go by it. A case that names a file as
JUDGE_NOW lets the programs' sleeps move it, without waiting. What cannot be equal is masked by
the case, with its reason, and every mask used is printed.

A program that talks to a server has a stand-in for it (Case.server), and what was asked of it
is compared as the programs started are. No case reaches the internet: HTTPS goes to a proxy
nobody listens at, unless the case names its own. A library, which has no program of its own,
is judged through a driver on each side (Case.driver).

The Python runs on the reference version (REFERENCE), as its launcher runs it
(roles/cluster_tools_lib/templates/command.j2). --binary defaults to $CLUSTER_TOOLS_BINARY.
A run without cases, or a program the binary does not have, is a failure. Python 3.9 or
newer, standard library only.
"""

import argparse
import concurrent.futures
import contextlib
import dataclasses
import difflib
import fcntl
import gzip
import hashlib
import importlib
import io
import json
import multiprocessing
import os
import pty
import random
import re
import select
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import zipfile
import zlib
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tests/lib"), str(ROOT / "tests/cluster-tools")]
from sandbox_path import sandbox_path  # noqa: E402
from world import REFUSED, dead_mounts  # noqa: E402

# The oldest Python the package supports: newer ones word some messages of argparse and json
# otherwise.
REFERENCE = "3.9"
ZONE = "Asia/Seoul"
NOW = 1798240000  # 2026-12-26 07:46:40 in Seoul
LIMIT = 60  # seconds a program may take before it counts as hung
# Written by the recording stand-ins below, beside the run's directory: no file of its own.
CALLS = "calls"

LAUNCHER = """
import sys
sys.path.insert(0, sys.argv.pop(1))
from cluster_tools import cli, site
import os
site.PATH = os.environ["CLUSTER_TOOLS_SITE"]
cli.line_output()
from importlib import import_module
main = import_module("cluster_tools." + sys.argv.pop(1)).main
sys.exit(main() if main.__defaults__ or not main.__code__.co_argcount else main(sys.argv))
"""

# A file of one line that a program of judge/stand_in.c reads: "recorder" stands before a fake
# program on PATH and writes down how it was called, "shown" is the `cat` of the stand-ins,
# which mostly show a file.
STANDS = "#!{program} {target}\n"

# Read by the shell of every stand-in: a failure of its own, not one it plays, is written down.
# Both programs meet it alike, so it would count as equal with nothing compared.
WATCH = """
command_not_found_handle() { echo "${0##*/}: $1: not found" >>"$JUDGE_BROKEN"; return 127; }
__watched() {
    [[ $2 == ". "* ]] || return "$1"
    local file
    eval "file=${2#. }"
    [ -e "$file" ] || echo "${0##*/}: $file: not there" >>"$JUDGE_BROKEN"
    return "$1"
}
trap '__watched $? "$BASH_COMMAND"' ERR
"""
# What slurm.parse says of a reply without a list or a field that every reader asks for.
LACKS = re.compile(rb"(QUERIES|FIELDS)\s+needs\s+updating")
# How a Python ends that never came to the program's own work.
NOT_STARTED = re.compile(rb"^(?:ModuleNotFound|Import|Syntax|Indentation|Name)Error\b", re.M)


# A mask (Case) for every program that takes a lock of files.held.
HOLDS = (r"PID \d+, since", "PID N, since", "the lock names the process that holds it")
HOLDER = """/usr/bin/mkdir -p "$(/usr/bin/dirname "$0")"; [ -s "$0" ] || echo '`somebody`, PID 7' >"$0"
(exec 9<>"$0"; /usr/bin/flock 9; : >held; while [ ! -e over ]; do sleep 0.02; done) &
while [ ! -e held ]; do sleep 0.02; done
"$@"; s=$?; : >over; wait; exit $s"""


# The clocks of a case (**) whose program sleeps to an end, moved on by the file `now` and by its
# sleeps alone (clock.c): what the run takes on a busy host brings no such end nearer. For a
# program that waits for nothing else, for a time limit never comes.
SLEEPS_ALONE = {"JUDGE_NOW": "{dir}/now", "JUDGE_MONOTONIC": "1000"}


def held_by_another(lock, pace):
    """What a case (**) needs to find the lock file LOCK of its directory another's for good, its
    clock PACE times as fast: how long a program waits, and what it says and leaves then. The pace is for
    every other limit of the program too: where it runs a command or asks a server before it comes to
    the lock, no more than leaves those some seconds. A pace past 1000 is more than Python's own clock
    holds on a host that is up for months."""
    return {"through": ("bash", "-c", HOLDER, lock), "env": {"JUDGE_PACE": str(pace)}}


@dataclasses.dataclass
class Case:
    """One run: PROGRAM (a module of the package) with ARGS and ENV, in a directory that
    FILES ({name: text, bytes or Path}) are put in. {dir} in an argument, a value of ENV or a
    file's text is that directory. DRIVER names a crate instead whose library is judged:
    crates/DRIVER/judge/driver.py calls the Python's functions and the binary DRIVER-driver the
    Rust's, both told PROGRAM as their first argument. SERVER, a stand-in the program talks to,
    has begin(directory), called before each run, and asked(), what was asked of it since as
    [bytes]. TTY, (columns, lines), gives it a terminal, to which KEYS types:
    [(a pattern to wait for, what is typed then)]. PREPARE(directory) is called once the files
    are there: links, times, modes, texts that name the directory. With HOST, lines of
    judge/host.c's settings or a function of the directory that gives them, called last, the
    program sees the owners, accounts, filesystems and doings of others that they say
    ({fakes} is where the stand-ins are). A line a run never came by fails the case, unless
    it starts with "?": the owner of each file of a tree, of which some are not looked at.
    MASKS, [(pattern, what stands for it, why)], take out what cannot be equal, wherever a
    run leaves it: its outputs, the calls it made and the text of its files; of a made-up name
    only the made-up part.

    A function in FILES is given the path and makes what stands there (a directory of a mode, a
    link). PATHS, {path: name of FILES}, puts a file of the case where the programs look for one
    of the host's (a `path` of HOST). THROUGH is a program that starts the one judged, whose words
    come after its own: a host of its own (judge/world.py), a socket passed on.

    UNCAUGHT, the program's name, is for a failure the Python has no words for: its traceback is
    taken down to the exception's own text, which the Rust says after its name. Both must end
    with 1, and the case is listed in PORTING.md, Known differences.

    A run that did not start, hung, was ended by a signal or met a stand-in that failed of itself
    shows nothing, though both programs do it alike: the case fails. ABRUPT says why where that
    is what the case is about; one that sends the signal itself (SIGNAL, KEYS, $JUDGE_END) need
    not.

    SAYS are words the Python has to say, in its outputs or a file it leaves, for the case to be about
    what its name says: two programs that both miss their configuration agree, and compare nothing of a
    dead server. For a case about one sentence, or one that its stand-ins have to bring about.

    With TOGETHER the program asks several at once: which of its calls came first says nothing,
    and they are compared in the order of their words."""

    name: str
    program: str
    args: tuple = ()
    env: dict = dataclasses.field(default_factory=dict)
    files: dict = dataclasses.field(default_factory=dict)
    stdin: str = ""
    fakes: str = "slurm"  # a directory of stand-ins (FAKES), "" for none at all
    tty: tuple = ()
    keys: tuple = ()
    signal: tuple = ()  # (a pattern to wait for, the signal sent then)
    unread: bool = False  # nobody reads its standard output: a pipe closed from the start
    masks: tuple = ()
    prepare: object = None
    host: object = None
    paths: dict = dataclasses.field(default_factory=dict)
    through: tuple = ()
    uncaught: str = ""
    driver: str = ""
    server: object = None
    abrupt: str = ""
    says: str = ""
    together: bool = False


def unreadable(path):
    """A file that is there and cannot be read, for root as for anybody."""
    path.mkdir()


DRIVERS = HERE.parent / "crates"
# The Python tests' own, and each directory of judge/fakes by its name.
FAKES = {"slurm": ROOT / "tests/cluster-tools/bin"}
FAKES.update((path.name, path) for path in (HERE / "fakes").glob("*/"))
TOOLS = ("bash", "env", "cat", "gzip", "sleep")
# The discard port of this host, where nobody listens.
NOWHERE = "http://127.0.0.1:9"


@dataclasses.dataclass
class Seen:
    """What a run left."""

    stdout: bytes
    stderr: bytes
    status: object
    files: dict
    calls: list
    unused: list  # the lines of the case's HOST the program never came by
    folded: int = 0  # tracebacks taken down to their exception's text (Case.uncaught)
    broken: list = dataclasses.field(default_factory=list)  # what stand-ins failed at of themselves
    quiet: bool = False  # it said nothing, called nothing and changed no file


def reference():
    """The Python the comparison stands on, or None where the host has none."""
    for name in (os.environ.get("JUDGE_PYTHON"), "/usr/bin/python3", f"python{REFERENCE}"):
        found = name and shutil.which(name)
        if not found:
            continue
        said = subprocess.run([found, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                              capture_output=True, text=True, errors="replace", check=False)  # fmt: skip
        if said.stdout.strip() == REFERENCE:
            return found
    return None


class Runner:
    """Runs cases in ZONE. LIB is the package's parent directory, another for a broken copy."""

    def __init__(self, python, binary=None, zone=ZONE):
        self.python, self.binary, self.zone = python, binary, zone
        self.holder = tempfile.TemporaryDirectory(prefix="judge-")
        self.top = Path(self.holder.name)
        self.part = ""  # what the directories of its cases begin with, each right below TOP (world.py)
        self.clock, self.host = self.top / "clock.so", self.top / "host.so"
        self.lib = package_copy(self.top / "package")
        self.compile(self.lib)
        self.made_up = Counter()  # {a kind of HOST's settings: how many runs came by one}
        for library in (self.clock, self.host):
            source = HERE / f"{library.stem}.c"
            subprocess.run(
                ["cc", "-shared", "-fPIC", "-O2", "-o", str(library), str(source), "-ldl"], check=True
            )
        recorder, shown = self.top / "recorder", self.top / "shown"
        subprocess.run(["cc", "-O2", "-o", str(recorder), str(HERE / "stand_in.c")], check=True)
        os.link(recorder, shown)
        tools = self.top / "tools"
        tools.mkdir()
        (tools / "cat").write_text(STANDS.format(program=shown, target=shutil.which("cat")))
        (tools / "cat").chmod(0o755)
        self.watch = self.top / "watch.sh"
        self.watch.write_text(WATCH)
        self.paths = {"": f"{tools}:{sandbox_path(None, TOOLS)}"}
        for name, directory in FAKES.items():
            recorded = self.top / f"fakes-{name}"
            recorded.mkdir()
            for fake in directory.iterdir():
                (recorded / fake.name).write_text(STANDS.format(program=recorder, target=fake))
                (recorded / fake.name).chmod(0o755)
            self.paths[name] = f"{recorded}:{self.paths['']}"

    def compile(self, lib):
        """Compiles the package below LIB once for all runs. Each would else compile what it
        imports anew: none writes anything there (-B)."""
        # What does not compile is said here, and again by the run that comes to it.
        subprocess.run([self.python, "-I", "-m", "compileall", "-q", str(lib)], check=False)

    def python_argv(self, case, lib=None):
        lib = str(lib or self.lib)
        if case.driver:
            return [
                self.python,
                "-I",
                "-B",
                str(DRIVERS / case.driver / "judge/driver.py"),
                lib,
                case.program,
            ]
        return [self.python, "-I", "-B", "-c", LAUNCHER, lib, case.program]

    def binary_argv(self, case):
        if case.driver:
            return [str(Path(self.binary).with_name(f"{case.driver}-driver")), case.program]
        return [str(self.binary), case.program]

    def run(self, case, argv, place):
        """What CASE leaves when ARGV runs it, in PLACE made anew."""
        cleared(place)
        inside, calls = place / "run", place / CALLS
        inside.mkdir(parents=True)

        def filled(text):
            return str(text).replace("{dir}", str(inside))

        for name, content in case.files.items():
            path = inside / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, Path) and content.is_dir():
                shutil.copytree(content, path, symlinks=True)
            elif isinstance(content, Path):
                shutil.copy(content, path)
            elif callable(content):
                content(path)
            else:
                path.write_bytes(content if isinstance(content, bytes) else filled(content).encode())
        # One age for all of them, that of the judge's clock: a program may write it down.
        for path in (*inside.rglob("*"), inside):
            os.utime(path, (NOW, NOW), follow_symlinks=False)

        # As every host has them; a case that has none, or broken ones, names another file.
        facts = place / "facts.json"
        facts.write_text('{"service_uids": []}\n')
        env = {"PATH": self.paths[case.fakes], "HOME": str(inside), "LANG": "C.UTF-8", "TZ": self.zone,
               "USER": "user1", "CLUSTER_TOOLS_SLURM_SHARE": "", "CLUSTER_TOOLS_SITE": str(facts),
               "CLUSTER_TOOLS_USAGE_CONFIG": str(inside / "no-rules.json"), "JUDGE_CALLS": str(calls),
               "JUDGE_NOW": str(NOW), "LD_PRELOAD": str(self.clock), "https_proxy": NOWHERE,
               "BASH_ENV": str(self.watch), "JUDGE_BROKEN": str(place / "broken")}  # fmt: skip
        env.update({k: filled(v) for k, v in case.env.items() if v is not None})
        env = {k: v for k, v in env.items() if case.env.get(k, "") is not None}
        if case.prepare:
            case.prepare(inside)
        settings, used = place / "host", place / "host.used"
        lines = [f"path\t{path}\t{inside / name}" for path, name in case.paths.items()]
        if case.host is not None:
            fakes = self.paths[case.fakes].partition(":")[0]
            own = case.host(inside) if callable(case.host) else case.host
            lines += [filled(line).replace("{fakes}", fakes) for line in own]
        if lines:
            settings.write_text("".join(line.removeprefix("?") + "\n" for line in lines))
            env.update(JUDGE_HOST=str(settings), LD_PRELOAD=f"{self.clock}:{self.host}")
        argv = [*map(filled, case.through), *argv, *map(filled, case.args)]
        if case.server:
            case.server.begin(inside)
        before = looked(inside)
        if case.tty:
            out, err, status = on_terminal(argv, env, inside, case)
        else:
            out, err, status = plainly(argv, env, inside, case)
        called = calls.read_bytes().split(b"\0\n")[:-1] if calls.exists() else []
        if case.server:
            called += case.server.asked()
        came_by = {int(number) for number in used.read_text().split()} if used.exists() else set()
        self.made_up.update(
            {line.removeprefix("?").split("\t")[0] for n, line in enumerate(lines) if n in came_by}
        )
        quiet = not (out or err or called) and looked(inside) == before
        failed = place / "broken"
        broken = failed.read_text(errors="replace").splitlines() if failed.exists() else []
        unused = [line for n, line in enumerate(lines) if n not in came_by and not line.startswith("?")]
        seen = Seen(out, err, status, tree(inside), called, unused, broken=broken, quiet=quiet)
        if case.uncaught:
            seen.stderr, seen.folded = TRACEBACK.subn(case.uncaught.encode() + b": ", seen.stderr)
        for pattern, stands, _ in case.masks:

            def masked(data, pattern=pattern.encode(), stands=stands.encode()):
                return re.sub(pattern, stands, data)

            seen.stdout, seen.stderr = masked(seen.stdout), masked(seen.stderr)
            seen.calls = [masked(call) for call in seen.calls]
            seen.files = {name: (mode, masked(content) if isinstance(content, bytes) else content)
                          for name, (mode, content) in seen.files.items()}  # fmt: skip
        if case.together:
            seen.calls.sort()
        return seen


# A traceback up to the exception's own text: its frames name files and lines of the Python.
# Of one raised while another was handled only the last is the program's end.
_FRAMES = rb"Traceback \(most recent call last\):\n(?: .*\n)+"
_BEFORE = _FRAMES + rb"(?:(?!Traceback ).*\n)+?\n(?:During handling|The above exception) .*:\n\n"
TRACEBACK = re.compile(rb"(?:" + _BEFORE + rb")*" + _FRAMES + rb"[\w.]+(?:: |(?=\n))")


def looked(top):
    """What of the files under TOP a program that does something would change. Looked at without
    a trace: a directory listed otherwise is one used just now, which some programs judge by."""
    seen, left = set(), [str(top)]
    while left:
        directory = left.pop()
        try:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOATIME | os.O_NOFOLLOW)
        except PermissionError:  # of a mode, or an owner, that shows nothing
            continue
        try:
            for name in os.listdir(fd):
                try:
                    st = os.lstat(name, dir_fd=fd)
                except PermissionError:  # one that shows its names alone
                    seen.add((directory, name))
                    continue
                seen.add((directory, name, st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns))
                if stat.S_ISDIR(st.st_mode):
                    left.append(f"{directory}/{name}")
        finally:
            os.close(fd)
    return seen


def shows_nothing(case, run):
    """Why RUN of CASE is no run of the program to compare, or None (Case, ABRUPT)."""
    if run.status == "hung":
        return "it hung"
    if b"Traceback" in run.stderr and NOT_STARTED.search(run.stderr):
        return "the Python did not start: " + run.stderr.decode(errors="replace").strip().split("\n")[-1]
    if case.abrupt:
        return None
    typed = [key for _, key in case.keys]
    sent = case.signal or "JUDGE_END" in case.env or any(isinstance(k, int) or "\x03" in k for k in typed)
    if not sent and (run.status < 0 or run.status >= 126):
        return f"it ended with {run.status}: not started, or killed"
    if LACKS.search(run.stdout + run.stderr):
        return "a reply of Slurm's that the case made up lacks what every reader asks for"
    if run.broken:
        return "a stand-in failed of itself: " + "; ".join(sorted(set(run.broken))[:5])
    return None


def cleared(place):
    """PLACE removed, whatever modes a case gave to what is in it."""
    if place.is_dir():
        for _ in entries(place):
            pass
    shutil.rmtree(place, ignore_errors=True)


def unread(argv, env, cwd):
    ours, theirs = os.pipe()
    os.close(ours)
    try:
        done = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=theirs, stderr=subprocess.PIPE,
                              start_new_session=True, timeout=LIMIT, check=False)  # fmt: skip
    except subprocess.TimeoutExpired as e:
        return b"", e.stderr or b"", "hung"
    finally:
        os.close(theirs)
    return b"", done.stderr, done.returncode


def readable(source, seconds):
    """Whether SOURCE has something to read within SECONDS. By poll: the stand-in servers of all
    the cases hold more descriptors than select can name."""
    watched = select.poll()
    watched.register(source, select.POLLIN)
    return bool(watched.poll(seconds * 1000))


def ended(child, given=None):
    """What CHILD, the first of its session, still writes to its end, and how it ends: killed with
    all it started where that takes longer than LIMIT."""
    try:
        return (*child.communicate(given, timeout=LIMIT), child.returncode)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        return (*child.communicate(), "hung")


def plainly(argv, env, cwd, case):
    if case.unread:
        return unread(argv, env, cwd)
    with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as child:  # fmt: skip
        if not case.signal:
            return ended(child, case.stdin.encode())
        child.stdin.close()
        child.stdin = None  # communicate() would flush it
        pattern, number = case.signal
        seen, until = b"", time.monotonic() + LIMIT
        while not re.search(pattern.encode(), seen) and time.monotonic() < until:
            if readable(child.stdout, 0.2):
                more = os.read(child.stdout.fileno(), 65536)
                if not more:
                    break
                seen += more
        os.kill(child.pid, number)
        out, err, status = ended(child)
        return seen + out, err, status


def on_terminal(argv, env, cwd, case):
    """The run on a terminal of its own: what it draws, its standard error apart."""
    ours, theirs = pty.openpty()
    columns, lines = case.tty
    size = struct.pack("HHHH", lines, columns, 0, 0)
    fcntl.ioctl(theirs, termios.TIOCSWINSZ, size)
    before = termios.tcgetattr(theirs)
    env = {"TERM": "xterm-256color", **env}
    # setsid makes the terminal the program's own, so that a Ctrl-C typed there reaches it.
    argv = [shutil.which("setsid"), "--ctty", *argv]
    child = subprocess.Popen(argv, env=env, cwd=cwd, stdin=theirs, stdout=theirs, stderr=subprocess.PIPE)
    seen, keys, until, status = b"", list(case.keys), time.monotonic() + LIMIT, None
    from_here = 0
    while time.monotonic() < until:
        if readable(ours, 0.05):
            seen += os.read(ours, 65536)
        elif child.poll() is not None and not readable(ours, 0):  # what it drew as it ended is read
            status = child.returncode
            break
        if keys and (found := re.search(keys[0][0].encode(), seen[from_here:])):
            from_here += found.end()
            typed = keys.pop(0)[1]
            if isinstance(typed, int):
                os.kill(child.pid, typed)
            else:
                os.write(ours, typed.encode())
    if status is None:
        with contextlib.suppress(ProcessLookupError):  # ended this moment
            os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        status = "hung"
    err = child.stderr.read()
    child.stderr.close()
    if termios.tcgetattr(theirs) != before:
        err += b"\n[judge: the terminal's settings were not given back]\n"
    os.close(ours)
    os.close(theirs)
    return seen, err, status


def entries(top):
    """(path, its lstat) of everything under TOP, each made readable once it was looked at."""
    for path in sorted(top.iterdir()):
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode):
            path.chmod(st.st_mode | 0o700)
        yield path, st
        if stat.S_ISDIR(st.st_mode):
            yield from entries(path)


def held(path, st):
    """What the file PATH holds. A sparse file may say any size and hold nothing: one larger than
    a case ever writes is told by that size."""
    return path.read_bytes() if st.st_size <= 1 << 30 else f"{st.st_size} bytes in {st.st_blocks} blocks"


def tree(top):
    """{name: (mode, content)} of everything under TOP. Of a gzip file the content is what it
    holds: two libraries that deflate the same text give other bytes. A checksum of such a
    file, in a list beside it (sha256sum's), is compared by being right."""
    found, packed = {}, {}
    for path, st in entries(top):
        content = os.readlink(path) if path.is_symlink() else held(path, st) if path.is_file() else None
        if path.suffix == ".xlsx" and isinstance(content, bytes):
            content = workbook(content)
        if path.suffix == ".gz" and isinstance(content, bytes):
            packed[path] = hashlib.sha256(content).hexdigest()
            content = unpacked(content)
        found[path] = (stat.filemode(st.st_mode), content)
    for path, digest in packed.items():
        for beside, (mode, content) in list(found.items()):
            if beside.parent == path.parent and beside not in packed and isinstance(content, bytes):
                name = f"  {path.name}\n".encode()
                found[beside] = (mode, content.replace(digest.encode() + name, b"(its checksum)" + name))
    return {str(path.relative_to(top)): left for path, left in found.items()}


def unpacked(data):
    """What a gzip file says and holds: the start of its header (its flags, time and name), then
    the content; its bytes, marked, where it is not a whole one."""
    try:
        held = gzip.decompress(data)
    except (OSError, EOFError, zlib.error) as e:
        return f"[judge: no whole gzip file: {e}]\n".encode() + data
    name = data[10:].split(b"\0")[0] if len(data) > 3 and data[3] & 8 else b""
    return f"[gzip {data[:10].hex()} {name!r}]\n".encode() + held


def workbook(data):
    """What a workbook holds: each member as the archive names it, in its order, with its time,
    mode and method, then its bytes. How they are packed is the compressor's own."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            parts = [
                (m.filename, m.date_time, m.compress_type, oct(m.external_attr), book.read(m))
                for m in book.infolist()
            ]
    except (zipfile.BadZipFile, zlib.error, EOFError) as e:
        return f"[judge: no whole workbook: {e}]\n".encode() + data
    return b"".join(f"[{said}]\n".encode() + held + b"\n" for *said, held in parts)


def differences(old, new):
    """[(what differs, a text of how)] between two runs."""
    found = []
    for what in ("status", "stderr", "stdout", "calls", "files"):
        a, b = getattr(old, what), getattr(new, what)
        if a == b:
            continue
        if what == "files":
            names = sorted(n for n in {*a, *b} if a.get(n) != b.get(n))
            found.append((what, "\n".join(f"{n}: {file_difference(a.get(n), b.get(n))}" for n in names)))
        elif isinstance(a, bytes):
            lines = difflib.unified_diff(shown(a), shown(b), "python", "rust", lineterm="", n=1)
            found.append((what, "\n".join(list(lines)[:40])))
        elif what == "calls":
            lines = difflib.unified_diff(*(b"\n".join(x).decode(errors="backslashreplace").split("\n") for x in (a, b)),
                                         "python", "rust", lineterm="", n=1)  # fmt: skip
            found.append((what, "\n".join(list(lines)[:40])))
        else:
            found.append((what, f"python {a!r}\nrust   {b!r}"))
    return found


def file_difference(old, new):
    """How a file, (mode, content) or None, differs; one of many lines by its lines."""
    texts = [f[1] for f in (old, new) if f and isinstance(f[1], bytes) and f[1].count(b"\n") > 1]
    if len(texts) == 2 and old[0] == new[0]:
        lines = difflib.unified_diff(*map(shown, texts), "python", "rust", lineterm="", n=0)
        return "\n".join(f"{line:.300}" for line in list(lines)[2:30])
    return f"{old!r:.300} | {new!r:.300}"


def shown(data):
    return [line.encode("unicode_escape").decode() if "\x1b" in line else line
            for line in data.decode(errors="backslashreplace").split("\n")]  # fmt: skip


# What differs of a case that compared nothing, and of one whose second run ended in a traceback.
NOTHING, ENDED = "nothing compared", "traceback"


def judge(runner, case, place, ours, theirs, quiet=None):
    """The differences between the two programs' runs of one case; one in which both were quiet
    is put in QUIET."""
    old, new = runner.run(case, ours, place), runner.run(case, theirs, place)
    cleared(place)
    if case.through and REFUSED.encode() in old.stderr + new.stderr:
        return [(NOTHING, (old.stderr + new.stderr).decode(errors="replace"))]
    runs = (("first", old), ("second", new))
    empty = [(who, why) for who, run in runs if (why := shows_nothing(case, run))]
    if empty:
        return [(NOTHING, f"the {who} run: {why}") for who, why in empty]
    # In another zone the moment a case is made for may not come: what both did is compared there,
    # and no more is asked of it.
    asks = runner.zone == ZONE
    # The first run's alone: a second that does not say it differs, and is told as that.
    left = (content for _, content in old.files.values() if isinstance(content, bytes))
    if asks and case.says and case.says.encode() not in b"\n".join((old.stdout, old.stderr, *left)):
        said = old.stderr.decode(errors="replace")[-300:]
        return [(NOTHING, f"the first run never says {case.says!r} (Case.says); it says: {said}")]
    if asks and case.uncaught and (old.status != 1 or not old.folded):
        # What they left is told too: whether the two are equal is another question.
        unfit = f"no traceback, or the status {old.status}: Case.uncaught is not for this one"
        return [("status", unfit), *differences(old, new)]
    if quiet is not None and old.quiet and new.quiet:
        quiet.append(case)
    if b"Traceback (most recent" in new.stderr and b"Traceback (most recent" not in old.stderr:
        return [(ENDED, ""), *differences(old, new)]
    unused = [(who, line) for who, run in (("first", old), ("second", new)) for line in run.unused if asks]
    return differences(old, new) + [("host", f"the {who} run never came by {line!r}") for who, line in unused]


def every(runner, cases, jobs, ours, theirs, *, quiet=None, enough=None):
    """[(case, differences)] of CASES, JOBS at once; until ENOUGH(a result) says so."""
    results = []
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        waiting = {
            pool.submit(
                judge, runner, case, runner.top / f"{runner.part}case{i}", ours(case), theirs(case), quiet
            ): case
            for i, case in enumerate(cases)
        }
        for done in concurrent.futures.as_completed(waiting):
            results.append((waiting[done], done.result()))
            if enough and enough(results[-1]):
                for other in waiting:
                    other.cancel()
                break
    return results


# How many cases one process of the judge keeps going: what it does of its own for them, the
# making and reading of trees and the comparing, is Python's, one thread at a time.
EACH = 8


def in_parts(runner, load, jobs, ours, theirs):
    """What every() gives for the cases of LOAD(part, of), the quiet ones, how often each kind of HOST's
    settings was met, and {title of a case: its file, after LEFT for one left out} of all: by processes that each run the part of
    so many that LOAD gives them with that map of them all. The cases are made, their modules imported, after the
    fork: a server among them is a thread, which no fork takes along, and a directory one makes
    for itself must be no other's."""
    of = max(1, jobs // EACH)
    fork, parts = multiprocessing.get_context("fork"), []
    sys.stdout.flush()
    for part in range(of):
        got, given = fork.Pipe(duplex=False)
        share = jobs // of + (part < jobs % of)
        process = fork.Process(target=one_part, args=(given, runner, load, share, ours, theirs, part, of), daemon=True)  # fmt: skip
        process.start()
        given.close()
        parts.append((process, got))
    results, quiet, made_up, homes = [], [], Counter(), []
    for process, got in parts:
        try:
            said = got.recv()
        except EOFError:
            process.join()
            sys.exit(f"judge: a part of the run died with {process.exitcode}: nothing is judged")
        if isinstance(said, str):
            sys.exit(said)
        home, some, still, met = said
        homes.append(home)
        results += some
        quiet += still
        made_up += met
    if {sum(not of.startswith(LEFT) for of in home.values()) for home in homes} != {len(results)} or any(
        home != homes[0] for home in homes
    ):
        sys.exit(f"judge: {len(results)} cases run of {sorted(map(len, homes))}: nothing is judged")
    return results, quiet, made_up, homes[0]


def one_part(given, runner, load, jobs, ours, theirs, part, of):
    """One process's part of a run, sent to the one that started it: a text where there is no run."""

    def told(case):
        """CASE as far as a result shows it: what makes its files need not pass between processes."""
        return dataclasses.replace(case, files={}, prepare=None, host=None, paths={}, server=None)

    # What a module of cases makes for itself goes with the runner's directory: a process that
    # was forked removes nothing at its end.
    runner.part = f"p{part}"
    tempfile.tempdir = str(runner.top / runner.part)
    os.mkdir(tempfile.tempdir)
    try:
        (cases, home), quiet = load(part, of), []
        results = every(runner, cases, jobs, ours, theirs, quiet=quiet)
        given.send((home, [(told(c), found) for c, found in results], [*map(told, quiet)], runner.made_up))
    except SystemExit as e:
        given.send(str(e.code))


def named(names):
    """NAMES, or every program there are cases for."""
    found = sorted(p.stem for p in (HERE / "cases").glob("*.py") if p.stem != "__init__")
    unknown = set(names) - set(found)
    if unknown:
        sys.exit(f"judge: no cases for {', '.join(sorted(unknown))} (judge/cases has {', '.join(found)})")
    return [*dict.fromkeys(names)] or found


def programs(names):
    """{program: its case module} of NAMES."""
    return {name: importlib.import_module(f"cases.{name}") for name in names}


def fitting(names):
    """(those of NAMES whose breaks fit their Python, the others). A break that no longer fits proves
    nothing, and cases that take a name the Python has moved do not load: their program waits for the
    mending, and the others go on."""

    def look(given):
        unfit = {}
        for name in names:
            try:
                for part, old, _ in programs([name])[name].BREAKS:
                    broken_place(part, old)
            except SystemExit as e:
                unfit[name] = str(e)
            except (ImportError, AttributeError) as e:
                unfit[name] = f"judge: cases/{name}.py does not load beside this Python ({e}): mend it"
        given.send(unfit)

    # In a process of its own, as in_parts: this one imports no module of cases before it forks.
    fork = multiprocessing.get_context("fork")
    got, given = fork.Pipe(duplex=False)
    process = fork.Process(target=look, args=(given,), daemon=True)
    process.start()
    given.close()
    try:
        unfit = got.recv()
    except EOFError:
        sys.exit("judge: the files of cases cannot be read: nothing is judged")
    process.join()
    for name, why in unfit.items():
        print(f"{why}; {name} is left out", file=sys.stderr)
    return [name for name in names if name not in unfit], sorted(unfit)


def title(case):
    return f"{case.program}: {case.name}"


IN_FULL = 5  # of a program's differences, how many are shown whole; each is named


def said(results, made_up, quiet):
    """Prints what differed, grouped by what of a run it was; the exit status."""
    failed = sorted((r for r in results if r[1]), key=lambda r: (r[0].program, r[0].name))
    told = Counter()
    for case, found in failed:
        print(f"DIFFERS {case.program}: {case.name}")
        told[case.program] += 1
        if told[case.program] > IN_FULL:
            continue
        env = " ".join(f"{k}={v}" for k, v in case.env.items())
        print(f"  {env} {case.program} {' '.join(map(str, case.args))}")
        for what, how in found:
            print(f"  -- {what}\n" + "\n".join(f"     {line}" for line in how.split("\n")))
    for kind, runs in sorted(made_up.items()):
        print(f"made up: {kind} (judge/host.c), in {runs} runs")
    masks = sorted({(pattern, why) for case, _ in results for pattern, _, why in case.masks})
    for pattern, why in masks:
        print(f"masked: {pattern} ({why})")
    if uncaught := sum(1 for case, _ in results if case.uncaught):
        print(f"{uncaught} cases of a failure the Python leaves to a traceback: its last line is compared")
    if quiet:
        names = ", ".join(sorted(f"{case.program}: {case.name}" for case in quiet)[:10])
        print(
            f"{len(quiet)} cases in which both said, called and changed nothing, by their status alone: {names}"
        )
    empty = sum(1 for _, found in failed if found[0][0] == NOTHING)
    print(f"summary: {len(results)} cases, {len(failed)} differ, {empty} of them compared nothing")
    return 1 if failed or not results else 0


def broken_place(module, old):
    """The file of the package that has OLD to break in MODULE: once, or the break says nothing."""
    # Its own, or one it has from Ansible's (roles/cluster_tools_lib/vars, the shared modules).
    directories = ("roles/cluster_tools_lib/files/cluster_tools", "plugins/module_utils", "plugins/filter")
    places = (f"{directory}/{module}.py" for directory in directories)
    place = next(place for place in places if (ROOT / place).exists())
    if (count := (ROOT / place).read_text().count(old)) != 1:
        sys.exit(f"judge: {module}.py has {old!r} {count} times, not once: mend the break (judge/cases)")
    return place


def package_copy(top):
    """A copy of the package below TOP, with what it has from Ansible's; the directory it is in."""
    role = top / "roles/cluster_tools_lib"
    if not role.exists():
        for part in ("files", "vars"):
            shutil.copytree(ROOT / "roles/cluster_tools_lib" / part, role / part)
        for part in ("module_utils", "filter"):
            shutil.copytree(ROOT / "plugins" / part, top / "plugins" / part)
    return role / "files"


def broken_copy(top, module, old, new):
    """A copy of the package with OLD in MODULE made NEW; the directory it is in."""
    lib = package_copy(top)
    place = broken_place(module, old)
    (top / place).write_text((ROOT / place).read_text().replace(old, new))
    return lib


LEFT = "left out of "  # before the file of a case that this run does not have


def is_dead(case):
    """Whether it mounts a filesystem that answers nothing."""
    spec = case.files.get("world.json")
    return isinstance(spec, str) and '"dead"' in spec and bool(json.loads(spec).get("dead"))


def prove(runner, modules, jobs, dead=False):
    """Every break of every program caught by what the program then does; the exit status. One
    that only keeps it from starting, or from ending by itself, proves nothing of the cases, and
    one that shows by a traceback alone little: both are counted apart."""
    counted = Counter()
    for name, module in modules.items():
        every_case = module.cases()
        cases = [case for case in every_case if is_dead(case) == dead]
        for number, (part, old, new) in enumerate(module.BREAKS):
            lib = broken_copy(runner.top / f"broken-{name}-{number}", part, old, new)
            runner.compile(lib)
            by = {}  # {how it was caught: the case}

            def enough(result, by=by):
                case, found = result
                if found:
                    kinds = {NOTHING: "did not run", ENDED: "by a traceback"}
                    by.setdefault(kinds.get(found[0][0], "caught"), case.name)
                return "caught" in by

            every(runner, cases, jobs, runner.python_argv,
                  lambda case, lib=lib: runner.python_argv(case, lib), enough=enough)  # fmt: skip
            how = next((kind for kind in ("caught", "by a traceback", "did not run") if kind in by), "MISSED")
            if how == "MISSED" and len(cases) < len(every_case):
                how = "OPEN"  # perhaps a case of the other run (--dead) catches it
            print(f"{how}  {part}.py: {old!r} -> {new!r}" + (f"  ({by[how]})" if how in by else ""))
            counted[how] += 1
    total = sum(counted.values())
    print(f"summary: {total} breaks, {counted['MISSED']} missed, {counted['did not run']} only kept it from running, "
          f"{counted['by a traceback']} caught by a traceback alone, "
          f"{counted['OPEN']} open: perhaps for the cases left out (--dead)")  # fmt: skip
    return 1 if counted["MISSED"] or counted["did not run"] or not total else 0


def shift_seeds(by):
    """Every generator a case makes from a seed made from another, the same at each run of BY."""

    class Shifted(random.Random):
        def __new__(cls, seed=None):
            return super().__new__(cls)

        def __init__(self, seed=None):
            super().__init__(None if seed is None else f"{seed} {by}")

    random.Random = Shifted


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("run", "self", "prove", "probe"))
    parser.add_argument("programs", nargs="*")
    parser.add_argument("--binary", default=os.environ.get("CLUSTER_TOOLS_BINARY"))
    # Most cases wait more than they compute, so there may be more of them at once than CPUs.
    at_once = int(os.environ.get("JUDGE_JOBS") or len(os.sched_getaffinity(0)))
    parser.add_argument(
        "--jobs", type=int, default=at_once, help="cases at once ($JUDGE_JOBS, else the CPUs)"
    )
    parser.add_argument("--told", metavar="FILE", help="also write the counts of each file of cases there")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--corpus", metavar="DIRECTORY", help="probe: one of files to a target of rust/fuzz")
    parser.add_argument("--shift", type=int, default=0, help="make the cases' values from other seeds")
    parser.add_argument("--zone", default=ZONE, help=f"the time zone of the programs (default {ZONE})")
    parser.add_argument(
        "--dead",
        action="store_true",
        help="the cases with a dead filesystem alone, in a virtual machine alone",
    )
    args = parser.parse_args(argv)
    if args.dead and args.told:
        print(
            "judge: the few cases of --dead are no judgement of a program, and keep no record",
            file=sys.stderr,
        )
        return 2
    if args.dead and not dead_mounts().in_a_vm():
        print(
            "judge: --dead runs in a virtual machine alone: who is stuck there holds a node", file=sys.stderr
        )
        return 2
    if args.shift:
        shift_seeds(args.shift)
    # A shell that runs this beside other commands (&) has it ignore Ctrl-C, and so would every
    # program it runs: a case that ends one so would never end.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)
    python = reference()
    if not python:
        print(f"judge: no Python {REFERENCE} here ($JUDGE_PYTHON names one)", file=sys.stderr)
        return 2
    if args.action in ("run", "probe") and not (args.binary and os.access(args.binary, os.X_OK)):
        print("judge: --binary or $CLUSTER_TOOLS_BINARY names the built binary", file=sys.stderr)
        return 2
    if args.action == "probe":
        if args.corpus:
            import corpus

            return corpus.main(python, Path(args.binary).with_name("ct-probe"), args.corpus)
        import probe

        return probe.main(python, Path(args.binary).with_name("ct-probe"), args.seed)
    names, unfit = fitting(named(args.programs))
    runner = Runner(python, args.binary, args.zone)
    if args.action == "prove":
        return prove(runner, programs(names), args.jobs, args.dead) or int(bool(unfit))
    theirs, has = runner.python_argv, None
    if args.action == "run":
        theirs = runner.binary_argv
        has = subprocess.run(
            [args.binary, "--list"], capture_output=True, text=True, errors="replace", check=True
        ).stdout.split()

    def load(part, of):
        """Program by program, each part beginning at another: thousands of cases listen at a port
        of their own from when they are made, and those of the other parts are let go at once."""
        mine, needed, home, twice = [], set(), {}, set()
        first = part * len(names) // of
        for at, name in [*enumerate(names)][first:] + [*enumerate(names)][:first]:
            for i, case in enumerate(programs([name])[name].cases()):
                twice |= {title(case)} & set(home)
                home[title(case)] = name if is_dead(case) == args.dead else LEFT + name
                if home[title(case)] != name:
                    continue
                needed |= set() if case.driver else {case.program}
                if (at + i) % of == part:
                    mine.append(case)
        if has is not None and (lacking := needed - set(has)):
            sys.exit(f"judge: the binary has no {', '.join(sorted(lacking))}")
        if twice:
            sys.exit(f"judge: two cases of one name: {', '.join(sorted(twice))}")
        return mine, home

    results, quiet, made_up, home = in_parts(runner, load, args.jobs, runner.python_argv, theirs)
    left = sorted(name for name, of in home.items() if of.startswith(LEFT))
    if left and not args.dead:
        print(f"{len(left)} cases with a filesystem that answers nothing are left out, for a virtual machine "
              f"(judge.py {args.action} --dead): {', '.join(left)}")  # fmt: skip
    if args.told:
        # Of each file of cases: how many ran, how many differ, how many of these compared nothing, and
        # how many were left out.
        counts = {name: [0, 0, 0, 0] for name in (*names, *unfit)}
        for name in left:
            counts[home[name].removeprefix(LEFT)][3] += 1
        for case, found in results:
            count = counts[home[title(case)]]
            count[0] += 1
            count[1] += bool(found)
            count[2] += bool(found) and found[0][0] == NOTHING
        Path(args.told).write_text(json.dumps(counts))
    return said(results, made_up, quiet) or int(bool(unfit))


if __name__ == "__main__":
    sys.exit(main())
