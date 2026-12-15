"""A person's home mode (people_home_mode): the mode of every new home, and the most a
home already there may allow where people_home_mode_hold is on (the default). A site moved
onto deepops whose people chose their homes' modes before it turns the hold off: new
homes take the mode, the homes there keep theirs, wider or stricter. /scratch's
directories, which deepops makes, are always held."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, role_defaults  # noqa: E402


def task(path, name):
    return next(t for t in load(path) if t.get("name", "").startswith(name))


class HomeModes(unittest.TestCase):
    TAKE_AWAY = task("roles/people/tasks/person_dirs.yml", "Take away permissions")

    def taken(self, mode, hold):
        item = {"key": "alice", "value": {"mode": mode}}
        return condition(
            self.TAKE_AWAY["when"], {"item": item, "people_dirs_mode": "0750", "people_dirs_hold": hold}
        )

    def test_a_held_home_loses_what_is_beyond_the_mode_only(self):
        self.assertTrue(self.taken("0777", True))
        self.assertTrue(self.taken("0755", True))
        self.assertFalse(self.taken("0750", True))
        self.assertFalse(self.taken("0700", True), "a stricter mode is its owner's choice")

    def test_a_home_there_keeps_its_mode_without_the_hold(self):
        for mode in ("0777", "0755", "0700"):
            with self.subTest(mode=mode):
                self.assertFalse(self.taken(mode, False))

    def test_a_new_home_takes_the_mode_either_way(self):
        made = task("roles/people/tasks/person_dirs.yml", "Create the directories")
        self.assertEqual(made["file"]["mode"], "{{ people_dirs_mode }}")
        self.assertNotIn("people_dirs_hold", str(made.get("when", "")))

    def test_homes_follow_the_setting_and_scratch_is_held(self):
        self.assertIs(role_defaults("people_defaults")["people_home_mode_hold"], True)
        homes = task("roles/people/tasks/main.yml", "Make each active person's home")
        self.assertEqual(homes["vars"]["people_dirs_hold"], "{{ people_home_mode_hold }}")
        scratch = task("roles/scratch_space/tasks/present.yml", "Make each active person's directory")
        self.assertIs(scratch["vars"]["people_dirs_hold"], True)


if __name__ == "__main__":
    unittest.main()
