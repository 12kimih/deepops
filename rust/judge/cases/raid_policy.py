"""raid_policy: declared policies and schedules against controllers in every state."""

import copy
import itertools
import json
import random

from cases.raid_metrics import edited, rows
from devices import ENV, answers, broken_configs, by_arguments, config
from fake_storcli import ANSWERS, SHOW_ALL, VALL, failed, ok
from judge import NOW, Case

SET = {"Controllers": [{"Command Status": {"Controller": 0, "Status": "Success", "Description": "VD is currently operating in WT mode.\n",
                                           "Detailed Status": [{"VD": 0, "Property": "wrCache", "Value": "WB", "Status": "Success", "ErrCd": 0, "ErrMsg": "-"}]}}]}  # fmt: skip
CONFIG = {"storcli": "storcli", "vd": {"write": "WB"}}
PATROL = {
    "PR Mode": "Auto",
    "PR Execution Delay": "168 hours",
    "PR Next Start time": "12/28/2026, 03:00:00",
    "PR Current State": "Stopped",
}
CHECK = {"CC Operation Mode": "Sequential", "CC Execution Delay": "168", "CC Current State": "Stopped"}
QUIET = ok(
    {
        "VD Operation Status": [
            {"VD": 238, "Status": "Not in progress"},
            {"VD": 239, "Status": "Not in progress"},
        ]
    }
)
RUNS = ok(
    {"VD Operation Status": [{"VD": 238, "Status": "Not in progress"}, {"VD": 239, "Status": "In progress"}]}
)
WHOLE = {**ANSWERS, "/c0 show patrolread": rows(PATROL), "/call show patrolread": rows(PATROL), "/c0 show cc": rows(CHECK), "/c0/vall show cc": QUIET,
         "/c0 show prrate": rows({"Patrol Read Rate": "30%"}), "/c0 show ccrate": rows({"CC Rate": "30%"})}  # fmt: skip
NO_MONTH = ("config starts of 2026/13", "config starts of 2026/00", "config starts of 0000")
ON = {"patrol_read": {"mode": "auto", "delay_hours": 168, "start": "2026/12/28 03", "rate": 30},
      "consistency_check": {"mode": "seq", "delay_hours": 168, "start": "2026/12/31 03", "rate": 30}}  # fmt: skip


def written_back(vall=VALL, word="WriteBack"):
    """VALL with every drive set to write as WORD says."""
    changed = copy.deepcopy(vall)
    for name, properties in changed["Controllers"][0]["Response Data"].items():
        if name.endswith("Properties"):
            properties["Write Cache(initial setting)"] = word
    return changed


def patrol(state, mode="Auto"):
    return rows({**PATROL, "PR Current State": state, "PR Mode": mode})


def storcli(replies):
    def text(reply):
        return reply if isinstance(reply, (str, tuple)) else json.dumps(reply, ensure_ascii=False)

    said = {
        f"{words} J": [text(r) for r in reply] if isinstance(reply, list) else text(reply)
        for words, reply in replies.items()
    }
    return "echo ran >>storcli.log\n" + by_arguments(said)


