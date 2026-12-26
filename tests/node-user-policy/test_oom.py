"""roles/node_user_policy: at a memory limit the kernel ends the largest process, not the
user manager of a few MiB (2026-12-26: it went first, and every tmux of its person with it,
as systemd weighs a manager 100 and its services 200 thousandths of the limit over what
they hold)."""

import configparser
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402

ROLE = ROOT / "roles/node_user_policy"
TASKS = {t["name"]: t for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text())}
VARS = yaml.safe_load((ROLE / "vars/main.yml").read_text())


def ini(text):
    parser = configparser.ConfigParser()
    parser.optionxform = str
    parser.read_string(text)
    return {s: dict(parser[s]) for s in parser.sections()}


class Files(unittest.TestCase):
    def test_a_manager_and_its_services_get_no_weight(self):
        manager = TASKS["Weigh a user manager by its memory"]["systemd_dropin"]
        self.assertEqual(ini(manager["content"]), {"Service": {"OOMScoreAdjust": "0"}})
        services = TASKS["Weigh a user manager's services by their memory"]["ansible.builtin.copy"]
        self.assertEqual(ini(services["content"]), {"Manager": {"DefaultOOMScoreAdjust": "0"}})

    def test_they_go_where_systemd_reads_them(self):
        self.assertRegex(
            VARS["_node_user_policy_oom_dropin"], r"^/etc/systemd/system/user@\.service\.d/.+\.conf$"
        )
        self.assertRegex(VARS["_node_user_policy_oom_default"], r"^/etc/systemd/user\.conf\.d/.+\.conf$")
        for name in ("_node_user_policy_oom_dropin", "_node_user_policy_oom_default"):
            self.assertIn(name, VARS["node_user_policy_items"], "claimed by the role")


class Running(unittest.TestCase):
    """The task's own script over a cgroup tree that names processes of this test."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.unit = self.root / "user.slice/user-1037.slice/user@1037.service"

    def sleeper(self, score):
        child = subprocess.Popen(["sleep", str(bounds.CHILD)])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        Path(f"/proc/{child.pid}/oom_score_adj").write_text(str(score))
        return child.pid

    def put(self, group, *pids):
        (self.unit / group).mkdir(parents=True)
        (self.unit / group / "cgroup.procs").write_text("".join(f"{p}\n" for p in pids))

    def found(self):
        script = TASKS["Find the running user managers weighed over their memory"]["ansible.builtin.shell"][
            "cmd"
        ]
        self.assertIn("/sys/fs/cgroup/", script)
        out = subprocess.run(
            ["sh", "-c", script.replace("/sys/fs/cgroup", str(self.root))],
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        )
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        return [int(p) for p in out.stdout.split()]

    def test_the_manager_and_its_bus_are_named_and_nothing_else(self):
        base = int(Path(f"/proc/{os.getpid()}/oom_score_adj").read_text())
        if base > 0:
            self.skipTest("this process is weighed itself")
        manager, bus = self.sleeper(100), self.sleeper(200)
        done, chosen = self.sleeper(0), self.sleeper(300)
        self.put("init.scope", manager, done)
        self.put("session.slice/dbus.service", bus)
        self.put("app.slice/run-1.service", chosen)  # a weight its person chose
        self.assertEqual(self.found(), [manager, bus])

    def test_a_process_that_ended_and_a_host_without_managers_are_no_failure(self):
        self.assertEqual(self.found(), [])
        self.put("init.scope", 2**22 + 1)
        self.assertEqual(self.found(), [])


if __name__ == "__main__":
    unittest.main()
