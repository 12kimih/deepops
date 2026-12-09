#!/usr/bin/env python3
"""rules.slice_limits: the one reading of the login nodes' [Slice] limits, for `usage`
and the docs (2026-12-09: the docs had a parser of their own that dropped a MemoryMax in
plain bytes, which `usage` showed raw)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import rules  # noqa: E402


class SliceLimits(unittest.TestCase):
    def test_systemds_forms_read_once(self):
        got = rules.slice_limits(
            {"CPUQuota": "150%", "MemoryMax": "68719476736", "MemoryHigh": "1.5G", "TasksMax": 4096}
        )
        self.assertEqual(
            got, {"cpus": 1.5, "memory_bytes": 2**36, "memory_high_bytes": 3 * 2**29, "tasks": 4096}
        )
        self.assertEqual(rules.slice_limits({"MemoryMax": "infinity", "CPUQuota": "x"}), {})

    def test_usage_says_each_as_read_and_nothing_else(self):
        """The I/O caps are not announced (owner 2026-12-02); usage showed them under
        systemd's own names (2026-12-09)."""
        text = rules.login_limits({"MemoryMax": "68719476736", "CPUQuota": "150%", "TasksMax": 4096,
                                   "IOAccounting": "yes", "IOReadBandwidthMax": "/dev/sda 250M"})  # fmt: skip
        self.assertEqual(text, "메모리 64G, 프로세스 4,096개, CPU 1.5개")


if __name__ == "__main__":
    unittest.main()
