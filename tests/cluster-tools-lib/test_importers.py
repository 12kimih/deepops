"""A program that imports the cluster_tools package moves with it (files/release.py,
tasks/release.yml): nothing is switched and then found broken.

2026-12-07: slurm-usage-report.yml switched the package on the head node and restarted
the Slack bot, whose own older program called the new package as the old one was called
(TypeError in DailyLog.__init__): a crash loop until cluster-bot.yml ran. The old bot and
the old package here are the real ones, from the commit before that call changed.
"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
import tool_modules  # noqa: E402
import unrecorded  # noqa: E402
from repo_scan import tracked  # noqa: E402

BIN = Path(sys.executable).parent
OLD = "1c426637^"  # the last commit whose DailyLog took a title
release = in_tree.load("roles/cluster_tools_lib/files/release.py")

# As systemctl for one service: `restart` starts the real command line of the unit file and
# keeps it when it stays up, so a program that fails is seen to fail.
SYSTEMCTL = """#!/usr/bin/env python3
import os, subprocess, sys, time
base = os.environ["FAKE"]
pid, log = f"{base}/pid", f"{base}/restarts"
def alive():
    try:
        return open(f"/proc/{open(pid).read()}/stat").read().split(")")[1].split()[0] != "Z"
    except OSError:
        return False
if sys.argv[1] == "restart":
    open(log, "a").write("x")
    env, argv = dict(os.environ), []
    for line in open(f"{base}/units/bot.service"):
        if line.startswith("Environment="):
            env.update([line.strip()[12:].split("=", 1)])
        if line.startswith("ExecStart="):
            argv = line.strip()[10:].split()
    if alive():
        os.kill(int(open(pid).read()), 15)
    p = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=open(f"{base}/stderr", "w"),
                         start_new_session=True)
    open(pid, "w").write(str(p.pid))
elif sys.argv[1] == "show":
    since = int(os.stat(pid).st_mtime) if alive() else 0
    print("Id=bot.service")
    print("ActiveState=" + ("active" if alive() else "failed"))
    print(f"ActiveEnterTimestamp=@{since}")
    print("MainPID=" + (open(pid).read() if alive() else "0"))
