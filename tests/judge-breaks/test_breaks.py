"""Every break of the judge's cases names code the Python has, once, and none is lost unsaid
(rust/judge/cases, BREAKS and FEWER).

The judge leaves a program out whose break names a line that moved, and refuses a run whose cases
have fewer breaks than before with no word why: both seen only after the push, when a release was
judged and its Rust was wanted (seven times on 2026-12-30)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "rust" / "judge"), str(ROOT / "rust" / "tools"), str(ROOT / "tests" / "lib")]
import judge  # noqa: E402
import judged  # noqa: E402
from repo_scan import tracked  # noqa: E402


class Breaks(unittest.TestCase):
    def test_every_break_names_code_that_is_there_once(self):
        cases = tracked("rust/judge/cases/*.py")
        modules = judge.programs(sorted(path.stem for path in cases if path.stem != "__init__"))
        breaks = {name: getattr(module, "BREAKS", ()) for name, module in modules.items()}
        self.assertGreater(sum(map(bool, breaks.values())), 50, "the programs with breaks")
        for name, own in breaks.items():
            for part, old, new in own:
                with self.subTest(program=name, module=part, code=old):
                    self.assertNotEqual(old, new)
                    try:
                        judge.broken_place(part, old)
                    except SystemExit as said:
                        self.fail(str(said))

    def test_fewer_breaks_than_before_come_with_the_reason(self):
        self.assertEqual(judged.lost(sorted(judged.present())), [])


if __name__ == "__main__":
    unittest.main()
