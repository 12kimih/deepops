"""A long oneshot an administrator stops ends clean. systemd counts SIGTERM as a clean end of
a service but not of a oneshot (systemd.service(5), SuccessExitStatus=), so a wanted stop of
the weekly scan left a failed unit and rang (2026-12-07). With SuccessExitStatus=SIGTERM a
stop is a success; a run past TimeoutStartSec still fails (Result=timeout, tried on 255)."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from repo_scan import tracked  # noqa: E402

LIMIT = re.compile(r"^TimeoutStartSec=(.+)$", re.M)
SHORT = re.compile(r"\d+(s|sec)?|[12]?\dmin")  # under half an hour: nobody stops it by hand
RINGS = {"maintenance-window.service.j2": "a window stopped half way must ring"}


class StoppedOneshot(unittest.TestCase):
    def test_every_long_oneshot_ends_clean_on_a_stop(self):
        seen, wrong = set(), []
        for path in tracked("roles/*/templates/*.service.j2"):
            text = path.read_text()
            limit = LIMIT.search(text)
            if (
                "Type=oneshot" not in text
                or "RemainAfterExit=" in text
                or not limit
                or SHORT.fullmatch(limit[1])
            ):
                continue
            seen.add(path.name)
            if ("\nSuccessExitStatus=SIGTERM\n" in text) == (path.name in RINGS):
                wrong.append(path.name)
        self.assertLessEqual({"disk-quota-scan.service.j2", *RINGS}, seen)
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