def cases():
    out = []

    def plain(name, args, files, replies=WHOLE, uncaught=""):
        # A start of no month is refused by the calendar, not by the config's check.
        uncaught = uncaught or ("raid-policy" if name.startswith(NO_MONTH) else "")
        given = {**answers(storcli=storcli(replies)), "now": f"{NOW}\n", **files}
        # The waits between two looks at a patrol read pass at once.
        env = {**ENV, "JUDGE_NOW": "{dir}/now"}
        out.append(Case(name, "raid_policy", args, env, given, fakes="devices", uncaught=uncaught))

    def add(name, action="check", keys=None, replies=WHOLE, **kw):
        plain(
            f"{action}: {name}", (action, "config.json"), config(**{**CONFIG, **(keys or {})}), replies, **kw
        )

    for args in (
        (),
        ("-h",),
        ("check",),
        ("show", "config.json"),
        ("check", "config.json", "x"),
        ("config.json", "check"),
    ):
        plain(f"arguments {args}", args, config(**CONFIG))
    checks = {
        "an unknown setting": {"vd": {"strip": "256"}}, "always write back": {"vd": {"write": "AWB"}}, "always write back for one": {"vds": {"239": {"write": "AWB"}}},
        "a wrong value": {"vd": {"disk_cache": "maybe"}}, "a value of true": {"vd": {"disk_cache": True}}, "a value of null": {"vd": {"read": None}},
        "a value of a number": {"vd": {"io": 1.5}}, "a drive's settings a list": {"vds": {"239": ["write"]}}, "a drive's settings a text": {"vds": {"/dev/sdb": "WB"}},
        "a wrong value for a drive in Korean": {"vds": {"가": {"write": "쓰기's"}}}, "vds a list": {"vds": []}, "a rate_max of a text": {"rate_max": "30"}, "a flag of a text": {"one_at_a_time": "yes"},
        "a gap of a flag": {"gap_hours": True}, "a patrol read of a text": {"patrol_read": "auto"},
    }  # fmt: skip
    for name, change in {
        "an unknown key": {"when": 1, "how": 2}, "an unknown mode": {"mode": "sometimes"}, "a mode of null": {"mode": None}, "a mode of the other": {"mode": "conc"}, "a delay of 0": {"delay_hours": 0},
        "a delay of a fraction": {"delay_hours": 1.5}, "a delay of true": {"delay_hours": True}, "a delay of null": {"delay_hours": None}, "a start of a day": {"start": "2026/12/28"},
        "a start of a number": {"start": 20261228}, "a start with more": {"start": "2026/12/28 03:00"}, "a start of null": {"start": None}, "a rate of 0": {"rate": 0}, "a rate past the most": {"rate": 31},
        "a rate of true": {"rate": True}, "a rate of null": {"rate": None}, "a rate of a text": {"rate": "30"},
    }.items():  # fmt: skip
        checks[f"a patrol read with {name}"] = {"patrol_read": {**ON["patrol_read"], **change}}
    for key in ON["consistency_check"]:
        left = {k: v for k, v in ON["consistency_check"].items() if k != key}
        checks[f"a check without {key}"] = {"consistency_check": left}
    checks["an empty check"] = {"consistency_check": {}}
    checks["a higher most"] = {**ON, "rate_max": 5}
    for start in (
        "2026/12/31 03",
        "2026/12/28 03",
        "2026/12/30 03",
        "2026/12/31 02",
        "2027/01/01 03",
        "2027/01/01 04",
        "2026/12/21 03",
        "2020/02/29 23",
        "2026/13/45 77",
        "0001/01/01 00",
        "0000/01/01 00",
        "2026/00/10 05",
    ):
        checks[f"starts of {start}"] = {
            **ON,
            "consistency_check": {**ON["consistency_check"], "start": start},
        }
    checks["periods that differ"] = {
        **ON,
        "consistency_check": {**ON["consistency_check"], "delay_hours": 336},
    }
    checks["a gap of the whole period"] = {**ON, "gap_hours": 100}
    checks["no gap"] = {
        **ON,
        "gap_hours": 0,
        "consistency_check": {**ON["consistency_check"], "start": "2026/12/28 03"},
    }
    checks["off beside another period"] = {
        "patrol_read": {"mode": "off"},
        "consistency_check": {**ON["consistency_check"], "delay_hours": 99},
    }
    broken_configs(plain, ("check", "config.json"), CONFIG, checks, written=("storcli",))
    for action in ("check", "apply", "one-check", "release", "released"):
        own = {"one_at_a_time": True}
        add("no storcli", action, {"storcli": "/nonexistent/storcli64", **own})
        add("nothing answered", action, own, {})
        for words in WHOLE:
            add(f"without {words}", action, {**ON, **own}, {k: v for k, v in WHOLE.items() if k != words})
            add(
                f"refused {words}",
                action,
                {**ON, **own},
                {**WHOLE, words: failed("not supported, 지원 안 함")},
            )
            add(f"nothing in {words}", action, {**ON, **own}, {**WHOLE, words: ok({})})
            add(f"no controller for {words}", action, {**ON, **own}, {**WHOLE, words: {"Controllers": []}})
    policy_cases(add)
    schedule_cases(add)
    patrol_cases(add)
    for seed in range(80):
        made_up(add, seed, random.Random(seed))
    return out


