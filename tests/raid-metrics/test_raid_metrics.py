"""cluster_tools.raid_metrics against a fake storcli (tests/lib/fake_storcli.py) answering
as master's SAS3908 did on 2026-12-03: two VDs at RWTD (write-through), no CacheVault,
no BBU, a patrol read running, no enclosure (":8")."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import fake_storcli  # noqa: E402
from cluster_tools import prom  # noqa: E402
from cluster_tools import raid_metrics as rm  # noqa: E402
from fake_storcli import ANSWERS, ok  # noqa: E402


class Collect(unittest.TestCase):
    def storcli(self, answers):
        return fake_storcli.storcli(self, answers)[0]

    def test_masters_controller_as_it_stood(self):
        v = rm.collect(self.storcli(ANSWERS), now=1)
        k = prom.key
        self.assertEqual(v[k("raid_controller_optimal", controller="0")], 1)
        self.assertEqual(v[k("raid_controller_temperature_celsius", controller="0")], 47)
        self.assertEqual(v[k("raid_controller_cache_bytes", controller="0")], 6678 * 2**20)
        self.assertEqual(v[k("raid_cachevault_present", controller="0")], 0)
        self.assertEqual(v[k("raid_bbu_present", controller="0")], 0)
        self.assertEqual(v[k("raid_cache_protected", controller="0")], 0, "the cache is unprotected")
        self.assertEqual(v[k("raid_patrol_read_active", controller="0")], 1)
        self.assertEqual(v[k("raid_vd_write_through", controller="0", vd="239")], 1)
        self.assertEqual(v[k("raid_vd_optimal", controller="0", vd="239")], 1)
        self.assertEqual(v[k("raid_vd_info", controller="0", vd="239", dg="0", type="RAID5", state="Optl",
                             read="ahead", write="WT", io="direct", configured_write="WriteThrough",
                             device="/dev/sdb")], 1)  # fmt: skip
        self.assertEqual(v[k("raid_pd_media_errors", controller="0", slot=":0")], 3)
        self.assertEqual(v[k("raid_pd_failed", controller="0", slot=":0")], 0)
        self.assertEqual(v[k("raid_pd_smart_alert", controller="0", slot=":8")], 0)
        self.assertEqual(v[k("raid_metrics_last_success_timestamp_seconds")], 1)

    def test_whether_the_drives_own_caches_hold_writes(self):
        """A write-through array whose drives cached writes lost some at a power cut and its
        filesystem came back damaged (2026-12-29), with nothing to say so before."""
        for policy, media, value in (
            ("Enabled", "SSD", 1), ("Disabled", "HDD", 0),
            ("Disk's Default", "HDD", 1), ("Disk's Default", "SSD", None),
        ):  # fmt: skip
            answers = json.loads(json.dumps(ANSWERS))
            data = answers["/c0/vall show all"]["Controllers"][0]["Response Data"]
            data["VD239 Properties"]["Disk Cache Policy"] = policy
            for pd in answers["/call show all"]["Controllers"][0]["Response Data"]["PD LIST"]:
                pd["Med"] = media
            v = rm.collect(self.storcli(answers), now=1)
            self.assertEqual(
                v.get(prom.key("raid_vd_drives_cache_writes", controller="0", vd="239")), value, policy
            )

    def test_a_degraded_array_a_failed_drive_and_a_rebuild(self):
        answers = json.loads(json.dumps(ANSWERS))
        data = answers["/call show all"]["Controllers"][0]["Response Data"]
        data["VD LIST"][1]["State"] = "Dgrd"
        data["PD LIST"][1]["State"] = "UBad"
        data["PD LIST"].append({"EID:Slt": "252:1", "State": "Rbld", "DG": 0, "Med": "HDD", "Model": "W"})
        v = rm.collect(self.storcli(answers), now=1)
        self.assertEqual(v[prom.key("raid_vd_optimal", controller="0", vd="239")], 0)
        self.assertEqual(v[prom.key("raid_pd_failed", controller="0", slot=":0")], 1)
        self.assertEqual(v[prom.key("raid_pd_rebuilding", controller="0", slot="252:1")], 1)
        # The drive's storcli path, with its enclosure when it has one.
        self.assertIn(prom.key("raid_pd_info", controller="0", slot="252:1", drive="/c0/e252/s1", dg="0",
                               state="Rbld", media="HDD", model="W"), v)  # fmt: skip
        self.assertIn(prom.key("raid_pd_info", controller="0", slot=":0", drive="/c0/s0", dg="0", state="UBad",
                               media="HDD", model="WUH721814ALE6L4"), v)  # fmt: skip

    def test_a_cachevault_present_protects_the_cache(self):
        answers = {
            **ANSWERS,
            "/c0/cv show all": ok({"Cachevault_Info": [{"Model": "CVPM05", "State": "Optimal"}]}),
        }
        v = rm.collect(self.storcli(answers), now=1)
        self.assertEqual(v[prom.key("raid_cache_protected", controller="0")], 1)

    def test_a_cache_module_storcli_did_not_answer_for_is_never_read_as_absent(self):
        """A `cv show all` past its timeout (a controller busy with a rebuild) or without
        JSON wrote raid_cache_protected 0, and RaidCacheUnprotected fired on a cache with
        its CacheVault in place."""
        for silent in ("/c0/cv show all", "/c0/bbu show all"):
            answers = {k: a for k, a in ANSWERS.items() if k != silent}
            v = rm.collect(self.storcli(answers), now=1)
            self.assertNotIn(prom.key("raid_cache_protected", controller="0"), v, silent)
            self.assertIn(prom.key("raid_vd_optimal", controller="0", vd="239"), v, "the rest is written")
        answers = {k: a for k, a in ANSWERS.items() if k != "/c0/bbu show all"}
        answers["/c0/cv show all"] = ok({"Cachevault_Info": [{"Model": "CVPM05", "State": "Optimal"}]})
        v = rm.collect(self.storcli(answers), now=1)
        self.assertEqual(v[prom.key("raid_cache_protected", controller="0")], 1, "one present is enough")
        self.assertNotIn(prom.key("raid_bbu_present", controller="0"), v)

    def test_a_part_storcli_cannot_show_is_left_out_not_the_run(self):
        answers = {k: a for k, a in ANSWERS.items() if k not in ("/c0 show patrolread", "/c0/sall show all")}
        v = rm.collect(self.storcli(answers), now=1)
        self.assertNotIn(prom.key("raid_patrol_read_active", controller="0"), v)
        self.assertNotIn(prom.key("raid_pd_media_errors", controller="0", slot=":0"), v)
        self.assertIn(prom.key("raid_vd_optimal", controller="0", vd="239"), v)

    def test_no_controller_or_no_storcli_fails_the_run(self):
        with self.assertRaises(rm.NoAnswer):
            rm.collect(self.storcli({}))
        with self.assertRaises(rm.NoAnswer):
            rm.collect("/nonexistent/storcli64")

    def test_the_command_writes_the_textfile(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d)
        (d / "c.json").write_text(
            json.dumps({"storcli": self.storcli(ANSWERS), "textfile": str(d / "raid.prom")})
        )
        env = {**os.environ, "PYTHONPATH": str(ROOT / "roles/cluster_tools_lib/files")}
        done = subprocess.run([sys.executable, "-m", "cluster_tools.raid_metrics", str(d / "c.json")],
                              env=env, capture_output=True, text=True)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('raid_vd_write_through{controller="0",vd="239"} 1', (d / "raid.prom").read_text())

    def test_storcli_leaves_no_log_where_it_was_started(self):
        # 2026-12-03: raid-metrics.service ran storcli in /, and its storcli.log (rotated,
        # megabytes each) piled up there every 5 minutes.
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d)
        here = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, here)
        rm.collect(self.storcli(ANSWERS), now=1)
        self.assertEqual(list(d.iterdir()), [])

    # `show patrolread` and `show cc` as storcli prints their Controller Properties (the
    # rows' names are the tool's; the captured answer of 2026-12-03 holds only the state).
    PATROL = ok({"Controller Properties": [
        {"Ctrl_Prop": "PR Mode", "Value": "Auto"}, {"Ctrl_Prop": "PR Execution Delay", "Value": "168 hours"},
        {"Ctrl_Prop": "PR iterations completed", "Value": "86"},
        {"Ctrl_Prop": "PR Next Start time", "Value": "12/12/2026, 03:00:00"},
        {"Ctrl_Prop": "PR Current State", "Value": "Stopped"}]})  # fmt: skip
    CC = ok({"Controller Properties": [
        {"Ctrl_Prop": "CC Operation Mode", "Value": "Disable"}, {"Ctrl_Prop": "CC Execution Delay", "Value": "168"},
        {"Ctrl_Prop": "CC Next Starttime", "Value": "07/28/2135, 02:00:00"},
        {"Ctrl_Prop": "CC Current State", "Value": "Stopped"},
        {"Ctrl_Prop": "CC Number of iterations", "Value": "0"}]})  # fmt: skip

    def test_what_the_site_declares_of_the_cache_is_said_beside_what_is_measured(self):
        """A controller that will get no CacheVault is declared so: the
        alert compares the two, so the absence it was told of is no fault."""
        k = prom.key("raid_cache_protection_declared", controller="0")
        self.assertEqual(rm.collect(self.storcli(ANSWERS), now=1)[k], 1, "expected unless said")
        self.assertEqual(rm.collect(self.storcli(ANSWERS), now=1, declared={"cache_protection": False})[k], 0)

    def test_the_patrol_read_and_the_consistency_check(self):
        answers = {**ANSWERS, "/c0 show patrolread": self.PATROL, "/c0 show cc": self.CC}
        v = rm.collect(
            self.storcli(answers), now=1, declared={"patrol_read_days": 30, "consistency_check_days": 0}
        )
        k = prom.key
        self.assertEqual(v[k("raid_patrol_read_active", controller="0")], 0)
        self.assertEqual(v[k("raid_patrol_read_mode_info", controller="0", mode="Auto")], 1)
        self.assertEqual(v[k("raid_patrol_reads_completed", controller="0")], 86)
        self.assertEqual(v[k("raid_patrol_read_next_start_timestamp_seconds", controller="0")],
                         int(__import__("datetime").datetime(2026, 12, 12, 3).timestamp()))  # fmt: skip
        self.assertEqual(v[k("raid_consistency_check_mode_info", controller="0", mode="Disable")], 1)
        self.assertEqual(v[k("raid_consistency_checks_completed", controller="0")], 0)
        self.assertEqual(v[k("raid_consistency_check_active", controller="0")], 0)
        self.assertEqual(v[k("raid_patrol_read_max_age_seconds")], 30 * 86400)
        self.assertNotIn(k("raid_consistency_check_max_age_seconds"), v, "0: never asked")
        self.assertNotIn(
            k("raid_patrol_read_last_success_timestamp_seconds", controller="0"), v, "no state file"
        )

    # Captured answers (PERCCLI 007.2313, Broadcom's storcli built for Dell, 2026-12-21):
    # `show prrate` and `show ccrate` as they came, and `/vall show cc` with VD 238's row
    # as captured. VD 239's running row is the captured row with a check in progress
    # (none ran while captured): its status and percent are the guide's words.
    PRRATE = ok({"Controller Properties": [{"Ctrl_Prop": "Patrol Read Rate", "Value": "30%"}]})
    CCRATE = ok({"Controller Properties": [{"Ctrl_Prop": "CC Rate", "Value": "30%"}]})
    VALL_CC = ok({"VD Operation Status": [
        {"VD": 238, "Operation": "CC", "Progress%": "-", "Status": "Not in progress", "Estimated Time Left": "-"},
        {"VD": 239, "Operation": "CC", "Progress%": 41, "Status": "In progress", "Estimated Time Left": "2 Days"}]})  # fmt: skip

    def test_the_rates_pauses_and_each_vds_progress(self):
        paused = ok({"Controller Properties": [{"Ctrl_Prop": "PR Current State", "Value": "Active 3"},
                                               {"Ctrl_Prop": "PR Execution Delay", "Value": "168 hours"}]})  # fmt: skip
        answers = {**ANSWERS, "/c0 show patrolread": paused, "/c0 show prrate": self.PRRATE,
                   "/c0 show ccrate": self.CCRATE, "/c0/vall show cc": self.VALL_CC}  # fmt: skip
        v = rm.collect(self.storcli(answers), now=1)
        k = prom.key
        self.assertEqual(v[k("raid_patrol_read_drives_done", controller="0")], 3)
        self.assertEqual(v[k("raid_patrol_read_delay_hours", controller="0")], 168)
        self.assertEqual(v[k("raid_patrol_read_paused", controller="0")], 0)
        self.assertEqual(v[k("raid_patrol_read_rate_percent", controller="0")], 30)
        self.assertEqual(v[k("raid_consistency_check_rate_percent", controller="0")], 30)
        op = {"controller": "0", "operation": "consistency_check"}
        self.assertEqual(v[k("raid_vd_operation_active", vd="239", **op)], 1)
        self.assertEqual(v[k("raid_vd_operation_progress_ratio", vd="239", **op)], 0.41)
        self.assertEqual(v[k("raid_vd_operation_active", vd="238", **op)], 0)
        self.assertNotIn(k("raid_vd_operation_progress_ratio", vd="238", **op), v, "none running: no figure")
        self.assertFalse([x for x in v if x[0] == "raid_metrics_part_unread"])

    def test_an_answer_without_what_is_read_is_said_never_guessed(self):
        odd = ok({"Controller Properties": [{"Ctrl_Prop": "Something Else", "Value": "7"}]})
        answers = {**ANSWERS, "/c0 show prrate": odd, "/c0/vall show cc": ok({"VD LIST": []})}
        v = rm.collect(self.storcli(answers), now=1)
        k = prom.key
        self.assertEqual(v[k("raid_metrics_part_unread", controller="0", part="show prrate")], 1)
        self.assertEqual(v[k("raid_metrics_part_unread", controller="0", part="/vall show cc")], 1)
        self.assertNotIn(k("raid_patrol_read_rate_percent", controller="0"), v)
        self.assertIn(k("raid_vd_optimal", controller="0", vd="239"), v, "the rest is still measured")

    def test_drives_with_no_error_counts_are_said(self):
        """storcli lists the drives in one answer and their errors in another: without the
        second every drive read as healthy, and RaidDriveErrors had nothing to judge."""
        k = prom.key
        silent = {c: a for c, a in ANSWERS.items() if "sall" not in c}
        v = rm.collect(self.storcli(silent), now=1)
        self.assertEqual(v[k("raid_metrics_part_unread", controller="0", part="/eall/sall show all")], 1)
        self.assertTrue([x for x in v if x[0] == "raid_pd_info"], "the drives themselves are there")
        whole = rm.collect(self.storcli(ANSWERS), now=1)
        self.assertNotIn(k("raid_metrics_part_unread", controller="0", part="/eall/sall show all"), whole)

    def test_the_last_completed_run_is_when_the_count_last_rose(self):
        """The controller keeps no date of its last patrol read: the collector notes when
        its count of completed ones changed, from the day it began to watch."""
        answers = {**ANSWERS, "/c0 show patrolread": self.PATROL}
        key, seen = prom.key("raid_patrol_read_last_success_timestamp_seconds", controller="0"), {}
        self.assertEqual(rm.collect(self.storcli(answers), now=1000, seen=seen)[key], 1000, "began to watch")
        self.assertEqual(rm.collect(self.storcli(answers), now=2000, seen=seen)[key], 1000, "nothing new")
        more = json.loads(json.dumps(answers))
        more["/c0 show patrolread"]["Controllers"][0]["Response Data"]["Controller Properties"][2][
            "Value"
        ] = "87"
        self.assertEqual(rm.collect(self.storcli(more), now=3000, seen=seen)[key], 3000, "one completed")
        self.assertEqual(seen, {"0/patrol_read": {"count": 87, "at": 3000}})
        self.assertEqual(
            rm.collect(self.storcli(ANSWERS), now=4000, seen=seen)[key], 3000, "a count left out once"
        )
        # No count said, as the captured answer: the watch still begins, so none completing comes overdue.
        seen = {}
        self.assertEqual(rm.collect(self.storcli(ANSWERS), now=5000, seen=seen)[key], 5000)
        self.assertEqual(rm.collect(self.storcli(ANSWERS), now=6000, seen=seen)[key], 5000)
        self.assertEqual(rm.collect(self.storcli(answers), now=7000, seen=seen)[key], 7000, "the first count")
        # Nothing of the check answered: nothing said.
        none = {**ANSWERS, "/c0 show patrolread": ok({})}
        self.assertNotIn(key, rm.collect(self.storcli(none), now=8000, seen={}))

    def test_the_command_keeps_the_state_and_reads_the_declaration(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d)
        answers = {**ANSWERS, "/c0 show patrolread": self.PATROL}
        (d / "c.json").write_text(json.dumps({
            "storcli": self.storcli(answers), "textfile": str(d / "raid.prom"), "state": str(d / "state/s.json"),
            "cache_protection": False, "patrol_read_days": 30.0, "consistency_check_days": 30.0}))  # fmt: skip
        env = {**os.environ, "PYTHONPATH": str(ROOT / "roles/cluster_tools_lib/files")}
        done = subprocess.run([sys.executable, "-m", "cluster_tools.raid_metrics", str(d / "c.json")],
                              env=env, capture_output=True, text=True)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        text = (d / "raid.prom").read_text()
        self.assertIn('raid_cache_protection_declared{controller="0"} 0', text)
        self.assertIn("raid_consistency_check_max_age_seconds{} 2592000", text)
        self.assertEqual(json.loads((d / "state/s.json").read_text())["0/patrol_read"]["count"], 86)
        # A config written before these keys reads as before.
        (d / "old.json").write_text(
            json.dumps({"storcli": self.storcli(ANSWERS), "textfile": str(d / "o.prom")})
        )
        rm.load_config(str(d / "old.json"))

    def test_cache_policies(self):
        self.assertEqual(rm.cache_policy("RWTD"), ("ahead", "WT", "direct"))
        self.assertEqual(rm.cache_policy("NRWBC"), ("none", "WB", "cached"))
        self.assertEqual(rm.cache_policy("RAWBD"), ("ahead", "AWB", "direct"))
        self.assertEqual(rm.cache_policy("?"), ("", "", ""))


if __name__ == "__main__":
    unittest.main()
