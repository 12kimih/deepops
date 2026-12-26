"""cluster_tools.slurm_share and the tools' side of it (cluster_tools.slurm.shared)."""

import contextlib
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import slurm, slurm_share  # noqa: E402

CONFIG = "ClusterName = c\nPrivateData             = {}\nPriorityType = priority/multifactor\n"
NODES = json.dumps({"meta": {"slurm": {"release": "26.05.6"}}, "errors": [], "nodes": []})


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Reads:
    """A stand-in for slurm.run that counts the reads, by command."""

    def __init__(self, private="none", fail=False):
        self.private, self.fail, self.calls = private, fail, []

    def __call__(self, *cmd):
        self.calls.append(cmd)
        if self.fail:
            raise slurm.Failed("scontrol: Unable to contact slurm controller")
        return CONFIG.format(self.private) if cmd[-1] == "config" else NODES


class Flags(unittest.TestCase):
    def test_private_data(self):
        self.assertEqual(slurm_share.private_flags(CONFIG.format("none")), set())
        self.assertEqual(slurm_share.private_flags(CONFIG.format("jobs,usage")), {"jobs", "usage"})
        self.assertEqual(slurm_share.private_flags("ClusterName = c\n"), set())
        empty = "PrivateData             = \nProctrackType           = jobs,nodes\n"
        self.assertEqual(slurm_share.private_flags(empty), set(), "the next line is another setting's")


class Answers(unittest.TestCase):
    def share(self, reads):
        clock = Clock()
        return slurm_share.Share(2, read=reads, clock=clock), clock

    def test_one_read_while_fresh_another_after(self):
        reads = Reads()
        share, clock = self.share(reads)
        self.assertEqual(share.answer("nodes"), b"ok\n" + NODES.encode())
        clock.now = 1.9
        share.answer("nodes")
        self.assertEqual(len([c for c in reads.calls if c[-1] == "nodes"]), 1)
        clock.now = 2.0
        share.answer("nodes")
        self.assertEqual(len([c for c in reads.calls if c[-1] == "nodes"]), 2)
        # The config is read again only after CONFIG_AGE.
        self.assertEqual(len([c for c in reads.calls if c[-1] == "config"]), 1)

    def test_a_failure_holds_as_long_as_a_reply(self):
        reads = Reads(fail=True)
        share, clock = self.share(reads)
        self.assertTrue(share.answer("jobs").startswith(b"error scontrol: Unable to contact"))
        clock.now = 1.0
        share.answer("jobs")
        self.assertEqual(len(reads.calls), 1)
        clock.now = 2.5
        share.answer("jobs")
        self.assertEqual(len(reads.calls), 2)

    def test_private_data_is_read_by_each(self):
        share, _ = self.share(Reads(private="jobs"))
        self.assertEqual(share.answer("jobs"), b"private\n")
        share, _ = self.share(Reads(private="usage,accounts"))
        self.assertTrue(share.answer("jobs").startswith(b"ok\n"))

    def test_only_the_shared_reads(self):
        reads = Reads()
        share, _ = self.share(reads)
        self.assertTrue(share.answer("qos").startswith(b"error 'qos' is not a shared read"))
        self.assertEqual(reads.calls, [])


