#!/usr/bin/env python3
"""Which side of a program runs on this host, the Python or the Rust, and the way back.

    cluster-tools-side status              each program: the side that runs, and why
    cluster-tools-side back PROGRAM WHY    the Python at once, until `again`, over every deploy
    cluster-tools-side again PROGRAM       the Rust again
    cluster-tools-side apply               what the config says (a deploy)
    cluster-tools-side apply --check FILE  what would change with FILE for the config; exit 3 if
                                           something would
    cluster-tools-side failed UNIT         UNIT failed: what that says of its program (OnFailure=)
    cluster-tools-side metrics TEXTFILE    what node_exporter shows of it (a timer)

The launcher of each command (roles/cluster_tools_lib, command.j2) looks at two files at every
start, in SIDES: PROGRAM, put there by a deploy, says that the Rust is wanted; PROGRAM.held, put
there by a person, the config or `failed`, that it is not to run. What it then runs is
rust/PROGRAM of the live release, which is there only if the program was judged against that
release (release.py, rust): so both sides are of one release, one switch moves both, and without
it the Python runs. A program changes its side at its next start: no config and no state is
touched, which both sides read and write alike (rust/PORTING.md). One that runs all the time is
restarted; a run of a timer's that is under way ends as it began.

`apply` tries the way back first: before a program stays on the Rust, its launchers have to go to
the Rust, back to the Python and to the Rust again, or it is left on the Python and the deploy
fails.

`failed` blames the Rust only if the Python does what the Rust did not. A program whose second
start does no harm (REPEATABLE) is started again at once, on the Python. Any other may have failed
in the middle of an act, so it is held back and nothing is started: its timer's next turn runs the
Python, and that run says who is to blame. Where the Python fails too, neither side is: the Rust is
back and the alert says that the fault is in what both were given.

rust/SWITCH.md has the design. Python 3.9 or newer, standard library only.
"""

import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import time

LIB = "/usr/local/lib/cluster-tools"
CONFIG = "/etc/cluster-tools/rust.json"  # {"programs": [PROGRAM...], "held": {PROGRAM: why}}
SIDES = "/etc/cluster-tools/rust"
UNITS = "/etc/systemd/system"
BIN_DIRS = ("/usr/local/bin", "/usr/local/sbin", "/usr/local/libexec")
HELD, FAILED = ".held", ".failed"
PERSON, BY_CONFIG, FAILURE = "person", "config", "failure"  # who holds a program back
WAITS, RUST, BOTH = "waits", "rust", "both"  # whose fault a failure is
DROPIN = "90-cluster-tools-side.conf"
DROPIN_TOP = "# Managed by roles/cluster_tools_lib (cluster-tools-side apply)\n[Unit]\n"
DROPIN_TEXT = DROPIN_TOP + "OnFailure=cluster-tools-side@%n.service\n"
# systemd forgets a service that no loaded unit names once its run ended well, and with it when that
# run was, which `settle` judges by. The timer that looks at the runs is loaded wherever a program is
# on the Rust, so it names them, by the dependency that does least: it starts nothing and orders
# nothing (Before= would close a circle with a service of the early boot; JoinsNamespaceOf= would tie
# the services to one another). Only `systemctl reload` of this timer, which nothing calls, passes on.
TIMER = "cluster-tools-side.timer"
NAMES = "PropagatesReloadTo="
START_LIMIT = 1800  # seconds for one more run of a unit; its own TimeoutStartSec comes first
LOCK_WAIT = 240  # seconds a change waits for another: less than the timer's unit has
UP = 300  # seconds a program that runs all the time has to stay up to count as working
FORGETFUL = ("tmpfs", "ramfs", "rootfs")  # a root filesystem that is made anew at each boot
# The programs a second start of which does no harm wherever the first one ended: they measure,
# or set what a host is declared to have. Every other one acts on people, jobs, files or
# messages, or is not known here.
REPEATABLE = frozenset(
    "bmc_reachability host_drift io_fairness io_usage journald log_search login_reserve metrics neighbour_metrics "
    "pin_watch power_policy raid_metrics raid_policy service_budget tls_expiry".split()
)


