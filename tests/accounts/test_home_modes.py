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
from ansible_yaml import condition, load, render, role_defaults  # noqa: E402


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
        made = task("roles/people/tasks/person_dirs.yml", "Hand each new directory to its person")
        self.assertEqual(made["change_command"]["argv"][-1], "{{ people_dirs_mode }}")
        self.assertNotIn("people_dirs_hold", str(made.get("when", "")))

    def test_homes_follow_the_setting_and_scratch_is_held(self):
        self.assertIs(role_defaults("people_defaults")["people_home_mode_hold"], True)
        homes = task("roles/people/tasks/main.yml", "Make each active person's home")
        self.assertEqual(homes["vars"]["people_dirs_hold"], "{{ people_home_mode_hold }}")
        scratch = task("roles/scratch_space/tasks/present.yml", "Make each active person's directory")
        self.assertIs(scratch["vars"]["people_dirs_hold"], True)

    def test_a_new_person_gets_their_directory_beside_their_home(self):
        """The runbook promised /data/<login> with the account; nothing made it, and two
        people added after the move had none (2026-12-23)."""
        made = task("roles/people/tasks/main.yml", "Make each active person's directory beside")
        self.assertEqual(made["loop"], "{{ people_data_dirs | dict2items }}")
        self.assertIs(made["vars"]["people_dirs_hold"], False, "one already there keeps its mode")
        self.assertNotIn("people_dirs_skel", made["vars"])
        defaults = role_defaults("people_defaults")
        self.assertEqual(defaults["people_data_dirs"], {})
        for dirs, want in (({}, ["/home/{login}"]), ({"/data": "0750"}, ["/home/{login}", "/data/{login}"])):
            got = render(
                defaults["people_purge_paths"], {"people_home_root": "/home", "people_data_dirs": dirs}
            )
            self.assertEqual(got, want, "what is made for a person is what a purge removes")


if __name__ == "__main__":
    unittest.main()
