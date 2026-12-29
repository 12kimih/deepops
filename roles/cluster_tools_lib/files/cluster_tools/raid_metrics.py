"""raid_metrics: a Broadcom MegaRAID controller's health, as node_exporter metrics.

    raid-metrics CONFIG.json

Linux sees a hardware RAID volume as one disk, so node_exporter's md and disk metrics
cannot tell a degraded array, a failing drive or a cache that fell back to
write-through (2026-12-03: /home's RAID5 ran write-through because its CacheVault was
absent, and every NFS write waited on the disks). This asks the controller itself, with
storcli's JSON output (`J`), and writes:

  raid_controller_info{controller,model,firmware}        1
  raid_controller_optimal{controller}                    1 when its status is Optimal
  raid_controller_temperature_celsius{controller}        the ROC's temperature
  raid_controller_cache_bytes{controller}                its write cache
  raid_cache_protected{controller}                       1 with a CacheVault or BBU present,
                                                         0 when storcli answered both absent;
                                                         left out while one it did not
                                                         answer (a timeout) could be there
  raid_cachevault_present{controller}, raid_bbu_present{controller}
  raid_cache_protection_declared{controller}             what the site declares of it (below)
  raid_patrol_read_active{controller}                    1 while a patrol read runs
  raid_patrol_read_mode_info{controller,mode}            1 (Auto, Manual, Disabled ...)
  raid_patrol_reads_completed{controller}                the controller's count of them
  raid_patrol_read_next_start_timestamp_seconds{controller}
  raid_consistency_check_active{controller}, raid_consistency_check_mode_info{controller,mode},
  raid_consistency_checks_completed{controller},
  raid_consistency_check_next_start_timestamp_seconds{controller}   the same of the
                                                         consistency check (`show cc`)
  raid_patrol_read_delay_hours{controller}, raid_consistency_check_delay_hours{controller}
                                                         the hours between scheduled runs
  raid_patrol_read_paused{controller}, raid_consistency_check_paused{controller}
                                                         1 while paused
  raid_patrol_read_drives_done{controller}               of a running patrol read, the
                                                         drives done ("Active N": the
                                                         StorCLI guide says N drives
                                                         completed)
  raid_patrol_read_rate_percent{controller}, raid_consistency_check_rate_percent{controller},
  raid_background_init_rate_percent{controller}, raid_rebuild_rate_percent{controller}
                                                         the share of the drives' time each
                                                         background task may take
                                                         (`show prrate`, ccrate, bgirate,
                                                         rebuildrate)
  raid_vd_operation_active{controller,vd,operation}      1 while a consistency check or a
                                                         background initialization runs
                                                         on the VD (`/cN/vall show cc`,
                                                         `show bgi`)
  raid_vd_operation_progress_ratio{controller,vd,operation}  its progress, 0 to 1
  raid_metrics_part_unread{controller,part}              1 when storcli answered a part
                                                         and none of what this reads was
                                                         in it: the parser is wrong for
                                                         this storcli, never a guess
  raid_patrol_read_last_success_timestamp_seconds{controller},
  raid_consistency_check_last_success_timestamp_seconds{controller}
      When this collector last saw the controller's count of completed runs rise or,
      before the first, when it began to watch (the controller keeps no date of its
      last run): kept in CONFIG's state file, and left out without one.
  raid_patrol_read_max_age_seconds, raid_consistency_check_max_age_seconds
      The declared periods (below), left out when 0.
  raid_vd_info{controller,vd,dg,type,state,read,write,io,configured_write,device}  1
  raid_vd_optimal{controller,vd}                         1 when Optl
  raid_vd_write_through{controller,vd}                   1 when its cache writes through
  raid_vd_drives_cache_writes{controller,vd}             1 when its drives' own write cache
                                                         is on: set so, or hard disks left
                                                         as they ship; 0 when set off; left
                                                         out for SSDs left to themselves
  raid_pd_info{controller,slot,drive,dg,state,media,model}  1 (drive: storcli's /cN/eE/sS)
  raid_pd_failed{controller,slot}                        1 when Offln, UBad or Failed
  raid_pd_rebuilding{controller,slot}                    1 when Rbld
  raid_pd_media_errors{controller,slot}, raid_pd_other_errors{controller,slot},
  raid_pd_predictive_failures{controller,slot}, raid_pd_smart_alert{controller,slot}
  raid_metrics_last_success_timestamp_seconds            when this was measured

configured_write is the policy the drive is set to (cluster_tools.storcli: it writes
through anyway while the cache is unprotected); write is what it does now.

CONFIG holds storcli (the CLI's path) and textfile (where the metrics go), and may hold
what the site declares of the controller, for the alerts to compare with what is
measured: cache_protection (whether it has a CacheVault or BBU, true unless said: a
controller that will never get one is declared so, and then only a module that appears
is told), patrol_read_days and consistency_check_days (within how many days each must
complete, 0 for never asked), and state (the file the last completions are kept in).
A field storcli does not report is left out, never guessed: the alerts (roles/prometheus
rules raid-metrics.yml) read what is there. The rates and the per-VD operations are read
from their documented commands (Broadcom's StorCLI 12Gb/s MegaRAID Tri-Mode guide names
`show prrate`, `show ccrate` and the rows "PR Mode", "PR Execution Delay", "CC Current
State"), in the shape captured answers have (tests/raid-metrics); a part answered
without what is read is raid_metrics_part_unread 1 and a line on stderr, never a value
made up. The file is written atomically. Python 3.9
or newer, standard library only.
"""

