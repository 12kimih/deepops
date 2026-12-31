"""Every lock of the cluster's programs, asked the same two things: who may hold it (whoever can
open a lock file can, so it is closed to all but its own account), and how long one waits
for it (never without an end: the run says who has it instead). A new one goes in LOCKS."""

import ast
import contextlib
import fcntl
import functools
import os
import re
import signal
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files")]
sys.path.insert(0, str(ROOT / "tests/lib"))
import ansible_yaml  # noqa: E402
import in_tree  # noqa: E402
import repo_scan  # noqa: E402
import swaps  # noqa: E402
from cluster_bot import notices as docs_notices  # noqa: E402
from cluster_tools import (  # noqa: E402
    actions,
    exits,
    files,
    gpu_diag_idle,
    node_recovery,
    record_archive,
    rolling_updates,
    shared_data,
    slurm_backup,
    ssh_rate,
    state,
    usage_bill,
)

WAIT = 0.2
PROGRAMS = [ROOT / name for name in map(str, repo_scan.tracked("roles/*/files/*.py", "roles/*/library/*.py"))]


def ledger(at):
    with shared_data.ledger({"ledger": f"{at}/ledger.json"}):
        pass


def listing(at):
    with shared_data.one_listing({"ledger": f"{at}/ledger.json"}):
        pass


def person(at):
    with ssh_rate.State({"state_dir": str(at)}, "alice"):
        pass


def document(at):
    with state.locked(f"{at}/seen.json", {}):
        pass


def backup(at):
    with slurm_backup.locked({"work_dir": str(at)}):
        pass


def docs_round(at):
    with docs_notices._one_round(f"{at}/seen.json", False):
        pass


def diagnosis(at):
    cfg = {"state_file": f"{at}/state.json", "raw_dir": str(at)}
    rec = {"raw": "", "result": "pass", "failed": [], "why": "", "drained": False}
    with mock.patch.object(gpu_diag_idle, "publish"):
        gpu_diag_idle.note(cfg, "n1", rec)


def recovery(at):
    with mock.patch.object(node_recovery, "one_run", return_value=0):
        node_recovery.run({"state_file": f"{at}/state.json"})


def update(at):
    cfg = {"state": f"{at}/state.json", "nodes": []}
    with (
        mock.patch.object(rolling_updates, "load_config", return_value=cfg),
        mock.patch.object(rolling_updates, "unarmed", return_value=["not today"]),
    ):
        return rolling_updates.main(["rolling-updates", "c.json", "check"], cluster=mock.Mock())


def archive(at):
    with (
        mock.patch.object(record_archive, "LOCK", f"{at}/archive"),
        mock.patch.object(record_archive, "load_config", return_value={}),
        mock.patch.object(record_archive, "run", return_value=0),
    ):
        return record_archive.main(["c.json"])


def bill(at):
    with mock.patch.object(usage_bill, "_run", return_value=0):
        usage_bill.run({"dir": str(at)})


# {what: (a run that takes it in a directory, its lock file there, (whose, the limit on its wait))}
LOCKS = {
    "a count in a textfile": (lambda at: files.count_in_textfile(f"{at}/x.prom", {}), "x.prom.lock", (files, "COUNT_WAIT")),
    "the actions": (lambda at: actions.Ledger(f"{at}/a.json", f"{at}/a.prom", 7).publish(0), "a.json.lock", (files, "COUNT_WAIT")),
    "a document of the bot's": (document, "seen.json.lock", (state, "WAIT")),
    "the round of the docs' notices": (docs_round, "seen.json.round", (state, "WAIT")),
    "a person's logins": (person, "alice", (ssh_rate, "WAIT")),
    "the backups": (backup, "lock", (slurm_backup, "LOCK_WAIT")),
    "the shared data's ledger": (ledger, "ledger.json.lock", (shared_data, "LEDGER_WAIT")),
    "the shared data's listing": (listing, "ledger.json.list.lock", (shared_data, "LIST_LIMIT")),
    "the diagnoses": (diagnosis, "state.json.lock", (gpu_diag_idle, "STATE_WAIT")),
    "the nodes' recovery": (recovery, "state.json.lock", (node_recovery, "STATE_WAIT")),
    "the month's update": (update, "state.json.lock", (rolling_updates, "STATE_WAIT")),
    "the archive": (archive, "archive.lock", (record_archive, "LOCK_WAIT")),
    "the bill": (bill, "state.json.lock", (usage_bill, "STATE_WAIT")),
}  # fmt: skip