class OverTheSocket(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, "s.sock")
        env = mock.patch.dict(os.environ, {slurm.SHARE_ENV: self.path})
        env.start()
        self.addCleanup(env.stop)

    def serve(self, reads, idle=0.5):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(self.path)
        sock.listen()
        thread = threading.Thread(
            target=slurm_share.serve, args=(sock, slurm_share.Share(2, read=reads), idle)
        )
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread

    def test_the_tools_read_through_the_share(self):
        reads = Reads()
        self.serve(reads)
        direct = mock.patch.object(slurm, "run", side_effect=AssertionError("read Slurm itself"))
        with direct:
            self.assertEqual(slurm.load("nodes")["nodes"], [])
            self.assertEqual(slurm.load("nodes")["nodes"], [])
        self.assertEqual([c[-1] for c in reads.calls], ["config", "nodes"])

    def test_it_leaves_when_idle(self):
        thread = self.serve(Reads(), idle=0.2)
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_a_client_that_says_nothing_holds_nobody_up(self):
        with mock.patch.object(slurm_share._Handler, "timeout", 0.3):
            thread = self.serve(Reads(), idle=0.2)
            silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(silent.close)
            silent.connect(self.path)
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_a_client_that_trickles_its_request_holds_nobody_up(self):
        """Each byte began the time anew: sixty of them, one every few seconds, held the server
        and all who waited for its next start for minutes."""
        with mock.patch.object(slurm_share._Handler, "timeout", 0.5):
            thread = self.serve(Reads(), idle=0.2)
            slow = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(slow.close)
            slow.connect(self.path)
            began = time.monotonic()
            while thread.is_alive() and time.monotonic() - began < 4:
                with contextlib.suppress(OSError):  # it was let go
                    slow.send(b"j")
                thread.join(0.2)
        self.assertLess(time.monotonic() - began, 3)

    def test_a_request_is_a_line_however_it_comes(self):
        reads = Reads()
        self.serve(reads)
        for parts in ((b"no", b"des", b"\n"), (b"nodes\nand more",), (b"nodes",)):
            with self.subTest(parts=parts), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect(self.path)
                for part in parts:
                    client.sendall(part)
                    time.sleep(0.02)
                client.shutdown(socket.SHUT_WR)
                self.assertEqual(client.recv(3), b"ok\n")

    def test_a_failed_read_fails_the_tool(self):
        self.serve(Reads(fail=True))
        with self.assertRaisesRegex(slurm.Failed, "^scontrol: Unable to contact"):
            slurm.load("jobs")

    def test_private_data_reads_slurm_itself(self):
        self.serve(Reads(private="jobs"))
        with mock.patch.object(slurm, "run", return_value=NODES) as run:
            slurm.load("nodes")
        run.assert_called_once()

    def test_no_share_or_none_listening_reads_slurm_itself(self):
        with mock.patch.object(slurm, "run", return_value=NODES) as run:
            slurm.load("nodes")  # no socket
            dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            dead.bind(self.path)  # a socket file nobody listens on
            dead.close()
            slurm.load("nodes")
            with mock.patch.dict(os.environ, {slurm.SHARE_ENV: ""}):
                slurm.load("nodes")
        self.assertEqual(run.call_count, 3)

    def test_a_service_that_may_open_no_socket_reads_slurm_itself(self):
        """RestrictAddressFamilies= or a seccomp filter refuses the socket, not its connection."""
        self.serve(Reads(), idle=0.2)
        refused = mock.patch.object(slurm.socket, "socket", side_effect=PermissionError(1, "refused"))
        with refused, mock.patch.object(slurm, "run", return_value=NODES) as run:
            slurm.load("nodes")
        run.assert_called_once()

    def test_named_records_are_read_by_each(self):
        reads = Reads()
        self.serve(reads, idle=0.2)
        with mock.patch.object(slurm, "run", return_value=NODES) as run:
            slurm.load("nodes", "gpu1")
        run.assert_called_once()
        self.assertEqual(reads.calls, [])


class Settings(unittest.TestCase):
    def test_the_socket_and_the_age_are_the_roles(self):
        import yaml

        role = Path(__file__).resolve().parents[2] / "roles/cluster_tools"
        role_vars = yaml.safe_load((role / "vars/main.yml").read_text())
        defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
        self.assertEqual(role_vars["_cluster_tools_share_socket"], slurm.SHARE_SOCKET)
        self.assertEqual(defaults["cluster_tools_slurm_share_max_age"], slurm.ASK_SECONDS)


if __name__ == "__main__":
    unittest.main()
