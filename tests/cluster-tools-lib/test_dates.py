"""cluster_tools.dates: every date, time and period a message shows in one form (the weekly status message's period had no year, the day messages had it),
and no date formatted anywhere else in the cluster's code but what no message shows."""

import ast
import re
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "roles/cluster_tools_lib/files"
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_tools import dates  # noqa: E402
from repo_scan import tracked  # noqa: E402

# Where a date is formatted that no message shows, and why: (file under roles/, function).
NOT_SHOWN = {
    ("cluster_bot/files/cluster_bot/account_form.py", "_ends"): "a request's form, as its digest covers it",
    ("cluster_tools_lib/files/cluster_tools/alert_acknowledged.py", "rfc3339"):
        "Alertmanager's API takes RFC 3339 times",
    ("cluster_tools_lib/files/cluster_tools/maintenance_window.py", "stamp"):
        "the window's config and state hold its own ISO form (TIME_FORMAT), which a person types",
    ("cluster_tools_lib/files/cluster_tools/usage_report.py", "parse_nodes"):
        "a node's reason time as the report's state records it, seconds and all",
    ("cluster_tools_lib/files/cluster_tools/slack.py", "_fold"):
        "the fold's key names its hour (fold YYYY-MM-DD HH), read back by restyle",
    ("cluster_tools_lib/files/cluster_tools/sq.py", "watch"): "the command's live footer, a terminal's clock",
    ("cluster_tools_lib/files/cluster_tools/host_drift.py", "<any>"): "a command's output for administrators",
    ("cluster_tools_lib/files/cluster_tools/units_kept.py", "<any>"): "a command's output for administrators",
    ("cluster_tools_lib/files/cluster_tools/people_renumber.py", "_now"): "the record's state file, read by the playbook",
    ("cluster_tools_lib/files/cluster_tools/scratch_space.py", "<any>"):
        "the purge list's file and the command's output, read by tools and administrators",
    ("cluster_tools_lib/files/cluster_tools/slurm_backup.py", "<any>"): "a backup file's name",
    ("cluster_tools_lib/files/cluster_tools/ldap_backup.py", "<any>"): "a backup file's name",
    ("cluster_tools_lib/files/cluster_tools/disk_usage.py", "<any>"): "a command's output",
    ("cluster_tools_lib/files/cluster_tools/rolling_updates.py", "<any>"): "a month's key in the state",
    ("cluster_tools_lib/files/cluster_tools/usage_bill.py", "key"): "a bill's file names and state key",
    ("cluster_tools_lib/files/cluster_tools/usage_bill.py", "read_day"): "sacct's --starttime and --endtime",
    ("cluster_tools_lib/files/cluster_tools/slurm.py", "sacct_time"): "a time as sacct and sacctmgr take it",
    ("cluster_tools_lib/files/cluster_tools/usage_bill.py", "_run"): "sacctmgr's period of the reservations",
    ("cluster_tools_lib/files/cluster_tools/usage_bill.py", "_moment"): "when a bill was sent, in its state file",
    ("cluster_tools_lib/files/cluster_tools/energy_ledger.py", "<any>"):
        "sacct's time window, the ledger's day keys and file names, and a report for administrators",

}  # fmt: skip


def formatted(path):
    """[(function, line, what)] of each date PATH's code formats: a strftime() or
    isoformat() call, or a date format (%) in an f-string's placeholder."""
    tree = ast.parse(path.read_text())
    out = []

    def visit(node, fn):
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) \
                    and child.func.attr in ("strftime", "isoformat"):  # fmt: skip
                out.append((name, child.lineno, child.func.attr))
            if isinstance(child, ast.FormattedValue) and child.format_spec is not None:
                spec = "".join(v.value for v in child.format_spec.values if isinstance(v, ast.Constant))
                if re.search(r"%[A-Za-z]", spec):
                    out.append((name, child.lineno, f"{{:{spec}}}"))
            visit(child, name)

    visit(tree, "<module>")
    return out