class Locks(unittest.TestCase):
    @contextlib.contextmanager
    def at_most(self, seconds):
        def late(*_):
            raise AssertionError("it waits without an end")

        before = signal.signal(signal.SIGALRM, late)
        signal.alarm(seconds)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, before)

    def test_only_its_own_account_may_open_it(self):
        for name, (take, lock, _) in LOCKS.items():
            # A person's file is the lock itself, made so by its first login in a directory of root's.
            for before in (None,) if lock == "alice" else (None, 0o644):
                with self.subTest(name, before=before), tempfile.TemporaryDirectory() as at:
                    path = Path(at, lock)
                    if before:
                        path.touch()
                        path.chmod(before)
                    with contextlib.redirect_stderr(None), contextlib.redirect_stdout(None):
                        take(at)
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_a_wait_for_it_ends_and_says_who_has_it(self):
        for name, (take, lock, (owner, limit)) in LOCKS.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as at, open(Path(at, lock), "w") as other:
                other.write("`somebody`, PID 7")
                other.flush()
                fcntl.flock(other, fcntl.LOCK_EX)
                wait = 1 if name == "the shared data's listing" else WAIT  # an alarm's, whole seconds
                with mock.patch.object(owner, limit, wait, create=True), self.at_most(5):
                    try:
                        with mock.patch("sys.stderr") as said:
                            status = take(at)
                    except (exits.NoAnswer, OSError) as e:
                        self.assertRegex(str(e), "somebody|no listing within|another login")
                    else:
                        self.assertNotIn(status, (None, 0), "it went on without the lock")
                        self.assertIn("somebody", "".join(str(c) for c in said.mock_calls))

    def test_a_thread_of_the_bots_waits_no_longer(self):
        with tempfile.TemporaryDirectory() as at:
            inside, done = threading.Event(), threading.Event()

            def hold():
                with state.locked(f"{at}/seen.json", {}):
                    inside.set()
                    done.wait(10)

            thread = threading.Thread(target=hold)
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(done.set)
            inside.wait(10)
            with (
                mock.patch.object(state, "WAIT", WAIT, create=True),
                self.at_most(5),
                self.assertRaisesRegex(exits.NoAnswer, "another thread"),
                state.locked(f"{at}/seen.json", {}),
            ):
                pass

    def test_a_count_that_cannot_be_written_stops_nobody_who_goes_on_without_a_file(self):
        self.assertTrue(issubclass(files.StillHeld, OSError) and issubclass(files.StillHeld, exits.NoAnswer))
        said = files.StillHeld("/x", 10, "`a`, PID 7")
        self.assertEqual(str(said), "/x is still held after 10 s by `a`, PID 7")

    def test_root_leaves_the_lock_to_whose_file_it_is(self):
        """In a directory of several accounts root's own is not the answer: a service whose lock
        root took could count no more."""
        with tempfile.TemporaryDirectory() as at:
            os.chmod(at, 0o3775)
            path = f"{at}/x.prom"
            Path(path).write_text("")
            for whose, wanted in ((os.getuid(), False), (os.getuid() + 1, True)):
                Path(path + ".lock").unlink(missing_ok=True)
                real = os.stat
                other = os.stat_result([*real(path)[:4], whose, *real(path)[5:10]])
                looks = lambda p, *a, other=other, real=real, **k: other if p == path else real(p, *a, **k)  # noqa: E731
                with (
                    swaps.given() as given,
                    mock.patch.object(os, "geteuid", return_value=0),
                    mock.patch.object(os, "stat", looks),
                    files.held(path, "x", 1),
                ):
                    pass
                self.assertEqual(given, [os.lstat(path + ".lock").st_ino] if wanted else [])

    def test_every_program_that_takes_one_is_asked(self):
        """By what it imports of files, under whatever name: one took held as something else and
        no search for it found it."""
        takes, found = {"held", "alone", "taken"}, set()
        for path in PROGRAMS:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("files"):
                    found |= {path.stem for name in node.names if name.name in takes}
                elif (
                    isinstance(node, ast.Attribute)
                    and node.attr in takes
                    and getattr(node.value, "id", "") == "files"
                ):
                    found.add(path.stem)
        # Those with a limit of their own that a test of theirs asks about, or that wait for nobody.
        elsewhere = {"home_links", "io_logins", "job_notice", "maintenance_window", "package_mirror"}
        asked = {owner.__name__.rsplit(".", 1)[-1] for _, _, (owner, _) in LOCKS.values()}
        self.assertEqual(found - elsewhere - asked, {"actions", "notices"}, "add it to LOCKS")

    def test_files_alone_takes_locks(self):
        """A lock taken anywhere else is one this file does not ask about."""
        found = []
        # side.py cannot use the package, whose release it chooses: test_side.py asks its lock.
        for path in PROGRAMS:
            if path.name not in ("files.py", "side.py") and re.search(
                r"\b(flock|lockf|LOCK_EX)\b", path.read_text()
            ):
                found.append(str(path.relative_to(ROOT)))
        self.assertEqual(found, [])


