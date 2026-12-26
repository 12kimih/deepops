"""plugins/action/path_filesystem.py and the file it runs on the host: which filesystem a
path is on, told without looking at the path. findmnt --target was believed to read the
mount table alone; on a hard NFS mount whose server was gone it never came back (measured in
virtual machines, 2026-12-26), and with it the purge of people and every deploy of a host
with someone leaving."""

import ast
import json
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
    str(ROOT / "scripts" / "deepops"),
    str(ROOT / "plugins" / "module_utils"),
    str(ROOT / "tests" / "lib"),
]
import dead_mount  # noqa: E402
import path_placement as pp  # noqa: E402
import unrecorded  # noqa: E402

MOUNTINFO = """\
22 1 8:4 / / rw,relatime shared:1 - ext4 /dev/sda4 rw
90 22 0:50 / /home rw,relatime shared:40 - nfs4 head:/home rw,vers=4.2
92 22 8:5 / /srv/two\\040words rw,relatime - xfs /dev/sda5 rw
93 22 8:6 / /data rw,relatime - xfs /dev/sda6 rw
94 93 0:60 / /data rw,relatime - gpfs data rw
"""
NETWORK = pp.network_types("nfs|nfs4|gpfs|fuse(blk|[.].+)?")


class Placement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.table = pp.mounts(MOUNTINFO)

    def link(self, at, to):
        path = self.root / at.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(to, path)

    def at(self, path):
        return pp.placement(path, self.table, NETWORK, str(self.root))

    def test_by_whole_names_and_the_deepest_mount(self):
        for path, mount, kind in (("/home2/x", "/", "ext4"), ("/home/a/b", "/home", "nfs4"), ("/home", "/home", "nfs4"),
                                  ("/srv/two words/x", "/srv/two words", "xfs"), ("/not/there/yet", "/", "ext4")):  # fmt: skip
            with self.subTest(path=path):
                got = self.at(path)
                self.assertEqual((got["mount"], got["fstype"]), (mount, kind))
        self.assertEqual(self.at("/data/x")["fstype"], "gpfs", "the last mounted on a point hides the other")

    def test_a_link_is_followed_from_this_hosts_own_directories_alone(self):
        self.link("/srv/people", "../home")
        self.link("/var/loop", "loop")
        got = self.at("/srv/people/alice")
        self.assertEqual((got["place"], got["network"]), ("/home/alice", True))
        self.at("/var/loop/x")  # a loop of links ends
        with mock.patch.object(pp.os, "readlink", side_effect=AssertionError("a path on the share was read")):
            self.assertTrue(self.at("/home/alice/link")["network"])

    def test_a_way_out_of_a_share_leads_through_it(self):
        self.link("/srv/out", "../home/a/../../etc")
        for path in ("/home/..", "/home/a/../../etc", "/srv/out/x"):
            with self.subTest(path=path):
                got = self.at(path)
                self.assertEqual((got["mount"], got["network"]), ("/home", True))
        got = self.at("/home2/../etc/./x")
        self.assertEqual(
            (got["place"], got["network"]), ("/etc/x", False), "one of this host's own is worked out"
        )

    def test_it_stands_alone_where_it_is_shipped(self):
        # break-glass-check imports it from /usr/local/libexec, with nothing beside it.
        tree = ast.parse((ROOT / "plugins/module_utils/path_placement.py").read_text())
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertLessEqual(imported, sys.stdlib_module_names)

    def test_a_path_is_absolute(self):
        with self.assertRaises(ValueError):
            self.at("home/alice")


class Action(unittest.TestCase):
    def run_it(self, paths, *options, **more):
        with tempfile.TemporaryDirectory() as tmp:
            play = [{"hosts": "localhost", "gather_facts": False, "connection": "local",
                     "tasks": [{"name": "place", "path_filesystem": {"paths": paths, **more}}]}]  # fmt: skip
            (Path(tmp) / "play.yml").write_text(json.dumps(play))
            env = unrecorded.env(
                ANSIBLE_ACTION_PLUGINS=str(ROOT / "plugins" / "action"),
                ANSIBLE_LOAD_CALLBACK_PLUGINS="1",
                ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
                ANSIBLE_LOCALHOST_WARNING="false",
            )
            done = subprocess.run(
                [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", *options, "play.yml"],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
        return json.loads(done.stdout)["plays"][0]["tasks"][0]["hosts"]["localhost"]

    def test_the_hosts_own_table_in_a_preview_too(self):
        for options in ((), ("--check",)):
            got = self.run_it(["/", "/proc/1", "/proc/none/such"], *options)
            self.assertFalse(got["changed"])
            self.assertEqual(got["paths"]["/"]["mount"], "/")
            self.assertEqual({got["paths"][p]["fstype"] for p in ("/proc/1", "/proc/none/such")}, {"proc"})

    def test_a_share_that_does_not_answer_fails_the_task_naming_it(self):
        def look(directory, fds):
            os.chdir("/")
            for fd in fds:
                os.close(fd)
            began = time.monotonic()
            named = self.run_it(["/etc", f"{directory}/x"])
            return [named["paths"][f"{directory}/x"]["network"], self.run_it([f"{directory}/x"], answering=True),
                    time.monotonic() - began, directory]  # fmt: skip

        placed, asked, took, directory = dead_mount.run(look, seconds=90)
        self.assertTrue(placed, "where it is is told without asking it")
        self.assertTrue(asked["failed"])
        self.assertIn(f"{directory}: no answer within {pp.ANSWER_SECONDS:g} s", asked["msg"])
        self.assertIn(f"Nothing was done below {directory}/x", asked["msg"])
        self.assertGreater(took, pp.ANSWER_SECONDS)

    def test_a_disk_of_the_hosts_own_is_asked_nothing(self):
        self.assertNotIn("failed", self.run_it(["/etc"], answering=True))

    def test_no_path_is_no_question(self):
        self.assertEqual(self.run_it([])["paths"], {})

    def test_what_is_no_list_of_absolute_paths_is_refused(self):
        self.assertTrue(self.run_it(["home"])["failed"])


if __name__ == "__main__":
    unittest.main()
