"""The state every tool keeps in a file (cluster_tools.files read_state, take_state): one that
is there and cannot be read is never taken for none and never written over; a damaged one is
set aside by the run about to write it, and left as it is by one that only reads."""

import contextlib
import datetime
import glob
import importlib
import io
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import repo_scan  # noqa: E402
from cluster_tools import files  # noqa: E402

DAY = datetime.date(2026, 12, 1)


def tool(name):
    return importlib.import_module(f"cluster_tools.{name}")


def ledger(path):
    return tool("actions").Ledger(path, f"{path}.prom", 7)


def raid(path):
    module = tool("raid_metrics")
    cfg = {"state": path, "storcli": "storcli", "textfile": f"{path}.prom"}
    with mock.patch.object(module, "load_config", lambda _: cfg), mock.patch.object(module, "collect", lambda *_, **__: {}):  # fmt: skip
        if module.main(["cfg"]) == 3:
            raise OSError("said, status 3")


def recovery(path):
    module = tool("node_recovery")
    cfg = {"state_file": path, "targets": {}}
    with mock.patch.object(module.slurm, "load", side_effect=RuntimeError("past the state")):
        module.run(cfg)


def window(path):
    module = tool("maintenance_window")
    return module.Run({"works": [], "start": "", "end": "", "state_file": path})


def scopes(path):
    module = importlib.import_module("cluster_bot.scopes")
    slack = mock.Mock(granted_scopes=lambda: set())
    cfg = {"channels": {"admin": "C1"}}
    with mock.patch.object(module.commands, "needed", lambda _: {"chat:write"}):
        module.run(cfg, slack, str(Path(path).parent), path, 0)


def projects(path):
    module = importlib.import_module("cluster_bot.projects")
    module.notify_deployed({}, path, "/p", lambda _: "U1", mock.Mock(), mock.Mock())


def locked(path):
    with tool("state").locked(path, {}):
        pass


# Each keeper of a state: what it does with PATH up to where it would write it.
KEEPERS = {
    "actions add": lambda p: ledger(p).add("kim", [("gpu-idle", 1)], 1e9),
    "actions publish": lambda p: ledger(p).publish(1e9),
    "boots": lambda p: tool("boots").write_down(p),
    "bot document": locked,
    "bot projects": projects,
    "bot scopes": scopes,
    "energy ledger": lambda p: tool("energy_ledger").read_day({"dir": p}, DAY),
    "fs usage": lambda p: tool("fs_usage").run({"state_file": p, "textfile": f"{p}.prom"}),
    "host drift": lambda p: tool("host_drift").run({"state": p}),
    "io usage": lambda p: tool("io_usage").run({"state_file": p}),
    "node recovery": recovery,
    "raid metrics": raid,
    "rolling updates": lambda p: tool("rolling_updates").load(p, holding=True),
    "usage report": lambda p: tool("usage_report").load_state(p),
    "usage report's others": lambda p: tool("usage_report").side_state(
        {"state_file": str(Path(p).parent / "x.json")}, Path(p).name
    ),
}

# Those that refuse a damaged one too: begun afresh, people are told or billed by it again.
REFUSE = {"energy ledger", "usage report", "usage report's others"}


