"""cluster_tools.shares: a path on a file server that is gone is told by the mount table, and
nothing waits for it. On a filesystem that has stopped answering (tests/lib/dead_mount.py),
the tools of this host's own disks leave the share alone and those whose work is on it end at
once, saying which; a backup's other destination still gets its copy."""

import ast
import contextlib
import io
import os
import pwd
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
sys.path[:0] = [str(PACKAGE.parent), str(ROOT / "tests/lib")]
from cluster_tools import (blockdev, cleanup, container_gc, disk_quota, disk_usage, home_links, package_mirror,  # noqa: E402
                           path_placement, record_archive, scratch_space, shared_data, shares, slurm_backup)  # fmt: skip
from cluster_tools.exits import NoAnswer  # noqa: E402
import dead_mount  # noqa: E402

SECONDS = 1


def refusal(call):
    """The mount a tool that works on the share names, with the time it took under the bound."""
    began = time.monotonic()
    try:
        with contextlib.redirect_stderr(io.StringIO()) as said:
            call()
    except NoAnswer as e:
        said = io.StringIO(str(e))
    return [said.getvalue(), time.monotonic() - began < SECONDS + 2]


class Dead(unittest.TestCase):
    def on_dead(self, look, **how):
        def call(directory, fds):
            for fd in fds:
                os.close(fd) if not how.get("taken") else None
            os.chdir("/")
            with mock.patch.object(shares, "SECONDS", SECONDS), \
                    mock.patch.object(shares.require, "__kwdefaults__", {"seconds": SECONDS}), \
                    mock.patch.object(shares.answers, "__defaults__", (SECONDS,)):  # fmt: skip
                return look(directory)

        return dead_mount.run(call, seconds=20, **how)

    def test_what_a_path_is_on_is_told_without_it(self):
        def look(directory):
            os.symlink(f"{directory}/home/user1", "/tmp/shares-test-link")
            try:
                there = shares.at("/tmp/shares-test-link/x")
                return [there["place"] == f"{directory}/home/user1/x", there["mount"] == directory, there["network"],
                        shares.own(directory), cleanup.mount_of(f"{directory}/home")[0] == directory,
                        blockdev.whole_disk_of(directory), home_links.local(f"{directory}/home/user1")]  # fmt: skip
            finally:
                os.unlink("/tmp/shares-test-link")

        self.assertEqual(self.on_dead(look), [True, True, True, False, True, None, False])

    def test_it_is_asked_for_a_bounded_time(self):
        for taken in (False, True):  # a child that a signal ends, and one that none does
            with self.subTest(taken=taken):
                said, bounded = self.on_dead(
                    lambda d: refusal(lambda: shares.require("/etc", d)), taken=taken
                )
                self.assertIn("no answer within 1 s", said)
                self.assertTrue(bounded)

    def test_each_tool_on_the_share_ends_at_once(self):
        def look(directory):
            cfg = {"root": f"{directory}/x", "kinds": ["datasets"]}
            quota = {"filesystems": {directory: {}}, "projects": {}, "scan": {}}
            with mock.patch.object(shared_data, "load_config", return_value=cfg), \
                    mock.patch.object(package_mirror, "load_config", return_value=cfg), \
                    mock.patch.object(disk_quota, "load_config", return_value=quota):  # fmt: skip
                return [
                    refusal(lambda: scratch_space.purge(scratch_space.Host(), cfg, 0)),
                    refusal(lambda: shared_data.main(["c", "metrics"])),
                    refusal(lambda: package_mirror.main(["sync"])),
                    refusal(lambda: disk_quota.main(["disk-quota", "c", "metrics"])),
                    refusal(lambda: record_archive.run({"dir": f"{directory}/records", "records": {}})),
                ]

        got = self.on_dead(look)
        self.assertNotEqual(got, dead_mount.HUNG)
        for said, bounded in got:
            self.assertIn("no answer within 1 s", said)
            self.assertTrue(bounded, said)

    def test_the_backups_other_destination_gets_its_copy(self):
        def look(directory):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "state").mkdir()
                good = Path(tmp) / "good"
                me = pwd.getpwuid(os.getuid()).pw_name
                cfg = {"destinations": [{"path": f"{directory}/slurm", "owner": me}, {"path": str(good), "owner": me}],
                       "database": "", "state_dir": f"{tmp}/state", "work_dir": f"{tmp}/work", "textfile_dir": tmp, "textfile": "b.prom",
                       "metrics_file": f"{tmp}/kept.prom", "weekly_day": 7, "step_timeout": 60}  # fmt: skip
                fstab = Path(tmp) / "fstab"
                fstab.write_text(f"server:/x {directory} nfs4 defaults 0 0\n")
                with mock.patch.object(slurm_backup.mounted, "__defaults__", (fstab, None)), \
                        mock.patch.object(slurm_backup, "run_as", as_self), \
                        contextlib.redirect_stderr(io.StringIO()) as said:  # fmt: skip
                    status = slurm_backup.backup(cfg)
                return [
                    status,
                    "no answer within" in said.getvalue(),
                    len(list(good.glob("*/daily/*/SHA256SUMS"))),
                ]

        self.assertEqual(self.on_dead(look), [1, True, 1])

    def test_the_other_stores_are_cleaned(self):
        def look(directory):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = {"stores": [{"name": n, "busy": [], "config": "c"} for n in ("dead", "here")], "unused_days": 1,
                       "max_used_percent": 90}  # fmt: skip
                parents = {"dead": directory, "here": tmp}
                with mock.patch.object(container_gc, "store_template", lambda s: parents[s["name"]] + "/user-$(id -u)"), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):  # fmt: skip
                    lines, ok = container_gc.run(cfg)
                return [ok, sorted({"here" in line for line in lines if "clock_known{" in line})]

        self.assertEqual(self.on_dead(look), [False, [True]])

    def test_a_person_is_told(self):
        said = self.on_dead(lambda d: disk_usage.scratch("ann", {"scratch": {"root": d}}, 5, 0).strip())
        self.assertIn("does not answer now", said)


