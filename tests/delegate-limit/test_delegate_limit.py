"""A task every host of a play sends to one other host is held below sshd's MaxSessions.

Ansible reaches that host over one shared SSH connection, and sshd opens 10 sessions on
it (MaxSessions); what it refuses opens connections of its own, which MaxStartups drops.
With that many forks a host was then reported unreachable and left the play."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import ansible_files, tasks  # noqa: E402

MAX_SESSIONS = 10
# A loop's hosts (item) are many, one after another; inventory_hostname is the host itself.
OWN = re.compile(r"\bitem\b|\binventory_hostname\b|^(localhost|127\.0\.0\.1)$")


def unlimited(found):
    """The names of the tasks of FOUND that many hosts send to one at once."""
    return [
        t.get("name")
        for t in found
        if t.get("delegate_to")
        and not OWN.search(str(t["delegate_to"]))
        and not t.get("run_once")
        and not 0 < int(t.get("throttle", 0)) < MAX_SESSIONS
    ]


class DelegateLimit(unittest.TestCase):
    def test_every_such_task_is_limited(self):
        bad = []
        for path in ansible_files():
            rel = path.relative_to(ROOT).as_posix()
            bad += [f"{rel}: {name}" for name in unlimited(tasks(path))]
        self.assertEqual(bad, [], "give it throttle: 8, or run_once")

    def test_what_counts(self):
        one = {"name": "x", "delegate_to": "{{ server }}"}
        self.assertEqual(unlimited([one]), ["x"])
        self.assertEqual(unlimited([{**one, "throttle": 25}]), ["x"])
        for fine in ({**one, "throttle": 8}, {**one, "run_once": True},
                     {**one, "delegate_to": "localhost"}, {**one, "delegate_to": "{{ item }}"}):  # fmt: skip
            self.assertEqual(unlimited([fine]), [])


if __name__ == "__main__":
    unittest.main()
