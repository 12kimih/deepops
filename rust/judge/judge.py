#!/usr/bin/env python3
"""The judge of the Rust port: the Python program and the Rust one on the same inputs.

    judge.py run [PROGRAM ...] [--binary PATH] [--jobs N]   each case of judge/cases, both programs
    judge.py self [PROGRAM ...]      the Python against itself: a case that differs is no case
    judge.py prove [PROGRAM ...]     copies of the Python, each broken in one place (BREAKS of
                                     a case file): each must be caught by a case
    judge.py probe [--binary PATH] [--seed N]   the shared functions on made-up values
                                                (judge/probe.py)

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
import dataclasses
import difflib
import fcntl
import gzip
import hashlib
import importlib
import os
import pty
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
import zlib
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tests/lib"), str(ROOT / "tests/cluster-tools")]
from sandbox_path import sandbox_path  # noqa: E402
from world import REFUSED  # noqa: E402

# The oldest Python the package supports: newer ones word some messages of argparse and json
# otherwise.
REFERENCE = "3.9"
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
sys.exit(import_module("cluster_tools." + sys.argv.pop(1)).main())
"""

# Stands before a fake program on PATH and writes down how it was called.
RECORDER = """#!/bin/bash
printf '%s\\0' "${{0##*/}}" "$@" >>"$JUDGE_CALLS"
printf '\\n' >>"$JUDGE_CALLS"
exec {target} "$@"
"""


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
    with 1, and the case is listed in PORTING.md, Known differences."""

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
    """Runs cases. LIB is the package's parent directory, another for a broken copy."""

    def __init__(self, python, binary=None):
        self.python, self.binary = python, binary
        self.lib = ROOT / "roles/cluster_tools_lib/files"
        self.holder = tempfile.TemporaryDirectory(prefix="judge-")
        self.top = Path(self.holder.name)
        self.clock, self.host = self.top / "clock.so", self.top / "host.so"
        self.made_up = Counter()  # {a kind of HOST's settings: how many runs came by one}
        for library in (self.clock, self.host):
            source = HERE / f"{library.stem}.c"
            subprocess.run(
                ["cc", "-shared", "-fPIC", "-O2", "-o", str(library), str(source), "-ldl"], check=True
            )
        self.paths = {"": sandbox_path(None, TOOLS)}
        for name, directory in FAKES.items():
            recorded = self.top / f"fakes-{name}"
            recorded.mkdir()
            for fake in directory.iterdir():
                (recorded / fake.name).write_text(RECORDER.format(target=fake))
                (recorded / fake.name).chmod(0o755)
            self.paths[name] = f"{recorded}:{self.paths['']}"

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

        env = {"PATH": self.paths[case.fakes], "HOME": str(inside), "LANG": "C.UTF-8", "TZ": "Asia/Seoul",
               "USER": "user1", "CLUSTER_TOOLS_SLURM_SHARE": "", "CLUSTER_TOOLS_SITE": str(inside / "no-site.json"),
               "CLUSTER_TOOLS_USAGE_CONFIG": str(inside / "no-rules.json"), "JUDGE_CALLS": str(calls),
               "JUDGE_NOW": str(NOW), "LD_PRELOAD": str(self.clock), "https_proxy": NOWHERE}  # fmt: skip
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
        unused = [line for n, line in enumerate(lines) if n not in came_by and not line.startswith("?")]
        seen = Seen(out, err, status, tree(inside), called, unused)
        if case.uncaught:
            seen.stderr, seen.folded = TRACEBACK.subn(case.uncaught.encode() + b": ", seen.stderr)
        for pattern, stands, _ in case.masks:

            def masked(data, pattern=pattern.encode(), stands=stands.encode()):
                return re.sub(pattern, stands, data)

            seen.stdout, seen.stderr = masked(seen.stdout), masked(seen.stderr)
            seen.calls = [masked(call) for call in seen.calls]
            seen.files = {name: (mode, masked(content) if isinstance(content, bytes) else content)
                          for name, (mode, content) in seen.files.items()}  # fmt: skip
        return seen


