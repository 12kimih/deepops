"""raid_metrics against a storcli that answers what controllers answered, and what they may."""

import copy
import json
import random

from devices import ENV, answers, broken_configs, by_arguments, config, failing_writes
from fake_storcli import ANSWERS, failed, ok
from judge import NOW, Case, unreadable

CONFIG = {"storcli": "storcli", "textfile": "raid.prom"}
PATROL = {"PR Mode": "Auto", "PR Execution Delay": "168 hours", "PR iterations completed": "86",
          "PR Next Start time": "12/28/2026, 03:00:00", "PR Current State": "Stopped"}  # fmt: skip
CHECK = {"CC Operation Mode": "Disable", "CC Execution Delay": "168", "CC Next Starttime": "07/28/2135, 02:00:00",
         "CC Current State": "Stopped", "CC Number of iterations": "0"}  # fmt: skip


def rows(shown):
    """An answer whose Controller Properties are SHOWN."""
    return ok({"Controller Properties": [{"Ctrl_Prop": k, "Value": v} for k, v in shown.items()]})


RATE = {f"/c0 show {word}": rows({name: "30%"}) for word, name in
        (("prrate", "Patrol Read Rate"), ("ccrate", "CC Rate"), ("bgirate", "BGI Rate"), ("rebuildrate", "Rebuild Rate"))}  # fmt: skip
OPERATIONS = ok({"VD Operation Status": [
    {"VD": 238, "Operation": "CC", "Progress%": "-", "Status": "Not in progress", "Estimated Time Left": "-"},
    {"VD": 239, "Operation": "CC", "Progress%": 41, "Status": "In progress", "Estimated Time Left": "2 Days"}]})  # fmt: skip
WHOLE = {**ANSWERS, "/c0 show patrolread": rows(PATROL), "/c0 show cc": rows(CHECK), **RATE,
         "/c0/vall show cc": OPERATIONS, "/c0/vall show bgi": OPERATIONS}  # fmt: skip


def storcli(replies):
    """The stand-in's script: its answers, and the log a real one leaves where it runs."""
    said = {f"{words} J": reply if isinstance(reply, (str, tuple)) else json.dumps(reply, ensure_ascii=False)
            for words, reply in replies.items()}  # fmt: skip
    return "echo ran >>storcli.log\n" + by_arguments(said)


def edited(edit, words="/call show all", replies=WHOLE):
    """REPLIES with the Response Data of the answer to WORDS changed by EDIT."""
    changed = copy.deepcopy(replies)
    edit(changed[words]["Controllers"][0]["Response Data"])
    return changed