def policy_cases(add):
    """The virtual drives' settings: what differs, what a set changes and what it does not."""
    every = {"write": "WB", "read": "RA", "io": "direct", "disk_cache": "off"}
    sets = {
        f"/c0/v{vd} set {what}": SET
        for vd in (238, 239)
        for what in (
            "wrcache=WB",
            "wrcache=WT",
            "rdcache=NoRA",
            "iopolicy=Cached",
            "iopolicy=Direct",
            "pdcache=On",
            "pdcache=Off",
            "pdcache=Default",
            "rdcache=RA",
        )
    }
    held = {**WHOLE, "/c0/vall show all": written_back()}
    for action in ("check", "apply"):
        add("as created", action, replies={**WHOLE, **sets})
        add("all settings", action, {"vd": every}, {**WHOLE, **sets})
        add(
            "other settings",
            action,
            {"vd": {"write": "WT", "read": "NoRA", "io": "cached", "disk_cache": "default"}},
            {**WHOLE, **sets},
        )
        add("held", action, replies=held)
        add("nothing declared", action, {"vd": {}})
        add(
            "a set that holds", action, replies={**WHOLE, **sets, "/c0/vall show all": [VALL, written_back()]}
        )
        add(
            "a set that is refused",
            action,
            replies={**WHOLE, **sets, "/c0/v239 set wrcache=WB": failed("busy")},
        )
        add("a set without an answer", action)
        add(
            "by device and by number",
            action,
            {"vds": {"/dev/sdb": {"disk_cache": "off"}, "238": {"disk_cache": "on", "write": "WT"}}},
            {**held, **sets},
        )
        add("a drive named twice", action, {"vds": {"/dev/sdb": {"write": "WT"}, "239": {"write": "WB"}}})
        add("a drive that is not there", action, {"vds": {"/dev/sdz": {"write": "WT"}, "7": {}, "239": {}}})
        for cache in ("RAWBC", "NRWBD", "RWTC", "?", None):
            add(
                f"a cache of {cache}",
                action,
                {"vd": every},
                {**edited(lambda d, c=cache: d["VD LIST"][0].update(Cache=c), replies=held), **sets},
            )
        for word in ("Always Write Back", "write-back", "WRITE THROUGH", "Unknown", "", None, 5):
            add(
                f"set to {word!r}",
                action,
                replies={**WHOLE, **sets, "/c0/vall show all": written_back(word=word)},
            )
        for cache in ("Disabled", "Disk's Default", "Default", "Enabled", "other", None):
            vall = edited(
                lambda d, c=cache: d["VD238 Properties"].update({"Disk Cache Policy": c}),
                "/c0/vall show all",
                {**WHOLE},
            )
            add(f"a disk cache of {cache}", action, {"vd": {"disk_cache": "default"}}, {**vall, **sets})
        odd = edited(
            lambda d: d.update({"VD LIST": [{"DG/VD": "0"}, {}, {"DG/VD": "1/238", "Cache": "RWBD"}]})
        )
        add("odd volumes", action, {"vds": {"238": {"read": "RA"}}}, {**odd, **sets})
        add("no volumes", action, replies=edited(lambda d: d.update({"VD LIST": None})))
        two = copy.deepcopy(SHOW_ALL)
        two["Controllers"] += ok(copy.deepcopy(two["Controllers"][0]["Response Data"]), 1)["Controllers"]
        both = {**WHOLE, **sets, "/call show all": two, "/c1/vall show all": written_back(), "/c1 show patrolread": rows({**PATROL, "PR Mode": "Manual"}), "/c1 show cc": rows(CHECK),
                "/c1 show prrate": rows({"Patrol Read Rate": "5%"}), "/c1 show ccrate": rows({"CC Rate": "30%"})}  # fmt: skip
        add("two controllers", action, ON, both)