import json
import os
import re
import sys
import time
from datetime import datetime

from . import config, prom
from .cli import run_main
from .exits import CANNOT_RUN, NoAnswer
from .files import read_state, write_atomic
from .storcli import ask, cache_policy, optional, vd_properties

CONFIG_KEYS = {"storcli": str, "textfile": str}
NUMBER = (int, float)
CONFIG_OPTIONAL = {"cache_protection": bool, "patrol_read_days": NUMBER, "consistency_check_days": NUMBER,
                   "state": str}  # fmt: skip
# The two background checks of a controller: storcli's `show` word, the series' name
# and the rows of its answer holding the mode, the count of completed runs, the next
# start and whether one runs.
CHECKS = (
    ("patrolread", "patrol_read", "patrol_reads_completed",
     {"mode": "PR Mode", "completed": "PR iterations completed", "next": "PR Next Start time", "active": "PR Current State",
      "delay": "PR Execution Delay"}),
    ("cc", "consistency_check", "consistency_checks_completed",
     {"mode": "CC Operation Mode", "completed": "CC Number of iterations", "next": "CC Next Starttime",
      "active": "CC Current State", "delay": "CC Execution Delay"}),
)  # fmt: skip
# The background tasks' rates: storcli's `show` word and the series' name (each answers
# one Controller Properties row, "Patrol Read Rate" "30%": tests/raid-metrics).
RATES = (("prrate", "patrol_read"), ("ccrate", "consistency_check"), ("bgirate", "background_init"),
         ("rebuildrate", "rebuild"))  # fmt: skip
# The per-VD operations: `/cN/vall show WORD` and the operation label (each answers a
# "VD Operation Status" row per VD: tests/raid-metrics).
VD_OPERATIONS = (("cc", "consistency_check"), ("bgi", "background_init"))
# The PD states that mean a drive is out of the array (storcli's legend).
# storcli's Disk Cache Policy, the drives' own write cache. "Disk's Default" leaves each drive
# as it ships: a hard disk with its cache on (smartctl -g wcache), an SSD perhaps with
# power-loss protection.
DRIVE_CACHE = {"Enabled": 1, "Disabled": 0}
FAILED = {"Offln", "UBad", "Failed", "UBUnsp"}


def load_config(path):
    """The config roles/raid_metrics writes (cluster_tools.config)."""
    return config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)


def number(value):
    """A number of storcli's VALUE ("47", 47, "30C (86.00 F)"), None when it holds none."""
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", str(value)) if value is not None else None
    return float(m[1]) if m else None


def _first(mapping, *names):
    for name in names:
        if isinstance(mapping, dict) and name in mapping:
            return mapping[name]
    return None