class Forms(unittest.TestCase):
    """In the runner's zone (tests/lib/strict_unittest.py ZONE)."""

    def test_whole_days_end_on_the_last(self):
        start, end = datetime(2026, 12, 21), datetime(2026, 12, 28)
        self.assertEqual(dates.days(start, end), "2026-12-21 ~ 2026-12-27")

    def test_days_in_a_row_are_listed_as_one(self):
        def said(*of):
            return dates.listed(date.fromisoformat(d) for d in of)

        self.assertEqual(said(), "")
        self.assertEqual(said("2026-12-10"), "2026-12-10")
        self.assertEqual(said("2027-01-01", "2026-12-20", "2026-12-31", "2026-12-10", "2026-12-11", "2026-12-12"),
                         "2026-12-10 ~ 2026-12-12, 2026-12-20, 2026-12-31 ~ 2027-01-01")  # fmt: skip

    def test_a_duration_in_two_units(self):
        for given, said in (("1d 2h 3m 4s", "1d 2h"), ("3h 12m 5s ago", "3h 12m ago"), ("2m 5s", "2m"),
                            ("41s", "41s"), ("5h", "5h"), ("in 3 days", "in 3 days")):  # fmt: skip
            self.assertEqual(dates.rounded(given), said)

    def test_one_form_for_a_day_a_minute_a_clock_and_a_period(self):
        t = datetime(2026, 12, 7, 14, 5).timestamp()
        self.assertEqual(dates.day(t), "2026-12-07")
        self.assertEqual(dates.minute(t), "2026-12-07 14:05")
        self.assertEqual(dates.second(t + 6), "2026-12-07 14:05:06")
        self.assertEqual(dates.moment(t, t - 3600), "14:05", "the same day: the clock alone")
        self.assertEqual(dates.moment(t + 11 * 3600, t), "2026-12-08 01:05", "another day: its date too")
        self.assertEqual(dates.moment(t - 15 * 3600, t), "2026-12-06 23:05", "a day before too")
        self.assertEqual(dates.moment(t + 11 * 3600, t, weekday=True), "2026-12-08(화) 01:05")
        self.assertFalse(hasattr(dates, "clock"), "no clock alone: moment() says its day when it is another")
        self.assertEqual(dates.period(t - 7 * 86400, t), "2026-11-30 14:05 ~ 2026-12-07 14:05")
        self.assertEqual(dates.weekday_minute(t), "2026-12-07(월) 14:05")
        self.assertEqual(dates.week(t), "2026-W50")
        self.assertEqual(dates.day(datetime(2026, 12, 7, 23, 0)), "2026-12-07", "a datetime as it is")
        self.assertEqual(dates.minute(date(2026, 12, 9)), "2026-12-09 00:00", "a day: its first minute")

    def test_a_week_across_the_new_year_names_both_years(self):
        end = datetime(2027, 1, 3, 9, 0).timestamp()
        self.assertEqual(dates.period(end - 7 * 86400, end), "2026-12-27 09:00 ~ 2027-01-03 09:00")


class OnePlace(unittest.TestCase):
    def test_no_code_but_dates_formats_a_date_a_message_shows(self):
        """Each Python file of the roles, read from the code (ast): a date formatted
        outside cluster_tools.dates fails here, naming the file, function and line, but
        where no message shows it (NOT_SHOWN, each with why)."""
        scanned, found, used = 0, [], set()
        for path in tracked("roles/*/files/**/*.py"):
            scanned += 1
            rel = path.relative_to(ROOT / "roles").as_posix()
            if rel == "cluster_tools_lib/files/cluster_tools/dates.py":
                continue
            for fn, line, what in formatted(path):
                for key in ((rel, fn), (rel, "<any>")):
                    if key in NOT_SHOWN:
                        used.add(key)
                        break
                else:
                    found.append(f"roles/{rel}:{line} {fn}: {what}")
        self.assertGreater(scanned, 50, "the roles' code was read")
        self.assertEqual(found, [], "format a date a message shows with cluster_tools.dates")
        self.assertEqual(set(NOT_SHOWN) - used, set(), "an exception nothing needs any more")

    def test_the_scan_sees_each_form(self):
        code = (
            "import time\nfrom datetime import datetime\n"
            "def f(t):\n    a = time.strftime('%H:%M', time.localtime(t))\n"
            "    b = f'{datetime.now():%m-%d}'\n    c = datetime.now().isoformat()\n"
            "    d = f'{t:.0f} {t:>5}'\n    return dates.day(t)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "m.py")
            path.write_text(code)
            self.assertEqual([(fn, line) for fn, line, _ in formatted(path)], [("f", 4), ("f", 5), ("f", 6)])


if __name__ == "__main__":
    unittest.main()