class Kept(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.err = io.StringIO()
        said = contextlib.redirect_stderr(self.err)
        said.__enter__()
        self.addCleanup(said.__exit__, None, None, None)

    def path_of(self, name):
        where = self.dir / name.replace(" ", "-").replace("'", "")
        where.mkdir()
        if name.startswith("energy ledger"):
            (where / "days").mkdir()
            return str(where), where / "days" / f"{DAY}.json"
        return str(where / "state.json"), where / "state.json"

    def test_one_that_cannot_be_read_ends_the_run_and_is_not_written(self):
        for name, run in KEEPERS.items():
            given, path = self.path_of(name)
            path.mkdir()  # a file whose read fails, for root as for anybody
            with self.subTest(name), mock.patch.object(files.os, "replace") as moved:
                with self.assertRaises(OSError):
                    run(given)
                self.assertNotIn(str(path), [str(c.args[-1]) for c in moved.call_args_list])
                self.assertNotIn(str(path), [str(c.args[0]) for c in moved.call_args_list])

    def test_a_damaged_one_is_refused_and_stays_where_people_would_be_told_or_billed_again(self):
        for name in sorted(REFUSE):
            for text in ('{"half": ', "[1]", ""):
                with self.subTest(name, text=text), tempfile.TemporaryDirectory() as d:
                    self.dir = Path(d)
                    given, path = self.path_of(name)
                    path.write_text(text)
                    for _ in range(2):  # by every run, not the first alone
                        with self.assertRaises(files.Damaged) as raised:
                            KEEPERS[name](given)
                        self.assertEqual(raised.exception.filename, str(path))
                        self.assertIn(f"mv {path} {path}.bad", raised.exception.strerror)
                    self.assertEqual(
                        [(p.name, p.read_text()) for p in path.parent.iterdir()], [(path.name, text)]
                    )

    def test_a_damaged_one_is_set_aside_as_it_was(self):
        for name, run in ((n, r) for n, r in KEEPERS.items() if n not in REFUSE):
            for text in ('{"half": ', "[1]"):
                with self.subTest(name, text=text):
                    given, path = self.path_of(f"{name} {len(text)}")
                    path.write_text(text)
                    with contextlib.suppress(Exception):  # what follows has no host to look at
                        run(given)
                    aside = [p.read_text() for p in path.parent.glob("*.json.bad.*")]
                    self.assertEqual(aside, [text])
                    self.assertIn("set aside as", self.err.getvalue())

    def test_a_run_that_only_reads_leaves_a_damaged_one(self):
        path = self.dir / "s.json"
        path.write_text("{")
        self.assertIsNone(files.read_state(str(path), "x"))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["s.json"])
        self.assertIsNone(files.read_state(str(self.dir / "none.json"), "x"))
        self.assertEqual(self.err.getvalue().count("\n"), 1, "none yet is nothing to say")

    def test_a_run_that_goes_on_without_it_leaves_it_too(self):
        path = self.dir / "s.json"
        path.mkdir()
        self.assertEqual(files.take_state(str(path), "x", "afresh"), ({}, False))
        self.assertIn("left as it is and not written, afresh", self.err.getvalue())
        path.rmdir()
        self.assertEqual(files.take_state(str(path), "x", "afresh"), ({}, True))
        path.write_text('{"a": 1}')
        self.assertEqual(files.take_state(str(path), "x", "afresh"), ({"a": 1}, True))

    def test_the_login_rules_go_on_without_their_state_and_do_not_write_it(self):
        from cluster_tools import enforcement

        path = self.dir / "s.json"
        path.mkdir()
        off = mock.MagicMock()
        off.__getitem__.return_value = enforcement.OFF
        off.get.return_value = enforcement.OFF
        leftovers, load = tool("login_leftovers"), tool("login_load")
        with mock.patch.object(files, "write_atomic") as write:
            cfg = {"state": str(path), "modes": off, "people_uids": (1000, 2000)}
            with mock.patch.object(leftovers, "judge", lambda *_, **__: []), mock.patch.object(leftovers, "read", dict):  # fmt: skip
                leftovers.run(cfg, {}, 0, present_now=lambda _: {}, proc_root={})
            with mock.patch.object(load, "judge", lambda *_, **__: []), mock.patch.object(load, "read", dict), \
                    mock.patch.object(load, "_uptime", lambda _: 0.0):  # fmt: skip
                load.run(cfg, {}, 0, proc_root={})
        write.assert_not_called()
        self.assertEqual(self.err.getvalue().count("left as it is and not written"), 2)

    def test_a_window_whose_state_is_damaged_or_unread_does_nothing(self):
        from cluster_tools.exits import CannotRun

        path = self.dir / "s.json"
        self.assertEqual(window(str(path)).state["phase"], "idle")
        for text in ("{", "[]"):
            path.write_text(text)
            with self.subTest(text), self.assertRaisesRegex(CannotRun, "nothing done"):
                window(str(path))
            self.assertEqual(path.read_text(), text)
        path.unlink()
        path.mkdir()
        with self.assertRaisesRegex(CannotRun, "not read .*nothing done"):
            window(str(path))

    def test_a_directory_that_cannot_be_read_is_not_one_without_files(self):
        """Path.glob takes it for empty: no app was kept, no certificate looked at."""
        (self.dir / "b.json").write_text("{}")
        (self.dir / "a.json").write_text("{}")
        (self.dir / "a.txt").write_text("")
        names = [Path(p).name for p in files.listed(str(self.dir), ".json")]
        self.assertEqual((names, files.listed(str(self.dir / "none"), ".json")), (["a.json", "b.json"], []))
        denied = PermissionError(13, "Permission denied", str(self.dir))
        readers = (tool("slack_apps").apps, tool("tls_expiry").declarations, tool("pin_watch").declarations)
        with mock.patch("os.listdir", side_effect=denied), mock.patch("os.scandir", side_effect=denied):
            for read in readers:
                with self.subTest(read.__module__), self.assertRaises(PermissionError):
                    read(str(self.dir))

    def test_a_pattern_matches_as_globs_and_says_what_it_could_not_read(self):
        for name in ("a1/x.json", "a1/.h.json", "a2/y.json", "b/x.json", "a[1]/z.json", "a3"):
            path = self.dir / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("")
        top = str(self.dir)
        here = glob.escape(top)
        for pattern in ("/a*/*.json", "/a?/x.json", "/a*", "/a1/.*", "/a1/x.json", "/none/*", "/none", "/a3/*",
                        "/a[1]/*", f"/{glob.escape('a[1]')}/*", "/[ab]*/[xz].json", "/*/"):  # fmt: skip
            with self.subTest(pattern):
                self.assertEqual(files.matching(here + pattern), sorted(glob.glob(here + pattern)))
        denied = PermissionError(13, "Permission denied", top)
        with mock.patch("os.listdir", side_effect=denied), mock.patch("os.scandir", side_effect=denied):
            self.assertEqual(glob.glob(f"{here}/a*"), [], "why glob.glob is not enough")
            for pattern in ("/a*", "/a*/x.json"):
                with self.subTest(pattern), self.assertRaises(PermissionError):
                    files.matching(here + pattern)

    def test_nothing_is_judged_by_a_directory_that_cannot_be_read(self):
        """Each took it for empty: nothing waiting, no drift, no GPU, no day, nothing due."""
        top = str(self.dir)
        for name in ("queue.00000001", "x.json", "repo/p.rpm", "store/image", "days/2026-12-01.json"):
            path = self.dir / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("{}")
        rule = tool("tmpfiles_age").rules(f"D {top}/repo* 0755 root root 7d\n")[0]
        readers = {
            "log_search": lambda m: m.queued(f"{top}/queue"),
            "journald": lambda m: m.last_lines(top),
            "tmpfiles_age": lambda m: m.oldest(rule),
            "tls_expiry": lambda m: m.current(f"{top}/*.pem"),
            "disk_quota": lambda m: m.Host().glob(f"{top}/*"),
            "power_policy": lambda m: m.nvidia_gpus(top),
            "energy_ledger": lambda m: m.kept_days({"dir": top}),
            "record_archive": lambda m: m.due_blocks(self.dir, 0, []),
            "package_mirror": lambda m: m.count_packages(top),
        }
        (self.dir / "bus/pci/devices").mkdir(parents=True)
        denied = PermissionError(13, "Permission denied", top)
        with mock.patch("os.listdir", side_effect=denied), mock.patch("os.scandir", side_effect=denied):
            for name, read in readers.items():
                with self.subTest(name), self.assertRaises(PermissionError):
                    read(tool(name))
            self.assertIn("Permission denied", " ".join(tool("config").installed(top)))
            evidence = tool("host_evidence")
            with mock.patch.dict(evidence.PARTS, clear=True), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(evidence.missing_tables(top, "nft"), [])
                self.assertEqual(evidence.PARTS, {"nft": False})
            os.utime(self.dir / "store", (0, 0))
            with mock.patch.object(tool("cleanup"), "names", side_effect=denied):
                used = tool("container_gc").last_used(str(self.dir / "store"))
            self.assertGreater(used, time.time() - 60, "a store that cannot be read is in use")