def controller_metrics(values, cid, data):
    """CID's controller-wide series from `/cN show all` DATA."""
    c = str(cid)
    basics, status, hw = (data.get(k) or {} for k in ("Basics", "Status", "HwCfg"))
    version = data.get("Version") or {}
    values[prom.key("raid_controller_info", controller=c, model=basics.get("Model", ""),
                    firmware=version.get("Firmware Version", ""))] = 1  # fmt: skip
    state = status.get("Controller Status")
    if state is not None:
        values[prom.key("raid_controller_optimal", controller=c)] = int(state == "Optimal")
    temp = number(_first(hw, "ROC temperature(Degree Celsius)", "ROC temperature(Degree Celcius)"))
    if temp is not None:
        values[prom.key("raid_controller_temperature_celsius", controller=c)] = temp
    cache = number(_first(hw, "Current Size of FW Cache (MB)"))
    if cache is not None:
        values[prom.key("raid_controller_cache_bytes", controller=c)] = int(cache * 2**20)


def vd_metrics(values, cid, data, configured):
    """Each VD's series from the VD LIST of `/cN show all` DATA; CONFIGURED is
    {vd: (configured write policy, OS device, Disk Cache Policy)} from `/cN/vall show all`."""
    c = str(cid)
    spinning = {str(pd.get("DG")) for pd in data.get("PD LIST") or [] if pd.get("Med") == "HDD"}
    for vd in data.get("VD LIST") or []:
        dg, _, num = str(vd.get("DG/VD", "")).partition("/")
        read, write, io = cache_policy(vd.get("Cache"))
        wanted, device, drives = configured.get(num, ("", "", ""))
        values[prom.key("raid_vd_info", controller=c, vd=num, dg=dg, type=vd.get("TYPE", ""),
                        state=vd.get("State", ""), read=read, write=write, io=io,
                        configured_write=wanted, device=device)] = 1  # fmt: skip
        values[prom.key("raid_vd_optimal", controller=c, vd=num)] = int(vd.get("State") == "Optl")
        if write:
            values[prom.key("raid_vd_write_through", controller=c, vd=num)] = int(write == "WT")
        caches = DRIVE_CACHE.get(drives, 1 if drives and dg in spinning else None)
        if caches is not None:
            values[prom.key("raid_vd_drives_cache_writes", controller=c, vd=num)] = caches


def configured_policies(data):
    """{vd: (configured write policy, OS device, Disk Cache Policy)} of `/cN/vall show all`
    DATA (cluster_tools.storcli.vd_properties)."""
    return {vd: (p["write"], p["device"], p["disk_cache"]) for vd, p in vd_properties(data).items()}


def pd_metrics(values, cid, data, details):
    """Each drive's series from the PD LIST of `/cN show all` DATA; DETAILS is {slot:
    {state fields}} from `/cN/eall/sall show all`."""
    c = str(cid)
    for pd in data.get("PD LIST") or []:
        slot = str(pd.get("EID:Slt", "")).strip()
        state = pd.get("State", "")
        enclosure, _, number_ = slot.partition(":")
        drive = f"/c{c}" + (f"/e{enclosure}" if enclosure else "") + f"/s{number_}"
        values[prom.key("raid_pd_info", controller=c, slot=slot, drive=drive, dg=str(pd.get("DG", "")), state=state,
                        media=pd.get("Med", ""), model=str(pd.get("Model", "")).strip())] = 1  # fmt: skip
        values[prom.key("raid_pd_failed", controller=c, slot=slot)] = int(state in FAILED)
        values[prom.key("raid_pd_rebuilding", controller=c, slot=slot)] = int(state == "Rbld")
        d = details.get(slot) or {}
        for name, field in (("raid_pd_media_errors", "Media Error Count"), ("raid_pd_other_errors", "Other Error Count"),
                            ("raid_pd_predictive_failures", "Predictive Failure Count")):  # fmt: skip
            n = number(d.get(field))
            if n is not None:
                values[prom.key(name, controller=c, slot=slot)] = int(n)
        smart = d.get("S.M.A.R.T alert flagged by drive")
        if smart is not None:
            values[prom.key("raid_pd_smart_alert", controller=c, slot=slot)] = int(
                str(smart).lower() == "yes"
            )


def drive_details(data):
    """{slot: state fields} of `/cN/eall/sall show all` DATA ("Drive /c0/e252/s0 -
    Detailed Information": {"Drive /c0/e252/s0 State": {...}}), keyed as the PD LIST's
    EID:Slt ("252:0", ":8" without an enclosure)."""
    out = {}
    for name, info in (data or {}).items():
        m = re.fullmatch(r"Drive /c\d+(?:/e(\d+))?/s(\d+) - Detailed Information", name)
        if not m or not isinstance(info, dict):
            continue
        state = next((v for k, v in info.items() if k.endswith(" State") and isinstance(v, dict)), {})
        out[f"{m[1] or ''}:{m[2]}"] = state
    return out


