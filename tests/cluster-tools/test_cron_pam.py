"""roles/cluster_tools puts cron's jobs in their owner's slice through cron's PAM stack, on a
host that has cron: a minimal Ubuntu has none, and the deploy stopped on the missing file."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

TASKS = ["Look for cron's PAM stack", "Put cron jobs under their owner's slice and limits"]


class CronPam(unittest.TestCase):
    def test_the_stack_is_edited_where_there_is_one(self):
        with tempfile.TemporaryDirectory() as d:
            stack = Path(d) / "cron"

            def run():
                return role_tasks.run(
                    "roles/cluster_tools/tasks/publish.yml", TASKS,
                    {"family": "Debian", "_cluster_tools_slice_limits": {"CPUQuota": "100%"}},
                    replace={"/etc/pam.d/cron": str(stack), "ansible_facts.os_family": "family"},
                )  # fmt: skip

            code, out = run()
            self.assertEqual(code, 0, out)
            self.assertFalse(stack.exists())
            stack.write_text("@include common-session-noninteractive\n@include common-auth\n")
            code, out = run()
            self.assertEqual(code, 0, out)
            self.assertEqual(
                stack.read_text().splitlines()[1], "session    optional   pam_systemd.so", stack.read_text()
            )


if __name__ == "__main__":
    unittest.main()