class Written(unittest.TestCase):
    def test_no_tool_reads_a_state_past_an_error(self):
        """The shape that lost them: a JSON file read, any error taken for none, by a module
        that writes files. Each left has its reason here."""
        import ast

        known = {
            "job_notice.py:muted": "a person's choice, which another program writes",
            "order.py:_rules": "a settings file the deploy writes; rules.load_config says what is wrong with it",
            "shared_data.py:unused": "a figure of the last listing",
            "shared_data_adopt.py:verify": "what was checked already, checked again",
            "side.py:read": "the switch's marks, each of which counts by being there",
            "state.py:configure": "a file not moved into the database, which stays",
        }
        found = set()
        tools = repo_scan.tracked("roles/cluster_tools_lib/files/*.py", "roles/cluster_bot/files/*.py")
        self.assertGreater(len(tools), 50)
        for path in tools:
            for fn in (n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.FunctionDef)):
                for tried in (n for n in ast.walk(fn) if isinstance(n, ast.Try)):
                    body = "".join(ast.unparse(s) for s in tried.body)
                    if "json.load" not in body or not re.search(r"\bopen\(|read_text", body):
                        continue
                    for handler in tried.handlers:
                        names = ast.unparse(handler.type) if handler.type else "OSError"
                        inside = [n for s in handler.body for n in ast.walk(s)]
                        does = [ast.unparse(n.func) for n in inside if isinstance(n, ast.Call)]
                        silent = not any(isinstance(n, ast.Raise) for n in inside) and set(does) <= {"print"}
                        if "OSError" in names and silent:
                            found.add(f"{path.name}:{fn.name}")
        self.assertEqual(sorted(found), sorted(known))


if __name__ == "__main__":
    unittest.main()
