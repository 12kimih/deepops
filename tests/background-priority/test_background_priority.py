"""Background work states no I/O priority. On the block layer's schedulers these hosts
use, mq-deadline and none, a priority protects nobody: mq-deadline reads only the class
(block/mq-deadline.c, ioprio_class_to_prio), so the lowest best-effort level is
everyone's level, and the idle class gets the disk only when nothing else wants it, so
on a busy disk (a home server's) a scan or a backup in it may never finish
(2026-11-23); none reads nothing. The lines read as a protection and were none
(2026-12-06: a weekly walk of every file took a home server's disk for most of a day
at "the lowest priority"). What holds a scan back is a cap on its reads
(IOReadIOPSMax, roles/disk_quota disk_quota_scan_read_iops); never a cap on writes,
which stalls a journaled filesystem for everyone (tests/systemd-unit
test_write_throttles). The scripts too: check.sh ran in the idle class, and with the disk
83% busy three of five 4 KiB reads took 10 to 12 s (mq-deadline's prio_aging_expire), 17
to 25 ms at best-effort 7 (2026-12-07)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
from repo_scan import tracked  # noqa: E402

PRIORITY = re.compile(r"IOSchedulingClass|IOSchedulingPriority|\bionice\b")


class BackgroundPriority(unittest.TestCase):
    def test_nothing_states_an_io_priority(self):
        files = [p for p in tracked("roles", "playbooks", "scripts", "plugins") if p.is_file()]
        self.assertGreater(len(files), 500, "the roles, playbooks and scripts were scanned")
        found = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in files
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if PRIORITY.search(line) and not line.lstrip().startswith("#")
        ]
        self.assertEqual(found, [], "an I/O priority holds nothing back here: cap the reads (IOReadIOPSMax)")

    def test_the_line_check_sh_had_is_found(self):
        self.assertRegex("    idle=(); command -v ionice >/dev/null && idle=(ionice -c 3)", PRIORITY)

    def test_the_weekly_scan_caps_its_reads(self):
        unit = (ROOT / "roles/disk_quota/templates/disk-quota-scan.service.j2").read_text()
        self.assertIn("IOReadIOPSMax={{ mount }} {{ iops | int }}", unit)
        self.assertNotRegex(unit, r"IOWrite\w+Max")


if __name__ == "__main__":
    unittest.main()
