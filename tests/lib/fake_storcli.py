"""A fake Broadcom storcli for the RAID tools' tests (cluster_tools.raid_metrics,
cluster_tools.raid_policy), answering as a SAS3908 did on 2026-12-03 (the text output
of the same commands): two VDs at RWTD (write-through), set to write through, no
CacheVault, no BBU, a patrol read running, drives without an enclosure (":8").

    path, d = storcli(test, answers)     an executable answering ANSWERS {args: JSON}
    calls(d)                              every call's arguments, in order

Like the real one it writes storcli.log into its working directory, so a test can see
where a tool ran it. A `set` it is asked for changes nothing it answers later; ANSWERS
names each call a test expects (an unknown one prints no JSON and fails).
"""

import copy
import json
import shutil
import stat
import sys
import tempfile
from pathlib import Path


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
    "/c0/v238": [{"DG/VD": "1/238"}],
    "VD238 Properties": {"Write Cache(initial setting)": "WriteThrough", "Disk Cache Policy": "Disk's Default",
                         "OS Drive Name": "/dev/sda"},
    "/c0/v239": [{"DG/VD": "0/239"}],
    "VD239 Properties": {"Write Cache(initial setting)": "WriteThrough", "Disk Cache Policy": "Enabled",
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
import json, os, sys
d = {dir!r}
answers = json.load(open(os.path.join(d, "answers.json")))
args = " ".join(a for a in sys.argv[1:] if a != "J")
with open("storcli.log", "a") as log:
    log.write(args + "\\n")
with open(os.path.join(d, "calls"), "a") as f:
    f.write(args + "\\n")
if args not in answers:
    print("not json")
    sys.exit(1)
print(json.dumps(answers[args]))
"""


def answers(**changes):
    """A copy of ANSWERS, each of CHANGES ({args: answer}) put in."""
    return {**copy.deepcopy(ANSWERS), **changes}


def storcli(test, answers):
    """(path, directory) of a fake storcli answering ANSWERS, removed after TEST."""
    d = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, d)
    (d / "answers.json").write_text(json.dumps(answers))
    fake = d / "storcli64"
    fake.write_text(FAKE.format(python=sys.executable, dir=str(d)))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return str(fake), d


def calls(d):
    """Every call's arguments (without J), in order."""
    path = Path(d) / "calls"
    return path.read_text().splitlines() if path.exists() else []
