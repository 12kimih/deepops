"""roles/container_service refuses a port another holds: a member's own Grafana on the
loopback port a service runs on took the port, so the container restarted in a loop
while its health check, answered by the member's, passed. The module reads the holders
from /proc (a fake one here); the role refuses before the service starts, run for real
on localhost against a socket this test holds."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import in_tree  # noqa: E402
import unrecorded  # noqa: E402

mod = in_tree.load("roles/container_service/library/port_holders.py")

CID = "c0ffee" * 10 + "abcd"
HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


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

    def test_listening_sockets_of_the_port_alone(self):
        self.assertEqual(mod.listening_inodes(str(self.proc), 3000), {"111", "444"})
        self.assertEqual(mod.listening_inodes(str(self.proc), 9100), set())

    def test_a_member_s_server_is_foreign_the_container_s_is_ours(self):
        self.process(
            3551,
            ["111"],
            "/user.slice/user-1001.slice/user@1001.service/app.slice/gpumon-grafana.service",
            1001,
        )
        self.process(4000, ["444"], f"/system.slice/docker-{CID}.scope", 472)
        self.process(4100, ["333"], "/system.slice/prometheus.service", 65534)  # another port
        pids = mod.holders_of(str(self.proc), mod.listening_inodes(str(self.proc), 3000))
        self.assertEqual(pids, ["3551", "4000"])
        member, container = (
            mod.describe(str(self.proc), p, mod.cgroup(str(self.proc), p), CID) for p in pids
        )
        self.assertFalse(member["ours"])
        self.assertEqual(member["unit"], "gpumon-grafana.service")
        self.assertEqual(member["label"], "grafana (pid 3551, uid 1001, gpumon-grafana.service)")
        self.assertTrue(container["ours"])
        # No container running: every holder is another's.
        self.assertFalse(mod.describe(str(self.proc), "4000", mod.cgroup(str(self.proc), "4000"), "")["ours"])
        # Docker is asked only when a holder runs in a container.
        self.assertTrue(mod.SCOPE.search(mod.cgroup(str(self.proc), "4000")))
        self.assertFalse(mod.SCOPE.search(mod.cgroup(str(self.proc), "3551")))


class Role(unittest.TestCase):
    PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: container_service
"""

    def run_play(self, port):
        base = local_scratch.directory("container-port")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(self.PLAY)
        service = {"unit": "docker.x.service", "image": "x:2@sha256:" + "2" * 64, "state": "started",
                   "enabled": False, "health_url": f"http://127.0.0.1:{port}/api/health"}  # fmt: skip
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"), "--check",
             "-e", json.dumps({"container_service": service})],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_a_port_another_holds_is_refused_before_the_service_starts(self):
        held = socket.socket()
        self.addCleanup(held.close)
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        done = self.run_play(port)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"docker.x.service: port {port} is held by python", done.stdout, done.stdout[-3000:])
        self.assertIn(f"pid {os.getpid()}", done.stdout)
        self.assertNotIn("Install the unit docker.x.service", done.stdout)

    def test_a_free_port_passes(self):
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        done = self.run_play(port)
        self.assertIn("Find who listens on the port of docker.x.service", done.stdout, done.stdout[-3000:])
        self.assertNotIn("is held by", done.stdout)
        self.assertIn("Install the unit docker.x.service", done.stdout)


if __name__ == "__main__":
    unittest.main()
