#!/usr/bin/env python3
"""The shadows a host runs by itself: a program a turn, its verdicts kept and shown.

    cluster-tools-shadow turn             the next program that is due, in the box (a timer)
    cluster-tools-shadow status           each program: what its shadows have said so far
    cluster-tools-shadow show PROGRAM     the differences found, as they were told
    cluster-tools-shadow settled PROGRAM WHY
                                          a difference was looked at and is none of the port: it ends
                                          the alert, and the days of the program begin again

shadow.py runs a program (rust/SHADOW.md); this says which, when and how often, and what of it is
kept. CONFIG is written by roles/cluster_tools_lib (tasks/shadow.yml).

A turn is one program: of those whose Rust was judged against the live Python and that have a unit
here, the one that has waited longest, if its last turn is every_hours ago. None is run
  - beside a deploy: a verdict would be of a host between two states. Each step of Ansible's that
    changes a host runs as root and says so in its words (DEPLOY); looked for over some seconds before
    a turn and after it, as nothing of a deploy runs between two steps. What is live has to be the
    same after the turn.
  - on a compute node while jobs run, unless this runs on the CPUs the node keeps from them.
  - once it is done: a program live in Rust gets its shadow for REVERSE days more.
NEVER names those no timer runs.

A turn that differs is run again at once, and is a difference only if the second says so too. Among
figures that move by themselves chance alone gives one in 120 to 250 turns, which is little for a person
who looks on and much for every host of a cluster, several times a day (rust/SHADOW.md). Where the second
does not, the verdict is "once": counted and kept, and no alert.

What is counted of a program hangs on its mark, the word for its Python, its Rust and its cases as
they were judged (rust/tools/judged.py): when one of them moves, its days begin again. A difference
stands until the mark moves or somebody has settled it, whatever later turns say. The lines of it are
kept for KEPT days in the state's directory, root's alone; node_exporter gets counts and verdicts.

Python 3.9 or newer, standard library only.
"""

import contextlib
import fcntl
import importlib.util
import json
import os
import re
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

CONFIG = "/etc/cluster-tools/shadow.json"
KEYS = {"binary": str, "textfile": str, "state": str, "every_hours": (int, float), "compute": bool}
SIDES = "/etc/cluster-tools/rust"  # which programs are live in Rust, and since when (files/side.py)
ROUNDS = 12  # at most; shadow.py ends as soon as nothing is open
REVERSE = 2  # days a program that is live in Rust still gets its shadow
KEPT = 14  # days the lines of a difference are kept
# Ansible's steps, and the binary's own deploy.
DEPLOY = re.compile(rb"BECOME-SUCCESS-|AnsiballZ_|\A(?:[^\0]*/)?cluster-tools\0converge\0")
LOOKS, BETWEEN = 20, 0.5  # how often, and seconds between, the look for a deploy
NEVER = {
    "scratch_space": "it walks the scratch space, on storage that others share: by hand at a quiet hour",
    "pin_watch": "it asks servers, and the box has no network: both sides fail alike",
}


def told(why):
    print(f"cluster-tools-shadow: {why}", flush=True)


def series(metric, value, /, **labels):
    """A line of node_exporter's text format."""
    said = ",".join(f'{key}="{one}"' for key, one in sorted(labels.items()))
    return f"{metric}{'{' + said + '}' if said else ''} {value}\n"


