"""A person's own group is people_gid (plugins/filter/people.py): their roster `gid`, else
their UID. Every role that gives a person's directory a group reads it there; one that
took the UID would hand, on a migrated site (groups one above their users), each
person's files to another person's group."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render  # noqa: E402

MIGRATED = {"alice": {"uid": 2001, "gid": 2002}, "bob": {"uid": 2002, "gid": 2003}, "dave": {"uid": 2010}}


class OwnGroup(unittest.TestCase):
    def test_no_task_or_template_takes_a_uid_for_a_group(self):
        found = []
        for path in sorted((ROOT / "roles").rglob("*")):
            if path.suffix not in (".yml", ".j2") or not path.is_file():
                continue
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if re.search(r"\bgroup:\s*\"\{\{[^}]*\buid\b[^}]*\}\}\"", line):
                    found.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
        self.assertEqual(found, [], "a person's group is people_gid, never their UID")

    def test_enroots_directories_are_each_persons_own_group(self):
        values = {"enroot_people": MIGRATED}
        gids = render(load("roles/enroot/vars/main.yml")["_enroot_user_dir_gids"], values)
        self.assertEqual(gids, {2001: 2002, 2002: 2003, 2010: 2010})
        template = (ROOT / "roles/enroot/templates/enroot-tmpfiles.conf.j2").read_text()
        self.assertIn("{{ uid }} {{ _enroot_user_dir_gids[uid] }}", template)

    def test_a_persons_directories_take_people_gid(self):
        dirs = (ROOT / "roles/people/tasks/person_dirs.yml").read_text()
        self.assertEqual(dirs.count('group: "{{ item.item.value | people_gid }}"'), 2)
        podman = (ROOT / "roles/podman/tasks/present.yml").read_text()
        self.assertIn('group: "{{ item.gid }}"', podman, "people_subids carries each person's gid")


if __name__ == "__main__":
    unittest.main()