def cases():
    out = []

    def plain(name, args, files, env=None):
        given = {**answers(storcli=storcli(ANSWERS)), **files}
        out.append(Case(name, "raid_metrics", args, {**ENV, **(env or {})}, given, fakes="devices"))

    def add(name, replies=WHOLE, keys=None, files=None, env=None):
        given = {**config(**{**CONFIG, **(keys or {})}), **answers(storcli=storcli(replies)), **(files or {})}
        plain(name, ("config.json",), given, env)

    for args in ((), ("-h",), ("config.json", "x"), ("--config",)):
        plain(f"arguments {args}", args, config(**CONFIG))
    broken_configs(plain, ("config.json",), CONFIG, {
        "days as a text": {"patrol_read_days": "30"}, "days as a flag": {"patrol_read_days": True}, "protection as a number": {"cache_protection": 1},
        "a state no text": {"state": 1}, "an empty state": {"state": ""}, "no storcli there": {"storcli": "/nonexistent/storcli64"},
        "a storcli that is a directory": {"storcli": "./answers"}, "an unwritable textfile": {"textfile": "/proc/raid.prom"},
        "a textfile in no directory": {"textfile": "none/raid.prom"}, "a state that cannot be": {"state": "config.json/state"},
        "a state that is a directory": {"state": "answers"}, "a state in a new directory": {"state": "a/b/state.json"},
    }, written=("storcli", "textfile"))  # fmt: skip
    for name, lines in failing_writes("raid.prom", "s.json"):
        given = {**config(**CONFIG, state="s.json"), **answers(storcli=storcli(WHOLE))}
        out.append(Case(name, "raid_metrics", ("config.json",), ENV, given, fakes="devices", host=lines))
    add("as captured", ANSWERS)
    add("whole")
    add("none answers", {})
    add("no controller", {"/call show all": {"Controllers": []}})
    for name, text in {"null controllers": '{"Controllers": null}', "no controllers": "{}", "nothing": "", "cut": '{"Controllers": [{"Comm',
                       "words": (3, "Controller not found", "no such device\nat all"),
                       "Korean words": (1, "제어기 없음", "제어기가 응답하지 않습니다 " * 20)}.items():  # fmt: skip
        add(f"answers {name}", {"/call show all": text})
        add(f"a part answers {name}", {**WHOLE, "/c0/vall show all": text})
        add(f"the module answers {name}", {**WHOLE, "/c0/cv show all": text})
    for words in WHOLE:
        add(f"without {words}", {k: v for k, v in WHOLE.items() if k != words})
        add(f"refused {words}", {**WHOLE, words: failed("un-supported command, 지원 안 함")})
        add(f"nothing in {words}", {**WHOLE, words: ok({})})
    several = copy.deepcopy(WHOLE["/call show all"])
    several["Controllers"] += ok(copy.deepcopy(several["Controllers"][0]["Response Data"]), 1)["Controllers"]
    add(
        "two controllers",
        {
            **WHOLE,
            "/call show all": several,
            "/c1/bbu show all": ok({"BBU_Info": []}),
            "/c1 show cc": rows({**CHECK, "CC Current State": "Active"}),
        },
    )
    broken = copy.deepcopy(several)
    broken["Controllers"][1] = failed("lost", 1)["Controllers"][0]
    add("a second controller that fails", {**WHOLE, "/call show all": broken})
    bare = {
        "Controllers": [
            {
                "Command Status": {
                    "Controller": 0,
                    "Status": "Failure",
                    "Description": "Controller 0 not found",
                }
            }
        ]
    }
    add("a failure without details", {**WHOLE, "/call show all": bare})
    add("a controller without a status", {**WHOLE, "/call show all": {"Controllers": [{}]}})
    hw = "Current Size of FW Cache (MB)"
    edits = {
        "a sick controller": lambda d: d.update(Status={"Controller Status": "Needs Attention"}), "no status": lambda d: d.pop("Status"),
        "an older spelling": lambda d: d.update(HwCfg={"ROC temperature(Degree Celcius)": "61C (141.80 F)", hw: "1024.5"}),
        "a cold one": lambda d: d.update(HwCfg={"ROC temperature(Degree Celsius)": -3.25, hw: "none"}), "no HwCfg": lambda d: d.pop("HwCfg"),
        "nulls": lambda d: d.update(Basics=None, Version=None, HwCfg=None), "no lists": lambda d: [d.pop("VD LIST"), d.pop("PD LIST")],
        "empty lists": lambda d: d.update({"VD LIST": [], "PD LIST": None}), "a degraded array": lambda d: d["VD LIST"][1].update(State="Dgrd"),
        "a drive with an enclosure": lambda d: d["PD LIST"].append({"EID:Slt": "252:1 ", "State": "Rbld", "DG": "-", "Med": "HDD", "Model": "  W 가\"\\ "}),
        "drives out of the array": lambda d: d["PD LIST"].extend({"EID:Slt": f"252:{n}", "State": s, "DG": n} for n, s in enumerate(("Offln", "UBad", "Failed", "UBUnsp", "UGood", "GHS", "JBOD"))),
        "a drive without a slot": lambda d: d["PD LIST"].append({"State": "Onln"}), "a drive of nothing": lambda d: d["PD LIST"].append({}),
        "a slot of a number": lambda d: d["PD LIST"].append({"EID:Slt": 7, "Model": 860, "DG": None}),
        "a drive twice": lambda d: d["PD LIST"].append({"EID:Slt": ":8", "State": "Offln", "DG": 1, "Med": "SSD", "Model": "X"}),
        "a volume without a group": lambda d: d["VD LIST"].append({"DG/VD": "240", "Cache": "NRAWBC"}), "a volume of nothing": lambda d: d["VD LIST"].append({}),
        "model of quotes": lambda d: d["Basics"].update(Model='a"b\\c\nd'), "firmware of a number": lambda d: d["Version"].update({"Firmware Version": 5.1}),
    }  # fmt: skip
    for name, edit in edits.items():
        add(name, edited(edit))
    for policy in ("Enabled", "Disabled", "Disk's Default", "", None, "enabled", 1):
        for media, group in (
            ("HDD", 1),
            ("HDD", "1"),
            ("SSD", 1),
            ("HDD", 0),
            ("HDD", None),
            ("HDD", "-"),
            (None, 1),
        ):
            disks = [
                {"EID:Slt": ":3", "State": "Onln", "DG": group, "Med": media},
                {"EID:Slt": ":4", "Med": "HDD"},
            ]
            volumes = [{"DG/VD": "1/7", "State": "Optl", "Cache": "RWTD"}, {"State": "Optl"}, {"DG/VD": None}]
            data = {"VD LIST": volumes, "PD LIST": disks}
            seven = ok(
                {
                    "VD7 Properties": {"Disk Cache Policy": policy},
                    "VD Properties": {"Disk Cache Policy": policy},
                }
            )
            add(
                f"disk cache {policy!r} of {media} in group {group!r}",
                {**WHOLE, "/call show all": ok(data), "/c0/vall show all": seven},
            )
    for cache in (
        "RWBD",
        "RAWBC",
        "NRWTD",
        "RWTC",
        "WB",
        "WT ",
        "AWBD",
        "RWT",
        "XX",
        "",
        None,
        "RWTDX",
        "nrwbd",
    ):
        add(f"a cache of {cache!r}", edited(lambda d, cache=cache: d["VD LIST"][0].update(Cache=cache)))
    properties = "/c0/vall show all"
    add("a volume's device missing", edited(lambda d: d["VD238 Properties"].pop("OS Drive Name"), properties))
    add("a volume's properties no map", edited(lambda d: d.update({"VD238 Properties": [1]}), properties))
    add(
        "names like a volume's",
        edited(
            lambda d: d.update({"VD Properties": {}, "VD238 Properties ": {}, "xVD1 Properties": {}}),
            properties,
        ),
    )
    drives = {
        "Drive /c0/e252/s1 - Detailed Information": {"Drive /c0/e252/s1 State": {"Media Error Count": "12", "Other Error Count": None,
                                                     "Predictive Failure Count": 2.7, "S.M.A.R.T alert flagged by drive": "YES"}},
        "Drive /c0/s8 - Detailed Information": {"a State": 5, "b State": {"Media Error Count": " 4 errors", "S.M.A.R.T alert flagged by drive": None}},
        "Drive /c0/s0": {}, "Drive /c0/s0 - Detailed Information": [], "Drive /cx/s0 - Detailed Information": {},
    }  # fmt: skip
    with_drive = edited(edits["a drive with an enclosure"])
    add("drives in enclosures", {**with_drive, "/c0/eall/sall show all": ok(drives)})
    add(
        "drives in one answer",
        {**with_drive, "/c0/eall/sall show all": ok(drives), "/c0/sall show all": failed("none")},
    )
    silent = {f"/c0{below}/sall show all": failed("none") for below in ("/eall", "")}
    add("drives none of which is told of", {**with_drive, **silent})
    add("drives told of in words nobody knows", {**with_drive, **silent, "/c0/sall show all": ok({"Disk 1": {"State": {"Media Error Count": 3}}})})  # fmt: skip
    add("a drive told of without a count", {**with_drive, **silent, "/c0/sall show all": ok({"Drive /c0/s8 - Detailed Information": {}})})  # fmt: skip
    add("no drive, and none told of", {**edited(edits["no lists"]), **silent})
    for state in (
        "Active 0",
        "Active 12",
        "Active  3",
        "Active",
        "active 3",
        "Paused",
        "Paused 4 ",
        "Unknown",
        "",
        None,
        5,
    ):
        add(
            f"a patrol read {state!r}",
            {**WHOLE, "/c0 show patrolread": rows({**PATROL, "PR Current State": state})},
        )
        add(f"a check {state!r}", {**WHOLE, "/c0 show cc": rows({**CHECK, "CC Current State": state})})
    for date in ("12/12/2026, 03:00:00", "2/3/2027, 4:5:6", " 01/31/2027, 23:59:59 ", "02/30/2027, 00:00:00", "13/01/2026, 00:00:00", "12/12/26, 03:00:00",
                 "12/12/2026 03:00:00", "12/12/2026,   03:00:00", "12/12/2026,03:00:00", "12/12/2026, 24:00:00", "12/12/2026, 03:00:60", "12/12/2026, 03:00:61",
                 "12/12/2026, 03:00:00 AM", "Not scheduled", "", None, "1/1/1970, 0:0:0", "12/31/9998, 23:59:59", "112/2026, 1:2:3", "1/123/2026, 1:2:3"):  # fmt: skip
        for zone in ("Asia/Seoul", "America/New_York", "UTC"):
            add(
                f"next at {date!r} in {zone}",
                {**WHOLE, "/c0 show patrolread": rows({**PATROL, "PR Next Start time": date})},
                env={"TZ": zone},
            )
    for date in ("03/14/2027, 02:30:00", "11/07/2027, 01:30:00", "03/14/2027, 03:00:00"):
        add(
            f"next at {date} where clocks change",
            {**WHOLE, "/c0 show patrolread": rows({**PATROL, "PR Next Start time": date})},
            env={"TZ": "America/New_York"},
        )
    for value in ("86", 86, "0", "-1", "1.9", "168 hours", "hours", None, " 7", "1e3", "٣", True):
        add(
            f"figures of {value!r}",
            {
                **WHOLE,
                "/c0 show patrolread": rows(
                    {**PATROL, "PR iterations completed": value, "PR Execution Delay": value}
                ),
            },
        )
    for mode in ("Manual", "Disabled", None, 3, 'a"b', "가"):
        add(f"a mode of {mode!r}", {**WHOLE, "/c0 show cc": rows({**CHECK, "CC Operation Mode": mode})})
    odd = {
        "Controller Properties": [
            {"Value": 1},
            "x",
            None,
            {"Ctrl_Prop": "PR Mode"},
            {"Ctrl_Prop": "PR Mode", "Value": "Auto"},
        ]
    }
    add("odd properties", {**WHOLE, "/c0 show patrolread": ok(odd)})
    for shown in (
        {"Patrol Read Rate": "30%", "Other rate": 5},
        {"Patrol Read Rate": "x", "PRrate": 5.5},
        {"Something Else": 7},
        {"RATE": -1},
        {},
    ):
        add(f"rates {shown}", {**WHOLE, "/c0 show prrate": rows(shown)})
    for progress in ("-", 41, "41", 0, 100, "99.5%", None, 33, 7, 1 / 3):
        add(
            f"a progress of {progress!r}",
            edited(
                lambda d, p=progress: d["VD Operation Status"][0].update({"Progress%": p}),
                "/c0/vall show bgi",
            ),
        )
    for status in ("In progress", "in Progress 3", "Not in progress", "", None, 3, "Paused"):
        add(
            f"an operation {status!r}",
            edited(lambda d, s=status: d["VD Operation Status"][1].update(Status=s), "/c0/vall show cc"),
        )
    for found in (None, [], {}, "x", [{"Operation": "CC"}], [1], [{"VD": None}], [{"VD": "가"}]):
        add(f"operations {found!r}", {**WHOLE, "/c0/vall show cc": ok({"VD Operation Status": found})})
    for declared in ({"cache_protection": False}, {"cache_protection": True, "patrol_read_days": 30, "consistency_check_days": 0},
                     {"patrol_read_days": 0.5, "consistency_check_days": 35.0000001}, {"patrol_read_days": -1}, {"patrol_read_days": 1e-9}):  # fmt: skip
        add(f"declared {declared}", keys=declared)
    states = {
        "none yet": None, "the same": {"0/patrol_read": {"at": 1700000000, "count": 86}}, "a run since": {"0/patrol_read": {"at": 1700000000, "count": 85}, "0/consistency_check": {"at": 5, "count": 0}},
        "a count that fell": {"0/patrol_read": {"at": 1700000000, "count": 900}}, "of another controller": {"9/patrol_read": {"at": 1, "count": 1, "가": [1.5, None]}},
        "without a count": {"0/patrol_read": {"at": 1700000000}}, "a count of null": {"0/patrol_read": {"at": 1700000000, "count": None}},
        "a list": [1], "damaged": "{", "empty": "", "a float count": {"0/patrol_read": {"at": 7, "count": 86.0}},
    }  # fmt: skip
    add("a state that cannot be read", keys={"state": "state/s.json"}, files={"state/s.json": unreadable})
    for name, state in states.items():
        files = (
            {} if state is None else {"state/s.json": state if isinstance(state, str) else json.dumps(state)}
        )
        add(f"a state {name}", keys={"state": "state/s.json"}, files=files)
        quiet = {k: v for k, v in PATROL.items() if k != "PR iterations completed"}
        add(
            f"a state {name}, no count now",
            {**WHOLE, "/c0 show patrolread": rows(quiet)},
            {"state": "state/s.json"},
            files,
        )
        silent = {k: v for k, v in quiet.items() if k != "PR Current State"}
        add(
            f"a state {name}, neither now",
            {**WHOLE, "/c0 show patrolread": rows(silent)},
            {"state": "state/s.json"},
            files,
        )
    add("another day", env={"JUDGE_NOW": str(NOW + 12345)}, keys={"state": "s.json"})
    for seed in range(60):
        add(f"made up {seed}", *made_up(random.Random(seed)))
    return out


