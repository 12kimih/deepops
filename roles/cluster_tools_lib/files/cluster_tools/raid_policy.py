"""raid_policy: each Broadcom MegaRAID virtual drive set to its declared cache policy.

    raid-policy check CONFIG.json     each setting that differs, one line; exit 1 if any
    raid-policy apply CONFIG.json     sets each that differs (storcli), then checks again
    raid-policy one-check CONFIG.json pauses the patrol read while a consistency check
                                      runs, resumes it otherwise (one_at_a_time)
    raid-policy release CONFIG.json   resumes a paused patrol read, whatever else runs
    raid-policy released CONFIG.json  exit 1 while a patrol read is paused

A virtual drive keeps the policy it was created with until someone sets another by hand
(2026-12-03: master's two were created write-through and ran so for years; the owner
set write-back with storcli). CONFIG declares it instead (roles/raid_policy):

  storcli   the CLI's path
  vd        the policy of every virtual drive: any of
              write       WB or WT (storcli wrcache); AWB is refused: it writes back with
                          no CacheVault or BBU, and a power cut loses what the cache held
              read        RA or NoRA (rdcache)
              io          direct or cached (iopolicy)
              disk_cache  on, off or default: the drives' own cache (pdcache). Said for
                          every virtual drive it holds for those of hard disks: a
                          controller refuses to turn an SSD's off (storcli.spinning_groups)
            a setting left out is left as the drive has it
  vds       {VD number or OS device ("239", "/dev/sdb"): settings}, over vd for that one

and, per controller, the two background checks' schedules and rates, each left as the
controller has it while undeclared ({}):

  patrol_read        {mode: auto, manual or off, delay_hours: hours between runs,
                      start: "YYYY/MM/DD HH" of the first, rate: percent}
  consistency_check  {mode: seq (one VD at a time), conc (all at once) or off,
                      delay_hours, start, rate}
  rate_max           the highest rate either may be declared (a bound: a high rate takes
                     the drives' time from what the host reads and writes)
  gap_hours          with both declared on: they share one period and start at least
                     this many hours apart, both ways round, so a scheduled run of one
                     never starts beside the other's (each still runs as long as it takes)

  one_at_a_time      one-check may act (raid-one-check.timer runs it): starts kept apart
                     cannot keep two runs apart once one outlasts the gap

one-check acts on what runs now and keeps no state of its own. The patrol read yields: the
MegaRAID guide says it "starts only when ... no other background tasks are active", so
the overlap that happens is a check starting beside a running patrol read, and a check
reads every stripe of the redundant drives itself. It is paused, never stopped ("You
cannot resume a stopped patrol read operation"). A state not read as expected, or a
pause or resume that does not show, fails the run, and an unread state changes nothing.

The syntax is Broadcom's StorCLI 12Gb/s MegaRAID Tri-Mode guide's ("Patrol Read",
"Consistency Check"): `set patrolread=on mode=auto|manual` or `=off`, `set patrolread
delay=<hours>` and `starttime=<yyyy/mm/dd hh>`, `set cc=off|seq|conc delay=<hours>
starttime=<yyyy/mm/dd hh>`, `pause patrolread`, `resume patrolread`, `show patrolread`,
`show cc`, `/vall show cc`, and `show` and `set` of prrate and ccrate. A row read
differently than expected stops the run (CannotRun), never a guess. A start is
the schedule's anchor: set when the mode or the period changes, never compared after
(the controller moves its next start each run).

write is the policy the drive is set to: WB writes back only while the cache is
protected (a CacheVault or BBU, healthy), through otherwise, so it is safe before the
CacheVault is in (cluster_tools.storcli). read and io are what the drive does now (its
Cache column), disk_cache its property. A vds entry no drive matches is refused, so a
typo never passes as a policy held. Python 3.9 or newer, standard library only.
"""

import calendar
import re
import sys
import time
from datetime import datetime

from . import config
from .cli import run_main
from .exits import AT_RISK, CANNOT_RUN, CannotRun, NoAnswer
from .storcli import ask, cache_policy, spinning_groups, vd_properties

