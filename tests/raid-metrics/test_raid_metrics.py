"""cluster_tools.raid_metrics against a fake storcli answering as master's SAS3908 did on
2026-12-03 (~/raid-report.txt, the text output of the same commands): two VDs at RWTD
(write-through), no CacheVault, no BBU, a patrol read running, no enclosure (":8")."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import prom  # noqa: E402
from cluster_tools import raid_metrics as rm  # noqa: E402


def ok(data, controller=0):
    return {"Controllers": [{"Command Status": {"Controller": controller, "Status": "Success",
                                                "Description": "None"}, "Response Data": data}]}  # fmt: skip


def failed(message, controller=0):
    return {"Controllers": [{"Command Status": {"Controller": controller, "Status": "Failure", "Description": "None",
                                                "Detailed Status": [{"Ctrl": 0, "Status": "Failed", "Property": "-",
                                                                     "ErrMsg": message, "ErrCd": 34}]}}]}  # fmt: skip


SHOW_ALL = ok({
    "Basics": {"Controller": 0, "Model": "SAS 3908", "Serial Number": "X"},
    "Version": {"Firmware Version": "5.240.02-3768"},
    "Status": {"Controller Status": "Optimal"},
    "HwCfg": {"ROC temperature(Degree Celsius)": 47, "Current Size of FW Cache (MB)": 6678},
    "VD LIST": [
        {"DG/VD": "1/238", "TYPE": "RAID1", "State": "Optl", "Access": "RW", "Consist": "Yes", "Cache": "RWTD"},
        {"DG/VD": "0/239", "TYPE": "RAID5", "State": "Optl", "Access": "RW", "Consist": "Yes", "Cache": "RWTD"},
    ],
    "PD LIST": [
        {"EID:Slt": ":8", "DID": 8, "State": "Onln", "DG": 1, "Med": "SSD", "Model": "SAMSUNG MZ7L3480HCHQ-00A07"},
        {"EID:Slt": ":0", "DID": 26, "State": "Onln", "DG": 0, "Med": "HDD", "Model": "WUH721814ALE6L4"},
    ],
})  # fmt: skip
VALL = ok({
    "/c0/v238": [{"DG/VD": "1/238"}], "VD238 Properties": {"Write Cache(initial setting)": "WriteThrough",
                                                            "OS Drive Name": "/dev/sda"},
    "/c0/v239": [{"DG/VD": "0/239"}], "VD239 Properties": {"Write Cache(initial setting)": "WriteThrough",
                                                            "OS Drive Name": "/dev/sdb"},
})  # fmt: skip
SALL = ok({
    "Drive /c0/s8 - Detailed Information": {"Drive /c0/s8 State": {
        "Media Error Count": 0, "Other Error Count": 0, "Predictive Failure Count": 0,
        "S.M.A.R.T alert flagged by drive": "No"}},
    "Drive /c0/s0 - Detailed Information": {"Drive /c0/s0 State": {
        "Media Error Count": 3, "Other Error Count": 1, "Predictive Failure Count": 0,
        "S.M.A.R.T alert flagged by drive": "No"}},
})  # fmt: skip
PATROL = ok({"Controller Properties": [{"Ctrl_Prop": "PR Current State", "Value": "Active 0"}]})
ANSWERS = {
    "/call show all": SHOW_ALL, "/c0/vall show all": VALL, "/c0/sall show all": SALL,
    "/c0/eall/sall show all": failed("No enclosure found"), "/c0/cv show all": failed("Cachevault is absent!"),
    "/c0/bbu show all": failed("use /cx/cv"), "/c0 show patrolread": PATROL,
}  # fmt: skip
FAKE = """#!{python}
import json, sys
answers = json.load(open({path!r}))
args = " ".join(a for a in sys.argv[1:] if a != "J")
if args not in answers:
    print("not json")
    sys.exit(1)
print(json.dumps(answers[args]))
"""


class Collect(unittest.TestCase):
    def storcli(self, answers):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d)
        (d / "answers.json").write_text(json.dumps(answers))
        fake = d / "storcli64"
        fake.write_text(FAKE.format(python=sys.executable, path=str(d / "answers.json")))
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        return str(fake)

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

    def test_cache_policies(self):
        self.assertEqual(rm.cache_policy("RWTD"), ("ahead", "WT", "direct"))
        self.assertEqual(rm.cache_policy("NRWBC"), ("none", "WB", "cached"))
        self.assertEqual(rm.cache_policy("RAWBD"), ("ahead", "AWB", "direct"))
        self.assertEqual(rm.cache_policy("?"), ("", "", ""))


if __name__ == "__main__":
    unittest.main()