# A traceback up to the exception's own text: its frames name files and lines of the Python.
# Of one raised while another was handled only the last is the program's end.
_FRAMES = rb"Traceback \(most recent call last\):\n(?: .*\n)+"
_BEFORE = _FRAMES + rb"(?:(?!Traceback ).*\n)+?\n(?:During handling|The above exception) .*:\n\n"
TRACEBACK = re.compile(rb"(?:" + _BEFORE + rb")*" + _FRAMES + rb"[\w.]+(?:: |(?=\n))")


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


def plainly(argv, env, cwd, case):
    if case.unread:
        return unread(argv, env, cwd)
    with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as child:  # fmt: skip
        if not case.signal:
            try:
                out, err = child.communicate(case.stdin.encode(), timeout=LIMIT)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                out, err = child.communicate()
                return out, err, "hung"
            return out, err, child.returncode
        child.stdin.close()
        pattern, number = case.signal
        seen, until = b"", time.monotonic() + LIMIT
        while not re.search(pattern.encode(), seen) and time.monotonic() < until:
            if readable(child.stdout, 0.2):
                more = os.read(child.stdout.fileno(), 65536)
                if not more:
                    break
                seen += more
        os.kill(child.pid, number)
        out, err = child.stdout.read(), child.stderr.read()
        return seen + out, err, child.wait()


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
        elif child.poll() is not None:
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
        child.kill()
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


def tree(top):
    """{name: (mode, content)} of everything under TOP. Of a gzip file the content is what it
    holds: two libraries that deflate the same text give other bytes. A checksum of such a
    file, in a list beside it (sha256sum's), is compared by being right."""
    found, packed = {}, {}
    for path, st in entries(top):
        content = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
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
    name = data[10:].split(b"\0")[0] if data[3] & 8 else b""
    return f"[gzip {data[:10].hex()} {name!r}]\n".encode() + held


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


def judge(runner, case, place, ours, theirs):
    """The differences between the two programs' runs of one case."""
    old, new = runner.run(case, ours, place), runner.run(case, theirs, place)
    cleared(place)
    if old.status in (-signal.SIGABRT, 128 + signal.SIGABRT):
        return [
            ("status", "the Python was aborted, as a command of the case's HOST that fails does: no case")
        ]
    if old.status == "hung":
        return [("status", "the Python hung: no case")]
    if case.through and REFUSED.encode() in old.stderr + new.stderr:
        return [("status", (old.stderr + new.stderr).decode(errors="replace"))]
    if case.uncaught and (old.status != 1 or not old.folded):
        return [("status", f"no traceback, or the status {old.status}: Case.uncaught is not for this one")]
    unused = [(who, line) for who, run in (("first", old), ("second", new)) for line in run.unused]
    return differences(old, new) + [("host", f"the {who} run never came by {line!r}") for who, line in unused]


def every(runner, cases, jobs, ours, theirs, stop_at=None):
    """[(case, differences)] of CASES, JOBS at once; until STOP_AT cases differ."""
    results = []
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        waiting = {
            pool.submit(judge, runner, case, runner.top / f"case{i}", ours(case), theirs(case)): case
            for i, case in enumerate(cases)
        }
        for done in concurrent.futures.as_completed(waiting):
            results.append((waiting[done], done.result()))
            if stop_at and sum(1 for _, found in results if found) >= stop_at:
                for other in waiting:
                    other.cancel()
                break
    return results


def programs(names):
    """{program: its case module} of NAMES, or of every one there is."""
    found = sorted(p.stem for p in (HERE / "cases").glob("*.py") if p.stem != "__init__")
    unknown = set(names) - set(found)
    if unknown:
        sys.exit(f"judge: no cases for {', '.join(sorted(unknown))} (judge/cases has {', '.join(found)})")
    return {name: importlib.import_module(f"cases.{name}") for name in names or found}


def said(results, made_up):
    """Prints what differed, grouped by what of a run it was; the exit status."""
    failed = sorted((r for r in results if r[1]), key=lambda r: r[0].name)
    for case, found in failed[:20]:
        env = " ".join(f"{k}={v}" for k, v in case.env.items())
        print(f"DIFFERS {case.program}: {case.name}\n  {env} {case.program} {' '.join(map(str, case.args))}")
        for what, how in found:
            print(f"  -- {what}\n" + "\n".join(f"     {line}" for line in how.split("\n")))
    if len(failed) > 20:
        print(f"... and {len(failed) - 20} more: " + ", ".join(case.name for case, _ in failed[20:]))
    for kind, runs in sorted(made_up.items()):
        print(f"made up: {kind} (judge/host.c), in {runs} runs")
    masks = sorted({(pattern, why) for case, _ in results for pattern, _, why in case.masks})
    for pattern, why in masks:
        print(f"masked: {pattern} ({why})")
    if uncaught := sum(1 for case, _ in results if case.uncaught):
        print(f"{uncaught} cases of a failure the Python leaves to a traceback: its last line is compared")
    print(f"summary: {len(results)} cases, {len(failed)} differ")
    return 1 if failed or not results else 0


