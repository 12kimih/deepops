"""What a program says on stderr decides no check: NHC drains nodes by what they return.

A count was read from stdout and stderr together: beside a message the comparison failed,
and a node that had crashed five times passed. The diagnostics were searched for "error" in
the same mixture, which would drain a healthy node for a warning.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from nhc_checks import CHECKS, argv  # noqa: E402

# Lines that each check would take for a finding, or for a good answer, on its stdout.
NOISE = """\
9
GPU 9: error: test failed
00000000:09:00.0, Yes, Yes
00000000:09:00.0, 16
NVRM: Xid (PCI:0000:09:00): 79, GPU has fallen off the bus.
mlx5_9 port 1 ==> ib0 (Up)
Effective Physical BER          : 15E-255
"""
# Each check that runs a program: (its arguments, the program, what it prints and its
# status on a healthy node, the same on a broken one).
PROGRAMS = {
    "check_nv_gpu_count": ("1", "nvidia-smi", ("GPU 0: Tesla\n", 0), ("GPU 0: Tesla\nGPU 1: Tesla\n", 0)),
    "check_nv_retired_pages": ("", "nvidia-smi", ("0:3B:00.0, No\n", 0), ("0:3B:00.0, Yes\n", 0)),
    "check_nv_pcie_link_width": ("16", "nvidia-smi", ("0:3B:00.0, 16\n", 0), ("0:3B:00.0, 8\n", 0)),
    "check_nv_dcgmi_diag": ("'' diag", "diag", ("Deployment: Pass\n", 0), ("PCIe: Fail\n", 0)),
    "check_ipoib_up": ("ib0", "ibdev2netdev", ("mlx5_0 port 1 ==> ib0 (Up)\n", 0),
                       ("mlx5_0 port 1 ==> ib0 (Down)\n", 0)),
    "check_ib_link_ber": ("mlx5_0", "mlxlink", ("Effective Physical BER : 15E-255\n", 0),
                          ("Effective Physical BER : 1E-7\n", 0)),
    "check_nv_xid": ("79", "journalctl", ("a kernel line\n", 0), ("NVRM: Xid (PCI:0000:3b:00): 79, off\n", 0)),
    "check_nv_remapped_rows": ("", "nvidia-smi", ("0:3B:00.0, No, No\n", 0), ("0:3B:00.0, Yes, No\n", 0)),
    "check_units_kept": ("kept /dev/null", "kept", ("5 units run\n", 0), ("docker.service inactive\n", 1)),
    "check_gres_topology": ("gres node1 /etc/slurm", "gres", ("", 0), ("gpu0: cores of socket 1\n", 1)),
    "check_pcie_acs": ("acs", "acs", ("", 0), ("0000:00:01.0 has ACS on\n", 1)),
    "check_unclean_boots": ("boots 3 24", "boots", ("0\n", 0), ("3\n", 0)),
}  # fmt: skip
# Those that ask no program for an answer they read (check_shared_mount: a status alone).
NO_PROGRAM = {"check_nv_drv_version", "check_num_numa_nodes", "check_num_nvme_devices", "check_shared_mount"}


def status(check, stdout, code, stderr):
    """The status of CHECK whose program prints STDOUT and STDERR and ends with CODE."""
    args, name, *_ = PROGRAMS[check]
    with tempfile.TemporaryDirectory() as tmp:
        for stream, text in (("out", stdout), ("err", stderr)):
            Path(tmp, stream).write_text(text)
        program = Path(tmp, name)
        program.write_text(f"#!/bin/sh\ncat {tmp}/err >&2\ncat {tmp}/out\nexit {code}\n")
        program.chmod(0o755)
        env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
        return subprocess.run(
            argv(f"{check} {args}"), env=env, capture_output=True, timeout=bounds.CHILD
        ).returncode


class Stderr(unittest.TestCase):
    def test_every_check_is_here(self):
        defined = set(re.findall(r"^(check_\w+)\(\)", CHECKS.read_text(), re.M))
        self.assertEqual(defined, set(PROGRAMS) | NO_PROGRAM)

    def test_it_changes_no_result(self):
        for check, (_, _, healthy, broken) in PROGRAMS.items():
            for what, (stdout, code), want in (("healthy", healthy, 0), ("broken", broken, 1)):
                for stderr in ("", NOISE):
                    with self.subTest(check=check, node=what, stderr=bool(stderr)):
                        self.assertEqual(status(check, stdout, code, stderr), want)


if __name__ == "__main__":
    unittest.main()