def schedule_cases(add):
    """The background checks' schedules and rates."""
    sets = {"/c0 set patrolread=off": SET, "/c0 set patrolread=on mode=auto": SET, "/c0 set patrolread=on mode=manual": SET, "/c0 set patrolread delay=168": SET, "/c0 set patrolread starttime=2026/12/28 03": SET,
            "/c0 set cc=off": SET, "/c0 set cc=seq delay=168 starttime=2026/12/31 03": SET, "/c0 set prrate=30": SET, "/c0 set ccrate=30": SET, "/c0 set prrate=5": SET, "/c0 set ccrate=5": SET}  # fmt: skip
    held = {**WHOLE, "/c0/vall show all": written_back(), **sets}
    for action in ("check", "apply"):
        add("schedules held", action, ON, held)
        add(
            "both off",
            action,
            {
                "patrol_read": {"mode": "off", "delay_hours": 5, "start": "2026/12/28 03"},
                "consistency_check": {"mode": "off", "rate": 5},
            },
            held,
        )
        add("rates alone", action, {"patrol_read": {"rate": 5}, "consistency_check": {"rate": 30}}, held)
        add("a start alone", action, {"patrol_read": {"start": "2026/12/28 03"}}, held)
        add("a period of null", action, {"patrol_read": {**ON["patrol_read"], "delay_hours": None}}, held)
        period = {"consistency_check": {"delay_hours": 24}}
        add("a period alone", action, period, held, uncaught="raid-policy" if action == "apply" else "")
        add(
            "a mode refused",
            action,
            {"consistency_check": {"mode": "off"}},
            {**held, "/c0 set cc=off": failed("busy")},
        )
        for mode in ("Auto", "Manual", "Disable", "Disabled", "disabled ", "Off", "Something", "", None, 3):
            replies = {**held, "/c0 show patrolread": [rows({**PATROL, "PR Mode": mode}), rows(PATROL)]}
            add(f"a patrol read's mode of {mode!r}", action, ON, replies)
        for mode in ("Concurrent", "Sequential", "Disable", "conc"):
            add(
                f"a check's mode of {mode!r}",
                action,
                ON,
                {**held, "/c0 show cc": rows({**CHECK, "CC Operation Mode": mode})},
            )
        for delay in ("336 hours", "168.9", 24, "", None, "never"):
            add(
                f"a delay of {delay!r}",
                action,
                ON,
                {**held, "/c0 show cc": rows({**CHECK, "CC Execution Delay": delay})},
            )
        for rate in (
            {"Patrol Read Rate": "5%"},
            {"Patrol Read Rate": "30.7%"},
            {"rate": "x"},
            {"a rate": 1, "b rate": 2},
            {},
        ):
            add(f"rates {rate}", action, ON, {**held, "/c0 show prrate": rows(rate)})


