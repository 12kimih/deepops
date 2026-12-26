"""roles/restart_due: a restart a failed or interrupted play never reached is asked for by
the next run, and a host that runs what its files say restarts nothing.

A handler runs at the end of its play. A play that failed after writing sssd.conf left
sssd on the old one, and the next run, finding the file right, asked for no restart.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
import in_tree  # noqa: E402
from repo_scan import ansible_files, module, tasks  # noqa: E402

restart_due = in_tree.load("roles/restart_due/library/restart_due.py")

BIN = Path(sys.executable).parent

# A handler that restarts something, notified by a role with no look for a restart left
# undone, and why that is right.
NO_LOOK = {
    "slurm": "its restarts are held and staged by the role itself",
    "nvidia-dgx": "vendor role, not linted here",
    "docker": "its restarts are docker_daemon_json's",
    "docker_socket_group": "asks from the live socket's group, every run",
    "container_service": "its callers' units",
    "alertmanager": "a container service, its unit and files are container_service's",
    "nginx-docker-registry-cache": "a container service",
    "nvidia-dcgm-exporter": "a container service",
    "prometheus": "a container service",
    "prometheus-ipmi-exporter": "a container service",
    "prometheus-node-exporter": "a container service",
    "standalone-container-registry": "a container service",
}

# As systemctl show and restart: the unit's start is kept in a file, counted from boot.
SYSTEMCTL = """#!/usr/bin/env python3
import os, sys, time
at = os.environ["FAKE"] + "/started"
if sys.argv[1] == "restart":
    with open(at, "w") as f:
        f.write(str(int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1e6)))
    with open(os.environ["FAKE"] + "/restarts", "a") as f:
        f.write("x")
elif "MainPID" in sys.argv:
    print(open(at + ".pid").read() if os.path.exists(at + ".pid") else 0)
elif os.path.exists(at):
    print("ActiveState=active\\nActiveEnterTimestampMonotonic=" + open(at).read())
else:
    print("ActiveState=inactive\\nActiveEnterTimestampMonotonic=0")
"""

# A role as the real ones are: looks first, writes, may fail, then its handler.
TASKS = """
- ansible.builtin.include_role:
    name: restart_due
  vars:
    restart_due_unit: svc.service
    restart_due_paths: ["{{ base }}/conf", "{{ base }}/conf.d"]
    restart_due_handler: Restart svc
    restart_due_dir: "{{ base }}/run"
- ansible.builtin.copy:
    dest: "{{ base }}/conf"
    content: "{{ text }}"
    mode: "0644"
  notify: Restart svc
- ansible.builtin.include_role:
    name: restart_due
    tasks_from: ask
  vars:
    restart_due_unit: svc.service
    restart_due_handler: Restart svc
    restart_due_dir: "{{ base }}/run"
  when: ask | default(false) | bool
- ansible.builtin.command: "{{ 'false' if fail | default(false) | bool else 'true' }}"
"""
HANDLERS = """
- name: Restart svc
  ansible.builtin.command: systemctl restart svc
  check_mode: false
  when: not ansible_check_mode