CONFIG_KEYS = {"storcli": str, "vd": dict}
CONFIG_OPTIONAL = {
    "vds": dict,
    "patrol_read": dict,
    "consistency_check": dict,
    "rate_max": int,
    "gap_hours": int,
    "one_at_a_time": bool,
}
# The seconds a pause or a resume may take to show, and between two looks.
SETTLE, LOOK = 60, 5
# The first words of `show patrolread`'s PR Current State, as the StorCLI guide lists them;
# its Unknown is no state to act on.
PATROL_STATES = ("ready", "active", "paused", "aborted", "stopped")
# The background checks: storcli's show word, the modes, the rows of its answer, the
# show and set words of its rate.
CHECKS = {
    "patrol_read": {"show": "patrolread", "modes": ("auto", "manual", "off"), "mode": "PR Mode",
                    "delay": "PR Execution Delay", "rate": "prrate"},
    "consistency_check": {"show": "cc", "modes": ("seq", "conc", "off"), "mode": "CC Operation Mode",
                          "delay": "CC Execution Delay", "rate": "ccrate"},
}  # fmt: skip
# storcli's mode words as this tool's.
_MODES = {"auto": "auto", "manual": "manual", "disable": "off", "disabled": "off", "off": "off",
          "concurrent": "conc", "sequential": "seq"}  # fmt: skip
START = re.compile(r"(\d{4})/(\d{2})/(\d{2}) (\d{2})")
# Each setting: its allowed values, storcli's set argument and each value's word there.
SETTINGS = {
    "write": ("wrcache", {"WB": "WB", "WT": "WT"}),
    "read": ("rdcache", {"RA": "RA", "NoRA": "NoRA"}),
    "io": ("iopolicy", {"direct": "Direct", "cached": "Cached"}),
    "disk_cache": ("pdcache", {"on": "On", "off": "Off", "default": "Default"}),
}
REFUSED = {
    (
        "write",
        "AWB",
    ): "write AWB (always write-back) keeps writing back with no CacheVault or BBU: a power cut "
    "loses what the cache held and can corrupt the filesystem. WB writes back whenever the cache is protected"
}


def _words(text):
    return re.sub(r"[^a-z]", "", str(text).lower())


# storcli's words for what a drive has, as this tool's values.
_WRITE = {"writeback": "WB", "writethrough": "WT", "alwayswriteback": "AWB"}
_DISK = {"enabled": "on", "disabled": "off", "disksdefault": "default", "default": "default"}
_READ = {"ahead": "RA", "none": "NoRA"}


def _check_settings(path, where, settings):
    if not isinstance(settings, dict):
        raise config.ConfigError(f"{path}: {where} is a map of settings")
    for name, value in settings.items():
        if name not in SETTINGS:
            raise config.ConfigError(f"{path}: {where}.{name} is no setting (one of {', '.join(SETTINGS)})")
        if (name, value) in REFUSED:
            raise config.ConfigError(f"{path}: {where}.{REFUSED[(name, value)]}")
        if value not in SETTINGS[name][1]:
            raise config.ConfigError(
                f"{path}: {where}.{name} is {value!r}, not one of {', '.join(SETTINGS[name][1])}"
            )


def _start_hours(text):
    """A start's hours since the epoch, by the calendar alone (the controller's clock);
    ValueError for one the calendar does not have."""
    given = START.fullmatch(str(text))
    if not given:
        raise ValueError(f"not a start: {text!r}")
    return calendar.timegm(datetime(*map(int, given.groups())).timetuple()) // 3600


def _check_schedules(path, cfg):
    """Each declared check's keys and values; with both on, one period, starts apart."""
    for name, rules in CHECKS.items():
        want = cfg[name]
        unknown = sorted(set(want) - {"mode", "delay_hours", "start", "rate"})
        if unknown:
            raise config.ConfigError(
                f"{path}: {name}.{unknown[0]} is no setting (mode, delay_hours, start, rate)"
            )
        if "mode" in want and want["mode"] not in rules["modes"]:
            raise config.ConfigError(
                f"{path}: {name}.mode is one of {', '.join(rules['modes'])}, not {want['mode']!r}"
            )
        delay = want.get("delay_hours", 1)
        if not isinstance(delay, int) or isinstance(delay, bool) or delay < 1:
            raise config.ConfigError(f"{path}: {name}.delay_hours is a whole number of hours, 1 or more")
        try:
            _start_hours(want.get("start", "2000/01/01 00"))
        except ValueError:
            raise config.ConfigError(
                f'{path}: {name}.start is "YYYY/MM/DD HH", not {want["start"]!r}'
            ) from None
        rate = want.get("rate", 1)
        if not isinstance(rate, int) or isinstance(rate, bool) or not 1 <= rate <= cfg["rate_max"]:
            raise config.ConfigError(
                f"{path}: {name}.rate is a percent from 1 to rate_max ({cfg['rate_max']})"
            )
        if want.get("mode", "off") != "off" and not {"delay_hours", "start"} <= set(want):
            raise config.ConfigError(f"{path}: {name} on needs its delay_hours and start")
        if "mode" not in want and {"delay_hours", "start"} & set(want):
            raise config.ConfigError(f"{path}: {name}'s delay_hours and start need its mode")
    pr, cc = cfg["patrol_read"], cfg["consistency_check"]
    if pr.get("mode", "off") != "off" and cc.get("mode", "off") != "off":
        period, gap = pr["delay_hours"], cfg["gap_hours"]
        if cc["delay_hours"] != period:
            raise config.ConfigError(f"{path}: patrol_read and consistency_check on together share one delay_hours, "
                                     "so their starts stay apart")  # fmt: skip
        apart = (_start_hours(cc["start"]) - _start_hours(pr["start"])) % period
        if not gap <= apart <= period - gap:
            raise config.ConfigError(f"{path}: the consistency check starts {apart} hours after the patrol read in a "
                                     f"{period}-hour period: keep them gap_hours ({gap}) apart both ways round")  # fmt: skip