def made_up(r):
    """A host of controllers nobody has, and what is declared of them."""

    def some(*values):
        return r.choice(values)

    replies, shown = {}, []
    for cid in range(r.randint(1, 3)):
        volumes = [{"DG/VD": f"{r.randint(0, 3)}/{n}", "TYPE": some("RAID1", "RAID6", ""), "State": some("Optl", "Dgrd", "Pdgd", "OfLn"),
                    "Cache": some("RWTD", "NRWBD", "RAWBC", "-", "")} for n in r.sample(range(240), r.randint(0, 5))]  # fmt: skip
        slots = [f"{some('', 252, 64)}:{n}" for n in r.sample(range(24), r.randint(0, 9))]
        drives = [{"EID:Slt": s, "State": some("Onln", "Onln", "Rbld", "Offln", "UBad", "UGood"), "DG": some(0, 1, "-"), "Med": some("SSD", "HDD"),
                   "Model": some("ST8000NM", " MZ7L3 ", "모델")} for s in slots]  # fmt: skip
        data = {"Basics": {"Model": some("SAS 3908", "PERC H755", "")}, "Version": {"Firmware Version": "5.2"},
                "Status": {"Controller Status": some("Optimal", "Degraded")}, "HwCfg": {"ROC temperature(Degree Celsius)": r.randint(20, 90)},
                "VD LIST": volumes, "PD LIST": drives}  # fmt: skip
        shown += ok(data, cid)["Controllers"]
        details = {}
        for s in slots:
            enclosure, _, n = s.partition(":")
            drive = f"Drive /c{cid}" + (f"/e{enclosure}" if enclosure else "") + f"/s{n}"
            details[f"{drive} - Detailed Information"] = {f"{drive} State": {
                "Media Error Count": r.randint(0, 9), "Other Error Count": some(0, "3"), "S.M.A.R.T alert flagged by drive": some("Yes", "No")}}  # fmt: skip
        parts = {
            "vall show all": ok({f"VD{v['DG/VD'].split('/')[1]} Properties": {"Write Cache(initial setting)": some("WriteBack", "WriteThrough"), "OS Drive Name": "/dev/sdx", **some({}, {"Disk Cache Policy": some("Enabled", "Disabled", "Disk's Default", "")})} for v in volumes}),
            "eall/sall show all": ok(details), "sall show all": some(ok(details), failed("none")), "cv show all": some(ok({}), failed("absent"), "no"), "bbu show all": some(ok({}), failed("absent"), "no"),
            "vall show cc": some(OPERATIONS, ok({})), "vall show bgi": some(OPERATIONS, "x"),
        }  # fmt: skip
        for words, reply in parts.items():
            replies[f"/c{cid}/{words}"] = reply
        replies[f"/c{cid} show patrolread"] = rows(
            {
                **PATROL,
                "PR Current State": some("Active 3", "Stopped", "Paused"),
                "PR iterations completed": str(r.randint(0, 99)),
            }
        )
        replies[f"/c{cid} show cc"] = rows({**CHECK, "CC Current State": some("Active", "Stopped")})
        replies[f"/c{cid} show prrate"] = rows({"Patrol Read Rate": f"{r.randint(0, 100)}%"})
    keys = {
        "patrol_read_days": some(0, 7, 30.5),
        "cache_protection": some(True, False),
        **some({}, {"state": "s.json"}),
    }
    return {**replies, "/call show all": {"Controllers": shown}}, keys


