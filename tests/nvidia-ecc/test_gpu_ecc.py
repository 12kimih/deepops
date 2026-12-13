"""gpu_ecc_plan (plugins/filter/gpu_ecc.py) on the role's NVML report.

A node held GPUs in both modes (three with ECC off, five on), so the role must look at
each GPU, set only the ones whose pending mode differs and ask for a reboot while any
still runs the other mode. By default each GPU's mode follows its memory: on with HBM,
off with GDDR, told by the memory bus width.
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gpu_ecc", ROOT / "plugins" / "filter" / "gpu_ecc.py")
gpu_ecc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gpu_ecc)

MIXED = """\
0, Disabled, Disabled, 384
1, Enabled, Enabled, 384
2, Enabled, Disabled, 384
3, [N/A], [N/A], 384
"""


def sets(**modes):
    """The plan's set list: sets(enabled=[1], disabled=[2]) in index order."""
    return sorted(
        ({"index": i, "mode": m} for m, ids in modes.items() for i in ids), key=lambda s: s["index"]
    )


class Plan(unittest.TestCase):
    def test_mixed_node(self):
        self.assertEqual(
            gpu_ecc.gpu_ecc_plan(MIXED, "disabled"),
            {"set": sets(disabled=[1]), "reboot": [1, 2], "unsupported": [3]},
        )
        self.assertEqual(
            gpu_ecc.gpu_ecc_plan(MIXED, "Enabled"),
            {"set": sets(enabled=[0, 2]), "reboot": [0], "unsupported": [3]},
        )

    def test_converged_and_empty(self):
        done = "0, Disabled, Disabled, 512\n1, Disabled, Disabled, 512\n"
        self.assertEqual(gpu_ecc.gpu_ecc_plan(done, "disabled"), {"set": [], "reboot": [], "unsupported": []})
        self.assertEqual(gpu_ecc.gpu_ecc_plan("", "disabled"), {"set": [], "reboot": [], "unsupported": []})

    def test_unknown_mode_refused(self):
        with self.assertRaises(ValueError):
            gpu_ecc.gpu_ecc_plan(MIXED, "off")


class ByMemory(unittest.TestCase):
    """HBM (an H100's 5120 bits, an H200's 6016) keeps ECC; GDDR (an A10's 384, an RTX
    5090's 512) runs without it."""

    def test_hbm_is_on_and_gddr_off(self):
        report = "0, Enabled, Enabled, 5120\n1, Disabled, Disabled, 6016\n2, Enabled, Enabled, 384\n3, Disabled, Disabled, 512\n"  # fmt: skip
        self.assertEqual(
            gpu_ecc.gpu_ecc_plan(report, "by-memory"),
            {"set": sets(enabled=[1], disabled=[2]), "reboot": [1, 2], "unsupported": []},
        )

    def test_the_line_between_is_one_hbm_stack(self):
        self.assertEqual(gpu_ecc.wanted("by-memory", 1024), "enabled")
        self.assertEqual(gpu_ecc.wanted("by-memory", 512), "disabled")

    def test_a_gpu_whose_width_is_unknown_is_left_alone(self):
        self.assertEqual(
            gpu_ecc.gpu_ecc_plan("0, Enabled, Enabled, 0\n", "by-memory"),
            {"set": [], "reboot": [], "unsupported": [0]},
        )
        self.assertEqual(gpu_ecc.wanted("disabled", 0), "disabled", "a declared mode needs no width")


if __name__ == "__main__":
    unittest.main()