def as_self(owner, argv, timeout, **kwargs):
    return subprocess.run(argv, check=True, timeout=timeout, **kwargs)


class Alive(unittest.TestCase):
    def test_this_hosts_own_disk_is_asked_nothing(self):
        with mock.patch.object(
            path_placement.subprocess, "Popen", side_effect=AssertionError("it was asked")
        ):
            shares.require("/etc", "/proc/self")
            self.assertTrue(shares.answers("/etc"))
        self.assertTrue(shares.own("/etc"))

    def test_the_device_is_what_a_stat_gives(self):
        for path in ("/", "/proc", "/dev/shm"):
            self.assertEqual(blockdev.device_number(path), os.stat(path).st_dev)
        with self.assertRaises(FileNotFoundError):
            blockdev.device_number("/not/there")


# Each module of the package that resolves a path or asks for its mount itself, and why no
# share can hold it there. Any other goes through shares.
LOOKS = {
    "__init__": "the package's own directory",
    "blockdev": "sysfs",
    "maintenance_window": "a rehearsal's own directory, made for it on this host's disk",
    "power_policy": "sysfs",
}


class OneWay(unittest.TestCase):
    def test_no_module_resolves_a_path_by_looking_at_it(self):
        found = {}
        for path in sorted(PACKAGE.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute) and node.attr in (
                    "realpath",
                    "ismount",
                    "resolve",
                    "samefile",
                ):
                    if (
                        node.attr != "resolve"
                        or not isinstance(node.value, ast.Name)
                        or node.value.id != "self"
                    ):
                        found.setdefault(path.stem, []).append(node.lineno)
        self.assertEqual({m: n for m, n in found.items() if m not in LOOKS}, {}, "shares.lands or shares.at")
        self.assertEqual(set(LOOKS) - set(found), set(), "no longer needed")


if __name__ == "__main__":
    unittest.main()