"""


class Runs(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        role = self.dir / "roles" / "svc"
        for part, text in (("tasks", TASKS), ("handlers", HANDLERS)):
            (role / part).mkdir(parents=True)
            (role / part / "main.yml").write_text(text)
        # The role's ask file is root's; here it is the one running the test's.
        shared = self.dir / "roles" / "restart_due"
        subprocess.run(["cp", "-r", str(ROOT / "roles" / "restart_due"), str(shared)], check=True)
        ask = shared / "tasks" / "ask.yml"
        ask.write_text(re.sub(r"    (owner|group): root\n", "", ask.read_text()))
        (self.dir / "play.yml").write_text(
            "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
            "  tasks: [{ansible.builtin.include_role: {name: svc}}]\n"
        )
        (self.dir / "conf.d").mkdir()
        (self.dir / "bin").mkdir()
        (self.dir / "bin" / "systemctl").write_text(SYSTEMCTL)
        (self.dir / "bin" / "systemctl").chmod(0o755)
        self.env = unrecorded.env(
            ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"), ANSIBLE_ROLES_PATH=f"{self.dir}/roles",
            FAKE=str(self.dir), PATH=f"{self.dir}/bin:{os.environ['PATH']}",
        )  # fmt: skip

    def deploy(self, text, *args, **extra):
        """(whether the play succeeded, how often the unit has restarted, its output)."""
        run = subprocess.run(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", *args,
             "-e", json.dumps({"base": str(self.dir), "text": text, **extra}), str(self.dir / "play.yml")],
            env=self.env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        count = self.dir / "restarts"
        return run.returncode == 0, len(count.read_text()) if count.exists() else 0, run.stdout + run.stderr

    def start(self, conf="one"):
        """A service that has run with CONF since before any deploy looked."""
        (self.dir / "conf").write_text(conf)
        time.sleep(0.05)
        subprocess.run([str(self.dir / "bin" / "systemctl"), "restart"], env=self.env, check=True)
        (self.dir / "restarts").unlink()

    def test_a_converged_host_restarts_nothing_on_the_first_run_and_after(self):
        self.start()
        for _ in range(2):
            ok, restarts, out = self.deploy("one")
            self.assertEqual((ok, restarts), (True, 0), out)
            self.assertIn("changed=1 ", out.replace("changed=1  ", "changed=1 "))  # the command task alone
            self.assertNotIn("WARNING", out)

    def test_a_change_restarts_once(self):
        self.start()
        self.assertEqual(self.deploy("two")[:2], (True, 1))
        self.assertEqual(self.deploy("two")[:2], (True, 1))

    def test_a_restart_a_failed_play_never_reached_is_made_by_the_next(self):
        self.start()
        self.assertEqual(self.deploy("two", fail=True)[:2], (False, 0))
        self.assertEqual(self.deploy("two", fail=True)[:2], (False, 0), "still due after a second failure")
        self.assertEqual(self.deploy("two", "--check")[1], 0)
        self.assertIn("changed after it started", self.deploy("two", "--check", "--diff")[2])
        self.assertEqual(self.deploy("two")[:2], (True, 1))
        self.assertEqual(self.deploy("two")[:2], (True, 1))

    def test_a_service_started_since_by_anything_is_not_restarted(self):
        self.start()
        self.deploy("two", fail=True)
        subprocess.run([str(self.dir / "bin" / "systemctl"), "restart"], env=self.env, check=True)
        self.assertEqual(self.deploy("two")[:2], (True, 1))  # that one

    def test_a_first_install_that_failed_before_its_restart(self):
        """The package starts its service before the role configures it."""
        self.deploy("one", fail=True)  # no unit yet: noted as having read nothing
        subprocess.run([str(self.dir / "bin" / "systemctl"), "restart"], env=self.env, check=True)
        time.sleep(0.05)
        (self.dir / "conf").write_text("two")
        self.assertEqual(self.deploy("two")[:2], (True, 2))

    def test_a_file_changed_before_the_first_look_is_only_warned_about(self):
        self.start()
        time.sleep(0.05)
        (self.dir / "conf").write_text("two")
        ok, restarts, out = self.deploy("two")
        self.assertEqual((ok, restarts), (True, 0), out)
        self.assertIn("changed after svc.service started", " ".join(out.split()))

    def test_a_program_a_package_replaced_and_did_not_restart(self):
        self.start()
        program = self.dir / "daemon"
        shutil.copy(shutil.which("sleep"), program)
        running = subprocess.Popen([program, "600"])
        self.addCleanup(running.wait)
        self.addCleanup(running.kill)
        (self.dir / "started.pid").write_text(str(running.pid))
        self.assertEqual(self.deploy("one")[:2], (True, 0))
        shutil.copy(program, self.dir / "new")
        (self.dir / "new").rename(program)
        self.assertIn("daemon was replaced under it", self.deploy("one", "--check", "--diff")[2])
        self.assertEqual(self.deploy("one")[:2], (True, 1))

    def test_a_restart_asked_for_without_a_file_is_kept_too(self):
        self.start()
        self.assertEqual(self.deploy("one", ask=True, fail=True)[:2], (False, 0))
        self.assertEqual(self.deploy("one")[:2], (True, 1))
        self.assertEqual(self.deploy("one")[:2], (True, 1))

    def test_files_of_a_directory_come_and_go_and_pycache_is_not_configuration(self):
        self.start()
        self.deploy("one")
        (self.dir / "conf.d" / "__pycache__").mkdir()
        (self.dir / "conf.d" / "__pycache__" / "a.pyc").write_text("x")
        self.assertEqual(self.deploy("one")[1], 0)
        (self.dir / "conf.d" / "a").write_text("x")
        self.assertEqual(self.deploy("one")[1], 1)
        self.assertEqual(self.deploy("one")[1], 1)
        (self.dir / "conf.d" / "a").unlink()
        self.assertEqual(self.deploy("one")[1], 2)


class Reloads(unittest.TestCase):
    """A reload leaves the unit's start time: a web server that had read its files by one was
    reloaded by every deploy after."""

    SAID = "ActiveState={}\nActiveEnterTimestampMonotonic=10000000\nStateChangeTimestampMonotonic=50000000\nReloadResult={}\n"

    def at(self, state="active", result="success", **more):
        return restart_due.started(self.SAID.format(state, result), 1000.0, 100.0, **more)

    def test_a_reload_that_succeeded_counts_where_it_reads_the_files(self):
        self.assertEqual(self.at(reloads=True), 950.0)
        self.assertEqual(self.at(), 910.0)

    def test_one_that_failed_or_is_under_way_does_not(self):
        self.assertEqual(self.at(result="exit-code", reloads=True), 910.0)
        self.assertEqual(self.at(state="reloading", reloads=True), 910.0)
        self.assertIsNone(self.at(state="failed", reloads=True))


class Scan(unittest.TestCase):
    def test_a_role_that_reloads_says_so_and_no_other_does(self):
        said = {}
        for path in ansible_files():
            for task in tasks(path):
                name, args = module(task)
                if name == "include_role" and args.get("name") == "restart_due":
                    given = task.get("vars") or {}
                    handler = given.get("restart_due_handler", "")
                    if handler.startswith("Reload ") or given.get("restart_due_reloads"):
                        said[str(path)] = (handler.startswith("Reload "), given.get("restart_due_reloads"))
        self.assertGreater(len(said), 1)
        self.assertEqual({k: v for k, v in said.items() if v != (True, True)}, {})

    def test_every_role_that_restarts_by_notify_looks_for_one_left_undone(self):
        looks, notifies = set(), {}
        for path in ansible_files():
            parts = path.relative_to(ROOT).parts
            if parts[0] != "roles" or "molecule" in parts:
                continue
            for task in tasks(path):
                name, args = module(task)
                if name == "include_role" and args.get("name") == "restart_due":
                    looks.add(parts[1])
                for handler in (
                    [task.get("notify")] if isinstance(task.get("notify"), str) else task.get("notify") or []
                ):
                    if handler.startswith("Restart "):
                        notifies.setdefault(parts[1], set()).add(handler)
        self.assertGreater(len(looks), 15)
        missing = {
            role: sorted(found) for role, found in notifies.items() if role not in looks | set(NO_LOOK)
        }
        self.assertEqual(missing, {}, "include roles/restart_due before the role changes anything")
        self.assertEqual([role for role in NO_LOOK if not (ROOT / "roles" / role).is_dir()], [])


if __name__ == "__main__":
    unittest.main()
