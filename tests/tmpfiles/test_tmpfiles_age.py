"""cluster_tools.tmpfiles_age: the oldest entry each of deepops' tmpfiles.d age rules
keeps, judged as systemd-tmpfiles judges it, so a rule that removes nothing is seen
(RetentionRuleBehind). The client log expiry counted access and kept 500 days for 90
(2026-12). The measure is held to the host's own systemd-tmpfiles: what it reads as
past the age before a cleanup is what the cleanup removes."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import prom, tmpfiles_age  # noqa: E402

DAY = 86400
TMPFILES = shutil.which("systemd-tmpfiles")


class Rules(unittest.TestCase):
    def test_the_age_by_the_first_level_and_the_age(self):
        (rule,) = tmpfiles_age.rules("e /var/log/deepops-hosts - - - mM:90d\n")
        self.assertEqual(rule, tmpfiles_age.Rule("/var/log/deepops-hosts", 90 * DAY, False, "m", "m"))
        (rule,) = tmpfiles_age.rules("D /tmp-inst 0000 root root ~30d\n")
        self.assertEqual(rule, tmpfiles_age.Rule("/tmp-inst", 30 * DAY, True, "abcm", "abm"))

    def test_lines_without_a_cleaning_age_are_left_out(self):
        text = (
            "# a comment e /x - - - 1d\n"
            "d /run/prometheus 0755 root root -\n"
            "C /run/prometheus/x.prom - - - - /var/lib/x.prom\n"
            "e /var/cache/x - - - 0\n"
            "x /var/tmp/keep - - - 1d\n"
        )
        self.assertEqual(tmpfiles_age.rules(text), [])

    def test_ages_in_systemds_units(self):
        self.assertEqual(tmpfiles_age.duration("2w"), 14 * DAY)
        self.assertEqual(tmpfiles_age.duration("1h 30min"), 5400)
        self.assertEqual(tmpfiles_age.duration("45"), 45)
        for text in ("soon", "3 fortnights", "1h 2x"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, f"not an age: '{text}'"):
                tmpfiles_age.duration(text)


class Tree(unittest.TestCase):
    """Day folders of logs: two read today and last written 200 and 100 days ago, one
    written now, a sticky file systemd never removes."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "logs"
        self.now = time.time()
        for host, day, age in (("n1", "a", 200), ("n1", "b", 100), ("n1", "c", 0), ("gone", "a", 200)):
            folder = self.root / host / day
            folder.mkdir(parents=True)
            (folder / "syslog.log").write_text("line\n")
            for path in (folder / "syslog.log", folder):
                os.utime(path, (self.now, self.now - age * DAY))
        os.utime(self.root / "gone", (self.now, self.now - 200 * DAY))
        sticky = self.root / "n1" / "sticky"
        sticky.write_text("kept\n")
        sticky.chmod(0o1644)
        os.utime(sticky, (self.now - 300 * DAY, self.now - 300 * DAY))

    def rule(self, age_by="mM", age="90d"):
        line = f"e {self.root} - - - {age_by}:{age}\n"
        return line, tmpfiles_age.rules(line)[0]

    def test_the_oldest_by_modification_ignores_reads_and_sticky_files(self):
        _, rule = self.rule()
        self.assertAlmostEqual(tmpfiles_age.oldest(rule), self.now - 200 * DAY, delta=2)

    def test_access_counted_reads_today_as_new(self):
        _, rule = self.rule("amAM")
        self.assertGreater(tmpfiles_age.oldest(rule), self.now - DAY)

    def test_an_empty_tree_has_none(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        (rule,) = tmpfiles_age.rules(f"e {empty} - - - 1d\n")
        self.assertIsNone(tmpfiles_age.oldest(rule))

    def test_the_budget_stops_the_walk(self):
        _, rule = self.rule()
        self.assertIsNotNone(tmpfiles_age.oldest(rule, budget=3))

    def test_the_series_carry_the_rule_and_its_oldest(self):
        line, _ = self.rule()
        conf = self.tmp / "deepops-x.conf"
        conf.write_text(line)
        values = tmpfiles_age.values([str(conf)])
        self.assertEqual(values[prom.key("deepops_tmpfiles_age_seconds", path=str(self.root))], 90 * DAY)
        self.assertAlmostEqual(
            values[prom.key("tmpfiles_entries_since_seconds", path=str(self.root))],
            self.now - 200 * DAY, delta=2,
        )  # fmt: skip

    @unittest.skipUnless(TMPFILES, "systemd-tmpfiles is not installed")
    def test_systemd_removes_what_it_reads_as_past_the_age(self):
        for age_by, age in (("mM", "90d"), ("mM", "150d"), ("amAM", "90d")):
            with self.subTest(age_by=age_by, age=age):
                line, rule = self.rule(age_by, age)
                before = tmpfiles_age.oldest(rule)
                conf = self.tmp / "rule.conf"
                conf.write_text(line)
                done = subprocess.run([TMPFILES, "--clean", conf], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                after = tmpfiles_age.oldest(rule)
                cutoff = time.time() - rule.age
                self.assertGreaterEqual(after, cutoff, "systemd left what the measure reads as past the age")
                if before >= cutoff:
                    self.assertEqual(after, before, "systemd removed what the measure reads as kept")


if __name__ == "__main__":
    unittest.main()
