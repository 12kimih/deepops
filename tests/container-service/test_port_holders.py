"""roles/container_service frees a service's port of people's processes and refuses one
any other holds: a member's own Grafana on the loopback port a service runs on took the
port, so the container restarted in a loop while its health check, answered by the
member's, passed. The module reads the holders from /proc (a fake one here) and stops a
person's; the role runs for real on localhost against a process this test starts."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import in_tree  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402

mod = in_tree.load("roles/container_service/library/port_holders.py")
listeners = sys.modules["ansible.module_utils.port_listeners"]
PEOPLE = [int(role_defaults("people_defaults")[k]) for k in ("people_uid_min", "people_uid_max")]

CID = "c0ffee" * 10 + "abcd"
HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def end(child):
    """Stop a throwaway child of a test and reap it."""
    if child.poll() is None:
        child.kill()
    child.wait(timeout=30)


def row(port, state, inode):
    return f"   0: 0100007F:{port:04X} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000  1001        0 {inode} 1\n"


class Proc(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.proc = Path(d.name)
        (self.proc / "net").mkdir()
        (self.proc / "net/tcp").write_text(
            HEADER + row(3000, "0A", 111) + row(3000, "01", 222) + row(9090, "0A", 333)
        )
        (self.proc / "net/tcp6").write_text(HEADER + row(3000, "0A", 444))

    def process(self, pid, inodes, cgroup, uid):
        d = self.proc / str(pid)
        (d / "fd").mkdir(parents=True)
        for n, inode in enumerate(inodes):
            os.symlink(f"socket:[{inode}]", d / "fd" / str(n))
        (d / "cgroup").write_text(f"0::{cgroup}\n")
        (d / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "comm").write_text("grafana\n")
        (d / "stat").write_text(
            f"{pid} (grafana server) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {pid}77 0 0\n"
        )

    def holder(self, pid):
        return listeners.describe(str(self.proc), str(pid), listeners.cgroup(str(self.proc), str(pid)), CID)

    def test_listening_sockets_of_the_port_alone(self):
        self.assertEqual(listeners.listening_inodes(str(self.proc), 3000), {"111", "444"})
        self.assertEqual(listeners.listening_inodes(str(self.proc), 9100), set())

    def test_a_member_s_server_is_foreign_the_container_s_is_ours(self):
        self.process(
            3551,
            ["111"],
            "/user.slice/user-1001.slice/user@1001.service/app.slice/gpumon-grafana.service",
            1001,
        )
        self.process(4000, ["444"], f"/system.slice/docker-{CID}.scope", 472)
        self.process(4100, ["333"], "/system.slice/prometheus.service", 65534)  # another port
        pids = listeners.holders_of(str(self.proc), listeners.listening_inodes(str(self.proc), 3000))
        self.assertEqual(pids, ["3551", "4000"])
        member, container = (
            listeners.describe(str(self.proc), p, listeners.cgroup(str(self.proc), p), CID) for p in pids
        )
        self.assertFalse(member["ours"])
        self.assertEqual(member["unit"], "gpumon-grafana.service")
        self.assertEqual(member["label"], "grafana (pid 3551, uid 1001, gpumon-grafana.service)")
        self.assertTrue(container["ours"])
        # No container running: every holder is another's.
        self.assertFalse(
            listeners.describe(str(self.proc), "4000", listeners.cgroup(str(self.proc), "4000"), "")["ours"]
        )
        # Docker is asked only when a holder runs in a container.
        self.assertTrue(listeners.SCOPE.search(listeners.cgroup(str(self.proc), "4000")))
        self.assertFalse(listeners.SCOPE.search(listeners.cgroup(str(self.proc), "3551")))

    def test_a_person_is_an_account_of_the_people_range_wherever_it_runs(self):
        self.process(
            3551,
            ["111"],
            "/user.slice/user-1001.slice/user@1001.service/app.slice/gpumon-grafana.service",
            1001,
        )
        self.process(3600, ["111"], "/user.slice/user-1001.slice/session-7.scope", 1001)
        self.process(
            3700, ["111"], "/user.slice/user-1001.slice/user@1001.service/app.slice/app-tmux-1.scope", 1001
        )
        self.process(3800, ["111"], "/system.slice/slurmstepd.scope/job_10/step_0/user/task_0", 1001)
        self.process(3900, ["111"], "/system.slice/slurmstepd.scope/job_10/step_0/slurm", 0)
        self.process(4100, ["111"], "/system.slice/grafana-server.service", 472)
        unit, login, tmux, job, stepd, system = (self.holder(p) for p in (3551, 3600, 3700, 3800, 3900, 4100))
        people = mod.people_of([unit, login, tmux, job, stepd, system], [1000, 60000])
        self.assertEqual(
            [h["pid"] for h in people], [3551, 3600, 3700, 3800], "a system account is no person"
        )
        self.assertEqual(mod.people_of([unit, login], []), [], "no range given: nobody is stopped")
        # deepops' service accounts may hold numbers in the range (slurm's 22078,
        # 2026-12-15): a service, never stopped.
        self.assertEqual(mod.people_of([unit, login], [1000, 60000], {1001}), [], "a service is no person")
        self.assertEqual(unit["user_unit"], {"uid": 1001, "name": "gpumon-grafana.service"})
        self.assertIsNone(login["user_unit"], "a login's scope has no unit to disable")
        self.assertIsNone(tmux["user_unit"], "nor a scope under the user manager")
        self.assertIsNone(job["user_unit"], "nor a Slurm job's process: terminated")
        self.assertEqual(unit["started"], "355177")
        with mock.patch.object(mod, "user_name", lambda uid: f"u{uid}"):
            self.assertEqual(mod.how(unit), "disable --now user unit gpumon-grafana.service of u1001")
            self.assertEqual(mod.how(login), "terminate pid 3600 (grafana) of u1001")

    def test_a_user_unit_is_disabled_through_its_manager(self):
        self.process(
            3551, ["111"], "/user.slice/user-1001.slice/user@1001.service/app.slice/x.slice/own.service", 1001
        )
        holder = self.holder(3551)
        ran = []

        def run(_module, argv, timeout):
            ran.append(argv)
            if argv[-2] == "stop":  # the manager stops it: the process is gone
                (self.proc / "3551" / "stat").unlink()
            return (1, "", "transient") if argv[-3:-1] == ["disable", "--now"] else (0, "", "")

        with mock.patch.object(mod.deepops_command, "run", run), mock.patch.object(mod, "user_name", lambda uid: "member"), \
                mock.patch.object(mod.os, "kill", side_effect=AssertionError("never a signal to a fake pid")):  # fmt: skip
            mod.stop(None, str(self.proc), holder, 1)
        manager = ["systemctl", "--user", "-M", "member@"]
        # A transient unit has no file to disable: stopped only.
        self.assertEqual(
            ran, [manager + ["disable", "--now", "own.service"], manager + ["stop", "own.service"]]
        )

    def test_a_reused_pid_is_never_signalled(self):
        self.process(3600, ["111"], "/user.slice/user-1001.slice/session-7.scope", 1001)
        holder = self.holder(3600)
        (self.proc / "3600" / "stat").write_text(
            "3600 (other) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 99 0 0\n"
        )
        with mock.patch.object(mod.os, "kill", side_effect=AssertionError("signalled another process")):
            mod.stop(None, str(self.proc), holder, 0.2)


class Terminate(unittest.TestCase):
    """A holder outside a user unit is signalled, SIGKILL after the grace."""

    def child(self, ignore_term):
        code = "import signal, time\n" + (
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else ""
        )
        code += "print('ready', flush=True)\ntime.sleep(60)\n"
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(end, child)
        self.assertEqual(child.stdout.readline().strip(), "ready")
        holder = {"pid": child.pid, "started": listeners.started("/proc", child.pid), "user_unit": None}
        return child, holder

    def test_sigterm_first(self):
        child, holder = self.child(ignore_term=False)
        mod.stop(None, "/proc", holder, 5)
        self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)

    def test_sigkill_after_the_grace(self):
        child, holder = self.child(ignore_term=True)
        began = time.monotonic()
        mod.stop(None, "/proc", holder, 0.5)
        self.assertEqual(child.wait(timeout=5), -signal.SIGKILL)
        self.assertGreaterEqual(time.monotonic() - began, 0.5)


class Role(unittest.TestCase):
    PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: container_service
        tasks_from: {tasks}
"""

    def run_play(self, port, check=True, tasks="main"):
        base = local_scratch.directory("container-port")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(self.PLAY.format(tasks=tasks))
        service = {"unit": "docker.x.service", "image": "x:2@sha256:" + "2" * 64, "state": "started",
                   "enabled": False, "health_url": f"http://127.0.0.1:{port}/api/health"}  # fmt: skip
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"), *(["--check"] if check else []),
             "-e", json.dumps({"container_service": service})],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def holder(self):
        """A throwaway process of this test listening on a free loopback port, and where it
        runs: a person's user unit, another process of a person (a UID of the people range,
        roles/people_defaults), or a system account's."""
        code = ("import socket, time\ns = socket.socket()\ns.bind(('127.0.0.1', 0))\ns.listen()\n"
                "print(s.getsockname()[1], flush=True)\ntime.sleep(300)\n")  # fmt: skip
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(end, child)
        port = int(child.stdout.readline())
        path = listeners.cgroup("/proc", str(child.pid))
        person = mod.people_of([listeners.describe("/proc", str(child.pid), path, "")], PEOPLE)
        where = "unit" if listeners.USER_UNIT.search(path) else "person" if person else "system"
        return child, port, where

    def test_a_person_s_port_is_freed_and_any_other_refused_in_a_preview(self):
        child, port, where = self.holder()
        done = self.run_play(port)
        self.assertIsNone(child.poll(), "a preview stops nothing")
        if where == "system":  # run by a system account (root in CI): its port is refused
            self.assertNotEqual(done.returncode, 0)
            self.assertIn(
                f"docker.x.service: port {port} is held by python", done.stdout, done.stdout[-3000:]
            )
            self.assertIn(f"pid {child.pid}", done.stdout)
            self.assertNotIn("Install the unit docker.x.service", done.stdout)
            return
        self.assertIn(f"docker.x.service: would stop on port {port}:", done.stderr, done.stdout[-3000:])
        self.assertNotIn("is held by", done.stdout)
        self.assertIn("Install the unit docker.x.service", done.stdout)

    def test_a_person_s_process_on_the_port_is_stopped(self):
        child, port, where = self.holder()
        if where != "person":  # never stop the user unit, or the service, this test runs in
            self.skipTest(f"this test runs in a {where}, not a login")
        done = self.run_play(port, check=False, tasks="port")
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        self.assertIn(
            f"docker.x.service: stopped on port {port}: terminate pid {child.pid} (python", done.stderr
        )
        self.assertEqual(child.wait(timeout=30), -signal.SIGTERM)

    def test_a_free_port_passes(self):
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        done = self.run_play(port)
        self.assertIn(
            "Free from people's processes the port of docker.x.service", done.stdout, done.stdout[-3000:]
        )
        self.assertNotIn("is held by", done.stdout)
        self.assertNotIn("would stop", done.stderr)
        self.assertIn("Install the unit docker.x.service", done.stdout)


if __name__ == "__main__":
    unittest.main()
