"""systemd_unit's state current and the judgment behind it (plugins/module_utils/
deepops_unit_age.py): a unit is restarted for what its host holds, not for what this run
changed. A run that stopped between writing a file and the restart left the file right, so
the next one restarted nothing: a Galera server went on with the certificate it had, DCGM's
host engine on TCP while every check asked its socket (2026-12-26)."""

import datetime
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for place in ("tests/lib", "plugins/module_utils", "plugins/action"):
    sys.path.insert(0, str(ROOT / place))
import bounds  # noqa: E402
import deepops_unit_age as age  # noqa: E402
import host_guard  # noqa: E402
import systemd_unit  # noqa: E402

SYSTEMCTL = """#!/bin/sh
for word; do case $word in show | -P | --*) ;; *) cat "$FAKE/$word"; exit ;; esac; done
"""
BEGAN = "Fri 2026-12-25 09:00:00.500000 UTC"


def at(path, seconds):
    """PATH, last changed SECONDS after the unit began."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    when = 1798189200.5 + seconds  # BEGAN
    os.utime(path, (when, when))
    return path


class Host(unittest.TestCase):
    """A host whose systemctl answers with the properties given."""

    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.dir = Path(held.name)
        fake = self.dir / "bin" / "systemctl"
        fake.parent.mkdir()
        fake.write_text(SYSTEMCTL)
        fake.chmod(0o755)
        path = f"{fake.parent}:{host_guard.path('/usr/bin:/bin')}"
        self.env = {"PATH": path, "FAKE": str(self.dir)}
        self.unit(ActiveState="active", Type="simple", Result="success", ExecMainStatus="0", FragmentPath="",
                  DropInPaths="", ExecStart="", MainPID="0", ExecMainStartTimestamp=BEGAN,
                  ActiveEnterTimestamp=BEGAN)  # fmt: skip

    def unit(self, **properties):
        for name, value in properties.items():
            (self.dir / name).write_text(f"{value}\n")

    def said(self, *args):
        argv = ["sh", "-c", age.JUDGE, "sh", *map(str, args)]
        done = subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=bounds.CHILD)
        self.assertEqual(done.stderr, "")
        return done.stdout

    def judged(self, *reads, unit="x.service"):
        return age.judged(self.said(unit, *reads))


class Judgment(Host):
    def test_its_own_files_and_what_it_reads(self):
        old, new = at(self.dir / "old", -0.1), at(self.dir / "new", 0.1)
        self.assertEqual(self.judged(old, self.dir / "none"), ("", []))
        self.assertEqual(self.judged(new), ("", [f"{new} changed after it started"]))
        for name, value in (
            ("FragmentPath", new),
            ("DropInPaths", f"{old} {new}"),
            ("ExecStart", f"{{ path={new} ; argv[]={new} -v ; ignore_errors=no ; pid=0 }}"),
        ):
            with self.subTest(name):
                self.unit(**{name: value})
                self.assertEqual(self.judged(), ("", [f"{new} changed after it started"]))
                self.unit(**{name: ""})

    def test_a_directory_stands_for_its_files(self):
        folder = self.dir / "conf.d"
        at(folder / "a", -9)
        at(folder / "__pycache__" / "a.pyc", 9)
        os.utime(folder, (0, 0))
        self.assertEqual(self.judged(folder), ("", []))
        os.utime(folder, None)  # one was removed
        at(folder / "a", 9)
        self.assertEqual(len(self.judged(folder)[1]), 2)

    def test_what_a_running_unit_already_has_or_never_reads_does_not_count(self):
        live = at(self.dir / "etc/systemd/system.control/x.service.d/50-CPUWeight.conf", 5)
        every = at(self.dir / "run/systemd/system/service.d/50-all.conf", 5)
        self.unit(DropInPaths=f"{live} {every}")
        self.assertEqual(self.judged(), ("", []))
        future = self.dir / "future"
        future.touch()
        os.utime(future, (time.time() + 900, time.time() + 900))
        self.assertEqual(self.judged(future), ("", []), "it would be newer for ever")

    def test_a_unit_that_does_not_run_and_a_oneshot_that_did(self):
        new = at(self.dir / "new", 1)
        self.unit(ActiveState="inactive")
        self.assertEqual(self.judged(new), ("off", []))
        self.unit(Type="oneshot")
        self.assertEqual(self.judged(), ("ran", []))
        self.assertEqual(self.judged(new)[1], [f"{new} changed after it started"])
        self.unit(ExecMainStartTimestamp="")
        self.assertEqual(self.judged(), ("off", []), "it has not run since the boot")
        self.unit(ActiveState="failed", Result="exit-code", ExecMainStartTimestamp=BEGAN)
        self.assertEqual(self.judged(), ("off", []))

    def test_a_timer_counts_from_when_it_became_active(self):
        new = at(self.dir / "new", 1)
        self.unit(ExecMainStartTimestamp="", FragmentPath=new, Type="")
        self.assertEqual(self.judged(unit="x.timer")[1], [f"{new} changed after it started"])

    def test_a_program_a_package_replaced(self):
        program = self.dir / "engine"
        shutil.copy(shutil.which("sleep"), program)
        os.utime(program, (0, 0))
        running = subprocess.Popen([program, "60"])
        self.addCleanup(running.wait)
        self.addCleanup(running.kill)
        while Path(f"/proc/{running.pid}/exe").readlink() != program:
            time.sleep(0.01)
        self.unit(MainPID=running.pid)
        self.assertEqual(self.judged(), ("", []))
        shutil.copy(program, self.dir / "new")
        os.utime(self.dir / "new", (0, 0))  # as built, long before the unit started
        (self.dir / "new").rename(program)
        self.assertEqual(self.judged(), ("", [f"{program} was replaced under it"]))
        program.unlink()
        self.assertEqual(self.judged(), ("", []), "removed: nothing newer to run")

    def test_a_reload_that_succeeded_counts_as_a_start_for_what_a_unit_reads(self):
        """sshd and unbound read their files again at a reload, which leaves the start's time."""
        early, late = at(self.dir / "early", 1), at(self.dir / "late", 3)
        self.unit(StateChangeTimestamp=BEGAN, ReloadResult="success", FragmentPath=late)
        both = self.said("--reloads", "x.service", early, late)
        self.assertEqual(both, f"unread {early}\nunread {late}\n", "not its unit's own file, newer as well")
        self.assertTrue(age.a_reload_does(both))
        reloaded = datetime.datetime.strptime(BEGAN, "%a %Y-%m-%d %H:%M:%S.%f UTC") + datetime.timedelta(
            seconds=2
        )
        self.unit(StateChangeTimestamp=reloaded.strftime("%a %Y-%m-%d %H:%M:%S.%f UTC"))
        self.assertEqual(self.said("--reloads", "x.service", early, late), f"unread {late}\n")
        self.unit(ReloadResult="exit-code")
        self.assertEqual(
            self.said("--reloads", "x.service", early, late), both, "a reload that failed read nothing"
        )
        self.assertEqual(age.judged(both)[1][0], f"{early} changed after it was last read")
        self.assertFalse(age.a_reload_does(both + "replaced /usr/sbin/x\n"), "a new program needs a restart")
        self.assertFalse(age.a_reload_does(""))

    def test_a_name_without_a_type_is_a_services(self):
        self.assertEqual([age.unit_name(n) for n in ("munge", "a.b", "x.timer", "user@1.service")],
                         ["munge.service", "a.b.service", "x.timer", "user@1.service"])  # fmt: skip


