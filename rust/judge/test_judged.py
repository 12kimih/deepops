#!/usr/bin/env python3
"""What a push judges, and what counts as a whole judgement (rust/tools)."""

import sys
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import judged  # noqa: E402
import port_map  # noqa: E402

GOOD = """summary: 12 cases, 0 differ, 0 of them compared nothing
summary: 3 functions, 90 of 90 calls answered, 0 differ
summary: 3 functions, 90 of 90 calls answered, 0 differ
"""


class Record(unittest.TestCase):
    def test_a_whole_run(self):
        self.assertEqual(judged.read(GOOD), {"cases": 12, "functions": 3, "calls": 180})

    def test_no_judgement(self):
        for text in (
            "",
            GOOD.splitlines()[0],
            GOOD.replace("0 differ, 0", "1 differ, 0"),
            GOOD.replace("0 of them", "1 of them"),
            GOOD.replace("12 cases", "0 cases"),
            GOOD.replace("90 of 90 calls answered, 0 differ", "89 of 90 calls answered, 0 differ", 1),
            GOOD.replace("answered, 0", "answered, 2", 1),
            GOOD + GOOD,
        ):
            with self.assertRaises(ValueError, msg=text):
                judged.read(text)


class Breaks(unittest.TestCase):
    def test_a_loss_is_refused_and_a_gain_is_not(self):
        before = {"sq": 20, "mail": 15, "gone": 3}
        self.assertEqual(
            judged.lost(before, {"sq": (20, None), "mail": (16, None), "gone": (3, None), "new": (1, None)}),
            [],
        )
        found = judged.lost(before, {"sq": (19, None), "mail": (15, None)})
        self.assertEqual(found, ["gone: 3 breaks before, 0 now", "sq: 20 breaks before, 19 now"])

    def test_a_step_down_that_is_said_holds_once(self):
        self.assertEqual(judged.lost({"sq": 20}, {"sq": (19, (20, 19))}), [])
        for now in ((18, (20, 19)), (19, (21, 19))):
            self.assertEqual(len(judged.lost({"sq": 20}, {"sq": now})), 1, now)

    def test_the_numbers_are_those_of_the_lists(self):
        now = judged.breaks("HEAD")
        self.assertGreater(now["sq"][0], 10)
        self.assertNotIn("__init__", now)


class Affected(unittest.TestCase):
    def setUp(self):
        self.plan, self.files = tomllib.loads(port_map.MAP.read_text()), port_map.sources()

    def of(self, *changed):
        return port_map.touched(changed, self.plan, self.files)

    def test_nothing_of_the_port(self):
        self.assertEqual(self.of("docs/deepops/rust.md", "roles/slurm/tasks/main.yml", "rust/PORTING.md"), [])

    def test_a_module_with_those_that_use_it(self):
        found = self.of("roles/cluster_tools_lib/files/cluster_tools/job_cgroup.py")
        self.assertIn("job_notice", found)
        self.assertNotIn("slurm_backup", found)

    def test_a_crate_with_those_that_stand_on_it(self):
        found = self.of("rust/crates/ct-operations/src/lib.rs")
        self.assertIn("failover_lease", found)
        self.assertNotIn("sq", found)

    def test_cases_alone(self):
        self.assertEqual(self.of("rust/judge/cases/bans.py"), ["bans"])

    def test_what_all_are_built_on(self):
        for name in (
            "rust/judge/judge.py",
            "rust/Cargo.lock",
            "rust/rust-toolchain.toml",
            "rust/crates/ct-text/src/lib.rs",
        ):
            self.assertIsNone(self.of(name), name)


if __name__ == "__main__":
    unittest.main()
