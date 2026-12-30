"""roles/cluster_tools_lib/files/cluster_tools/gres_topology.py: a node's gres.conf lines
against its GPUs' sockets, on a fake /sys and /proc."""

import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import gres_topology as gt, slurm  # noqa: E402


class Node(unittest.TestCase):
    """Two sockets of 4 cores with 2 threads each (CPUs n and n+8 share a core), CPUs
    numbered across sockets as on these servers, and 4 GPUs, two on each socket."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.sys, self.proc = self.tmp / "sys", self.tmp / "proc"
        for cpu in range(16):
            core = cpu % 8
            topo = self.sys / f"devices/system/cpu/cpu{cpu}/topology"
            topo.mkdir(parents=True)
            (topo / "physical_package_id").write_text(f"{core // 4}\n")
            (topo / "thread_siblings_list").write_text(f"{core},{core + 8}\n")
        (self.sys / "devices/system/cpu/cpu16").mkdir()  # offline: no topology
        self.gpu("0000:1A:00.0", 0, "0-3,8-11")
        self.gpu("0000:1B:00.0", 1, "0-3,8-11")
        self.gpu("0000:8A:00.0", 2, "4-7,12-15")
        self.gpu("0000:8B:00.0", 3, "4-7,12-15")

    def gpu(self, bus, minor, local):
        info = self.proc / "driver/nvidia/gpus" / bus
        info.mkdir(parents=True, exist_ok=True)
        (info / "information").write_text(f"Model: \t\t X\nDevice Minor: \t {minor}\n")
        dev = self.sys / "bus/pci/devices" / bus.lower()
        dev.mkdir(parents=True, exist_ok=True)
        (dev / "local_cpulist").write_text(local + "\n")

    def run_main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            status = gt.main(list(argv), sys_root=str(self.sys), proc_root=str(self.proc))
        return status, out.getvalue()

    def check(self, *lines):
        """check of node n1 with LINES (gres.conf fields) given on stdin, as a deploy does."""
        text = "AutoDetect=nvml\n" + "".join(f"NodeName=n1 Name=gpu {line}\n" for line in lines)
        with mock.patch.object(sys, "stdin", io.StringIO(text)):
            return self.run_main("check", "--conf", "-", "--node", "n1")

    def test_slurm_numbers_cores_socket_by_socket(self):
        socket_cores, socket_of = gt.cores(str(self.sys))
        self.assertEqual(socket_cores, {0: [0, 1, 2, 3], 1: [4, 5, 6, 7]})
        self.assertEqual(socket_of[12], 1)

    def test_lines_of_each_gpus_socket_hold(self):
        self.assertEqual(
            self.check("File=/dev/nvidia[0-1] Cores=0-3", "File=/dev/nvidia[2,3] Cores=4-7"), (0, "")
        )

    def test_cores_of_the_other_socket_or_a_line_across_sockets_fail(self):
        status, out = self.check("File=/dev/nvidia[0-1] Cores=4-7")
        self.assertEqual(status, 1)
        self.assertIn("Cores=4-7: its socket's cores are 0-3", out)
        status, out = self.check("File=/dev/nvidia[1-2] Cores=0-7")
        self.assertEqual(status, 1)
        self.assertIn("not on one socket", out)

    def test_a_list_that_is_none_names_its_line(self):
        for line in ("File=/dev/nvidia0 Cores=0-x", "File=/dev/nvidia[-1] Cores=0-3"):
            with self.subTest(line=line):
                status, out = self.check(line, "File=/dev/nvidia[2,3] Cores=0-3")
                self.assertEqual(status, 1)
                self.assertIn(f"{line}: not lists of numbers", out)
                self.assertIn("its socket's cores are 4-7", out, "the lines after it are judged too")

    def test_a_gpu_back_under_another_minor_fails_the_written_line(self):
        shutil.rmtree(self.proc / "driver/nvidia/gpus")
        self.gpu("0000:1A:00.0", 2, "0-3,8-11")
        self.gpu("0000:8A:00.0", 0, "4-7,12-15")
        conf = self.tmp / "gres.conf"
        conf.write_text(
            "AutoDetect=nvml\nNodeName=n1 Name=gpu File=/dev/nvidia0 Cores=0-3\nNodeName=n2 Name=gpu File=/dev/nvidia0 Cores=4-7\n"
        )
        status, out = self.run_main("check", "--conf", str(conf), "--node", "n1")
        self.assertEqual(status, 1)
        self.assertEqual(self.run_main("check", "--conf", str(conf), "--node", "n2")[0], 0)

    def test_under_autodetect_slurm_gives_a_line_without_cores_its_devices_cores(self):
        conf = self.tmp / "gres.conf"
        conf.write_text("AutoDetect=nvml\nNodeName=n[1-2] Name=gpu Type=a40 File=/dev/nvidia[0-3]\n")
        self.assertEqual(self.run_main("check", "--conf", str(conf), "--node", "n1"), (0, ""))
        # Cores written beside AutoDetect are judged: Slurm only checks them against it.
        conf.write_text("AutoDetect=nvml\nNodeName=n[1-2] Name=gpu File=/dev/nvidia[0-1] Cores=4-7\n")
        self.assertEqual(self.run_main("check", "--conf", str(conf), "--node", "n1")[0], 1)
        # The node's own AutoDetect=off replaces the global one: a line across sockets fails.
        conf.write_text("AutoDetect=nvml\nNodeName=n1 AutoDetect=off Name=gpu File=/dev/nvidia[0-3]\n")
        status, out = self.run_main("check", "--conf", str(conf), "--node", "n1")
        self.assertEqual(status, 1)
        self.assertIn("not on one socket", out)

    def test_a_host_list_names_the_node(self):
        self.assertEqual(
            gt.node_records(
                "NodeName=n[1-3] Name=gpu File=/dev/nvidia0\nNodeName=n4 Name=gpu File=/dev/nvidia1\n", "n2"
            ),
            ([{"NodeName": "n[1-3]", "Name": "gpu", "File": "/dev/nvidia0"}], "off"),
        )

    def test_no_driver_or_no_line_has_nothing_to_judge(self):
        self.assertEqual(self.check(), (0, ""))
        shutil.rmtree(self.proc / "driver")
        self.assertEqual(self.check("File=/dev/nvidia0 Cores=4-7"), (0, ""))

    def test_the_measured_lines_are_one_per_socket(self):
        status, out = self.run_main("lines", "--type", "a40")
        self.assertEqual(status, 0)
        self.assertEqual(
            out.splitlines(),
            [
                '  - {Name: gpu, Type: a40, File: "/dev/nvidia[0-1]", Cores: 0-3}',
                '  - {Name: gpu, Type: a40, File: "/dev/nvidia[2-3]", Cores: 4-7}',
            ],
        )

    def test_the_conf_is_the_one_beside_the_slurm_conf_slurm_reads(self):
        built_in, configless = self.tmp / "etc-slurm", self.tmp / "run-slurm-conf"
        built_in.mkdir()
        configless.mkdir()
        with mock.patch.object(slurm, "SLURMD_COPY", str(configless)):
            # A configless node: no slurm.conf in the built-in directory, slurmd's copy.
            (configless / "slurm.conf").write_text("")
            self.assertEqual(gt.gres_conf(str(built_in), {}), str(configless / "gres.conf"))
            # A controller keeps its own.
            (built_in / "slurm.conf").write_text("")
            self.assertEqual(gt.gres_conf(str(built_in), {}), str(built_in / "gres.conf"))
            self.assertEqual(gt.gres_conf(str(built_in), {"SLURM_CONF": "/x/slurm.conf"}), "/x/gres.conf")

    def test_an_unreadable_conf_cannot_run(self):
        self.assertEqual(self.run_main("check", "--conf", str(self.tmp / "none"))[0], 2)

    def test_list_forms(self):
        self.assertEqual(gt.files("/dev/nvidia[0-1,3]"), ["/dev/nvidia0", "/dev/nvidia1", "/dev/nvidia3"])
        self.assertEqual(gt.compact([0, 1, 2, 5, 7, 8]), "0-2,5,7-8")


if __name__ == "__main__":
    unittest.main()