def load_config(path):
    """The config roles/raid_policy writes (cluster_tools.config), each setting checked."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    cfg.setdefault("vds", {})
    for name in CHECKS:
        cfg.setdefault(name, {})
    cfg.setdefault("rate_max", 30)
    cfg.setdefault("gap_hours", 72)
    cfg.setdefault("one_at_a_time", False)
    _check_settings(path, "vd", cfg["vd"])
    for name, settings in cfg["vds"].items():
        _check_settings(path, f"vds[{name}]", settings)
    _check_schedules(path, cfg)
    return cfg


def drives(storcli):
    """[{"controller", "vd", "device", "spinning", "has": {setting: value}}] of every virtual
    drive; spinning: of hard disks."""
    out = []
    shown = ask(storcli, "/call", "show", "all")
    if not shown:
        raise NoAnswer("storcli found no controller")
    for cid, data, error in shown:
        if data is None:
            raise NoAnswer(f"storcli /c{cid} show all: {error}")
        props = {}
        for _, vdata, verror in ask(storcli, f"/c{cid}/vall", "show", "all"):
            if vdata is None:
                raise NoAnswer(f"storcli /c{cid}/vall show all: {verror}")
            props.update(vd_properties(vdata))
        spinning = spinning_groups(data)
        for vd in data.get("VD LIST") or []:
            group, _, num = str(vd.get("DG/VD", "")).partition("/")
            read, writes, io = cache_policy(vd.get("Cache"))
            p = props.get(num, {})
            has = {
                # The properties word an always-write-back drive as a write-back one.
                "write": "AWB" if writes == "AWB" else _WRITE.get(_words(p.get("write", "")), ""),
                "read": _READ.get(read, ""),
                "io": io,
                "disk_cache": _DISK.get(_words(p.get("disk_cache", "")), ""),
            }
            out.append({"controller": str(cid), "vd": num, "device": p.get("device", ""),
                        "spinning": group in spinning, "has": has})  # fmt: skip
    return out


def wanted(cfg, found):
    """[(drive, setting, has, wants)] of each setting of FOUND that differs from CFG."""
    matched, out = set(), []
    for d in found:
        names = [n for n in (d["vd"], d["device"]) if n and n in cfg["vds"]]
        if len(names) > 1:
            raise CannotRun(
                f"vds names /c{d['controller']}/v{d['vd']} twice ({' and '.join(names)}): keep one"
            )
        matched.update(names)
        every = {k: v for k, v in cfg["vd"].items() if k != "disk_cache" or d["spinning"]}
        settings = {**every, **(cfg["vds"][names[0]] if names else {})}
        for name, value in settings.items():
            if d["has"].get(name) != value:
                out.append((d, name, d["has"].get(name) or "unknown", value))
    unmatched = sorted(set(cfg["vds"]) - matched)
    if unmatched:
        raise CannotRun(f"vds names {', '.join(unmatched)}: no virtual drive has that number or device")
    return out


def _answer(storcli, cid, *args):
    """The Response Data of `storcli /cCID ARGS`, or CannotRun naming the command."""
    for _, data, error in ask(storcli, f"/c{cid}", *args):
        if data is None:
            raise CannotRun(f"storcli /c{cid} {' '.join(args)}: {error}")
        return data
    raise NoAnswer(f"storcli /c{cid} {' '.join(args)}: no controller answered")


def check_state(storcli, cid, name):
    """What controller CID has of check NAME: {mode, delay_hours, rate}, only what its
    declaration asks being read; a row not read as expected is CannotRun."""
    from .raid_metrics import number, properties, rate

    rules = CHECKS[name]
    shown = properties(_answer(storcli, cid, "show", rules["show"]))
    mode = _MODES.get(_words(shown.get(rules["mode"], "")))
    delay = number(shown.get(rules["delay"]))
    if mode is None or delay is None:
        raise CannotRun(f"storcli /c{cid} show {rules['show']}: {rules['mode']!r} {shown.get(rules['mode'])!r}, "
                        f"{rules['delay']!r} {shown.get(rules['delay'])!r}: not read as expected; capture its J output "
                        "and fix cluster_tools.raid_policy")  # fmt: skip
    got = rate(properties(_answer(storcli, cid, "show", rules["rate"])))
    if got is None:
        raise CannotRun(f"storcli /c{cid} show {rules['rate']}: no rate row read; capture its J output")
    return {"mode": mode, "delay_hours": int(delay), "rate": int(got)}


def check_wanted(cfg, controllers):
    """[(controller, check, setting, has, wants)] of each declared schedule setting that
    differs (the start never: an anchor)."""
    out = []
    for name in CHECKS:
        want = {k: v for k, v in cfg[name].items() if k != "start"}
        if want.get("mode") == "off":
            want = {"mode": "off", **({"rate": want["rate"]} if "rate" in want else {})}
        if not want:
            continue
        for cid in controllers:
            has = check_state(cfg["storcli"], cid, name)
            out += [(cid, name, k, has[k], v) for k, v in sorted(want.items()) if has[k] != v]
    return out


def check_commands(cfg, cid, name, settings):
    """The storcli argument lists that set SETTINGS (the ones that differ) of check NAME."""
    want, rules, out = cfg[name], CHECKS[name], []
    if {"mode", "delay_hours"} & set(settings):
        start = str(want.get("start", "")).split(" ")
        if name == "patrol_read":
            out.append(
                ["set", "patrolread=off"]
                if want["mode"] == "off"
                else ["set", "patrolread=on", f"mode={want['mode']}"]
            )
            if want["mode"] != "off":
                out.append(["set", "patrolread", f"delay={want['delay_hours']}"])
                out.append(["set", "patrolread", f"starttime={start[0]}", start[1]])
        elif want["mode"] == "off":
            out.append(["set", "cc=off"])
        else:
            out.append(
                [
                    "set",
                    f"cc={want['mode']}",
                    f"delay={want['delay_hours']}",
                    f"starttime={start[0]}",
                    start[1],
                ]
            )
    if "rate" in settings:
        out.append(["set", f"{rules['rate']}={want['rate']}"])
    return out


def _line(d, name, has, wants):
    device = f" ({d['device']})" if d["device"] else ""
    return f"/c{d['controller']}/v{d['vd']}{device} {name}: {has}, wanted {wants}"


def controllers(found):
    return sorted({d["controller"] for d in found})


def check(cfg):
    """Each setting that differs, one line; AT_RISK if any."""
    found = drives(cfg["storcli"])
    differ = wanted(cfg, found)
    checks = check_wanted(cfg, controllers(found))
    for item in differ:
        print(_line(*item))
    for cid, name, setting, has, wants in checks:
        print(f"/c{cid} {name} {setting}: {has}, wanted {wants}")
    return AT_RISK if differ or checks else 0


def apply(cfg):
    """Set each setting that differs, saying each, then check: AT_RISK if one still
    differs (a set storcli took but the drive does not show)."""
    for d, name, has, wants in wanted(cfg, drives(cfg["storcli"])):
        option, words = SETTINGS[name]
        target = f"/c{d['controller']}/v{d['vd']}"
        for _, data, error in ask(cfg["storcli"], target, "set", f"{option}={words[wants]}"):
            if data is None:
                raise CannotRun(f"storcli {target} set {option}={words[wants]}: {error}")
        print(f"set {_line(d, name, has, wants)}")
    found = drives(cfg["storcli"])
    by_check = {}
    for cid, name, setting, has, wants in check_wanted(cfg, controllers(found)):
        by_check.setdefault((cid, name), set()).add(setting)
    for (cid, name), settings in sorted(by_check.items()):
        for args in check_commands(cfg, cid, name, settings):
            _answer(cfg["storcli"], cid, *args)
            print(f"set /c{cid} {' '.join(args)}")
    differ = wanted(cfg, found)
    checks = check_wanted(cfg, controllers(found))
    for item in differ:
        print(f"still {_line(*item)}", file=sys.stderr)
    for cid, name, setting, has, wants in checks:
        print(f"still /c{cid} {name} {setting}: {has}, wanted {wants}", file=sys.stderr)
    return AT_RISK if differ or checks else 0


def patrol_read(storcli, cid):
    """(state, mode) of controller CID's patrol read: one of PATROL_STATES, one of _MODES."""
    from .raid_metrics import properties

    shown = properties(_answer(storcli, cid, "show", "patrolread"))
    text, mode = shown.get("PR Current State"), _MODES.get(_words(shown.get("PR Mode", "")))
    state = (str(text or "").lower().split() or [""])[0]
    if state not in PATROL_STATES or mode is None:
        raise CannotRun(f"storcli /c{cid} show patrolread: 'PR Current State' {text!r}, 'PR Mode' "
                        f"{shown.get('PR Mode')!r}: not read as expected, nothing changed")  # fmt: skip
    return state, mode


