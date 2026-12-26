#!/usr/bin/env python3
"""Which side of a program runs on this host, the Python or the Rust, and the way back.

    side.py status                  each switched program: the side that runs, and why
    side.py set [PROGRAM ...]       the Rust for those of these programs that this host has, and
                                    for no other (a deploy)
    side.py back PROGRAM WHY        the Python at once, until `again`; a deploy keeps it so
    side.py again PROGRAM           the Rust again
    side.py failed UNIT             UNIT failed: if its program is on the Rust, go back, run it
                                    once more, and stay back if the Python does what the Rust
                                    did not
    side.py metrics TEXTFILE        what node_exporter shows of it

The launcher of each command (templates/command.j2) asks two files at every start, in SIDES:
PROGRAM, put there by a deploy, says that the Rust is wanted; PROGRAM.held, put there by a person
or by `failed`, that it is not to run. The binary is the live release's, beside the package
(release.py, rust), so both sides are of one release and one switch moves both; where a release
has no binary the Python runs. So a program changes its side at its next start: no config and no
state is touched, which both sides read and write alike (rust/PORTING.md). One that runs all the
time is restarted; a run of a timer's that is under way ends as it began.

`set` tries the way back first: before a program stays on the Rust, its launchers have to go to
the Rust, back to the Python and to the Rust again, or it is left on the Python and the deploy
fails. Python 3.9 or newer, standard library only.
"""

import contextlib
import fcntl
import importlib.util
import json
import os
import re
import sys
import tempfile
import time

LIB = "/usr/local/lib/cluster-tools"
SIDES = "/etc/cluster-tools/rust"
BIN_DIRS = ("/usr/local/bin", "/usr/local/sbin", "/usr/local/libexec")
HELD = ".held"
START_LIMIT = 1800  # seconds for one more run of a unit; its own TimeoutStartSec comes first
IMAGE = "/warewulf"  # there on a node booted from an image, whose files are its image's
RUN = ("ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic")


class Wrong(Exception):
    """Why nothing was changed, in words."""