"""

# The bot's start without Slack: its log of deletes made as app.main makes it, then waiting.
START = """
import sys, time
from cluster_bot import remove
remove.log("admin")
time.sleep(600)
"""


def old_tree(dest):
    """The bot and the package as OLD holds them, or False where its history is not here."""
    paths = ["roles/cluster_bot/files/cluster_bot", "roles/cluster_tools_lib/files/cluster_tools"]
    got = subprocess.run(["git", "archive", OLD, *paths], cwd=ROOT, capture_output=True)
    if got.returncode != 0:
        return False
    with tarfile.open(fileobj=io.BytesIO(got.stdout)) as tar:
        tar.extractall(dest, filter="data")
    return True


class Importers(unittest.TestCase):
    """The role's own tasks against a host that runs the old bot on the old package, the
    bot's program in a directory of its own as it was installed then."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        if not old_tree(self.dir / "old"):
            self.skipTest(f"{OLD} is not in this clone's history")
        self.lib, self.live = self.dir / "lib", self.dir / "lib" / "cluster_tools"
        self.copy = self.dir / "deepops" / "cluster-bot" / "lib" / "cluster_bot"
        shutil.copytree(self.dir / "old/roles/cluster_bot/files/cluster_bot", self.copy)
        before = self.lib / "releases" / "0ld" / "cluster_tools"
        shutil.copytree(self.dir / "old/roles/cluster_tools_lib/files/cluster_tools", before)
        self.live.symlink_to(before)
        (self.dir / "units").mkdir()
        (self.dir / "start.py").write_text(START)
        self.config = self.dir / "bot.json"
        self.config.write_text("{}")
        self.unit(f"{sys.executable} {self.dir}/start.py")
        (self.dir / "bin").mkdir()
        (self.dir / "bin" / "systemctl").write_text(SYSTEMCTL)
        (self.dir / "bin" / "systemctl").chmod(0o755)
        self.env = unrecorded.env(
            ANSIBLE_ROLES_PATH=f"{self.dir}/roles:{ROOT}/roles", HOME=str(self.dir), FAKE=str(self.dir),
            PATH=f"{self.dir}/bin:{os.environ['PATH']}", PYTHONDONTWRITEBYTECODE="1",
        )  # fmt: skip
        self.addCleanup(self.stop)
        # The role itself: its files this account's, its units this directory's.
        role = self.dir / "roles" / "cluster_tools_lib"
        shutil.copytree(ROOT / "roles/cluster_tools_lib", role, ignore=shutil.ignore_patterns("__pycache__"))
        for path in (role / "tasks").glob("*.yml"):
            text = re.sub(r"    (owner|group): root\n", "", path.read_text())
            path.write_text(text.replace("/etc/systemd/system", str(self.dir / "units")))
        for name in ("scripts", "plugins"):
            (self.dir / name).symlink_to(ROOT / name)
        (self.dir / "roles" / "cluster_bot").symlink_to(ROOT / "roles" / "cluster_bot")
        (self.dir / "play.yml").write_text(
            "- hosts: localhost\n  connection: local\n  gather_facts: false\n  roles: [cluster_tools_lib]\n"
        )

    def unit(self, command, path=None):
        (self.dir / "units" / "bot.service").write_text(
            f"[Unit]\nX-Imports-Cluster-Tools=yes\n[Service]\n"
            f"Environment=PYTHONPATH={path or f'{self.copy.parent}:{self.lib}'}\nExecStart={command}\n"
        )

    def stop(self):
        try:
            os.kill(int((self.dir / "pid").read_text()), 9)
        except (OSError, ValueError):
            pass

    def start(self):
        subprocess.run([str(self.dir / "bin" / "systemctl"), "restart"], env=self.env, check=True)
        os.utime(self.dir / "pid", (1, 1))  # running since long before any switch

    def up(self):
        out = subprocess.run(
            [str(self.dir / "bin" / "systemctl"), "show"], env=self.env, capture_output=True, text=True
        )
        return "ActiveState=active" in out.stdout

    def move(self, *args, **extra):
        variables = {"cluster_tools_lib_dir": str(self.lib), "cluster_tools_lib_config_dir": str(self.dir / "etc"),
                     "cluster_tools_lib_python": sys.executable, "deepops_dir": str(self.dir / "deepops"),
                     "_cluster_tools_lib_up_seconds": 3, "cluster_tools_lib_move": True, "ansible_become": False, "deepops_component_record": str(self.dir / "components.fact"), "component_record_become": False, **extra}  # fmt: skip
        run = subprocess.run(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", "-e", json.dumps(variables), *args, str(self.dir / "play.yml")],
            env=self.env, capture_output=True, text=True, cwd=ROOT, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.said = " ".join((run.stdout + run.stderr).split())
        return run.returncode == 0

    def test_the_old_program_fails_on_the_new_package(self):
        """What happened, so that the rest tests something: the two apart do not run."""
        with tempfile.TemporaryDirectory() as new:
            os.mkdir(f"{new}/cluster_tools")
            for path in tool_modules.package().values():
                shutil.copy(path, f"{new}/cluster_tools/")
            code = 'from cluster_bot import remove; remove.log("admin")'
            for package, fails in ((self.lib, False), (new, True)):
                env = {**os.environ, "PYTHONPATH": f"{self.copy.parent}:{package}"}
                done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
                self.assertEqual("TypeError: DailyLog.__init__()" in done.stderr, fails, done.stderr)

    def test_one_switch_moves_the_program_and_the_package(self):
        self.start()
        self.assertTrue(self.up())
        self.assertTrue(self.move("--check"), self.said)
        self.assertFalse(self.copy.is_symlink(), "a preview moves nothing")
        self.assertTrue(self.move(), self.said)
        self.assertTrue(self.up(), (self.dir / "stderr").read_text())
        new = (ROOT / "roles/cluster_bot/files/cluster_bot/remove.py").read_text()
        for found in (self.copy, self.lib / "cluster_bot"):  # the old unit's path, the new one's
            self.assertEqual((found / "remove.py").read_text(), new)
            self.assertTrue((found / "people_roster.py").exists())
        old = self.lib / "releases" / "0ld" / "cluster_bot" / "remove.py"
        self.assertIn("log_title", old.read_text(), "the release before holds the program that fits it")

    def test_a_service_that_does_not_stay_up_gets_its_old_release_back(self):
        # Runs on the old release alone: the new one has no such word in it.
        (self.dir / "start.py").write_text(
            "import time, pathlib, cluster_bot.remove as r\n"
            "time.sleep(1)\nassert 'log_title' in pathlib.Path(r.__file__).read_text()\ntime.sleep(600)\n"
        )
        self.start()
        before = os.readlink(self.live)
        self.assertFalse(self.move(), self.said)
        self.assertIn("bot.service did not stay up", self.said)
        self.assertIn("The package before it is live again and its services run.", self.said)
        self.assertEqual(os.readlink(self.live), before)
        self.assertTrue(self.up())

    def test_a_run_after_a_cut_one_finds_the_way_back(self):
        """The run cut after its switch leaves the new release live, its note, and the service down:
        the next run left it so, on a release that never ran."""
        self.start()
        before = os.path.dirname(os.readlink(self.live))
        self.assertTrue(self.move(), self.said)
        note = self.lib / "came-from"
        self.assertFalse(note.exists(), "the switch ended")
        self.assertNotEqual(os.path.dirname(os.readlink(self.live)), before)
        note.write_text(f"{before}\n")  # as the cut run leaves them: the note, the service down
        self.stop()
        (self.dir / "start.py").write_text(
            "import time, pathlib, cluster_bot.remove as r\n"
            "time.sleep(1)\nassert 'log_title' in pathlib.Path(r.__file__).read_text()\ntime.sleep(600)\n"
        )
        self.assertFalse(self.move(), self.said)
        self.assertIn("The package before it is live again and its services run.", self.said)
        self.assertEqual(os.path.dirname(os.readlink(self.live)), before)
        self.assertFalse(note.exists(), "the way back ended")
        self.assertTrue(self.up())

    def test_the_way_back_is_noted_before_the_switch(self):
        names = [
            t["name"]
            for t in yaml.safe_load((ROOT / "roles/cluster_tools_lib/tasks/release.yml").read_text())
        ]
        order = ["Note it until the services are up", "Make the release the live package",
                 "Bring each service still running an older package onto this one", "Note that the switch ended"]  # fmt: skip
        self.assertEqual([n for n in names if n in order], order)

    def test_a_program_that_cannot_start_from_the_release_stops_it_before_the_switch(self):
        self.start()
        self.unit(f"{sys.executable} -m cluster_bot.app {self.config}")
        before = os.readlink(self.live)
        restarts = (self.dir / "restarts").read_text()
        for args in ((), ("--check",)):
            self.assertFalse(self.move(*args), self.said)
            self.assertRegex(
                self.said, r"would not start from this checkout's cluster_tools package: bot\.service: "
            )
            self.assertIn("The live package is unchanged", self.said)
        self.assertEqual((os.readlink(self.live), (self.dir / "restarts").read_text()), (before, restarts))
        self.assertFalse(self.copy.is_symlink())

    def test_a_site_deploy_leaves_such_a_service_to_its_own_play(self):
        self.start()
        self.unit(f"{sys.executable} -m cluster_bot.app {self.config}")
        restarts = (self.dir / "restarts").read_text()
        self.assertTrue(self.move(deepops_site_run="slurm-cluster"), self.said)
        self.assertEqual((self.dir / "restarts").read_text(), restarts)


class Restart(unittest.TestCase):
    """release.restart over a systemctl of this test's: each unit's states in turn."""

    def go(self, units, seconds=20):
        now, looks = [0.0], []

        def outcome(argv, timeout):
            return (1 if argv[1] == "restart" and units[argv[-1]] is None else 0), "", ""

        def state_of(proc, unit):
            looks.append(unit)
            states = units[unit]
            state, pid = states[min(int(now[0]), len(states) - 1)]
            return {"ActiveState": state, "MainPID": pid}

        def sleep(seconds):
            now[0] += seconds

        clock = types.SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
        said = io.StringIO()
        with mock.patch.multiple(release, proc_of=lambda path: types.SimpleNamespace(outcome=outcome),
                                 state_of=state_of, time=clock), contextlib.redirect_stderr(said):  # fmt: skip
            code = release.restart(list(units), seconds)
        return code, said.getvalue().splitlines(), now[0]

    def test_all_are_watched_in_the_time_of_one(self):
        up = [("active", "7")]
        self.assertEqual(self.go({"a": up, "b": up, "c": up}), (0, [], 20.0))

    def test_each_that_does_not_start_stay_or_keep_its_process_is_named(self):
        code, said, _ = self.go({
            "a": [("active", "1")],
            "b": None,
            "c": [("active", "3"), ("active", "3"), ("failed", "0")],
            "d": [("active", "4")] * 5 + [("active", "5")],
        })  # fmt: skip
        self.assertEqual(code, 1)
        self.assertEqual(
            said, ["b did not start", "c did not stay up (failed)", "d did not stay up (active)"]
        )


class Preflight(unittest.TestCase):
    def test_only_programs_of_the_release_are_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in {
                "a.service": "X-Imports-Cluster-Tools=yes\nExecStart=/v/bin/python -m cluster_bot.app /etc/c.json\n",
                "b.service": "X-Imports-Cluster-Tools=yes\nExecStart=/usr/local/libexec/nfsd-usage /etc/n.json\n",
                "c.service": "ExecStart=/v/bin/python -m cluster_bot.app /etc/c.json\n",
            }.items():
                Path(tmp, name).write_text(text)
            self.assertEqual(
                release.programs([tmp]), {"a.service": ["/v/bin/python", "cluster_bot.app", "/etc/c.json"]}
            )

    def test_nothing_outside_the_release_imports_the_package(self):
        """A new importer joins the release too (PROGRAMS), or a switch breaks it."""
        found = set()
        for path in tracked("roles/*"):
            rel = path.relative_to(ROOT / "roles").parts
            if rel[0] in ("cluster_tools_lib", "galaxy"):
                continue
            if re.search(r"(?m)^\s*(from|import) cluster_tools\b", path.read_text(errors="replace")):
                found.add(rel[0])
        self.assertEqual(found, set(release.PROGRAMS))

    def test_a_unit_that_stays_active_on_the_package_says_it_imports_it(self):
        """2026-12-26: the unit that keeps the system's memory (a oneshot that stays active)
        did not say so, so four servers kept what its older code had set at their boot."""
        commands = set()
        for path in tracked("roles/*/tasks/*.yml"):
            text = path.read_text(errors="replace")
            commands |= set(re.findall(r"cluster_tools_lib_command:\n\s+dest: \"\{\{ (\w+) \}\}\"", text))
        # A role's list of them (cluster_tools_lib_commands), in its vars.
        for path in tracked("roles/*/vars/main.yml"):
            commands |= set(
                re.findall(r"- dest: \"\{\{ (\w+) \}\}\"\n\s+module: cluster_tools\.", path.read_text())
            )
        self.assertGreater(len(commands), 20, "the commands' names are read")
        staying, silent = 0, []
        for path in tracked("roles/*/templates/*.service.j2"):
            text = path.read_text()
            if not any(re.search(rf"(?m)^ExecStart=\S*\{{\{{ {c}\b", text) for c in commands):
                continue
            if "Type=oneshot" in text and "RemainAfterExit=yes" not in text:
                continue  # it runs the new code at its next start
            if "It keeps the module it started with" in " ".join(text.replace("#", "").split()):
                continue  # its own unit says why
            staying += 1
            if release.CONSUMER not in text:
                silent.append(path.name)
        self.assertGreater(staying, 3)
        self.assertEqual(silent, [])


if __name__ == "__main__":
    unittest.main()
