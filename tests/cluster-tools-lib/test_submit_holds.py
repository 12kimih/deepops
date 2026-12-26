"""cluster_tools.submit_holds: who may not submit for now. Someone at a disk hard limit,
with the reason they are shown, once the limit is enforced; the file job_submit.lua reads, and a
failed Prometheus read that leaves the last file in place."""

import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/slurm-usage-report"))
from cluster_tools import disk_report, submit_holds  # noqa: E402
from cluster_tools.prometheus import Error as PrometheusError  # noqa: E402
from test_disk import NOW, site  # noqa: E402

UIDS = {"alice": 1001, "bob": 1002, "carol": 1003}
DISK = {"disk": True, "ends": {}}
DAY = 86400


def held_by(*args):
    return submit_holds.holds(*args)[0]


class HoldTests(unittest.TestCase):
    def data(self):
        return disk_report.collect(site(), NOW)

    def test_only_a_hard_limit_holds_with_the_reason(self):
        held = held_by(self.data(), DISK, NOW, UIDS.get)
        self.assertEqual(list(held), [1002], "bob is at his hard limit; alice only past her warn level")
        self.assertIn("at the hard limit 20G", held[1002])
        self.assertIn("New jobs are held until you free space there", held[1002])
        # The command that shows one's own use anywhere, not quota on a host they cannot log in to.
        self.assertIn("(`usage storage` shows it)", held[1002])

    def test_a_file_limit_asks_for_fewer_files(self):
        data = self.data()
        entry = next(e for (_, _, login), e in data["users"].items() if login == "bob")
        entry.update(used=0, inodes=2000, inode_warn=900, inode_hard=1000)
        held = held_by(data, DISK, NOW, UIDS.get)
        self.assertIn("is 2,000 files, at the hard limit 1,000 files", held[1002])
        self.assertIn("until you have fewer files there", held[1002])
        self.assertNotIn("free space", held[1002])

    def test_a_host_whose_figures_stopped_holds_no_one(self):
        data = self.data()
        data["reported"]["login"] = NOW - 2 * submit_holds.FRESH
        self.assertEqual(held_by(data, DISK, NOW, UIDS.get), {})
        del data["reported"]["login"]
        self.assertEqual(held_by(data, DISK, NOW, UIDS.get), {})

    def test_no_one_before_the_limit_is_enforced_nor_without_an_account(self):
        announced = self.data()
        for entry in announced["users"].values():
            entry["from"] = NOW + DAY  # disk_quota_limit_from_timestamp_seconds
        self.assertEqual(held_by(announced, DISK, NOW, UIDS.get), {})
        self.assertEqual(submit_holds.holds(self.data(), DISK, NOW, {}.get), ({}, ["bob"]))
        self.assertEqual(held_by(None, DISK, NOW, UIDS.get), {})

    def test_the_file_job_submit_lua_reads(self):
        # A reason is one line whatever it holds: the file is a line per person.
        self.assertEqual(
            submit_holds.text({1002: "a\nreason  here"}, NOW + 0.5),
            f"generated {NOW}\n1002 a reason here\n",
        )
        self.assertEqual(submit_holds.text({}, NOW), f"generated {NOW}\n")

    def test_the_metrics_carry_how_long_job_submit_lua_trusts_the_file(self):
        # SubmitHoldsStale compares the last run with half of it, so the alert and
        # job_submit.lua read one value (submit_holds_max_age).
        out = submit_holds.metrics({}, {**DISK, "max_age": 1800}, NOW)
        self.assertIn("submit_holds_max_age_seconds{} 1800\n", out)
        rules = (ROOT / "roles/prometheus/files/rules/submit-holds.yml").read_text()
        self.assertIn("> submit_holds_max_age_seconds / 2", rules)
        self.assertNotIn("max_age_seconds", submit_holds.metrics({}, DISK, NOW))

    def test_a_config_written_with_the_retired_disk_from_still_loads(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d, "c.json")
            cfg.write_text(
                json.dumps({**DISK, "disk_from": 0, "prometheus_url": "x", "file": "/f", "textfile": "/t"})
            )
            self.assertEqual(submit_holds.load_config(str(cfg))["disk_from"], 0)

    def test_a_config_written_before_max_age_still_loads(self):
        with tempfile.TemporaryDirectory() as d:
            old = {**DISK, "prometheus_url": "http://x", "file": "/f", "textfile": "/t"}
            cfg = Path(d, "c.json")
            cfg.write_text(json.dumps(old))
            self.assertNotIn("max_age", submit_holds.load_config(str(cfg)))
            cfg.write_text(json.dumps({**old, "max_age": 1800}))
            self.assertEqual(submit_holds.load_config(str(cfg))["max_age"], 1800)

    def test_a_failed_read_keeps_the_last_file(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, holds, prom = Path(d, "c.json"), Path(d, "holds"), Path(d, "h.prom")
            cfg.write_text(
                json.dumps({**DISK, "prometheus_url": "http://x", "file": str(holds), "textfile": str(prom)})
            )
            holds.write_text("generated 1\n1002 at the hard limit\n")
            good = f"submit_holds_last_success_timestamp_seconds{{}} {int(time.time()) - 60}\n"
            prom.write_text(good)
            away = mock.patch.object(submit_holds.disk_report, "collect", side_effect=PrometheusError("away"))
            with away, mock.patch("sys.stderr"):
                self.assertEqual(submit_holds.main(["submit-holds", str(cfg)]), 3)
            self.assertTrue(holds.read_text().endswith("\n1002 at the hard limit\n"))
            self.assertEqual(prom.read_text(), good, "no success is recorded: SubmitHoldsStale fires")
            prom.write_text(f"submit_holds_last_success_timestamp_seconds{{}} {int(time.time()) - 7200}\n")
            with away, mock.patch("sys.stderr"):
                self.assertEqual(submit_holds.main(["submit-holds", str(cfg)]), 3)
            self.assertEqual(
                len(holds.read_text().splitlines()), 1, "read too long ago: nobody is held by it"
            )
            with mock.patch.object(submit_holds.disk_report, "collect", return_value=None):
                self.assertEqual(submit_holds.main(["submit-holds", str(cfg)]), 0)
            self.assertTrue(holds.read_text().startswith("generated "))
            self.assertIn("submit_holds_people{} 0", prom.read_text())

    def test_a_silent_directory_lifts_no_hold(self):
        """2026-12-26: a login without an account here was "not held", so every hold went while
        the directory did not answer."""
        with tempfile.TemporaryDirectory() as d:
            cfg, holds, prom = Path(d, "c.json"), Path(d, "holds"), Path(d, "h.prom")
            cfg.write_text(json.dumps({**DISK, "ends": EndsTests.ENDS, "prometheus_url": "http://x",
                                       "file": str(holds), "textfile": str(prom)}))  # fmt: skip
            before = ["1001 at the hard limit", "1002 at the hard limit", "1003 Your membership ended on x"]
            names = {1001: "alice"}
            for uids, stand in (({}, before[1:]), (UIDS, [])):
                holds.write_text("\n".join(["generated 1", *before]) + "\n")
                said = io.StringIO()
                with (
                    mock.patch.object(submit_holds.disk_report, "collect", return_value=self.data()),
                    mock.patch.object(submit_holds, "uid_of", uids.get),
                    mock.patch.object(
                        submit_holds.accounts, "name_of", lambda uid, n=names: n.get(uid, str(uid))
                    ),
                    mock.patch.object(submit_holds, "disk_holds", return_value={"bob": "full"}),
                    contextlib.redirect_stderr(said),
                ):
                    self.assertEqual(submit_holds.main(["submit-holds", str(cfg)]), 0)
                lines = holds.read_text().splitlines()[1:]
                if stand:
                    self.assertEqual(lines, stand, "alice has a name and no reason: hers goes")
                    self.assertIn("no account here: bob, carol", said.getvalue())
                    self.assertIn("2 holds of the last run stand", said.getvalue())
                    self.assertIn("submit_holds_unnamed_people{} 2", prom.read_text())
                else:
                    self.assertEqual([line.split()[0] for line in lines], ["1002", "1003"])
                    self.assertEqual(lines[0], "1002 full")
                    self.assertIn("submit_holds_unnamed_people{} 0", prom.read_text())

    def test_holds_that_cannot_be_read_are_not_written_over(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(submit_holds.last_holds(str(Path(d, "none"))), {})
            with self.assertRaises(OSError):
                submit_holds.last_holds(d)


class EndsTests(unittest.TestCase):
    ENDS = {"carol": {"ends": "2026-11-21", "login_expires": "2026-12-21"}}

    def at(self, day):
        return time.mktime(time.strptime(day + " 00:00:01", "%Y-%m-%d %H:%M:%S"))

    def test_held_from_the_day_after_the_end_with_the_login_date(self):
        cfg = {**DISK, "disk": False, "ends": self.ENDS}
        self.assertEqual(held_by(None, cfg, self.at("2026-11-21"), UIDS.get), {})
        held = held_by(None, cfg, self.at("2026-11-22"), UIDS.get)
        self.assertEqual(list(held), [1003])
        self.assertIn("Your membership ended on 2026-11-21", held[1003])
        self.assertIn("stops on 2026-12-21", held[1003])

    def test_without_disk_the_disk_metrics_hold_no_one(self):
        data = disk_report.collect(site(), NOW)
        self.assertEqual(held_by(data, {**DISK, "disk": False}, NOW, UIDS.get), {})

    def test_prometheus_down_and_an_end_passing_still_writes_the_hold(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, holds, prom = Path(d, "c.json"), Path(d, "holds"), Path(d, "h.prom")
            cfg.write_text(json.dumps({**DISK, "ends": self.ENDS, "prometheus_url": "http://x",
                                       "file": str(holds), "textfile": str(prom)}))  # fmt: skip
            prom.write_text(
                f"submit_holds_last_success_timestamp_seconds{{}} {int(self.at('2026-11-22')) - 60}\n"
            )
            holds.write_text("generated 1\n1002 at the hard limit\n1003 Your membership ended on old\n")
            away = mock.patch.object(submit_holds.disk_report, "collect", side_effect=PrometheusError("away"))
            today = mock.patch.object(submit_holds.time, "time", return_value=self.at("2026-11-22"))
            with away, today, mock.patch("sys.stderr"), mock.patch.object(submit_holds, "uid_of", UIDS.get):
                self.assertEqual(submit_holds.main(["submit-holds", str(cfg)]), 3)
            lines = holds.read_text().splitlines()
            self.assertEqual(lines[1], "1002 at the hard limit")
            self.assertTrue(lines[2].startswith("1003 Your membership ended on 2026-11-21."))
            self.assertEqual(len(lines), 3)


if __name__ == "__main__":
    unittest.main()