def broken_copy(top, module, old, new):
    """A copy of the package with OLD in MODULE made NEW; the directory it is in."""
    role = top / "roles/cluster_tools_lib"
    if not role.exists():
        for part in ("files", "vars"):
            shutil.copytree(ROOT / "roles/cluster_tools_lib" / part, role / part)
        for part in ("module_utils", "filter"):
            shutil.copytree(ROOT / "plugins" / part, top / "plugins" / part)
    # Its own, or one it has from Ansible's (roles/cluster_tools_lib/vars, the shared modules).
    directories = ("roles/cluster_tools_lib/files/cluster_tools", "plugins/module_utils", "plugins/filter")
    places = (f"{directory}/{module}.py" for directory in directories)
    place = next(place for place in places if (ROOT / place).exists())
    text = (ROOT / place).read_text()
    if text.count(old) != 1:
        sys.exit(f"judge: {module}.py has {old!r} {text.count(old)} times, not once")
    (top / place).write_text(text.replace(old, new))
    return role / "files"


def prove(runner, modules, jobs):
    """Every break of every program caught; the exit status."""
    missed = total = 0
    for name, module in modules.items():
        cases = module.cases()
        for number, (part, old, new) in enumerate(module.BREAKS):
            total += 1
            lib = broken_copy(runner.top / f"broken-{name}-{number}", part, old, new)
            results = every(runner, cases, jobs, runner.python_argv, lambda case, lib=lib: runner.python_argv(case, lib),
                            stop_at=1)  # fmt: skip
            caught = next((case.name for case, found in results if found), None)
            print(
                f"{'caught' if caught else 'MISSED'}  {part}.py: {old!r} -> {new!r}"
                + (f"  ({caught})" if caught else "")
            )
            missed += not caught
    print(f"summary: {total} breaks, {missed} missed")
    return 1 if missed or not total else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("run", "self", "prove", "probe"))
    parser.add_argument("programs", nargs="*")
    parser.add_argument("--binary", default=os.environ.get("CLUSTER_TOOLS_BINARY"))
    parser.add_argument("--jobs", type=int, default=len(os.sched_getaffinity(0)))
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    python = reference()
    if not python:
        print(f"judge: no Python {REFERENCE} here ($JUDGE_PYTHON names one)", file=sys.stderr)
        return 2
    if args.action in ("run", "probe") and not (args.binary and os.access(args.binary, os.X_OK)):
        print("judge: --binary or $CLUSTER_TOOLS_BINARY names the built binary", file=sys.stderr)
        return 2
    if args.action == "probe":
        import probe

        return probe.main(python, Path(args.binary).with_name("ct-probe"), args.seed)
    modules = programs(args.programs)
    runner = Runner(python, args.binary)
    if args.action == "prove":
        return prove(runner, modules, args.jobs)
    cases = [case for module in modules.values() for case in module.cases()]
    theirs = runner.python_argv
    if args.action == "run":
        theirs = runner.binary_argv
        has = subprocess.run(
            [args.binary, "--list"], capture_output=True, text=True, errors="replace", check=True
        ).stdout.split()
        lacking = sorted({case.program for case in cases if not case.driver} - set(has))
        if lacking:
            print(f"judge: the binary has no {', '.join(lacking)}", file=sys.stderr)
            return 1
    names = [f"{case.program}: {case.name}" for case in cases]
    twice = {name for name in names if names.count(name) > 1}
    if twice:
        sys.exit(f"judge: two cases of one name: {', '.join(sorted(twice))}")
    return said(every(runner, cases, args.jobs, runner.python_argv, theirs), runner.made_up)


if __name__ == "__main__":
    sys.exit(main())
