"""rust/tools/shadow_watch.py: which program a host shadows by itself, when it does not, and what it
keeps and shows. The box and the programs are a stand-in here (rust/judge/test_shadow.py has them)."""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "rust/tools"))
import shadow  # noqa: E402
import shadow_watch as watch  # noqa: E402

NOW = time.mktime((2026, 1, 5, 12, 0, 0, 0, 0, -1))
HOUR, DAY = 3600, 86400


class Host(unittest.TestCase):
    """A host with three judged programs that have a unit; what the box says is SAID."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top, self.now, self.ran = Path(os.path.realpath(tmp.name)), NOW, []
        self.said, self.meanwhile = {}, lambda: None
        self.config = {"binary": str(self.top / "live/cluster-tools"), "textfile": str(self.top / "x.prom"),
                       "state": str(self.top / "state"), "every_hours": 3, "compute": False}  # fmt: skip
        self.release(
            "r1",
            {
                "journald": "a" * 16,
                "io_usage": "b" * 16,
                "metrics": "c" * 16,
                "pin_watch": "d" * 16,
                "sq": "e" * 16,
            },
        )
        self.fake = mock.Mock(
            WAYS=shadow.WAYS, PLACE=str(self.top), digest=shadow.digest, reports=self.reports
        )
        self.fake.live_units.return_value = {
            name: [] for name in ("journald", "io_usage", "metrics", "pin_watch")
        }
        self.deploy, self.jobs = False, False
        for name, stand_in in {"deploying": lambda: self.deploy, "costs_a_job": lambda: self.jobs}.items():
            patch = mock.patch.object(watch, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def release(self, name, marks):
        directory = self.top / name
        directory.mkdir()
        (directory / "cluster-tools").write_text(name)
        said = {"sha256": shadow.digest(directory / "cluster-tools"), "marks": marks, "files": {}}
        (directory / "cluster-tools.json").write_text(json.dumps(said))
        with contextlib.suppress(FileNotFoundError):
            (self.top / "live").unlink()
        (self.top / "live").symlink_to(directory)

    def reports(self, binary, programs, rounds, private):
        self.ran += programs
        self.assertTrue(private.is_dir())
        self.meanwhile()
        said = self.said.get(programs[0], ["same"])
        for verdict in said.pop(0) if isinstance(said[0], list) else said:
            yield {"program": programs[0], "verdict": verdict, "rounds": 2, "differences": [{"line": "x"}]}

    def turn(self, hours=0.0):
        self.now += hours * HOUR
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(watch.turn(self.config, self.fake, lambda: self.now), 0)
        self.assertEqual([path.name for path in self.top.glob("shadow-*")], [])
        return out.getvalue().strip()

    def shown(self):
        found = {}
        for line in (self.top / "x.prom").read_text().splitlines():
            name, labels, value = re.fullmatch(r"cluster_tools_shadow_(\w+)\{(.*)\} ([\d.]+)", line).groups()
            labels = dict(re.findall(r'(\w+)="([^"]*)"', labels))
            if name != "cpu_seconds":
                found.setdefault(labels["program"], {})[name] = labels.get("verdict", int(float(value)))
        return found


class Turns(Host):
    def test_a_program_a_turn_the_one_that_waited_longest(self):
        for _ in range(4):
            self.turn(0.25)
        self.assertEqual(self.ran, ["io_usage", "journald", "metrics"], "each once, and none that is not due")
        self.assertNotIn("pin_watch", self.ran, "the box has no network for it")
        self.turn(2.5)
        self.assertEqual(self.ran[3:], ["io_usage"])

    def test_no_turn_beside_a_deploy_or_on_a_jobs_cpus(self):
        self.deploy = True
        self.assertIn("a deploy", self.turn())
        self.deploy, self.config["compute"], self.jobs = False, True, True
        self.assertIn("jobs run here", self.turn())
        self.assertEqual(self.ran, [])
        self.assertEqual(self.shown(), {}, "and the file is written, or its age would alert")
        self.config["compute"] = False  # a login node has no jobs of its own to cost
        self.turn()
        self.assertEqual(len(self.ran), 1)

    def test_a_verdict_beside_a_deploy_counts_for_nothing(self):
        def comes():
            self.deploy = True

        def moves():
            self.release("r2", {"io_usage": "b" * 16})

        for self.meanwhile in (comes, moves):
            self.assertIn("counts for nothing", self.turn())
            self.deploy = False
        self.assertEqual(watch.Kept(self.config["state"]).programs, {})

    def test_a_binary_of_which_nothing_is_said_gives_no_turn(self):
        (self.top / "r1/cluster-tools").write_text("another")
        self.assertIn("no judged binary", self.turn())
        self.assertEqual(self.ran, [])

    def test_no_box_costs_the_program_its_turn_and_no_other(self):
        def refused():
            if self.ran[-1] == "io_usage":
                raise SystemExit("shadow: no box here")

        self.meanwhile = refused
        self.assertIn("no box here", self.turn())
        self.turn(0.25)
        self.assertEqual(
            (self.ran, self.shown()["io_usage"]["verdict"]), (["io_usage", "journald"], "not run")
        )

    def test_one_that_is_live_in_rust_gets_its_days_more_and_no_shadow_then(self):
        sides = self.top / "sides"
        sides.mkdir()
        since = NOW - 3 * DAY
        (sides / "sq").write_text(json.dumps({"at": since}))
        days = [watch.date(since + n * DAY) for n in range(3)]
        for given, now, expected in (
            (days, NOW, True),
            (days[:1], NOW, False),
            ([watch.date(since - DAY), days[0]], NOW, False),
            (days, since + DAY, False),
        ):
            self.assertEqual(watch.done("sq", given, now, sides), expected, (given, now))
        self.assertFalse(watch.done("metrics", days, NOW, sides), "not in Rust")
        (sides / "sq.held").write_text("{}")
        self.assertFalse(watch.done("sq", days, NOW, sides), "held back on the Python")


class Kept(Host):
    def all_day(self, days=1):
        for _ in range(days * 24):
            self.turn(1)

    def test_what_is_told_of_days_without_a_difference(self):
        self.all_day(3)
        shown = self.shown()
        self.assertEqual(
            shown["journald"], {"verdict": "same", "rounds": 48, "same_days": 4, "differed": 0, "once": 0}
        )

    def test_nothing_compared_is_no_same(self):
        self.said = {
            "journald": ["nothing compared"],
            "metrics": ["not run"],
            "io_usage": ["same", "not run"],
        }
        self.all_day()
        shown = self.shown()
        self.assertEqual((shown["journald"]["same_days"], shown["journald"]["rounds"]), (0, 0))
        self.assertEqual((shown["metrics"]["verdict"], shown["metrics"]["same_days"]), ("not run", 0))
        self.assertEqual(shown["io_usage"]["verdict"], "same", "its other unit does something else")

    def test_a_difference_stands_until_it_is_settled_or_the_program_moves(self):
        self.all_day()
        self.said = {"io_usage": ["differs"]}
        self.turn(3)
        self.said = {}
        self.all_day()
        self.assertEqual(
            (self.shown()["io_usage"]["verdict"], self.shown()["io_usage"]["differed"]), ("same", 1)
        )
        kept = watch.Kept(self.config["state"])
        (path,) = kept.differences("io_usage")
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertNotIn(
            "x", (self.top / "x.prom").read_text().replace("max", ""), "no line of it in the metrics"
        )
        self.release("r2", {"io_usage": "f" * 16, "journald": "a" * 16})
        self.turn(3)
        shown = self.shown()
        self.assertNotIn("metrics", shown, "not judged any more")
        self.assertEqual(
            shown["io_usage"], {"verdict": "same", "rounds": 2, "same_days": 1, "differed": 0, "once": 0}
        )
        self.assertGreater(shown["journald"]["same_days"], 1, "its mark stands")

    def test_a_difference_that_does_not_come_again_is_told_as_once(self):
        """By chance alone a moving figure is on one side in every round of one turn in some hundreds."""
        self.said = {"io_usage": [["differs"], ["same"]]}
        self.turn()
        self.assertEqual(self.ran, ["io_usage"] * 2, "at once, in the same turn")
        shown = self.shown()["io_usage"]
        self.assertEqual(
            {key: shown[key] for key in ("verdict", "once", "differed", "same_days")},
            {"verdict": "once", "once": 1, "differed": 0, "same_days": 0},
        )
        (path,) = watch.Kept(self.config["state"]).differences("io_usage")
        self.assertEqual(
            [one["verdict"] for one in json.loads(path.read_text())], ["once", "same"], "both reports"
        )
        self.said = {}
        self.all_day()
        shown = self.shown()["io_usage"]
        self.assertEqual((shown["verdict"], shown["once"]), ("same", 1), "and not forgotten")

    def test_a_difference_that_comes_again_is_one(self):
        self.said = {"io_usage": [["differs"], ["differs"]]}
        self.turn()
        self.assertEqual((self.ran, self.shown()["io_usage"]["differed"]), (["io_usage"] * 2, 1))

    def test_the_lines_of_a_difference_go_after_their_days(self):
        self.said = {"io_usage": ["differs"]}
        self.turn()
        kept = watch.Kept(self.config["state"])
        (path,) = kept.differences("io_usage")
        for age, there in ((watch.KEPT - 1, True), (watch.KEPT + 1, False)):
            os.utime(path, (self.now - age * DAY,) * 2)
            kept.swept(self.now)
            self.assertEqual(path.exists(), there)
        self.assertTrue((kept.directory / "state.json").exists())


class Words(Host):
    def tell(self, *words, uid=0, session=False):
        path = self.top / "config.json"
        path.write_text(json.dumps(self.config))
        out = io.StringIO()
        self.fake.in_a_session.return_value = session
        self.fake.somebody.return_value = False
        with (
            contextlib.redirect_stdout(out),
            mock.patch.object(watch, "the_shadow", return_value=self.fake),
            mock.patch.object(os, "getuid", return_value=uid),
        ):
            status = watch.main(list(words), path)
        return status, out.getvalue()

    def test_an_administrator_reads_and_settles_a_difference(self):
        self.said = {"io_usage": ["differs"]}
        self.turn()
        self.assertRegex(
            self.tell("status")[1], r"io_usage: differs, last .*; same on 0 days, 4 rounds, differed 1 times"
        )
        self.assertIn("pin_watch: never by the timer: it asks servers", self.tell("status")[1])
        self.assertIn('"line": "x"', self.tell("show", "io_usage")[1])
        self.assertIn("metrics: no turn yet", self.tell("status")[1])
        self.fake.live_units.return_value.pop("metrics")
        self.assertIn("metrics: no unit of this host runs it", self.tell("status")[1])
        self.assertEqual(self.tell("settled", "journald", "why")[0], 1)
        self.assertEqual(self.tell("settled", "io_usage", "the host's own")[0], 0)
        self.assertNotIn("io_usage", self.shown())
        self.assertIn("the host's own", self.tell("show", "io_usage")[1])

    def test_a_host_that_gives_no_turn_says_why_and_since_when(self):
        self.config["compute"], self.jobs = True, True
        for _ in range(3):
            self.turn(24)
        self.assertIn(f"No turn since {watch.moment(NOW + DAY)}: jobs run here", self.tell("status")[1])
        self.jobs = False
        self.turn()
        self.assertNotIn("No turn since", self.tell("status")[1])

    def test_a_turn_is_roots_and_the_units(self):
        self.assertEqual(self.tell("turn", uid=1000)[0], 1)
        self.assertIn("systemctl start", self.tell("turn", session=True)[1])
        self.assertEqual(self.ran, [])
        self.config["more"] = 1
        self.assertEqual(self.tell("turn")[0], 1, "a config it does not know")


class Signs(unittest.TestCase):
    def test_a_deploy_is_known_by_roots_processes_alone(self):
        with tempfile.TemporaryDirectory() as proc:
            step = b"sudo\0-H\0-S\0-n\0/bin/sh\0-c\0echo BECOME-SUCCESS-abc ; /usr/bin/python3\0"
            for pid, text in ((10, b"sshd: x\0"), (11, step)):
                Path(proc, str(pid)).mkdir()
                Path(proc, str(pid), "cmdline").write_bytes(text)
            owner = mock.Mock(st_uid=0)
            naps = []
            with mock.patch.object(watch.os, "stat", return_value=owner):
                self.assertTrue(watch.deploying(proc, sleep=naps.append))
                Path(proc, "11/cmdline").write_bytes(b"/usr/local/bin/cluster-tools\0converge\0--compare\0")
                self.assertTrue(watch.deploying(proc, sleep=naps.append), "a deploy of the binary's own")
                Path(proc, "11/cmdline").write_bytes(b"/usr/local/bin/cluster-tools\0journald\0converge\0")
                self.assertFalse(watch.deploying(proc, sleep=naps.append))
            self.assertEqual(len(naps), watch.LOOKS - 1)
            Path(proc, "11/cmdline").write_bytes(step)
            owner.st_uid = 1000
            with mock.patch.object(watch.os, "stat", return_value=owner):
                self.assertFalse(watch.deploying(proc, sleep=naps.append), "anybody can write these words")

    def test_a_job_is_known_by_its_cgroup_and_costs_nothing_beside_a_reserve(self):
        with tempfile.TemporaryDirectory() as top, mock.patch.object(watch.os, "cpu_count", return_value=4):
            with mock.patch.object(watch.os, "sched_getaffinity", return_value={0, 1, 2, 3}):
                self.assertFalse(watch.costs_a_job(top))
                Path(top, "system.slice/slurmstepd.scope/job_12/step_0").mkdir(parents=True)
                self.assertTrue(watch.costs_a_job(top))
            with mock.patch.object(watch.os, "sched_getaffinity", return_value={0}):
                self.assertFalse(watch.costs_a_job(top))

    def test_every_program_left_out_has_a_way_and_a_reason(self):
        self.assertLessEqual(set(watch.NEVER), set(shadow.WAYS))


if __name__ == "__main__":
    unittest.main()