BREAKS = [
    ("raid_metrics", 'if pd.get("Med") == "HDD"', "if True"),
    ("raid_metrics", "1 if drives and dg in spinning", "1 if dg in spinning"),
    ("raid_metrics", 'int(state == "Optimal")', 'int(state != "Failed")'),
    ("raid_metrics", 'FAILED = {"Offln", "UBad", "Failed", "UBUnsp"}', 'FAILED = {"Offln", "UBad", "Failed"}'),
    ("raid_metrics", "if any(present.values()) or len(present) == 2:", "if True:"),
    ("raid_metrics", 'int(str(state).startswith("Active"))', 'int(str(state).title().startswith("Active"))'),
    ("raid_metrics", "= progress / 100", "= progress"),
    ("raid_metrics", "return found[0] if len(found) == 1 else None", "return found[0] if found else None"),
    ("raid_metrics", 'completed != was.get("count")', 'completed > (was.get("count") or 0)'),
    ("raid_metrics", '"%m/%d/%Y, %H:%M:%S"', '"%d/%m/%Y, %H:%M:%S"'),
    ("raid_metrics", "int(cache * 2**20)", "int(cache) * 2**20"),
    ("raid_metrics", '("raid_pd_other_errors", "Other Error Count")', '("raid_pd_other_errors", "Media Error Count")'),
    ("raid_metrics", "int(days * 86400)", "int(days) * 86400"),
    ("raid_metrics", "if smart is not None:", 'if smart == "No":'),
    ("raid_metrics", "sort_keys=True", "sort_keys=False"),
    ("raid_metrics", 'if data.get("PD LIST") and not details:', "if not details:"),
    ("raid_metrics", 'and not details:', "and details:"),
    ("storcli", "cwd=cwd", "cwd=None"),
    ("storcli", 'r"(NR|R)?(AWB|WB|WT)(C|D)?"', 'r"(NR|R)?(WB|WT)(C|D)?"'),
    ("storcli", 'error or status.get("Description", "")', 'status.get("Description", "")'),
    ("storcli", "done.stderr.strip()[:200]", "done.stderr.strip()"),
]  # fmt: skip
