"""roles/people tasks/person_dirs.yml: a new person's directory is whole or not there. Made
theirs before it was filled, one a run was cut short on counted as there: its person had a
home without the skeleton's files for good. It is root's alone until then, and the next
run finishes it. The tasks as they are, this account standing in for root and the person."""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
import yaml  # noqa: E402

TASKS = "roles/people/tasks/person_dirs.yml"
ME, MINE = os.getuid(), os.getgid()


class PersonDirs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.homes, self.skel = Path(tmp.name, "home"), Path(tmp.name, "skel")
        self.homes.mkdir()
        (self.skel / ".config").mkdir(parents=True)
        (self.skel / ".bashrc").write_text("umask 027\n")
        (self.skel / ".config/app").write_text("x\n")

    def run_it(self, only=None):
        names = [t["name"] for t in yaml.safe_load((ROOT / TASKS).read_text())]
        code, out = role_tasks.run(
            TASKS, names if only is None else names[:only],
            {"people": {"ann": {"uid": ME, "gid": MINE}}, "people_dirs_root": str(self.homes), "people_dirs_mode": "0750",
             "people_dirs_hold": True, "people_dirs_skel": True, "deepops_selinux": False},
            replace={"/etc/skel/": f"{self.skel}/", "owner: root": f"owner: '{ME}'", "group: root": f"group: '{MINE}'",
                     "'equalto', 0)": f"'equalto', {ME})"},
        )  # fmt: skip
        self.assertEqual(code, 0, out)
        return int(re.search(r"changed=(\d+)", out)[1])

    def home(self):
        home = self.homes / "ann"
        files = sorted(str(p.relative_to(home)) for p in home.rglob("*"))
        return oct(home.stat().st_mode & 0o777), files

    WHOLE = ("0o750", [".bashrc", ".config", ".config/app"])

    def test_a_new_one_is_filled_and_a_second_run_changes_nothing(self):
        self.assertGreater(self.run_it(), 0)
        self.assertEqual(self.home(), self.WHOLE)
        self.assertEqual(self.run_it(), 0)

    def test_a_run_cut_short_is_finished_by_the_next(self):
        self.run_it(only=4)  # made, not filled
        self.assertEqual(self.home(), ("0o700", []))
        self.run_it()
        self.assertEqual(self.home(), self.WHOLE)

    def test_one_there_is_left_as_it_is(self):
        (self.homes / "ann").mkdir(mode=0o711)
        (self.homes / "ann/work").touch()
        self.run_it()
        self.assertEqual(self.home()[1], ["work"])


if __name__ == "__main__":
    unittest.main()