class Task(Host):
    """The task itself, systemd_service's part noted."""

    def act(self, *, check=False, **args):
        self.asked = []

        def execute(module_name, module_args, task_vars):
            del task_vars
            if module_name != "ansible.legacy.command":
                self.asked.append(module_args)
                return {"changed": module_args.get("state") == "restarted"}
            done = subprocess.run(module_args["argv"], env=self.env, capture_output=True, text=True,
                                  timeout=bounds.CHILD)  # fmt: skip
            return {"rc": done.returncode, "stdout": done.stdout, "stderr": done.stderr}

        module = systemd_unit.ActionModule.__new__(systemd_unit.ActionModule)
        module._task = mock.Mock(
            args={"name": "x", "state": "current", "settle": 0, **args}, check_mode=check
        )
        module._connection = mock.Mock(transport="ssh")
        module._execute_module = execute
        with mock.patch.object(systemd_unit.ActionBase, "run", return_value={}):
            return module.run(task_vars={})

    def test_it_is_restarted_for_what_the_host_holds_and_says_why(self):
        self.assertFalse(self.act()["changed"])
        self.assertEqual(self.asked, [{"name": "x", "state": "started"}])
        new = at(self.dir / "new", 1)
        done = self.act(reads=[str(new)])
        self.assertEqual(self.asked, [{"name": "x", "state": "restarted"}])
        self.assertEqual(done["diff"]["prepared"], f"restart x: {new} changed after it started\n")
        self.assertTrue(self.act(reads=str(new))["changed"], "one path needs no list")

    def test_a_oneshot_that_ran_is_left(self):
        self.unit(ActiveState="inactive", Type="oneshot")
        self.assertFalse(self.act()["changed"])
        self.assertEqual(self.asked, [])
        self.act(enabled=True)
        self.assertEqual(self.asked, [{"name": "x", "enabled": True}])

    def test_a_preview_says_the_restart_a_run_would_make(self):
        self.assertIn("this run would change", self.act(check=True, written=True)["diff"]["prepared"])
        self.assertNotIn("diff", self.act(check=True, written=False))
        self.act(written=True)
        self.assertEqual(self.asked, [{"name": "x", "state": "started"}], "a run asks the host alone")
        self.unit(ActiveState="inactive")
        self.act(check=True, written=True)
        self.assertEqual(self.asked, [{"name": "x", "state": "started"}])

    def test_a_unit_that_is_off_may_be_left_off(self):
        self.unit(ActiveState="inactive")
        self.act()
        self.assertEqual(self.asked, [{"name": "x", "state": "started"}])
        self.assertFalse(self.act(start=False, reads=[str(at(self.dir / "new", 1))])["changed"])
        self.assertEqual(self.asked, [])
        self.unit(ActiveState="active")
        self.assertTrue(self.act(start=False, reads=[str(self.dir / "new")])["changed"])

    def test_a_unit_left_off_still_has_systemd_read_its_new_file(self):
        """A socket's service, off until somebody calls, had its new unit file ignored."""
        self.unit(ActiveState="inactive")
        self.act(start=False, daemon_reload=True)
        self.assertEqual(self.asked, [{"name": "x", "daemon_reload": True}])
        self.act(start=False, daemon_reload=False)
        self.assertEqual(self.asked, [])

    def test_a_unit_that_reads_at_a_reload_is_reloaded(self):
        self.unit(StateChangeTimestamp=BEGAN, ReloadResult="success")
        new = str(at(self.dir / "new", 1))
        self.assertFalse(self.act(reloads=True)["changed"])
        self.assertEqual(self.asked, [{"name": "x", "state": "started"}])
        done = self.act(reloads=True, reads=new)
        self.assertEqual(self.asked, [{"name": "x", "state": "reloaded"}])
        self.assertEqual(done["reloaded_for"], [f"{new} changed after it was last read"])
        self.assertIn("reload x: ", done["diff"]["prepared"])
        self.assertIn("reload x: ", self.act(check=True, reloads=True, written=True)["diff"]["prepared"])
        self.unit(ActiveState="inactive")
        self.act(reloads=True, reads=new)
        self.assertEqual(self.asked, [{"name": "x", "state": "started"}])

    def test_its_arguments_go_with_it_alone(self):
        for args in ({"reads": ["/etc/x"]}, {"written": True}, {"start": False}, {"reloads": True}):
            self.assertTrue(self.act(state="started", **args)["failed"], args)
        self.act(state="stopped", reads=["/etc/x"])
        self.assertEqual(self.asked, [{"name": "x", "state": "stopped"}], "a unit held back for now")


if __name__ == "__main__":
    unittest.main()
