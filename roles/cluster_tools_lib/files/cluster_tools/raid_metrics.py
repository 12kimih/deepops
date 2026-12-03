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
  raid_cache_protected{controller}                       1 with a CacheVault or BBU present
  raid_cachevault_present{controller}, raid_bbu_present{controller}
  raid_patrol_read_active{controller}                    1 while a patrol read runs
  raid_vd_info{controller,vd,dg,type,state,read,write,io,configured_write,device}  1
  raid_vd_optimal{controller,vd}                         1 when Optl
  raid_vd_write_through{controller,vd}                   1 when its cache writes through
  raid_pd_info{controller,slot,drive,dg,state,media,model}  1 (drive: storcli's /cN/eE/sS)
  raid_pd_failed{controller,slot}                        1 when Offln, UBad or Failed
  raid_pd_rebuilding{controller,slot}                    1 when Rbld
  raid_pd_media_errors{controller,slot}, raid_pd_other_errors{controller,slot},
  raid_pd_predictive_failures{controller,slot}, raid_pd_smart_alert{controller,slot}
  raid_metrics_last_success_timestamp_seconds            when this was measured

CONFIG holds storcli (the CLI's path) and textfile (where the metrics go). A field
storcli does not report is left out, never guessed: the alerts (roles/prometheus rules
raid-metrics.yml) read what is there. The file is written atomically. Python 3.9 or
newer, standard library only.
"""

import json
import re
import sys
import time

from . import config, proc, prom
from .cli import run_main
from .exits import CANNOT_RUN, NoAnswer
from .files import write_atomic

CONFIG_KEYS = {"storcli": str, "textfile": str}
# storcli answers in seconds; a controller busy with a rebuild a little slower.
TIMEOUT = 120
# The PD states that mean a drive is out of the array (storcli's legend).
FAILED = {"Offln", "UBad", "Failed", "UBUnsp"}
_CACHE = re.compile(r"(NR|R)?(AWB|WB|WT)(C|D)?")


def load_config(path):
    """The config roles/raid_metrics writes (cluster_tools.config)."""
    return config.require(path, CONFIG_KEYS)


def ask(storcli, *args):
    """[(controller, response data or None, error message)] of `storcli ARGS J`."""
    try:
        done = proc.run([storcli, *args, "J"], timeout=TIMEOUT, check=False, capture_output=True, text=True)
    except OSError as e:  # no storcli on this host
        raise NoAnswer(f"storcli: {e}") from e
    except proc.TimeoutExpired as e:
        raise NoAnswer(f"storcli {' '.join(args)}: no answer in {TIMEOUT}s") from e
    try:
        answer = json.loads(done.stdout)
    except json.JSONDecodeError as e:
        raise NoAnswer(f"storcli {' '.join(args)}: no JSON ({e}): {done.stderr.strip()[:200]}") from e
    out = []
    for c in answer.get("Controllers") or []:
        status = c.get("Command Status") or {}
        ok = status.get("Status") == "Success"
        error = "; ".join(
            d.get("ErrMsg", "") for d in status.get("Detailed Status") or [] if isinstance(d, dict)
        )
        out.append(
            (
                status.get("Controller"),
                c.get("Response Data") if ok else None,
                error or status.get("Description", ""),
            )
        )
    return out


def optional(storcli, *args):
    """ask(), or [] when storcli gives no JSON for ARGS: a part a controller lacks (no
    enclosure, no patrol read support) leaves its series out, never the rest."""
    try:
        return ask(storcli, *args)
    except NoAnswer:
        return []


def cache_policy(text):
    """(read, write, io) of a VD's Cache column ("RWTD": read ahead, write-through, direct
    IO); unknown parts are ""."""
    m = _CACHE.fullmatch((text or "").strip())
    if not m:
        return "", "", ""
    read, write, io = m.groups()
    return (
        {"R": "ahead", "NR": "none"}.get(read or "", ""),
        write,
        {"C": "cached", "D": "direct"}.get(io or "", ""),
    )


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
    {vd: (configured write policy, OS device)} from `/cN/vall show all`."""
    c = str(cid)
    for vd in data.get("VD LIST") or []:
        dg, _, num = str(vd.get("DG/VD", "")).partition("/")
        read, write, io = cache_policy(vd.get("Cache"))
        wanted, device = configured.get(num, ("", ""))
        values[prom.key("raid_vd_info", controller=c, vd=num, dg=dg, type=vd.get("TYPE", ""),
                        state=vd.get("State", ""), read=read, write=write, io=io,
                        configured_write=wanted, device=device)] = 1  # fmt: skip
        values[prom.key("raid_vd_optimal", controller=c, vd=num)] = int(vd.get("State") == "Optl")
        if write:
            values[prom.key("raid_vd_write_through", controller=c, vd=num)] = int(write == "WT")


def configured_policies(data):
    """{vd: (configured write policy, OS device)} of `/cN/vall show all` DATA ("VD239
    Properties": {"Write Cache(initial setting)": "WriteThrough", "OS Drive Name":
    "/dev/sdb"})."""
    out = {}
    for name, props in (data or {}).items():
        m = re.fullmatch(r"VD(\d+) Properties", name)
        if m and isinstance(props, dict):
            out[m[1]] = (props.get("Write Cache(initial setting)", ""), props.get("OS Drive Name", ""))
    return out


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
        d = details.get(slot) or details.get(slot.lstrip(":")) or {}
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


def patrol_active(data):
    """Whether `/cN show patrolread` DATA says a patrol read runs ("PR Current State":
    "Active ..."); None when it does not say."""
    for row in (data or {}).get("Controller Properties") or []:
        if isinstance(row, dict) and row.get("Ctrl_Prop") == "PR Current State":
            return int(str(row.get("Value", "")).startswith("Active"))
    return None


def collect(storcli, now=None):
    """{series: value} of every controller storcli answers for."""
    values = {}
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
        pd_metrics(values, cid, data, details)
        present = {}
        for what, args in (("cachevault", "cv"), ("bbu", "bbu")):
            answers = optional(storcli, f"/c{cid}/{args}", "show", "all")
            present[what] = int(any(d is not None for _, d, _ in answers))
            values[prom.key(f"raid_{what}_present", controller=str(cid))] = present[what]
        values[prom.key("raid_cache_protected", controller=str(cid))] = int(any(present.values()))
        for _, pdata, _ in optional(storcli, f"/c{cid}", "show", "patrolread"):
            active = patrol_active(pdata)
            if active is not None:
                values[prom.key("raid_patrol_read_active", controller=str(cid))] = active
    values[prom.key("raid_metrics_last_success_timestamp_seconds")] = int(now or time.time())
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: raid-metrics CONFIG.json", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        write_atomic(cfg["textfile"], prom.render(collect(cfg["storcli"])))

    return run_main("raid-metrics", body)


if __name__ == "__main__":
    sys.exit(main())