def patrol_cases(add):
    """One background check at a time: what runs, what is paused, what cannot be read."""
    own = {"one_at_a_time": True}
    verbs = {"/c0 pause patrolread": SET, "/c0 resume patrolread": SET}
    states = ("Active 0", "Active 12", "Paused", "Stopped", "Ready", "Aborted", "Unknown", "", None, "ACTIVE")
    for state, checks, mode in itertools.product(states, (QUIET, RUNS), ("Auto", "Disable")):
        after = "Paused" if str(state).lower().startswith("active") else "Active 1"
        replies = {
            **WHOLE,
            **verbs,
            "/c0 show patrolread": [patrol(state, mode), patrol(after, mode)],
            "/c0/vall show cc": checks,
        }
        for action in ("one-check", "release", "released"):
            add(
                f"{state!r}, {'a check runs' if checks is RUNS else 'none runs'}, {mode}",
                action,
                own,
                replies,
            )
    add("not declared", "one-check")
    active = {
        **WHOLE,
        **verbs,
        "/c0 show patrolread": [patrol("Active 0"), patrol("Paused")],
        "/c0/vall show cc": RUNS,
    }
    add("a mode nobody knows", "one-check", own, {**active, "/c0 show patrolread": patrol("Active", "x")})
    add("a pause refused", "one-check", own, {**active, "/c0 pause patrolread": failed("not now")})
    for state in ("Active", "active 3", "Stopped", "", None):
        add(
            f"the scheduled check is {state!r}",
            "one-check",
            own,
            {**active, "/c0 show cc": rows({**CHECK, "CC Current State": state}), "/c0/vall show cc": QUIET},
        )
    for statuses in (
        ["Paused", "not started"],
        ["suspended"],
        ["In progress"],
        ["done"],
        [None],
        ["진행 중"],
        [],
    ):
        found = ok({"VD Operation Status": [{"VD": n, "Status": s} for n, s in enumerate(statuses)]})
        add(f"statuses {statuses}", "one-check", own, {**active, "/c0/vall show cc": found})
    add(
        "a status that is not there",
        "one-check",
        own,
        {**active, "/c0/vall show cc": ok({"VD Operation Status": [{"VD": 1}]})},
    )
    several = {"Controllers": [ok({}, n)["Controllers"][0] for n in range(3)]}
    for cid, state in ((1, "Paused"), (2, "Active 1")):
        active |= {f"/c{cid} show patrolread": [patrol(state), patrol("Active 1" if state == "Paused" else "Paused")], f"/c{cid} show cc": rows(CHECK),
                   f"/c{cid}/vall show cc": RUNS if cid == 2 else QUIET, f"/c{cid} pause patrolread": SET, f"/c{cid} resume patrolread": SET}  # fmt: skip
    for action in ("one-check", "release", "released"):
        add("three controllers", action, own, {**active, "/call show patrolread": several})
    lost = copy.deepcopy(several)
    lost["Controllers"][1] = failed("lost", 1)["Controllers"][0]
    add("one controller of three lost", "release", own, {**active, "/call show patrolread": lost})
    slow = [patrol("Active 0"), patrol("Active 0"), patrol("Paused")]
    add(
        "a pause that takes a while",
        "one-check",
        own,
        {**WHOLE, **verbs, "/c0 show patrolread": slow, "/c0/vall show cc": RUNS},
    )
    add(
        "a pause that never shows",
        "one-check",
        own,
        {**WHOLE, **verbs, "/c0 show patrolread": patrol("Active 0"), "/c0/vall show cc": RUNS},
    )


