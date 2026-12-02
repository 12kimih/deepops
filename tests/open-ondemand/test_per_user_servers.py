"""roles/open_ondemand: a per-user server (PUN) reads nginx_stage.yml and the cluster
files (clusters.d) when it starts, and one already running keeps what it read (OOD's
docs: restart the PUNs after either changes). Every task that writes or removes one of
them stops the PUNs, as the menu and the widget already did; each user's next request
starts a new one. The portal's own file (ood_portal.yml) goes through the generator,
which restarts Apache."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402

STOP = "Stop the per-user servers"


def writes(task):
    for mod in ("template", "copy", "file"):
        args = task.get(mod)
        if isinstance(args, dict):
            return str(args.get("dest") or args.get("path") or "")
    return ""


class PerUserServers(unittest.TestCase):
    def test_what_a_pun_reads_at_start_stops_the_puns(self):
        tasks = load("roles/open_ondemand/tasks/config.yml")
        read_at_start = [t for t in tasks if "nginx_stage.yml" in writes(t) or "clusters.d" in writes(t)
                         or "{{ item.path }}" in writes(t)]  # fmt: skip
        self.assertGreaterEqual(len(read_at_start), 3, [t.get("name") for t in read_at_start])
        for task in read_at_start:
            with self.subTest(task=task.get("name")):
                self.assertIn(STOP, task.get("notify") or "")


if __name__ == "__main__":
    unittest.main()