def consistency_check_runs(storcli, cid):
    """Whether a consistency check runs on CID: the scheduled one (`show cc`), or one on a
    virtual drive (`/vall show cc`), which a check started by hand also shows."""
    from .raid_metrics import operation_rows, properties

    state = properties(_answer(storcli, cid, "show", "cc")).get("CC Current State")
    rows = operation_rows(_answer(storcli, f"{cid}/vall", "show", "cc"))
    words = None if rows is None else [str(r.get("Status", "")).lower() for r in rows]
    if (
        not state
        or words is None
        or not all(w.startswith(("in progress", "not ", "paused", "suspended")) for w in words)
    ):
        raise CannotRun(f"storcli /c{cid} show cc, /c{cid}/vall show cc: 'CC Current State' {state!r}, "
                        f"statuses {words}: not read as expected, nothing changed")  # fmt: skip
    return str(state).lower().startswith("active") or any(w.startswith("in progress") for w in words)


def _patrol(storcli, cid, verb, left):
    """`storcli /cCID VERB patrolread`, then wait until its state is no longer LEFT."""
    _answer(storcli, cid, verb, "patrolread")
    end = time.monotonic() + SETTLE
    while patrol_read(storcli, cid)[0] == left:
        if time.monotonic() >= end:
            raise CannotRun(f"storcli /c{cid} {verb} patrolread: taken, yet still {left} after {SETTLE} s")
        time.sleep(LOOK)