def series(metric, value, /, **labels):
    """A line of node_exporter's text format."""
    said = ",".join(f'{key}="{one}"' for key, one in sorted(labels.items()))
    return f"{metric}{{{said}}} {value}\n"


class Wrong(Exception):
    """Why nothing was changed, in words."""


def boot():
    with open("/proc/sys/kernel/random/boot_id") as f:
        return f.read().strip()


def forgets(mounts="/proc/self/mounts"):
    """Whether this host has its files from an image at each boot."""
    with open(mounts, errors="replace") as f:
        kinds = [words[2] for words in map(str.split, f) if len(words) > 2 and words[1] == "/"]
    return bool(kinds) and kinds[-1] in FORGETFUL


class Host:
    def __init__(self, top="/", lib=LIB, bin_dirs=BIN_DIRS, systemctl="systemctl"):
        def below(path):
            return os.path.join(str(top), path.lstrip("/"))

        self.config, self.sides, self.unit_dir = below(CONFIG), below(SIDES), below(UNITS)
        self.lib, self.bin_dirs, self.systemctl = str(lib), bin_dirs, systemctl
        self.release = os.path.join(self.lib, "cluster_tools", os.pardir)
        self.proc = None

    def told(self, argv, env=None, limit=60):
        """(status, output) of a command of the host's, started by the live package's proc."""
        if not self.proc:
            path = os.path.join(self.lib, "cluster_tools", "proc.py")
            spec = importlib.util.spec_from_file_location("side_proc", path)
            self.proc = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.proc)
        return self.proc.outcome(argv, timeout=limit, env={**os.environ, **(env or {})})[:2]

    # --- what there is

    def names(self):
        found = os.listdir(self.sides) if os.path.isdir(self.sides) else []
        return {name for name in found if not name.startswith(".")}

    def wanted(self):
        return {name for name in self.names() if not name.endswith((HELD, FAILED))}

    def said(self, ending):
        """{program: what its file with ENDING says}."""
        found = (name for name in self.names() if name.endswith(ending))
        return {name[: -len(ending)]: self.read(name) for name in found}

    def read(self, name):
        try:
            with open(os.path.join(self.sides, name), encoding="utf-8", errors="replace") as f:
                said = json.load(f)
        except (OSError, ValueError):
            return {}
        return said if isinstance(said, dict) else {}

    def judged(self):
        """The programs whose Rust was judged against the live release."""
        directory = os.path.join(self.release, "rust")
        return set(os.listdir(directory)) if os.path.isdir(directory) else set()

    def launchers(self):
        """{program: [the path of each command of this host that runs it]}."""
        found = {}
        for directory in self.bin_dirs:
            for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
                program = self.program_of(os.path.join(directory, name))
                if program:
                    found.setdefault(program, []).append(os.path.join(directory, name))
        return found

    @staticmethod
    def program_of(path):
        """The program a launcher of ours at PATH runs, or None."""
        try:
            with open(path, "rb") as f:
                text = f.read(1 << 14).decode("utf-8", "replace")
        except OSError:
            return None
        found = re.search(r"^from cluster_tools\.(\w+) import main", text, re.M)
        return found[1] if found else None

    @staticmethod
    def asks(path):
        with open(path, "rb") as f:
            return b"CLUSTER_TOOLS_SIDE" in f.read(1 << 14)

    def units(self):
        """{unit: program} of the services that run a launcher of ours, from their files: a node
        image has no systemd to ask."""
        found = {}
        for name in sorted(os.listdir(self.unit_dir)) if os.path.isdir(self.unit_dir) else []:
            path = os.path.join(self.unit_dir, name)
            if not name.endswith(".service") or os.path.islink(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            for command in re.findall(r"^ExecStart=[-@:+!|]*(/\S+)", text, re.M):
                program = self.program_of(command)
                if program:
                    found[name] = program
        return found

    def shown(self, unit):
        """What systemd says of UNIT's last run, {} where there is none to ask."""
        keys = "Type,ActiveState,Result,ExecMainStartTimestampMonotonic,ExecMainExitTimestampMonotonic"
        status, text = self.told([self.systemctl, "show", "--no-pager", f"--property={keys}", "--", unit])
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line) if status == 0 else {}

    @staticmethod
    def ran(shown):
        """(when the last run began, how long it took or None), in seconds since boot."""
        began, ended = (
            int(shown.get(f"ExecMain{end}TimestampMonotonic") or 0) / 1e6 for end in ("Start", "Exit")
        )
        return began, ended - began if ended >= began > 0 else None

    def side(self, program, launchers=None):
        """The side each launcher of PROGRAM says it would run: one word where all agree."""
        paths = (self.launchers() if launchers is None else launchers).get(program, [])
        # One that does not know the question would run its program.
        said = {
            self.told([path], {"CLUSTER_TOOLS_SIDE": "say"})[1].strip()
            if self.asks(path)
            else "python, and asks no file"
            for path in paths
        }
        return said.pop() if len(said) == 1 else "mixed" if said else "none"

    # --- what changes it

    @contextlib.contextmanager
    def alone(self):
        """One change at a time: a deploy, a person and a failing unit may come at once. Wrong when
        another has not ended after LOCK_WAIT. Whoever can open a lock file can hold it: this
        one is root's alone, in a directory that everybody's launchers read. Its own lock and
        not the library's (files.alone): this command stands without it."""
        os.makedirs(self.sides, mode=0o755, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        with open(os.open(os.path.join(self.sides, ".lock"), flags, 0o600), "w") as lock:
            os.fchmod(lock.fileno(), 0o600)
            until = time.monotonic() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        raise Wrong(
                            f"another change of the sides has not ended after {LOCK_WAIT} s"
                        ) from None
                time.sleep(0.1)
            yield

    @staticmethod
    def put(path, text):
        fd, beside = tempfile.mkstemp(prefix=".new-", dir=os.path.dirname(path) or ".")
        with open(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(beside, 0o644)
        os.rename(beside, path)

    def write(self, name, **said):
        text = json.dumps({"at": int(time.time()), **said}, ensure_ascii=False, sort_keys=True)
        self.put(os.path.join(self.sides, name), text + "\n")

    def remove(self, name):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(self.sides, name))

    def tried(self, paths):
        """What stands for the launchers at PATHS as they are: tried once, not at each deploy."""
        digest = hashlib.sha256()
        for path in paths:
            with open(path, "rb") as f:
                digest.update(path.encode() + b"\0" + f.read())
        return digest.hexdigest()[:16]

    def turn(self, program, launchers):
        """PROGRAM to the Rust, once its way back was tried."""
        said = self.read(program)
        for step, expected in enumerate(("python", "rust", "python", "rust")):
            if expected == "python":
                self.write(program + HELD, by=BY_CONFIG, why="the way back is tried")
            else:
                self.remove(program + HELD)
            if step == 0:
                self.write(program, **said)
            found = self.side(program, launchers)
            if found != expected:
                self.remove(program)
                self.remove(program + HELD)
                raise Wrong(
                    f"{program}: its launcher said {found} where {expected} was due; it stays on the Python"
                )
        self.write(program, **{**said, "tried": self.tried(launchers[program])})

    def renew(self, programs):
        """Restart the units that run all the time on PROGRAMS: they are on the side they started
        on. A timer's run is let end: stopped halfway, one that acts would leave half."""
        for unit in sorted(unit for unit, program in self.units().items() if program in programs):
            kind = self.shown(unit).get("Type") if "@." not in unit else None
            if kind and kind != "oneshot":
                if self.told([self.systemctl, "try-restart", "--", unit], limit=START_LIMIT)[0]:
                    raise Wrong(f"{unit} did not restart (journalctl -u {unit})")

    def handlers(self, wanted, check):
        """OnFailure= for the units of the programs WANTED, and the timer's names for them, and for no
        other: (the files that are there now, the units it was changed for)."""
        mine = sorted(unit for unit, program in self.units().items() if program in wanted)
        due = dict.fromkeys(mine, DROPIN_TEXT)
        named = [unit for unit in mine if "@." not in unit]  # a template has no run of its own
        if named:
            due[TIMER] = DROPIN_TOP + "".join(f"{NAMES}{unit}\n" for unit in named)
        have = {}
        for name in os.listdir(self.unit_dir) if os.path.isdir(self.unit_dir) else []:
            path = os.path.join(self.unit_dir, name, DROPIN)
            if name.endswith(".d") and os.path.exists(path):
                with open(path, encoding="utf-8", errors="replace") as f:
                    have[name[: -len(".d")]] = f.read()
        changed = sorted(unit for unit in {*due, *have} if due.get(unit) != have.get(unit))
        for unit in changed if not check else []:
            directory = os.path.join(self.unit_dir, f"{unit}.d")
            if unit in due:
                os.makedirs(directory, mode=0o755, exist_ok=True)
                self.put(os.path.join(directory, DROPIN), due[unit])
            else:
                os.unlink(os.path.join(directory, DROPIN))
                with contextlib.suppress(OSError):  # another's drop-in is in it
                    os.rmdir(directory)
        if changed and not check:
            self.told([self.systemctl, "daemon-reload"])  # an image has none, and reads them at boot
        return [os.path.join(self.unit_dir, f"{unit}.d", DROPIN) for unit in sorted(due)], changed

    def apply(self, check=None):
        """This host as the config says: which programs are on the Rust, and which the config
        holds back. A hold of a person's or of a failure is left as it is. CHECK: a file to read for
        the config; nothing is changed then."""
        try:
            with open(check or self.config, encoding="utf-8") as f:
                said = json.load(f)
        except FileNotFoundError:
            said = {}
        listed, holds = set(said.get("programs") or ()), dict(said.get("held") or {})
        changed, launchers, judged = [], self.launchers(), self.judged()
        self.known(listed | set(holds))
        with self.alone() if not check else contextlib.nullcontext():
            here, wanted, held = listed & set(launchers), self.wanted(), self.said(HELD)
            sides = {program: self.side(program, launchers) for program in here | (wanted & set(launchers))}
            for program in sorted(wanted - here):
                changed.append(f"{program}: python")
                if not check:
                    for ending in (
                        "",
                        FAILED,
                        *([] if held.get(program, {}).get("by") == PERSON else [HELD]),
                    ):
                        self.remove(program + ending)
            for program, why in sorted(holds.items()):
                if program in launchers and held.get(program, {}).get("by") in (None, BY_CONFIG, FAILURE):
                    if (held.get(program, {}).get("by"), held.get(program, {}).get("why")) != (
                        BY_CONFIG,
                        why,
                    ):
                        changed.append(f"{program}: held back")
                        if not check:
                            self.write(program + HELD, by=BY_CONFIG, why=why)
            for program in sorted(held):
                if held[program].get("by") == BY_CONFIG and program not in holds and program in here:
                    changed.append(f"{program}: no longer held back")
                    if not check:
                        self.remove(program + HELD)
            held = self.said(HELD) if not check else {**held, **{p: {} for p in holds}}
            for program in sorted(here):
                if program not in wanted:
                    changed.append(f"{program}: rust")
                    if not check:
                        took = {u: self.ran(self.shown(u))[1] for u, own in self.units().items() if own == program and "@." not in u}  # fmt: skip
                        self.write(program, python_seconds={u: s for u, s in took.items() if s is not None})
                if program in held or program not in judged:
                    continue
                if self.read(program).get("tried") != self.tried(launchers[program]):
                    if program in wanted:
                        changed.append(f"{program}: its way back is tried")
                    if not check:
                        self.turn(program, launchers)
            files, units = self.handlers(here, check)
            changed += [f"{unit}: {'names the units' if unit == TIMER else 'OnFailure'}" for unit in units]
        if not check:
            self.renew({program for program, side in sides.items() if side != self.side(program, launchers)})
        return {"changed": changed, "files": files, "waits": sorted(here - judged - set(held)),
                "held": {program: one.get("why", "") for program, one in sorted(held.items())}}  # fmt: skip

    def known(self, programs):
        """Refuse a name that no binary has: there is one to ask once a release has any."""
        binary = os.path.join(self.release, "cluster-tools")
        if programs and os.path.exists(binary):
            unknown = sorted(programs - set(self.told([binary, "--list"])[1].split()))
            if unknown:
                raise Wrong(f"{', '.join(unknown)}: not in the binary")

    def back(self, program, why, by=PERSON):
        with self.alone():
            if program not in self.launchers():
                raise Wrong(f"{program}: no command of this host runs it")
            before = self.side(program)
            self.write(program + HELD, by=by, why=why)
            found = self.side(program)
        if found != "python":
            raise Wrong(f"{program}: its launcher says {found}: {self.sides} is not what it reads")
        if before != found:
            self.renew({program})

    def again(self, program):
        with self.alone():
            by = self.said(HELD).get(program, {}).get("by")
            if by is None:
                raise Wrong(f"{program} is not held back here")
            if by == BY_CONFIG:
                raise Wrong(
                    f"{program} is held back by the config (cluster_tools_lib_rust_held): a deploy would hold it again"
                )
            self.remove(program + HELD)
            self.remove(program + FAILED)
        self.renew({program})

    # --- a failure

    def failed(self, unit):
        """What the failure of UNIT says, in words; None where the Rust had no part."""
        program = self.units().get(re.sub(r"@.*(?=\.service$)", "@", unit))
        if not program:
            return None
        before, hold = self.said(FAILED).get(program, {}), self.said(HELD).get(program, {})
        if self.side(program) != "rust":
            if hold.get("by") == FAILURE and before.get("verdict") == WAITS and before.get("unit") == unit:
                return self.neither(program, unit)
            return None
        self.write(program + FAILED, unit=unit, verdict=WAITS, boot=boot(), since=time.monotonic())
        self.back(program, f"{unit} failed on the Rust", FAILURE)
        if program not in REPEATABLE and self.shown(unit).get("Type") == "oneshot":
            return f"{program}: {unit} failed on the Rust. Its next turn runs the Python: nothing is started before"
        self.told(
            [self.systemctl, "reset-failed", "--", unit]
        )  # or its start limit could answer for the Python
        if self.told([self.systemctl, "start", "--", unit], limit=START_LIMIT)[0]:
            return self.neither(program, unit)
        if program not in REPEATABLE:
            return f"{program}: {unit} failed on the Rust and was started on the Python"
        return self.blamed(program, unit)

    def neither(self, program, unit):
        with self.alone():
            self.write(program + FAILED, unit=unit, verdict=BOTH, boot=boot(), since=time.monotonic())
            if self.said(HELD).get(program, {}).get("by") == FAILURE:
                self.remove(program + HELD)
        return f"{program}: {unit} fails on the Python too: the fault is in what both were given, and the Rust is back"

    def blamed(self, program, unit):
        with self.alone():
            self.write(program + FAILED, unit=unit, verdict=RUST)
        return f"{program}: {unit} failed on the Rust and ran on the Python: it stays there (cluster-tools-side again {program})"

    def settle(self):
        """What the runs since say of each failure: a run of the Python that came through blames
        the Rust, one of the Rust after both had failed ends the matter."""
        for program, said in self.said(FAILED).items():
            if said.get("verdict") not in (WAITS, BOTH) or not said.get("unit"):
                continue
            shown = self.shown(said["unit"])
            began, took = self.ran(shown)
            up = time.monotonic() - began > UP and shown.get("ActiveState") == "active"
            since = said.get("since", 0) if said.get("boot") == boot() else 0
            if shown.get("Result") != "success" or began <= since or not (up or took is not None):
                continue
            if said["verdict"] == WAITS:
                self.blamed(program, said["unit"])
            else:
                self.remove(program + FAILED)

    def metrics(self):
        self.settle()
        wanted, held, failed = self.wanted(), self.said(HELD), self.said(FAILED)
        launchers, units, lines = self.launchers(), self.units(), []
        for program in sorted((wanted | set(held)) & set(launchers)):
            side = self.side(program, launchers)
            if program in wanted:
                lines.append(series("cluster_tools_rust", int(side == "rust"), program=program))
            if program in held:
                by = held[program].get("by", PERSON)
                kept = "no" if by == PERSON and forgets() else "yes"
                lines.append(series("cluster_tools_rust_held", 1, program=program, by=by, kept=kept))
            if program in failed:
                said = failed[program]
                lines.append(
                    series(
                        "cluster_tools_rust_failed",
                        1,
                        program=program,
                        name=said.get("unit", ""),
                        verdict=said.get("verdict", ""),
                    )
                )
            for unit, before in sorted(self.read(program).get("python_seconds", {}).items()):
                lines.append(
                    series(
                        "cluster_tools_run_seconds",
                        round(before, 3),
                        program=program,
                        name=unit,
                        side="python",
                    )
                )
            for unit in sorted(
                u for u, own in units.items() if own == program and side == "rust" and "@." not in u
            ):
                took = self.ran(self.shown(unit))[1]
                if took is not None:
                    lines.append(
                        series(
                            "cluster_tools_run_seconds",
                            round(took, 3),
                            program=program,
                            name=unit,
                            side="rust",
                        )
                    )
        return "".join(sorted(lines))


def main(argv, host=None):
    host = host or Host()
    action, words = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if action == "status" and not words:
            held, failed, launchers = host.said(HELD), host.said(FAILED), host.launchers()
            for program in sorted(host.wanted() | set(held)):
                why = (
                    f"  held back by {held[program].get('by', PERSON)}: {held[program].get('why', '')}"
                    if program in held
                    else ""
                )
                what = (
                    f"  {failed[program].get('unit')}: {failed[program].get('verdict')}"
                    if program in failed
                    else ""
                )
                waits = (
                    ""
                    if program in held or program in host.judged()
                    else "  no judged binary for this release"
                )
                print(f"{program}: {host.side(program, launchers)}{why}{waits}{what}")
        elif action == "apply" and (not words or (words[0] == "--check" and len(words) == 2)):
            said = host.apply(*words[1:])
            print(json.dumps(said, ensure_ascii=False))
            return 3 if words and said["changed"] else 0
        elif action == "back" and len(words) == 2:
            host.back(*words)
            print(f"{words[0]}: python from its next start on")
            if forgets():
                print("This node has its files from an image: at its next boot it forgets this. To keep it, name the "
                      "program in cluster_tools_lib_rust_held, deploy, and build the image.")  # fmt: skip
        elif action == "again" and len(words) == 1:
            host.again(words[0])
            print(f"{words[0]}: {host.side(words[0])} from its next start on")
        elif action == "failed" and len(words) == 1:
            print(host.failed(words[0]) or f"{words[0]}: the Rust had no part in it")
        elif action == "metrics" and len(words) == 1:
            host.put(words[0], host.metrics())
        else:
            print(__doc__.split("\n\n")[1], file=sys.stderr)
            return 2
    except Wrong as e:
        print(f"cluster-tools-side: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