# {a lock whose module others import for more than the lock: the one program that takes it, itself
# imported for its parts too}
TAKEN_BY = {"the bill": "usage_report"}
PACKAGE, BOT = (
    ROOT / "roles/cluster_tools_lib/files/cluster_tools",
    ROOT / "roles/cluster_bot/files/cluster_bot",
)
MODULES = {
    **{f"cluster_tools.{p.stem}": p for p in PACKAGE.glob("*.py")},
    **{f"cluster_bot.{p.stem}": p for p in BOT.glob("*.py")},
}


@functools.cache
def imported(module):
    """The modules of the two packages that MODULE imports."""
    out, own = set(), module.partition(".")[0]
    for node in ast.walk(ast.parse(MODULES[module].read_text())):
        if isinstance(node, ast.ImportFrom):
            of = f"{own}.{node.module or ''}".rstrip(".") if node.level else node.module or ""
            out |= {of} | {f"{of}.{name.name}" for name in node.names}
    return out & set(MODULES)


def reached(module):
    seen, todo = set(), [module]
    while todo:
        if (one := todo.pop()) not in seen:
            seen.add(one)
            todo += imported(one)
    return seen


def seconds(span):
    """A systemd time span ("5min", "110s", "1200") in seconds."""
    of = {"": 1, "s": 1, "min": 60, "h": 3600, "d": 86400}
    return sum(int(n) * of[unit] for n, unit in re.findall(r"(\d+)([a-z]*)", str(span)))


def units():
    """{unit's template: (the modules it runs, its TimeoutStartSec in seconds)} of every service
    of the roles that runs a module of the two packages and has a limit."""
    settings, commands, out = {}, {}, {}
    for path in repo_scan.tracked("roles/*/defaults/main.yml"):
        settings.update(yaml.safe_load(path.read_text()) or {})
    command = re.compile(r'dest: "\{\{ (\w+) \}\}"[^}]*?module: (cluster_tools\.\w+)', re.S)
    for path in repo_scan.tracked("roles/*/tasks/*.yml"):
        commands.update(command.findall(path.read_text()))
    for path in repo_scan.tracked("roles/*/templates/*.service.j2"):
        text = path.read_text()
        starts = " ".join(re.findall(r"^ExecStart\w*=(.*)$", text, re.M))
        runs = {commands[word] for word in re.findall(r"\w+", starts) if word in commands}
        runs |= set(re.findall(r"-m (cluster_bot\.\w+)", starts))
        limit = re.search(r"^TimeoutStartSec=(.*)$", text, re.M)
        if runs and limit:
            out[path.name] = runs, seconds(ansible_yaml.render(limit[1], settings))
    return out


class Limits(unittest.TestCase):
    """A run whose unit's time is over before its wait is, is ended by systemd without a word of
    who has the lock: the backups waited six hours in a unit of six."""

    def test_no_wait_is_as_long_as_its_units_own_limit(self):
        found = units()
        self.assertGreater(len(found), 30, "the services are found by their commands")
        asked = set()
        for unit, (runs, limit) in found.items():
            modules = set().union(*map(reached, runs))
            for name, (_, _, (owner, constant)) in LOCKS.items():
                program = f"cluster_tools.{TAKEN_BY.get(name)}"
                if program in runs if name in TAKEN_BY else owner.__name__ in modules:
                    asked.add(name)
                    with self.subTest(unit=unit, lock=name):
                        self.assertLess(getattr(owner, constant), limit)
        self.assertEqual(set(LOCKS) - asked, set(), "a lock no unit is found to take is not asked about")

    def test_a_lock_said_to_be_taken_by_one_module_is(self):
        for name, taker in TAKEN_BY.items():
            owner = LOCKS[name][2][0].__name__.rpartition(".")[2]
            takes = {m for m, path in MODULES.items() if re.search(rf"\b{owner}\.(run|settle)\(", path.read_text())}  # fmt: skip
            self.assertEqual(takes, {f"cluster_tools.{taker}"}, name)

    def test_the_change_of_sides_waits_within_its_unit(self):
        """It waits for another change before and after the one run it starts."""
        side = in_tree.load("roles/cluster_tools_lib/files/side.py")
        unit = (ROOT / "roles/cluster_tools_lib/templates/cluster-tools-side@.service.j2").read_text()
        limit = seconds(re.search(r"^TimeoutStartSec=(.*)$", unit, re.M)[1])
        self.assertLess(2 * side.LOCK_WAIT + side.START_LIMIT, limit)


if __name__ == "__main__":
    unittest.main()