class Host:
    def __init__(self, lib=LIB, sides=SIDES, bin_dirs=BIN_DIRS, systemctl="systemctl"):
        self.lib, self.sides, self.bin_dirs, self.systemctl = str(lib), str(sides), bin_dirs, systemctl
        self.proc = None
        self.binary = os.path.join(self.lib, "cluster_tools", os.pardir, "cluster-tools")

    def told(self, argv, env=None, limit=60):
        """(status, output) of a command of the host's, started by the live package's proc."""
        if not self.proc:
            path = os.path.join(self.lib, "cluster_tools", "proc.py")
            spec = importlib.util.spec_from_file_location("side_proc", path)
            self.proc = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.proc)
        return self.proc.outcome(argv, timeout=limit, env={**os.environ, **(env or {})})[:2]

    # --- what there is

    def files(self):
        """(the programs the Rust is wanted for, {program held back: why})."""
        names = os.listdir(self.sides) if os.path.isdir(self.sides) else []
        names = [name for name in names if not name.startswith(".")]
        held = {name[: -len(HELD)]: self.read(name).get("why", "") for name in names if name.endswith(HELD)}
        return {name for name in names if not name.endswith(HELD)}, held

    def read(self, name):
        try:
            with open(os.path.join(self.sides, name), encoding="utf-8", errors="replace") as f:
                said = json.load(f)
        except (OSError, ValueError):
            return {}
        return said if isinstance(said, dict) else {}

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

    def units(self):
        """{unit: program} of the services that run a launcher of ours."""
        _, listed = self.told(
            [self.systemctl, "list-unit-files", "--type=service", "--plain", "--no-legend", "--no-pager"]
        )
        names = [
            line.split()[0] for line in listed.splitlines() if line.strip() and "@." not in line.split()[0]
        ]
        return self.programs_of(names) if names else {}

    def programs_of(self, units):
        _, shown = self.told([self.systemctl, "show", "--no-pager", "--property=Id,ExecStart", "--", *units])
        found = {}
        for block in shown.split("\n\n"):
            unit = re.search(r"^Id=(.*)$", block, re.M)
            for path in re.findall(r"^ExecStart=.*?argv\[\]=(\S+)", block, re.M):
                program = self.program_of(path)
                if unit and program:
                    found[unit[1]] = program
        return found

    def seconds(self, unit):
        """How long the last run of UNIT took, None without one that ended."""
        _, shown = self.told(
            [self.systemctl, "show", "--no-pager", f"--property={','.join(RUN)}", "--", unit]
        )
        said = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
        began, ended = (int(said.get(key) or 0) for key in RUN)
        return (ended - began) / 1e6 if ended >= began > 0 else None

    def side(self, program, launchers=None):
        """The side each launcher of PROGRAM says it would run: one word where all agree."""
        paths = (self.launchers() if launchers is None else launchers).get(program, [])
        said = {self.told([path], {"CLUSTER_TOOLS_SIDE": "say"})[1].strip() for path in paths}
        return said.pop() if len(said) == 1 else "mixed" if said else "none"

    # --- what changes it

    @contextlib.contextmanager
    def alone(self):
        """One change at a time: a deploy, a person and a failing unit may come at once."""
        os.makedirs(self.sides, mode=0o755, exist_ok=True)
        with open(os.path.join(self.sides, ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def write(self, name, said):
        fd, beside = tempfile.mkstemp(prefix=".new-", dir=self.sides)
        with open(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(said, ensure_ascii=False, sort_keys=True) + "\n")
        os.chmod(beside, 0o644)
        os.rename(beside, os.path.join(self.sides, name))

    def remove(self, name):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(self.sides, name))

    def able(self):
        """The programs of the live release's binary; Wrong where it has none that fits."""
        release = os.path.basename(os.path.dirname(os.path.realpath(os.path.join(self.lib, "cluster_tools"))))
        if not os.path.exists(self.binary):
            raise Wrong(f"release {release} has no binary: every program runs the Python")
        status, said = self.told([self.binary, "--version"])
        judged = dict(line.split(" ", 1) for line in said.splitlines() if " " in line).get(
            "python", "unknown"
        )
        if status or judged != release:
            raise Wrong(f"the binary was judged against release {judged}, not {release}")
        return set(self.told([self.binary, "--list"])[1].split())

    def turn(self, program, launchers, units):
        """PROGRAM to the Rust, once its way back was tried."""
        why = {"why": "the way back is tried", "at": int(time.time())}
        took = {unit: self.seconds(unit) for unit, own in units.items() if own == program}
        self.write(program + HELD, why)
        self.write(
            program,
            {"since": int(time.time()), "python_seconds": {u: s for u, s in took.items() if s is not None}},
        )
        for step, expected in enumerate(("python", "rust", "python", "rust")):
            if step:
                self.remove(program + HELD) if expected == "rust" else self.write(program + HELD, why)
            found = self.side(program, launchers)
            if found != expected:
                self.remove(program)
                self.remove(program + HELD)
                raise Wrong(
                    f"{program}: its launcher said {found} where {expected} was due; it stays on the Python"
                )

    def renew(self, programs):
        """Restart the units that run all the time on PROGRAMS: they are on the side they started
        on. A timer's run is let end: stopped halfway, one that acts would leave half."""
        mine = sorted(unit for unit, program in self.units().items() if program in programs)
        for unit in mine:
            _, kind = self.told(
                [self.systemctl, "show", "--no-pager", "--property=Type", "--value", "--", unit]
            )
            if kind.strip() == "oneshot":
                continue
            if self.told([self.systemctl, "try-restart", "--", unit], limit=START_LIMIT)[0]:
                raise Wrong(f"{unit} did not restart (journalctl -u {unit})")

    def set(self, programs):
        """The Rust for PROGRAMS alone, of which this host may have some; (what changed, {program
        held back: why}). One that is held back stays so: a person, or its own failure, said it."""
        changed = []
        with self.alone():
            wanted, held = self.files()
            for program in sorted((wanted | set(held)) - set(programs)):
                self.remove(program)
                self.remove(program + HELD)
                changed.append(f"{program}: python")
            launchers = self.launchers()
            new = sorted((set(programs) - wanted) & set(launchers))
            if new:
                able, units = self.able(), self.units()
                unknown = [program for program in new if program not in able]
                if unknown:
                    raise Wrong(f"{', '.join(unknown)}: not in the binary")
                for program in new:
                    self.turn(program, launchers, units)
                    changed.append(f"{program}: rust")
            if changed:
                self.renew({line.split(":")[0] for line in changed})
            return changed, self.files()[1]

    def back(self, program, why):
        with self.alone():
            if program not in self.files()[0]:
                raise Wrong(f"{program} is not on the Rust here")
            self.write(program + HELD, {"why": why, "at": int(time.time())})
            found = self.side(program)
        if found != "python":
            raise Wrong(f"{program}: its launcher says {found}: {self.sides} is not what it reads")
        self.renew({program})

    def again(self, program):
        with self.alone():
            if program not in self.files()[1]:
                raise Wrong(f"{program} is not held back here")
            self.able()
            self.remove(program + HELD)
        self.renew({program})

    def failed(self, unit):
        """What was done about the failure of UNIT, in words; None where the Rust had no part."""
        program = self.programs_of([unit]).get(unit)
        if not program or self.side(program) != "rust":
            return None
        self.back(program, f"{unit} failed on the Rust; the Python was tried")
        self.told(
            [self.systemctl, "reset-failed", "--", unit]
        )  # or its start limit could answer for the Python
        status, _ = self.told([self.systemctl, "start", "--", unit], limit=START_LIMIT)
        if status == 0:
            return f"{program}: {unit} failed on the Rust and ran on the Python: it stays there (side.py again {program})"
        self.again(program)
        return f"{program}: {unit} fails on the Python too: the Rust has no part in it, and is back"

    def metrics(self):
        wanted, held = self.files()
        launchers, units = self.launchers(), self.units() if wanted else {}
        lines = []

        def series(metric, value, /, **labels):
            said = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
            lines.append(f"{metric}{{{said}}} {value}")

        for program in sorted(wanted):
            side = self.side(program, launchers)
            series("cluster_tools_rust", int(side == "rust"), program=program)
            series("cluster_tools_rust_held", int(program in held), program=program)
            for unit, before in sorted(self.read(program).get("python_seconds", {}).items()):
                series("cluster_tools_run_seconds", before, program=program, name=unit, side="python")
            for unit in sorted(u for u, own in units.items() if own == program and side == "rust"):
                took = self.seconds(unit)
                if took is not None:
                    series("cluster_tools_run_seconds", took, program=program, name=unit, side="rust")
        return "".join(f"{line}\n" for line in sorted(lines))


def main(argv, host=None):
    host = host or Host()
    action, words = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if action == "status" and not words:
            wanted, held = host.files()
            launchers = host.launchers()
            for program in sorted(wanted):
                why = f"  held back: {held[program]}" if program in held else ""
                print(f"{program}: {host.side(program, launchers)}{why}")
        elif action == "set":
            changed, held = host.set(words)
            print(json.dumps({"changed": changed, "held": held}, ensure_ascii=False))
        elif action == "back" and len(words) == 2:
            host.back(*words)
            print(f"{words[0]}: python from its next start on")
            if os.path.isdir(IMAGE):
                print("this node boots from an image: at its next boot it is as the image has it")
        elif action == "again" and len(words) == 1:
            host.again(words[0])
            print(f"{words[0]}: rust from its next start on")
        elif action == "failed" and len(words) == 1:
            print(host.failed(words[0]) or f"{words[0]}: not of the Rust")
        elif action == "metrics" and len(words) == 1:
            fd, beside = tempfile.mkstemp(prefix=".side-", dir=os.path.dirname(words[0]) or ".")
            with open(fd, "w") as f:
                f.write(host.metrics())
            os.chmod(beside, 0o644)
            os.rename(beside, words[0])
        else:
            print(__doc__.split("\n\n")[1], file=sys.stderr)
            return 2
    except Wrong as e:
        print(f"side.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