def _controller_ids(storcli):
    shown = ask(storcli, "/call", "show", "patrolread")
    if not shown or any(data is None for _, data, _ in shown):
        raise NoAnswer(
            f"storcli /call show patrolread: {'; '.join(e for _, _, e in shown) or 'no controller'}"
        )
    return [cid for cid, _, _ in shown]


def one_check(cfg):
    """On each controller: the patrol read paused while a consistency check runs, resumed
    once none does (one whose schedule is off stays as it is)."""
    if not cfg["one_at_a_time"]:
        raise CannotRun("one_at_a_time is not declared (raid_policy_one_check_at_a_time): nothing done")
    for cid in _controller_ids(cfg["storcli"]):
        state, mode = patrol_read(cfg["storcli"], cid)
        if state not in ("active", "paused"):
            continue
        checking = consistency_check_runs(cfg["storcli"], cid)
        if checking and state == "active":
            _patrol(cfg["storcli"], cid, "pause", "active")
            print(f"/c{cid}: patrol read paused, a consistency check runs")
        elif not checking and state == "paused" and mode != "off":
            _patrol(cfg["storcli"], cid, "resume", "paused")
            print(f"/c{cid}: patrol read resumed, no consistency check runs")
    return 0


def _paused(cfg):
    """The controllers whose patrol read is paused, its schedule not off."""
    seen = {cid: patrol_read(cfg["storcli"], cid) for cid in _controller_ids(cfg["storcli"])}
    return [cid for cid, (state, mode) in seen.items() if state == "paused" and mode != "off"]


def release(cfg):
    for cid in _paused(cfg):
        _patrol(cfg["storcli"], cid, "resume", "paused")
        print(f"/c{cid}: patrol read resumed")
    return 0


def released(cfg):
    return AT_RISK if _paused(cfg) else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {
        "apply": apply,
        "check": check,
        "one-check": one_check,
        "release": release,
        "released": released,
    }
    if len(argv) != 2 or argv[0] not in commands:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return CANNOT_RUN
    return run_main("raid-policy", lambda: commands[argv[0]](load_config(argv[1])))


if __name__ == "__main__":
    sys.exit(main())
