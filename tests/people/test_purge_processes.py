"""roles/people tasks/purge_processes.yml: whose processes end at a purge, and by which
number. playbooks/utilities/people-purge.yml includes it on every host by itself, so it
reads the accounts it needs; on a host that takes its people from a directory a purged
person has no account any more, and their processes run on under the roster's number.
Run for real with stand-ins for pgrep and pkill that only write down what they are given."""

import os
import pwd
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

TASKS = ["Read the accounts here, for the people purged", "End the processes of people purged"]


class Purge(unittest.TestCase):
    def killed(self, people):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "log")
            for name, does in (("pgrep", "echo 1"), ("pkill", f'echo "$@" >> {log}')):
                Path(tmp, name).write_text(f"#!/bin/sh\n{does}\n")
                os.chmod(Path(tmp, name), 0o755)
            code, out = role_tasks.run(
                "roles/people/tasks/purge_processes.yml", TASKS, {"people": people},
                replace={"pkill": f"{tmp}/pkill", "pgrep": f"{tmp}/pgrep"},
            )  # fmt: skip
            self.assertEqual(code, 0, out)
            return log.read_text().splitlines() if log.exists() else []

    def test_someone_the_directory_no_longer_names_by_the_rosters_number(self):
        people = {"gone-one": {"uid": 59991, "status": "purged"}, "here": {"uid": 59992}}
        self.assertEqual(self.killed(people), ["--signal KILL --uid 59991"])

    def test_an_account_here_by_its_own_number(self):
        own = pwd.getpwnam("daemon").pw_uid
        people = {"daemon": {"uid": 59991, "status": "purged"}}
        self.assertEqual(self.killed(people), [f"--signal KILL --uid {own}"])

    def test_never_a_number_another_account_here_holds(self):
        people = {"gone-one": {"uid": pwd.getpwnam("daemon").pw_uid, "status": "purged"}}
        self.assertEqual(self.killed(people), [])


if __name__ == "__main__":
    unittest.main()
