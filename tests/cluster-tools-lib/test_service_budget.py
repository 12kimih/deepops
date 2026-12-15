"""deepops' own services' budget (cluster_tools.service_budget): on a Slurm compute node
the slice gets the CPUs and memory slurmd keeps itself to, which are what Slurm keeps for
the system there (CoreSpecCount, MemSpecLimit); nothing of its own. docs/deepops/service-budget.md"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))

from cluster_tools import service_budget as sb  # noqa: E402

SLICE = "system-deepops.slice"


class Slurmd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # As slurmd 26.05 left it on a node with CoreSpecCount=8 and MemSpecLimit=131072
        # (2026-12-15): its own cgroup below its unit's, the reserved cores' threads.
        self.cgroup = self.root / "system.slice" / "slurmd.service" / "slurmd"
        self.cgroup.mkdir(parents=True)
        self.write("104-111,216-223\n", str(131072 << 20) + "\n")
        self.proc_cgroup = self.root / "cgroup"
        self.proc_cgroup.write_text("0::/system.slice/slurmd.service/slurmd\n")

    def write(self, cpus, memory):
        (self.cgroup / "cpuset.cpus").write_text(cpus)
        (self.cgroup / "memory.max").write_text(memory)

    def run_main(self, *args, pid="24610"):
        calls = []

        def run(argv, **_):
            calls.append(argv)
            return SimpleNamespace(stdout=pid + "\n")

        real = Path

        def path(p, *rest):
            return self.proc_cgroup if str(p) == f"/proc/{pid}/cgroup" else real(p, *rest)

        with mock.patch.object(sb.proc, "run", run), mock.patch.object(sb, "CGROUP", str(self.root)), \
             mock.patch.object(sb, "Path", path), mock.patch("sys.stdout"):  # fmt: skip
            rc = sb.main(["service-budget", *args])
        return rc, [c[3:] for c in calls if c[1] == "set-property"]

    def test_the_slice_gets_what_slurmd_keeps_itself_to(self):
        rc, calls = self.run_main(SLICE, "--slurmd")
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [[SLICE, "AllowedCPUs=104-111,216-223", f"MemoryMax={131072 << 20}"]])

    def test_off_spec_slurmd_runs_on_what_the_reserve_leaves(self):
        """SlurmdOffSpec: slurmd's cpuset is every other online CPU (slurmd.c,
        _core_spec_init), so the reserve is what it leaves out."""
        self.write("0-103,112-215\n", str(131072 << 20) + "\n")
        online = self.root / "online"
        online.write_text("0-223\n")
        with mock.patch.object(sb, "ONLINE", str(online)):
            _, calls = self.run_main(SLICE, "--slurmd", "--off-spec")
        self.assertEqual(calls, [[SLICE, "AllowedCPUs=104-111,216-223", f"MemoryMax={131072 << 20}"]])

    def test_a_node_without_a_reserve_bounds_nothing(self):
        self.write("\n", "max\n")
        _, calls = self.run_main(SLICE, "--slurmd")
        self.assertEqual(calls, [[SLICE, "AllowedCPUs=", "MemoryMax=infinity"]])

    def test_no_slurmd_running_changes_nothing(self):
        rc, calls = self.run_main(SLICE, "--slurmd", pid="0")
        self.assertEqual((rc, calls), (0, []))

    def test_release_bounds_nothing(self):
        _, calls = self.run_main(SLICE, "--release")
        self.assertEqual(calls, [[SLICE, "AllowedCPUs=", "MemoryMax=infinity"]])

    def test_a_dry_run_changes_nothing(self):
        rc, calls = self.run_main(SLICE, "--slurmd", "--dry-run")
        self.assertEqual((rc, calls), (0, []))

    def test_one_slice_and_one_source(self):
        for args in (
            (),
            (SLICE,),
            ("deepops.service", "--slurmd"),
            (SLICE, "--slurmd", "--release"),
            (SLICE, "--slurmd", "--soon"),
        ):
            rc, calls = self.run_main(*args)
            self.assertEqual((rc, calls), (sb.CANNOT_RUN, []), args)


if __name__ == "__main__":
    unittest.main()
