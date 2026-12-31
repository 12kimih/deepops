"""The series of Slurm's state (slurm_gpu_*, slurm_node_*) come from the host that asks the
controller, and for as long as two hosts tell of the same nodes (a controller moved, a second
exporter) each is there twice. A sum or a count of the series as they are is then doubled: a
job's GPUs on a node passed the limit that cancels it (2026-12). Take one of each first:
sum(max by (node) (slurm_node_gpus))."""

import re
import sys
import unittest

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

RAW = re.compile(r"\b(?:sum|count|avg)(?:\s+by\s*\([^)]*\))?\s*\(\s*slurm_(?:gpu|node)_")


class OneTeller(unittest.TestCase):
    def test_what_the_pattern_takes(self):
        for text in (
            "sum(slurm_gpu_configured)",
            "sum(slurm_node_{name})",
            "count by (state) (slurm_node_state == 1)",
            'sum by (node) (\n  slurm_gpu_configured{gpu_type="a"})',
        ):
            self.assertTrue(RAW.search(text), text)
        for text in ("sum(max by (node) (slurm_node_gpus))", "max(slurm_node_gpus)", "sum(slurm_jobs)"):
            self.assertFalse(RAW.search(text), text)

    def test_nothing_sums_what_two_hosts_may_tell(self):
        offenders, scanned = [], 0
        for path in tracked("roles", "rust/crates", "scripts", "src"):
            if path.suffix not in {".py", ".rs", ".yml", ".j2", ".json"}:
                continue
            scanned += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            for found in RAW.finditer(text):
                line = text.count("\n", 0, found.start()) + 1
                offenders.append(f"{path.relative_to(ROOT)}:{line}: {found.group(0)}")
        self.assertGreater(scanned, 100, "the scan found the repository's files")
        self.assertEqual(offenders, [], "take one series of each first: max by (node, ...)")


if __name__ == "__main__":
    unittest.main()
