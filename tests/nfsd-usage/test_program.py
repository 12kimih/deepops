"""roles/nfsd_usage's bpftrace program ends before a map is full: a full map takes no new
key, and the client or person it belongs to would go uncounted without a word."""

import re
import unittest
from pathlib import Path

PROGRAM = (Path(__file__).resolve().parents[2] / "roles/nfsd_usage/files/nfsd-usage.bt").read_text()


class Bound(unittest.TestCase):
    def test_it_ends_after_a_print_past_three_quarters_of_its_keys(self):
        [most] = re.findall(r"max_map_keys = (\d+)", PROGRAM)
        interval = PROGRAM.split("interval:s:30", 1)[1]
        [bound] = re.findall(r"if \(@keys > (\d+)\) \{\s*exit\(\);", interval)
        self.assertEqual(int(bound), int(most) * 3 // 4)
        self.assertRegex(
            PROGRAM,
            r"@seen\[(.+)\] = 1;\s*@keys\+\+;\s*\}\s*@requests\[\1\] = count\(\)",
            "the keys of @requests",
        )
        self.assertLess(interval.index("nfsd-usage end"), interval.index("exit()"), "the print is whole")


if __name__ == "__main__":
    unittest.main()
