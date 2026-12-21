"""slurm_gres_devices (plugins/filter/slurm_gres.py)."""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("slurm_gres", ROOT / "plugins" / "filter" / "slurm_gres.py")
gres = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gres)

CONF = """
# n1
NodeName=n1 Name=gpu Type=a File=/dev/nvidia[0-3] Cores=0-47
NodeName=n1 Name=gpu Type=a File=/dev/nvidia[4-7] Cores=48-95
NodeName=n[2-3] Name=gpu Type=b File=/dev/nvidia[0-2,4]
NodeName=n9 AutoDetect=nvml
"""


class GresDevices(unittest.TestCase):
    def test_lines_of_a_node_expand_and_join(self):
        self.assertEqual(gres.slurm_gres_devices(CONF, "n1"), [f"/dev/nvidia{i}" for i in range(8)])

    def test_host_lists_and_gaps(self):
        self.assertEqual(
            gres.slurm_gres_devices(CONF, "n3"),
            ["/dev/nvidia0", "/dev/nvidia1", "/dev/nvidia2", "/dev/nvidia4"],
        )

    def test_a_node_without_lines_has_none(self):
        self.assertEqual(gres.slurm_gres_devices(CONF, "cpu1"), [])

    def test_autodetect_leaves_nothing_to_check(self):
        self.assertIsNone(gres.slurm_gres_devices(CONF, "n9"))
        self.assertIsNone(gres.slurm_gres_devices("AutoDetect=nvml\n", "n1"))
        self.assertEqual(
            gres.slurm_gres_devices(
                "AutoDetect=nvml\nNodeName=n1 AutoDetect=off Name=gpu File=/dev/nvidia0\n", "n1"
            ),
            ["/dev/nvidia0"],
        )


class Unmatched(unittest.TestCase):
    """slurm_gres_unmatched: a Type AutoDetect cannot match to the node's GPUs."""

    NAMES = ["NVIDIA H100 80GB HBM3"] * 2

    def unmatched(self, lines, names=None, autodetect="AutoDetect=nvml\n"):
        text = autodetect + "".join(f"NodeName=n1 Name=gpu {line}\n" for line in lines)
        return gres.slurm_gres_unmatched(text, "n1", self.NAMES if names is None else names)

    def test_a_type_is_part_of_the_name_lowercased_with_underscores(self):
        self.assertEqual(self.unmatched(["Type=h100_80gb Count=2"]), [])
        self.assertEqual(self.unmatched(["Type=H100 Count=2"]), [], "case aside")
        self.assertEqual(self.unmatched(["Type=hbm3 Count=2"]), [])

    def test_a_type_in_no_name_is_named(self):
        self.assertEqual(self.unmatched(["Type=h10080gb Count=2"]), ["h10080gb"])
        self.assertEqual(
            self.unmatched(["Type=a100 Count=1", "Type=h100 Count=1"], ["NVIDIA A100-SXM4-80GB"]),
            ["h100"],
        )

    def test_without_autodetect_types_are_the_sites(self):
        self.assertEqual(self.unmatched(["Type=mytype File=/dev/nvidia0"], autodetect=""), [])
        self.assertEqual(self.unmatched(["Type=mytype File=/dev/nvidia0"], autodetect="AutoDetect=off\n"), [])

    def test_a_line_without_type_or_of_another_name_is_not_judged(self):
        self.assertEqual(self.unmatched(["Count=2"]), [])
        text = "AutoDetect=nvml\nNodeName=n1 Name=mps Type=x Count=100\n"
        self.assertEqual(gres.slurm_gres_unmatched(text, "n1", self.NAMES), [])


if __name__ == "__main__":
    unittest.main()
