"""plugins/module_utils/systemd_reload.py: systemd reads its units again where something it
reads changed since it last did, by its own account of when that was, and wherever it cannot
be told. On made-up unit directories; roles/restart_due's scenario tries each case on a real
systemd of every platform."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "plugins" / "module_utils"),
    str(ROOT / "plugins" / "action"),
    str(ROOT / "tests" / "lib"),
]
import bounds  # noqa: E402
import systemd_reload  # noqa: E402
import systemd_unit  # noqa: E402

FINE = "Id=x.service\nLoadState=loaded\nNeedDaemonReload=no\n"


class Host(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.etc, self.lib, self.run, self.fstab, self.done = (
            Path(tmp.name, n) for n in ("etc", "lib", "run", "fstab", "units-load")
        )
        for path in (self.etc / "x.service.d", self.etc / "y.target.wants", self.lib, self.run):
            path.mkdir(parents=True)
        for path in (
            self.etc / "x.service",
            self.etc / "x.service.d/10.conf",
            self.lib / "y.service",
            self.fstab,
        ):
            path.write_text("[Unit]\n")
        self.shown, self.asked_of = FINE, None
        time.sleep(0.05)
        self.read = time.time()  # systemd's last look, after all of that
        time.sleep(0.05)
        self.times = {t: 0 for t in systemd_reload.TIMES}
        self.loaded(self.read)

    def loaded(self, at):
        """systemd began to read its units at AT, and is done now."""
        self.done.touch()
        self.times["UnitsLoadTimestamp"] = int(at * 1e6)
        self.times["UnitsLoadTimestampMonotonic"] = int((at - time.time() + time.monotonic()) * 1e6)

    def asked(self, argv):
        if argv[0] == "busctl":
            return "".join(f"t {self.times[t]}\n" for t in systemd_reload.TIMES)
        if "--property=UnitPath" in argv:
            return f"{self.etc} /run/systemd/generator {self.etc}/system.control /not/there {self.lib} {self.run}\n"
        self.asked_of = argv[argv.index("--") + 1 :]
        return self.shown

    def due(self, *units, **how):
        return systemd_reload.due(
            list(units),
            asked=self.asked,
            also=[str(self.fstab)],
            runtime=str(self.run),
            loaded=str(self.done),
            **how,
        )

    def test_nothing_changed(self):
        self.assertEqual(self.due("x.service"), "")

    def test_each_thing_systemd_reads(self):
        old = (1e9, 1e9)
        cases = {
            "a changed unit": lambda: (self.etc / "x.service").write_text("[Unit]\n#\n"),
            "with an old age": lambda: ((self.etc / "x.service").write_text("#\n"), os.utime(self.etc / "x.service", old)),
            "a new unit": lambda: (self.etc / "n.service").write_text("[Unit]\n"),
            "one before the package's": lambda: (self.etc / "y.service").write_text("[Unit]\n"),
            "a removed unit": lambda: (self.etc / "x.service").unlink(),
            "a first drop-in": lambda: ((self.etc / "y.service.d").mkdir(), (self.etc / "y.service.d/1.conf").touch()),
            "a changed drop-in": lambda: (self.etc / "x.service.d/10.conf").write_text("#\n"),
            "a removed drop-in": lambda: (self.etc / "x.service.d/10.conf").unlink(),
            "a link made": lambda: (self.etc / "y.target.wants/x.service").symlink_to("../x.service"),
            "a mask": lambda: (self.etc / "y.service").symlink_to("/dev/null"),
            "the package's unit": lambda: (self.lib / "y.service").write_text("#\n"),
            "what a generator reads": lambda: self.fstab.write_text("#\n"),
        }  # fmt: skip
        for name, change in cases.items():
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                change()
                self.assertIn("changed since systemd read its units", self.due("x.service"))
                self.loaded(time.time() + 0.1)
                self.assertEqual(self.due("x.service"), "", "read again, and that is all")

    def test_what_a_generator_writes_for_this_boot_was_read(self):
        # netplan's, on Ubuntu 24.04, at every reload: each made the next one due.
        (self.run / "generated.service").write_text("[Unit]\n")
        time.sleep(0.05)
        self.done.touch()
        self.assertEqual(self.due("x.service"), "")
        time.sleep(0.05)
        (self.run / "by-hand.service").write_text("[Unit]\n")
        self.assertIn("changed since", self.due("x.service"))

    def test_what_systemd_says_of_the_unit(self):
        self.shown = FINE + "\n" + FINE.replace("=no", "=yes")
        self.assertEqual(self.due("x.service"), "x.service changed on disk")
        self.shown = FINE.replace("loaded", "bad-setting")
        self.assertIn("bad-setting", self.due("x.service"))
        self.shown = FINE.replace("loaded", "masked").replace("=no", "=yes")
        self.assertEqual(self.due("x.service"), "", "systemd 252 and 255 never stop saying so")
        for state in ("masked", "not-found"):
            self.shown = FINE.replace("loaded", state)
            self.assertEqual(self.due("x.service"), "", "nothing changed: a reload brings no unit")

    def test_a_unit_linked_from_elsewhere_is_asked_about(self):
        (self.etc / "far.service").symlink_to("/opt/far.service")
        (self.etc / "far@.service").symlink_to("/opt/far@.service")
        (self.etc / "alias.service").symlink_to(self.lib / "y.service")
        (self.etc / "masked.service").symlink_to("/dev/null")
        self.loaded(time.time() + 0.1)
        self.assertEqual(self.due(), "")
        self.assertEqual(self.asked_of, ["far.service"])

    def test_after_a_boot_and_a_reexec_the_generators_began(self):
        # Neither sets a later UnitsLoadTimestamp than the end of the load; both ran the
        # generators first, so what changed while they ran may not have been read by them.
        mono = time.monotonic() - time.time()
        for units_load in (0, self.read + 0.02):
            self.times |= {
                "UnitsLoadTimestamp": int(units_load * 1e6),
                "UnitsLoadTimestampMonotonic": int((units_load + mono) * 1e6) if units_load else 0,
                "UnitsLoadFinishTimestampMonotonic": int((self.read + 0.03 + mono) * 1e6),
                "GeneratorsStartTimestamp": int(self.read * 1e6),
                "GeneratorsStartTimestampMonotonic": int((self.read + mono) * 1e6),
            }
            at, _ = systemd_reload.began(self.times)
            self.assertAlmostEqual(at, self.read, places=3)
            self.assertEqual(self.due("x.service"), "")

    def test_a_clock_set_back_reloads_once_and_not_for_ever(self):
        self.assertIn("clock was set", self.due("x.service", now=lambda: time.time() - 3600))
        # Read again under the clock set back: what was changed before looks an hour younger.
        os.utime(self.etc)
        now, back = time.time(), 3600
        self.times["UnitsLoadTimestamp"] = int((now - back) * 1e6)
        self.times["UnitsLoadTimestampMonotonic"] = int(time.monotonic() * 1e6)
        self.assertEqual(self.due("x.service", now=lambda: time.time() - back), "")
        # Once the clock is past that time again it counts, for one reload more.
        later = {"now": time.time, "monotonic": lambda: time.monotonic() + back}
        self.assertIn("changed since", self.due("x.service", **later))

    def test_where_it_cannot_be_told_it_is_due(self):
        self.assertIn("clock was set", self.due("x.service", now=lambda: time.time() - 60))
        self.times = {t: 0 for t in self.times}
        self.assertIn("does not say", self.due("x.service"))

        def silent(argv):
            raise ValueError("busctl: Connection timed out")

        self.assertIn("cannot be told", systemd_reload.due(["x.service"], asked=silent))
        self.assertIn("does not say", systemd_reload.due(["x.service"], asked=lambda argv: ""))


class Task(unittest.TestCase):
    """The task of plugins/action/systemd_unit.py around it."""

    def run_it(self, said, args, check=False, rc=0):
        ran = []

        def execute(module_name, module_args, task_vars):
            argv = module_args.get("argv") or []
            ran.append(
                (
                    module_name.rsplit(".", 1)[1],
                    argv[:1] + argv[3:] if argv[:1] == ["python3"] else argv or module_args,
                )
            )
            if argv[:1] == ["python3"]:
                return {"rc": rc, "stdout": said, "stderr": "Failed to reload daemon: x"}
            return {"rc": 0, "stdout": "", "stderr": ""}

        action = systemd_unit.ActionModule.__new__(systemd_unit.ActionModule)
        action._task = mock.Mock(args=args, check_mode=check)
        action._connection = mock.Mock(transport="ssh")
        action._execute_module = execute
        with mock.patch.object(systemd_unit.ActionBase, "run", return_value={}):
            return action.run(task_vars={}), ran

    def test_it_is_asked_before_the_unit_is_acted_on(self):
        args = {"name": "x.timer", "state": "started", "daemon_reload": "due"}
        result, ran = self.run_it('{"due": "y changed", "reloaded": true}', args)
        self.assertEqual(ran[0], ("command", ["python3", "--reload", "x.timer"]))
        self.assertEqual(ran[1], ("systemd_service", {"name": "x.timer", "state": "started"}))
        self.assertEqual(result["daemon_reload"], "reloaded systemd: y changed")

    def test_a_preview_reloads_nothing(self):
        result, ran = self.run_it(
            '{"due": "y changed", "reloaded": false}', {"daemon_reload": "due"}, check=True
        )
        self.assertEqual(ran, [("command", ["python3"])])
        self.assertEqual(result["daemon_reload"], "would reload systemd: y changed")

    def test_a_reload_that_fails_fails_the_task(self):
        result, ran = self.run_it("", {"name": "x", "state": "started", "daemon_reload": "due"}, rc=1)
        self.assertTrue(result["failed"])
        self.assertIn("Failed to reload daemon", result["msg"])
        self.assertEqual(len(ran), 1, "the unit is left alone")

    def test_the_program_runs_as_it_is_sent(self):
        done = subprocess.run(
            [sys.executable, "-c", systemd_unit.RELOAD.read_text()],
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        )
        self.assertRegex(done.stdout, r'^\{"due": ".*", "reloaded": false\}\n$', done.stderr)


if __name__ == "__main__":
    unittest.main()
