"""A maintenance window's settings as the roles read them: the schedule's value forms
(plugins/filter/schedule.py) and each work completed from where its settings are held
(plugins/filter/maintenance_window.py). Owner 2026-12-05: the schedule held a window's day
alone, so the reservation, the run and the limits that follow it each needed a person
to restate the hours."""

import datetime
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render  # noqa: E402

schedule = in_tree.load("plugins/filter/schedule.py")
works = in_tree.load("plugins/filter/maintenance_window.py")
SCHEDULE = {
    "notice_day": datetime.date(2026, 11, 25),
    "downtime": {"start": "2026-12-09T02:00", "end": "2026-12-09 10:00"},
    "limits_from": {"after": "downtime"},
    "opening": "2026-12-10T09:30",
}


class Schedule(unittest.TestCase):
    def test_each_form_is_read_one_way(self):
        got = schedule.resolve(SCHEDULE)
        self.assertEqual(
            got["windows"], {"downtime": {"start": "2026-12-09T02:00", "end": "2026-12-09T10:00"}}
        )
        self.assertEqual(got["times"], {"limits_from": "2026-12-09T10:00", "opening": "2026-12-10T09:30"})
        self.assertEqual(got["dates"], {"notice_day": "2026-11-25", "downtime": "2026-12-09",
                                        "limits_from": "2026-12-09", "opening": "2026-12-10"})  # fmt: skip

    def test_what_follows_a_window_moves_with_it(self):
        moved = {**SCHEDULE, "downtime": {"start": "2026-12-16T02:00", "end": "2026-12-16T06:00"}}
        self.assertEqual(schedule.schedule_at(moved, "limits_from"), "2026-12-16T06:00")
        self.assertEqual(schedule.schedule_at(SCHEDULE, "notice_day"), "2026-11-25")
        self.assertEqual(schedule.schedule_window(SCHEDULE, "downtime")["start"], "2026-12-09T02:00")
        self.assertEqual(schedule.schedule_window(SCHEDULE, ""), {"start": "", "end": ""}, "no window set")

    def test_anything_else_is_named(self):
        for bad, why in (
            ({"w": {"start": "2026-12-09T10:00", "end": "2026-12-09T02:00"}}, "end after the start"),
            ({"w": {"start": "2026-12-09", "end": "2026-12-10"}}, "a day and an hour"),
            ({"a": {"after": "nothing"}}, "no window"),
            ({"a": "soon"}, "not a day"),
            ({"a": {"from": "x"}}, "not a day"),
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, why):
                schedule.resolve(bad)
        with self.assertRaisesRegex(ValueError, "is a window"):
            schedule.schedule_at(SCHEDULE, "downtime")
        with self.assertRaisesRegex(ValueError, "not a window"):
            schedule.schedule_window(SCHEDULE, "opening")

    def test_as_a_site_writes_it(self):
        """An unquoted hour in YAML is a string; a limit that follows the window begins at
        the window's end, read by the one reading of a moment."""
        text = "{downtime: {start: 2026-12-09T02:00, end: 2026-12-09T10:00}, limits_from: {after: downtime}}"
        expr = "{{ ('" + text + "' | from_yaml) | schedule_at('limits_from') | moment_start }}"
        ten = int(datetime.datetime(2026, 12, 9, 10, 0).timestamp())
        self.assertEqual(int(render(expr, {})), ten)


class Works(unittest.TestCase):
    def test_a_work_takes_the_rest_from_where_it_is_held(self):
        private = {
            "conf_file": "/etc/security/namespace.d/x.conf",
            "conf_text": "t\n",
            "paths": ["/tmp"],
            "excluded": ["root"],
        }
        got = works.maintenance_works(
            [{"kind": "move_to_owners", "source": "/home/data/"}, {"kind": "private_dirs"}],
            {1001: "kim", 1002: "lee"}, "/home", "0750", private,
        )  # fmt: skip
        self.assertEqual(got[0], {"kind": "move_to_owners", "source": "/home/data/", "home_root": "/home",
                                  "home_mode": "0750", "logins": {"1001": "kim", "1002": "lee"},
                                  "subdir": "from-data", "remove_source": True})  # fmt: skip
        self.assertEqual(got[1], {"kind": "private_dirs", **private})

    def test_a_sites_own_setting_wins_and_a_work_without_its_settings_is_refused(self):
        got = works.maintenance_works(
            [{"kind": "move_to_owners", "source": "/d", "subdir": "old"}], {}, "/home", "0750", {}
        )
        self.assertEqual(got[0]["subdir"], "old")
        for bad in ([{"kind": "private_dirs"}], [{"kind": "move_to_owners"}], [{"source": "/d"}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                works.maintenance_works(bad, {}, "/home", "0750", {})

    def test_the_tool_takes_what_the_filter_gives(self):
        sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
        from cluster_tools import maintenance_window as maintenance

        private = {
            "conf_file": "/etc/security/namespace.d/x.conf",
            "conf_text": "t\n",
            "paths": ["/tmp"],
            "excluded": ["root"],
        }
        for work in works.maintenance_works(
            [{"kind": "move_to_owners", "source": "/home/data"}, {"kind": "private_dirs"}],
            {1001: "kim"},
            "/home",
            "0750",
            private,
        ):
            maintenance.WORKS[work["kind"]].check(work)


if __name__ == "__main__":
    unittest.main()