def the_shadow():
    """shadow.py, which lies beside this."""
    path = Path(__file__).resolve().with_name("shadow.py")
    spec = importlib.util.spec_from_file_location("shadow", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- when not


def deploying(proc="/proc", looks=LOOKS, sleep=time.sleep):
    """Whether a deploy works on this host now, by root's processes: another's words are anybody's."""
    own = str(os.getpid())
    for look in range(looks):
        if look:
            sleep(BETWEEN)
        for name in os.listdir(proc):
            if name.isdigit() and name != own:
                try:
                    if os.stat(os.path.join(proc, name)).st_uid:
                        continue
                    with open(os.path.join(proc, name, "cmdline"), "rb") as f:
                        if DEPLOY.search(f.read(1 << 16)):
                            return True
                except OSError:  # it ended meanwhile
                    continue
    return False


def costs_a_job(cgroup="/sys/fs/cgroup"):
    """Whether a job runs on this node on CPUs that this may take from it."""
    if len(os.sched_getaffinity(0)) < (os.cpu_count() or 1):
        return False  # on the CPUs the node keeps for its system (docs/deepops/service-budget.md)
    for top, below, _ in os.walk(cgroup):
        if any(re.fullmatch(r"job_\d+", name) for name in below):
            return True
        if top.count("/") > cgroup.count("/") + 3:
            below.clear()
    return False


def done(program, days, now, sides=SIDES):
    """Whether PROGRAM is live in Rust and had its shadows of that time. DAYS: its days with "same"."""
    path = Path(sides, program)
    if not path.is_file() or path.with_name(f"{program}.held").exists():
        return False
    try:
        since = float(json.loads(path.read_text())["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    after = [day for day in days if day >= date(since)]
    return now - since > REVERSE * 86400 and len(after) >= REVERSE


def used():
    """The seconds of a core this and all it started have used."""
    return sum(sum(resource.getrusage(who)[:2]) for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))


def date(when):
    return time.strftime("%Y-%m-%d", time.localtime(when))


# --- what is kept


class Kept:
    """What the shadows of this host have said, by program, for as long as its mark stands."""

    FRESH = {"last": 0, "verdict": "", "rounds": 0, "days": [], "differed": 0, "once": 0, "cpu": 0}

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        try:
            said = json.loads((self.directory / "state.json").read_text())
        except (OSError, ValueError):
            said = {}
        self.programs, self.waits = said.get("programs", {}), said.get("waits")

    def save(self):
        self.put("state.json", {"programs": self.programs, "waits": self.waits})

    def wait(self, why, now):
        """No turn was given, and WHY; since when it has been so."""
        same = self.waits and self.waits["why"] == why
        self.waits = {"why": why, "since": self.waits["since"] if same else int(now)}
        self.save()

    @contextlib.contextmanager
    def alone(self):
        """One turn or one word of an administrator's at a time; None where another has it."""
        with open(self.directory / ".lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True

    def put(self, name, value, mode=0o600):
        put(self.directory / name, json.dumps(value, indent=1, sort_keys=True) + "\n", mode)

    def of(self, program, mark):
        """What is known of PROGRAM as it is judged now; nothing of it as it was before."""
        one = self.programs.get(program)
        if not one or one["mark"] != mark:
            one = self.programs[program] = {**self.FRESH, "days": [], "mark": mark}
        return one

    def add(self, program, mark, said, now, cpu=0.0):
        """The reports SAID on the units of PROGRAM in one turn, which took CPU seconds of a core."""
        one = self.of(program, mark)
        verdicts = {report["verdict"] for report in said}
        verdict = next((v for v in ("differs", "write refused", "once", "moved", "nothing compared", "same") if v in verdicts), "not run")  # fmt: skip
        one.update(last=int(now), verdict=verdict, cpu=round(cpu, 1))
        if verdict in ("same", "moved", "once", "differs"):
            one["rounds"] += sum(report.get("rounds", 0) for report in said)
        if verdict == "same":
            one["days"] = sorted({*one["days"], date(now)})
        if verdict == "differs":
            one["differed"] += 1
        if verdict == "once":
            one["once"] += 1
        self.waits = None
        if verdict in ("differs", "once", "write refused"):
            self.put(f"{program}-{time.strftime('%Y%m%dT%H%M%S', time.localtime(now))}.json", said)
        self.save()
        return verdict

    def differences(self, program):
        return sorted(path for path in self.directory.glob("*.json") if re.fullmatch(rf"{re.escape(program)}-\d+T\d+\.json", path.name))  # fmt: skip

    def swept(self, now):
        for path in self.directory.glob("*-*T*.json"):
            if now - path.stat().st_mtime > KEPT * 86400:
                path.unlink()

    def metrics(self, marks):
        """What node_exporter shows of the programs judged as MARKS says."""
        lines = []
        for program, one in sorted(self.programs.items()):
            if marks.get(program) != one["mark"] or not one["last"]:
                continue
            mark = one["mark"][:12]
            lines += [
                series("cluster_tools_shadow_verdict", 1, program=program, mark=mark, verdict=one["verdict"]),
                series("cluster_tools_shadow_rounds", one["rounds"], program=program, mark=mark),
                series("cluster_tools_shadow_same_days", len(one["days"]), program=program, mark=mark),
                series("cluster_tools_shadow_differed", one["differed"], program=program, mark=mark),
                series("cluster_tools_shadow_once", one["once"], program=program, mark=mark),
                series("cluster_tools_shadow_cpu_seconds", one["cpu"], program=program, mark=mark),
            ]
        return "".join(sorted(lines))


def put(path, text, mode):
    fd, beside = tempfile.mkstemp(prefix=".new-", dir=os.path.dirname(path))
    with open(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(beside, mode)
    os.rename(beside, path)


# --- a turn


def read_config(path):
    config = json.loads(Path(path).read_text())
    if set(config) != set(KEYS) or not all(isinstance(config[key], kind) for key, kind in KEYS.items()):
        raise ValueError(f"{path}: it has to have {', '.join(KEYS)}")
    return config


def marks_of(shadow, binary):
    """{program: its mark} of BINARY, by what lies beside it; nothing where that is of another."""
    try:
        said = json.loads(Path(f"{binary}.json").read_text())
    except (OSError, ValueError):
        return {}
    return said.get("marks", {}) if said.get("sha256") == shadow.digest(binary) else {}


def next_one(shadow, kept, marks, every, now):
    """The program that is due and has waited longest, or None."""
    waiting = [
        (kept.of(program, mark)["last"], program)
        for program, mark in marks.items()
        if program in shadow.WAYS
        and program not in NEVER
        and not done(program, kept.of(program, mark)["days"], now)
    ]
    here = shadow.live_units() if waiting else {}
    due = [(last, program) for last, program in waiting if program in here and now - last >= every * 3600]
    return min(due)[1] if due else None


def turn(config, shadow, now=time.time):
    """One program's shadow, unless something speaks against it. The metrics are written each time."""
    binary = Path(config["binary"]).resolve()
    kept = Kept(config["state"])
    with kept.alone() as mine:
        if not mine:
            told("another turn is under way")
            return 0
        marks = marks_of(shadow, binary)
        kept.swept(now())
        try:
            one_turn(config, shadow, kept, marks, binary, now)
        finally:
            put(config["textfile"], kept.metrics(marks), 0o644)
    return 0


def one_turn(config, shadow, kept, marks, binary, now):
    if not marks:
        return told("no judged binary with its marks is live here")
    program = next_one(shadow, kept, marks, config["every_hours"], now())
    if program is None:
        return None
    against = "jobs run here, and this has no CPUs of its own" if config["compute"] and costs_a_job() else ""
    against = against or ("a deploy works on this host" if deploying() else "")
    if against:
        kept.wait(against, now())
        return told(against)
    before = used()
    said = in_the_box(shadow, binary, program)
    if differs(said):
        again = in_the_box(shadow, binary, program)
        if not differs(again):
            said = [{**one, "verdict": "once"} if one["verdict"] == "differs" else one for one in said]
        said += again
    if Path(config["binary"]).resolve() != binary or marks_of(shadow, binary) != marks or deploying():
        return told(f"{program}: a deploy came by meanwhile: its verdict counts for nothing")
    return told(f"{program}: {kept.add(program, marks[program], said, now(), used() - before)}")


def differs(said):
    return any(one["verdict"] == "differs" for one in said)


def in_the_box(shadow, binary, program):
    """The reports on the units of PROGRAM."""
    private = Path(tempfile.mkdtemp(prefix="shadow-", dir=shadow.PLACE))
    try:
        return list(shadow.reports(binary, [program], ROUNDS, private))
    except SystemExit as e:  # shadow.refuse(): no box, or too much to copy; its turn is over all the same
        told(e)
        return [{"program": program, "verdict": "not run", "why": str(e)}]
    finally:
        shutil.rmtree(private, ignore_errors=True)


def standing(shadow, kept, marks, now):
    """A line for each program of MARKS that a shadow can show: what was said, or why nothing."""
    here = shadow.live_units()
    if kept.waits:
        yield f"No turn since {moment(kept.waits['since'])}: {kept.waits['why']}"
    for program, mark in sorted(marks.items()):
        if program not in shadow.WAYS:
            continue
        one = kept.of(program, mark)
        if program in NEVER:
            why = f"never by the timer: {NEVER[program]}"
        elif program not in here:
            why = "no unit of this host runs it"
        elif not one["last"]:
            why = "no turn yet"
        else:
            why = (
                f"{one['verdict']}, last {moment(one['last'])}; same on {len(one['days'])} days, {one['rounds']} "
                f"rounds, differed {one['differed']} times, and {one['once']} that did not come again"
            )
            why += "; live in Rust and done" if done(program, one["days"], now) else ""
        yield f"{program}: {why}"


def moment(when):
    return time.strftime("%F %R", time.localtime(when))


def main(argv, config=CONFIG):
    action, words = (argv[0], argv[1:]) if argv else ("", [])
    if os.getuid() != 0:
        told("it is root's: the state is, and what a turn reads")
        return 1
    try:
        config = read_config(config)
    except (OSError, ValueError) as e:
        told(e)
        return 1
    shadow = the_shadow()
    if action == "turn" and not words:
        if shadow.in_a_session():
            told("a turn is the unit's: systemctl start cluster-tools-shadow.service")
            return 1
        # The unit's own directory, which goes with it however it ends.
        shadow.PLACE = os.environ.get("RUNTIME_DIRECTORY", shadow.PLACE)
        if shadow.somebody(shadow.ACCOUNT):
            told(f"the account number {shadow.ACCOUNT} is somebody's here")
            return 1
        return turn(config, shadow)
    kept, marks = Kept(config["state"]), marks_of(shadow, Path(config["binary"]).resolve())
    if action == "status" and not words:
        for line in standing(shadow, kept, marks, time.time()):
            print(line)
    elif action == "show" and len(words) == 1:
        for path in kept.differences(words[0]):
            print(path.read_text(), end="")
    elif action == "settled" and len(words) == 2:
        with kept.alone() as mine:
            if not mine:
                told("a turn is under way: again once it has ended")
                return 1
            if words[0] not in marks or not kept.of(words[0], marks[words[0]])["differed"]:
                told(f"{words[0]} has no difference that stands")
                return 1
            last = kept.programs.pop(words[0])
            kept.put(f"{words[0]}-{time.strftime('%Y%m%dT%H%M%S')}.json", {"settled": words[1], "was": last})
            kept.save()
            put(config["textfile"], kept.metrics(marks), 0o644)
        told(f"{words[0]}: settled; its days begin again")
    else:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
