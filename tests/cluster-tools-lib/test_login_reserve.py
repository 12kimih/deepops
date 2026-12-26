"""The CPUs and memory a host people log in to keeps for its system (cluster_tools.login_reserve):
whole cores, the last of each socket in turn, read from sysfs as the kernel lays it out; the
rest of the memory is everyone's together, and with --no-swap their processes never swap."""

import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))

from cluster_tools import host_reserve  # noqa: E402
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
        self.assertEqual(host_reserve.parse_list("0-2,8,10-11\n"), {0, 1, 2, 8, 10, 11})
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
        sysfs(self.root, 1, 8, 2)
        kept, _ = lr.plan(lr.cores(self.root), 3)
        self.assertEqual(lr.cpu_list(kept), "6-7,14-15")

    def test_without_threads_a_cpu_is_a_core(self):
        sysfs(self.root, 2, 8, 1)
        kept, _ = lr.plan(lr.cores(self.root), 4)
        self.assertEqual(lr.cpu_list(kept), "6-7,14-15")

    def test_an_offline_cpu_is_never_counted(self):
        sysfs(self.root, 1, 8, 2, offline={7, 15})
        kept, left = lr.plan(lr.cores(self.root), 2)
        self.assertEqual(lr.cpu_list(kept), "6,14")
        self.assertEqual(lr.cpu_list(left), "0-5,8-13")

    def test_the_figure_is_kept_as_given_on_a_small_host(self):
        # 8 CPUs: eight wanted, all eight taken; main refuses such a host (below).
        sysfs(self.root, 1, 4, 2)
        kept, left = lr.plan(lr.cores(self.root), 8)
        self.assertEqual(lr.cpu_list(kept), "0-7")
        self.assertEqual(left, set())


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.services = self.root / "service.d" / "50-system-reserve.conf"
        sysfs(self.root, 2, 12, 2)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *args, memtotal_kb=125 * 1024 * 1024, whole=False):
        meminfo = self.root / "meminfo"
        meminfo.write_text(f"MemTotal:       {memtotal_kb} kB\nMemFree:  1 kB\n")
        with mock.patch.dict("os.environ", {"SYSFS_CPU": str(self.root), "MEMINFO": str(meminfo), "SERVICES": str(self.services)}), \
             mock.patch.object(lr.proc, "run") as run:  # fmt: skip
            rc = lr.main(["login-reserve", *args])
        said = [c.args[0] for c in run.call_args_list]
        self.reloaded = said.count(["systemctl", "daemon-reload"])
        return rc, [c[3:] if whole else c[-2:] for c in said if c != ["systemctl", "daemon-reload"]]

    def test_the_system_keeps_its_cpus_and_memory_for_this_boot(self):
        rc, calls = self.run_main("8", "32G", "--no-swap")
        self.assertEqual(rc, 0)
        self.assertEqual(
            calls,
            [
                ["user.slice", "AllowedCPUs=0-9,12-21,24-33,36-45"],
                ["system.slice", f"MemoryMin={32 << 30}"],
                ["user.slice", f"MemoryMax={(125 - 32) << 30}"],
                ["user.slice", "MemorySwapMax=0"],
            ],
        )

    def test_each_service_claims_the_memory_kept_itself(self):
        """What no child of system.slice claims goes to the largest there, Slurm's jobs, or
        to none where cgroup2 is mounted without memory_recursiveprot (2026-12-26)."""
        self.run_main("8", "32G")
        self.assertIn(f"[Service]\nMemoryMin={32 << 30}\n", self.services.read_text())
        self.assertEqual(self.reloaded, 1)
        self.run_main("8", "32G")
        self.assertEqual(self.reloaded, 0, "nothing changed")
        self.run_main("0", "0")
        self.assertEqual((self.services.exists(), self.reloaded), (False, 1))

    def test_people_swap_unless_told_not_to(self):
        _, calls = self.run_main("8", "32G")
        self.assertEqual(calls[3], ["user.slice", "MemorySwapMax=infinity"])

    def test_a_host_the_figures_would_leave_people_under_half_of_is_refused(self):
        # 48 CPUs and 62 GiB: 32 GiB would leave people under half; so would 26 CPUs.
        for args, memtotal_kb in ((("8", "32G"), 62 * 1024 * 1024), (("26", "32G"), 125 * 1024 * 1024)):
            rc, calls = self.run_main(*args, memtotal_kb=memtotal_kb)
            self.assertEqual(rc, lr.CANNOT_RUN, args)
            self.assertEqual(calls, self.NONE, args)
        # --no-swap needs no figure: it holds where the figures are refused.
        _, calls = self.run_main("8", "32G", "--no-swap", memtotal_kb=62 * 1024 * 1024)
        self.assertEqual(calls[3], ["user.slice", "MemorySwapMax=0"])

    NONE = [
        ["user.slice", "AllowedCPUs="],
        ["system.slice", "MemoryMin="],
        ["user.slice", "MemoryMax=infinity"],
        ["user.slice", "MemorySwapMax=infinity"],
    ]

    def test_half_is_still_allowed(self):
        rc, calls = self.run_main("8", "32G", memtotal_kb=64 * 1024 * 1024)
        self.assertEqual((rc, calls[1]), (0, ["system.slice", f"MemoryMin={32 << 30}"]))

    def test_a_figure_of_0_gives_its_share_back(self):
        _, calls = self.run_main("0", "0")
        self.assertEqual(calls, self.NONE)

    def test_the_services_budget_gets_the_cpus_and_memory_kept(self):
        """deepops' own services (docs/deepops/service-budget.md) run on the cores kept,
        off people's, and hold at most the memory kept."""
        rc, calls = self.run_main("8", "32G", "--budget", "system-deepops.slice", whole=True)
        self.assertEqual(rc, 0)
        self.assertEqual(
            calls[0], ["system-deepops.slice", "AllowedCPUs=10-11,22-23,34-35,46-47", f"MemoryMax={32 << 30}"]
        )
        self.assertEqual(calls[1], ["system-deepops.slice", f"MemoryMin={32 << 30}"])
        self.assertEqual(calls[2], ["user.slice", "AllowedCPUs=0-9,12-21,24-33,36-45"])

    def test_a_refused_or_empty_reserve_bounds_the_services_by_nothing(self):
        for args, memtotal_kb in ((("8", "32G"), 62 * 1024 * 1024), (("0", "0"), 125 * 1024 * 1024)):
            _, calls = self.run_main(
                *args, "--budget", "system-deepops.slice", memtotal_kb=memtotal_kb, whole=True
            )
            self.assertEqual(calls[0], ["system-deepops.slice", "AllowedCPUs=", "MemoryMax=infinity"], args)

    def test_the_budget_names_a_slice(self):
        for args in (("8", "32G", "--budget"), ("8", "32G", "--budget", "deepops.service")):
            rc, calls = self.run_main(*args)
            self.assertEqual((rc, calls), (lr.CANNOT_RUN, []), args)

    def test_cpus_that_cannot_be_read_are_not_none_to_keep(self):
        """Path.glob takes a directory it may not read for an empty one: no CPU was kept
        though asked for, the services' bound was lifted, and the run was a success. The
        memory is kept, whose CPUs are whose is left alone, and the run fails."""
        kept = [
            [f"MemoryMax={32 << 30}"],
            [f"MemoryMin={32 << 30}"],
            [f"MemoryMin={32 << 30}"],
            [f"MemoryMax={(125 - 32) << 30}"],
            ["MemorySwapMax=infinity"],
        ]
        denied = PermissionError(13, "Permission denied", str(self.root))
        unread = mock.patch("os.listdir", side_effect=denied), mock.patch("os.scandir", side_effect=denied)
        for how, why in ((unread, "Permission denied"), ((), "no CPU's socket and core can be read")):
            if not how:  # a sysfs without topology
                for d in self.root.glob("cpu[0-9]*"):
                    shutil.rmtree(d)
            with contextlib.ExitStack() as held, contextlib.redirect_stderr(io.StringIO()) as err:
                for patch in how:
                    held.enter_context(patch)
                rc, calls = self.run_main("8", "32G", "--budget", "system-deepops.slice", whole=True)
            self.assertEqual((rc, [c[1:] for c in calls]), (lr.CANNOT_RUN, kept), why)
            self.assertIn(f"{self.root}: {why}", err.getvalue())

    def test_a_dry_run_changes_nothing(self):
        rc, calls = self.run_main("8", "32G", "--dry-run")
        self.assertEqual((rc, calls), (0, []))

    def test_both_figures_are_required(self):
        for args in (("eight", "32G"), ("8",), ("8", "lots")):
            rc, calls = self.run_main(*args)
            self.assertNotEqual(rc, 0, args)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
