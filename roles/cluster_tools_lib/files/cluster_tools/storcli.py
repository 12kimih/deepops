"""storcli: Broadcom's MegaRAID CLI, asked with JSON output, for the RAID tools.

    ask(storcli, *args)         -> [(controller, response data or None, error)]: None
                                   where it failed, {} where it did what was asked and
                                   shows nothing (a set)
    optional(storcli, *args)    -> ask(), or [] where storcli gives no JSON
    cache_policy(text)          -> (read, write, io) of a VD LIST's Cache column
    vd_properties(data)         -> {vd: {write, disk_cache, device}} of `/cN/vall show all`

The VD LIST's Cache column ("RWTD") is what a virtual drive does now; its properties'
"Write Cache(initial setting)" is the write policy it is set to, which the controller
follows only while the cache is protected (a WB drive writes through without a healthy
CacheVault or BBU). A drive set to write back always (AWB) shows as a WB one there: only
the Cache column says it (AVAGO 3108, 2026-12-25). cluster_tools.raid_metrics reports both, cluster_tools.raid_policy
sets the second.

storcli writes its log (storcli.log, rotated, megabytes each) into its working
directory: each call here runs in a throwaway directory, so none is left in / by a
service (raid-metrics.service, 2026-12-03). Python 3.9 or newer, standard library only.
"""

import json
import re
import tempfile

from . import proc
from .exits import NoAnswer

# storcli answers in seconds; a controller busy with a rebuild a little slower.
TIMEOUT = 120
_CACHE = re.compile(r"(NR|R)?(AWB|WB|WT)(C|D)?")


def ask(storcli, *args):
    """[(controller, response data or None, error message)] of `storcli ARGS J`."""
    try:
        with tempfile.TemporaryDirectory(prefix="storcli-") as cwd:
            done = proc.run(
                [storcli, *args, "J"], timeout=TIMEOUT, check=False, capture_output=True, text=True, cwd=cwd
            )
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
                c.get("Response Data", {}) if ok else None,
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


def spinning_groups(data):
    """The drive groups ("0", as the PD LIST names them) with a hard disk, of `/cN show all`
    DATA. A hard disk ships with its own write cache on, which a power cut empties; of an
    SSD's nothing is said: it may have power-loss protection, and the controller refuses to
    turn it off ("SSD Physical drive is present", SMC3108)."""
    return {str(pd.get("DG")) for pd in (data or {}).get("PD LIST") or [] if pd.get("Med") == "HDD"}


def vd_properties(data):
    """{vd: {"write", "disk_cache", "device"}} of `/cN/vall show all` DATA ("VD239
    Properties": {"Write Cache(initial setting)": "WriteBack", "Disk Cache Policy":
    "Enabled", "OS Drive Name": "/dev/sdb"}), each as storcli words it ("" if absent)."""
    out = {}
    for name, props in (data or {}).items():
        m = re.fullmatch(r"VD(\d+) Properties", name)
        if m and isinstance(props, dict):
            out[m[1]] = {
                "write": props.get("Write Cache(initial setting)", ""),
                "disk_cache": props.get("Disk Cache Policy", ""),
                "device": props.get("OS Drive Name", ""),
            }
    return out