def properties(data):
    """{property: value} of a `show patrolread` or `show cc` answer's Controller
    Properties rows."""
    return {
        row["Ctrl_Prop"]: row.get("Value")
        for row in (data or {}).get("Controller Properties") or []
        if isinstance(row, dict) and "Ctrl_Prop" in row
    }


def when(value):
    """The Unix time of a date as the controller prints it ("12/12/2026, 03:00:00", its
    own clock, taken as this host's local time), None when it holds none."""
    try:
        return int(datetime.strptime(str(value).strip(), "%m/%d/%Y, %H:%M:%S").timestamp())
    except ValueError:
        return None


def check_metrics(values, cid, name, counter, rows, shown):
    """The series of one background check (CHECKS) from its properties SHOWN; returns
    the controller's count of completed runs, None when it does not say."""
    c = str(cid)
    state = shown.get(rows["active"])
    if state is not None:
        values[prom.key(f"raid_{name}_active", controller=c)] = int(str(state).startswith("Active"))
        values[prom.key(f"raid_{name}_paused", controller=c)] = int(str(state).startswith("Paused"))
        done = re.fullmatch(r"Active (\d+)", str(state).strip())
        if done and name == "patrol_read":
            values[prom.key("raid_patrol_read_drives_done", controller=c)] = int(done[1])
    delay = number(shown.get(rows["delay"]))
    if delay is not None:
        values[prom.key(f"raid_{name}_delay_hours", controller=c)] = delay
    mode = shown.get(rows["mode"])
    if mode is not None:
        values[prom.key(f"raid_{name}_mode_info", controller=c, mode=str(mode))] = 1
    start = when(shown.get(rows["next"]))
    if start is not None:
        values[prom.key(f"raid_{name}_next_start_timestamp_seconds", controller=c)] = start
    completed = number(shown.get(rows["completed"]))
    if completed is not None:
        values[prom.key(f"raid_{counter}", controller=c)] = int(completed)
    return None if completed is None else int(completed)


def unread(values, cid, part):
    """PART was answered and held nothing this reads: said, and exported, never guessed."""
    print(f"raid-metrics: storcli /c{cid} {part} answered without what is read from it: "
          "capture its J output and fix the parser (cluster_tools.raid_metrics)", file=sys.stderr)  # fmt: skip
    values[prom.key("raid_metrics_part_unread", controller=str(cid), part=part)] = 1


def rate(shown):
    """The percent of a `show prrate` (ccrate, ...) answer's Controller Properties: the
    one row whose name says rate, its value a number ("30", "30%"); None without one."""
    found = [number(v) for k, v in shown.items() if "rate" in k.lower() and number(v) is not None]
    return found[0] if len(found) == 1 else None


def rate_metrics(values, cid, word, name, data):
    value = rate(properties(data))
    if value is None:
        unread(values, cid, f"show {word}")
    else:
        values[prom.key(f"raid_{name}_rate_percent", controller=str(cid))] = value


def operation_rows(data):
    """The "VD Operation Status" rows of `/cN/vall show cc` (bgi) DATA ({"VD", "Operation",
    "Progress%", "Status"}); None when it holds none that read so."""
    rows = (data or {}).get("VD Operation Status")
    if not isinstance(rows, list) or not all(isinstance(r, dict) and "VD" in r for r in rows):
        return None
    return rows


def operation_metrics(values, cid, word, operation, data):
    """Each VD's operation from `/cN/vall show WORD` DATA, progress "-" while none runs."""
    rows = operation_rows(data)
    if rows is None:
        unread(values, cid, f"/vall show {word}")
        return
    for r in rows:
        labels = {"controller": str(cid), "vd": str(r["VD"]), "operation": operation}
        status = str(r.get("Status", ""))
        values[prom.key("raid_vd_operation_active", **labels)] = int(status.lower().startswith("in progress"))
        progress = number(r.get("Progress%"))
        if progress is not None:
            values[prom.key("raid_vd_operation_progress_ratio", **labels)] = progress / 100