def made_up(add, seed, r):
    """Declared settings and a host's own at random."""

    def some(**values):
        return {key: r.choice(options) for key, options in values.items() if r.random() < 0.6}

    settings = {
        "write": ("WB", "WT"),
        "read": ("RA", "NoRA"),
        "io": ("direct", "cached"),
        "disk_cache": ("on", "off", "default"),
    }
    vall = {f"VD{vd} Properties": {"Write Cache(initial setting)": r.choice(("WriteBack", "WriteThrough")), "Disk Cache Policy": r.choice(("Enabled", "Disabled", "Disk's Default")),
                                   "OS Drive Name": f"/dev/sd{name}"} for vd, name in ((238, "a"), (239, "b"))}  # fmt: skip
    replies = edited(
        lambda d: [v.update(Cache=r.choice(("RWTD", "NRWBD", "RAWBC", "NRWTC"))) for v in d["VD LIST"]]
    )
    patrol_read = {
        **PATROL,
        "PR Mode": r.choice(("Auto", "Manual", "Disable")),
        "PR Execution Delay": r.choice(("168 hours", "24")),
    }
    replies |= {
        "/c0/vall show all": ok(vall),
        "/c0 show patrolread": rows(patrol_read),
        "/c0 show ccrate": rows({"CC Rate": f"{r.choice((5, 30))}%"}),
    }
    keys = {
        "vd": some(**settings),
        "vds": {r.choice(("238", "/dev/sda")): some(**settings)} if r.random() < 0.6 else {},
    }
    if r.random() < 0.7:
        keys["patrol_read"] = {**ON["patrol_read"], **some(mode=("auto", "manual", "off"), rate=(5, 30))}
    if r.random() < 0.5:
        keys["consistency_check"] = {**ON["consistency_check"], **some(rate=(5, 30))}
    words = {
        "/c0 set patrolread=off",
        "/c0 set patrolread=on mode=auto",
        "/c0 set patrolread=on mode=manual",
        "/c0 set patrolread delay=168",
        "/c0 set patrolread starttime=2026/12/28 03",
    }
    words |= {f"/c0 set {name}={rate}" for name in ("prrate", "ccrate") for rate in (5, 30)}
    words |= {
        f"/c0/v{vd} set {what}"
        for vd in (238, 239)
        for what in (
            "wrcache=WB",
            "wrcache=WT",
            "rdcache=RA",
            "rdcache=NoRA",
            "iopolicy=Direct",
            "iopolicy=Cached",
            "pdcache=On",
            "pdcache=Off",
            "pdcache=Default",
        )
    }
    add(
        f"made up {seed}",
        r.choice(("check", "apply", "apply")),
        keys,
        {**WHOLE, **replies, **dict.fromkeys(sorted(words), SET)},
    )


BREAKS = [
    ("raid_policy", "if delay is not None and (not isinstance(delay, int) or isinstance(delay, bool) or delay < 1):", "if delay is not None and (not isinstance(delay, int) or isinstance(delay, bool) or delay < 0):"),
    ("raid_policy", 'not 1 <= rate <= cfg["rate_max"]', 'not 1 <= rate <= 100'),
    ("raid_policy", "if not gap <= apart <= period - gap:", "if not gap <= apart:"),
    ("raid_policy", 'cfg.setdefault("gap_hours", 72)', 'cfg.setdefault("gap_hours", 48)'),
    ("raid_policy", '"write": "AWB" if writes == "AWB" else', '"write":'),
    ("raid_policy", "if len(names) > 1:", "if len(names) > 2:"),
    ("raid_policy", 'settings = {**cfg["vd"], **(cfg["vds"][names[0]] if names else {})}', 'settings = {**(cfg["vds"][names[0]] if names else cfg["vd"])}'),
    ("raid_policy", 'if k != "start"}', "if k}"),
    ("raid_policy", 'if want.get("mode") == "off":', 'if want.get("mode") == "never":'),
    ("raid_policy", 'print(f"still {_line(*item)}", file=sys.stderr)', 'print(f"still {_line(*item)}")'),
    ("raid_policy", 'elif not checking and state == "paused" and mode != "off":', 'elif not checking and state == "paused":'),
    ("raid_policy", 'return [cid for cid, (state, mode) in seen.items() if state == "paused" and mode != "off"]', 'return [cid for cid, (state, mode) in seen.items() if state == "paused"]'),
    ("raid_policy", 'w.startswith(("in progress", "not ", "paused", "suspended"))', 'w.startswith(("in progress", "not ", "paused"))'),
    ("raid_policy", "SETTLE, LOOK = 60, 5", "SETTLE, LOOK = 0, 5"),
    ("raid_policy", 'str(state).lower().startswith("active") or any', "any"),
    ("raid_policy", 'out.append(["set", "patrolread", f"starttime={start[0]}", start[1]])', 'out.append(["set", "patrolread", f"starttime={start[0]} {start[1]}"])'),
    ("raid_policy", '"disksdefault": "default", "default": "default"', '"disksdefault": "default"'),
]  # fmt: skip
