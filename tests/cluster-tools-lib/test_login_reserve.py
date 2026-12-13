"""The CPUs a login node keeps for its system (cluster_tools.login_reserve): whole cores,
the last of each socket in turn, read from sysfs as the kernel lays it out."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))

from cluster_tools import login_reserve as lr  # noqa: E402


def sysfs(root, sockets, cores_per_socket, threads, offline=()):
    """A CPU directory as Linux numbers an Intel host: the first thread of every core,
    socket by socket, then the second threads in the same order."""
    total = sockets * cores_per_socket
    for t in range(threads):
        for s in range(sockets):
            for c in range(cores_per_socket):
                cpu = t * total + s * cores_per_socket + c
                siblings = [k * total + s * cores_per_socket + c for k in range(threads)]
                d = root / f"cpu{cpu}" / "topology"
                d.mkdir(parents=True)
                (d / "physical_package_id").write_text(f"{s}\n")
                (d / "core_cpus_list").write_text(",".join(map(str, siblings)) + "\n")
    online = [c for c in range(total * threads) if c not in offline]
    (root / "online").write_text(lr.cpu_list(online) + "\n")
    (root / "cpufreq").mkdir()  # not a CPU


class Lists(unittest.TestCase):
    def test_a_list_reads_and_writes_as_the_kernel_writes_it(self):
        self.assertEqual(lr.parse_list("0-2,8,10-11\n"), {0, 1, 2, 8, 10, 11})
        self.assertEqual(lr.cpu_list({0, 1, 2, 8, 10, 11}), "0-2,8,10-11")
        self.assertEqual(lr.cpu_list({5}), "5")


class Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_eight_cpus_are_the_last_two_cores_of_each_socket(self):
        # Two sockets of 12 cores, 2 threads: socket 0 holds 0-11 and 24-35.
        sysfs(self.root, 2, 12, 2)
        kept, left = lr.plan(lr.cores(self.root), 8)
        self.assertEqual(lr.cpu_list(kept), "10-11,22-23,34-35,46-47")
        self.assertEqual(lr.cpu_list(left), "0-9,12-21,24-33,36-45")

    def test_whole_cores_so_an_odd_count_rounds_up(self):
        sysfs(self.root, 1, 4, 2)
        kept, _ = lr.plan(lr.cores(self.root), 3)
        self.assertEqual(lr.cpu_list(kept), "2-3,6-7")

    def test_without_threads_a_cpu_is_a_core(self):
        sysfs(self.root, 2, 8, 1)
        kept, _ = lr.plan(lr.cores(self.root), 4)
        self.assertEqual(lr.cpu_list(kept), "6-7,14-15")

    def test_an_offline_cpu_is_never_counted(self):
        sysfs(self.root, 1, 4, 2, offline={3, 7})
        kept, left = lr.plan(lr.cores(self.root), 2)
        self.assertEqual(lr.cpu_list(kept), "2,6")
        self.assertEqual(lr.cpu_list(left), "0-1,4-5")

    def test_a_host_too_small_keeps_nothing(self):
        sysfs(self.root, 1, 2, 2)
        kept, left = lr.plan(lr.cores(self.root), 8)
        self.assertEqual(kept, set())
        self.assertEqual(lr.cpu_list(left), "0-3")


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        sysfs(self.root, 2, 12, 2)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *args):
        with mock.patch.dict("os.environ", {"SYSFS_CPU": str(self.root)}), \
             mock.patch.object(lr.proc, "run") as run:  # fmt: skip
            rc = lr.main(["login-reserve", *args])
        return rc, run

    def test_people_s_slices_are_kept_off_the_system_s_cpus_for_this_boot(self):
        rc, run = self.run_main("8")
        self.assertEqual(rc, 0)
        run.assert_called_once_with(
            ["systemctl", "set-property", "--runtime", "user.slice", "AllowedCPUs=0-9,12-21,24-33,36-45"],
            timeout=lr.TIMEOUT,
        )

    def test_a_dry_run_changes_nothing(self):
        rc, run = self.run_main("8", "--dry-run")
        self.assertEqual(rc, 0)
        run.assert_not_called()

    def test_a_count_is_required(self):
        rc, run = self.run_main("eight")
        self.assertNotEqual(rc, 0)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