def last_completed(seen, key, completed, now):
    """When KEY's count of completed runs last changed, by what an earlier run SEEN
    ({key: {"count", "at"}}, updated here). The first sight of the check starts the watch
    at NOW, with or without a count (COMPLETED None: a check that never completes must
    still come overdue), and so does a count that fell (a controller replaced)."""
    was = seen.get(key)
    if was is None or (completed is not None and completed != was.get("count")):
        seen[key] = {"count": completed, "at": int(now)}
    return seen[key]["at"]


def collect(storcli, now=None, declared=None, seen=None):
    """{series: value} of every controller storcli answers for. DECLARED: the config's
    cache_protection, patrol_read_days and consistency_check_days. SEEN: the completions
    an earlier run saw (the state file's content, updated here); None without one."""
    values = {}
    declared = declared or {}
    at = int(now or time.time())
    shown = ask(storcli, "/call", "show", "all")
    if not shown:
        raise NoAnswer("storcli found no controller")
    for cid, data, error in shown:
        if data is None:
            raise NoAnswer(f"storcli /c{cid} show all: {error}")
        controller_metrics(values, cid, data)
        vds = {}
        for _, vdata, _ in optional(storcli, f"/c{cid}/vall", "show", "all"):
            vds.update(configured_policies(vdata))
        vd_metrics(values, cid, data, vds)
        details = {}
        for _, ddata, _ in optional(storcli, f"/c{cid}/eall/sall", "show", "all"):
            details.update(drive_details(ddata))
        for _, ddata, _ in optional(storcli, f"/c{cid}/sall", "show", "all"):
            details.update(drive_details(ddata))
        if data.get("PD LIST") and not details:  # with no error count of any drive RaidDriveErrors is blind
            unread(values, cid, "/eall/sall show all")
        pd_metrics(values, cid, data, details)
        present = {}
        for what, args in (("cachevault", "cv"), ("bbu", "bbu")):
            try:
                answers = ask(storcli, f"/c{cid}/{args}", "show", "all")
            except NoAnswer as e:  # silent past the timeout, or no JSON: not known
                print(f"raid-metrics: {e}: raid_{what}_present left out", file=sys.stderr)
                continue
            present[what] = int(any(d is not None for _, d, _ in answers))
            values[prom.key(f"raid_{what}_present", controller=str(cid))] = present[what]
        if any(present.values()) or len(present) == 2:
            values[prom.key("raid_cache_protected", controller=str(cid))] = int(any(present.values()))
        values[prom.key("raid_cache_protection_declared", controller=str(cid))] = int(
            declared.get("cache_protection", True)
        )
        for word, name, counter, rows in CHECKS:
            for _, pdata, _ in optional(storcli, f"/c{cid}", "show", word):
                props = properties(pdata)
                completed = check_metrics(values, cid, name, counter, rows, props)
                if seen is not None and (completed is not None or rows["active"] in props):
                    values[prom.key(f"raid_{name}_last_success_timestamp_seconds", controller=str(cid))] = (
                        last_completed(seen, f"{cid}/{name}", completed, at)
                    )
        for word, name in RATES:
            for _, rdata, _ in optional(storcli, f"/c{cid}", "show", word):
                if rdata is not None:
                    rate_metrics(values, cid, word, name, rdata)
        for word, operation in VD_OPERATIONS:
            for _, odata, _ in optional(storcli, f"/c{cid}/vall", "show", word):
                if odata is not None:
                    operation_metrics(values, cid, word, operation, odata)
    for name in ("patrol_read", "consistency_check"):
        days = declared.get(f"{name}_days", 0)
        if days:
            values[prom.key(f"raid_{name}_max_age_seconds")] = int(days * 86400)
    values[prom.key("raid_metrics_last_success_timestamp_seconds")] = at
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: raid-metrics CONFIG.json", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        seen = None
        if cfg.get("state"):
            seen = read_state(cfg["state"], "raid-metrics", "every check counts from now", holding=True) or {}
        values = collect(cfg["storcli"], declared=cfg, seen=seen)
        if seen is not None:
            os.makedirs(os.path.dirname(os.path.abspath(cfg["state"])), exist_ok=True)
            write_atomic(cfg["state"], json.dumps(seen, indent=1, sort_keys=True) + "\n")
        write_atomic(cfg["textfile"], prom.render(values))

    return run_main("raid-metrics", body)


if __name__ == "__main__":
    sys.exit(main())
