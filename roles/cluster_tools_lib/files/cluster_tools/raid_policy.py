"""raid_policy: each Broadcom MegaRAID virtual drive set to its declared cache policy.

    raid-policy check CONFIG.json     each setting that differs, one line; exit 1 if any
    raid-policy apply CONFIG.json     sets each that differs (storcli), then checks again

A virtual drive keeps the policy it was created with until someone sets another by hand
(2026-12-03: master's two were created write-through and ran so for years; the owner
set write-back with storcli). CONFIG declares it instead (roles/raid_policy):

  storcli   the CLI's path
  vd        the policy of every virtual drive: any of
              write       WB or WT (storcli wrcache); AWB is refused: it writes back with
                          no CacheVault or BBU, and a power cut loses what the cache held
              read        RA or NoRA (rdcache)
              io          direct or cached (iopolicy)
              disk_cache  on, off or default: the drives' own cache (pdcache)
            a setting left out is left as the drive has it
  vds       {VD number or OS device ("239", "/dev/sdb"): settings}, over vd for that one

write is the policy the drive is set to: WB writes back only while the cache is
protected (a CacheVault or BBU, healthy), through otherwise, so it is safe before the
CacheVault is in (cluster_tools.storcli). read and io are what the drive does now (its
Cache column), disk_cache its property. A vds entry no drive matches is refused, so a
typo never passes as a policy held. Python 3.9 or newer, standard library only.
"""

import re
import sys

from . import config
from .cli import run_main
from .exits import AT_RISK, CANNOT_RUN, CannotRun, NoAnswer
from .storcli import ask, cache_policy, vd_properties

CONFIG_KEYS = {"storcli": str, "vd": dict}
CONFIG_OPTIONAL = {"vds": dict}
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


def load_config(path):
    """The config roles/raid_policy writes (cluster_tools.config), each setting checked."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    cfg.setdefault("vds", {})
    _check_settings(path, "vd", cfg["vd"])
    for name, settings in cfg["vds"].items():
        _check_settings(path, f"vds[{name}]", settings)
    return cfg


def drives(storcli):
    """[{"controller", "vd", "device", "has": {setting: value}}] of every virtual drive."""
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
        for vd in data.get("VD LIST") or []:
            num = str(vd.get("DG/VD", "")).partition("/")[2]
            read, _, io = cache_policy(vd.get("Cache"))
            p = props.get(num, {})
            has = {
                "write": _WRITE.get(_words(p.get("write", "")), ""),
                "read": _READ.get(read, ""),
                "io": io,
                "disk_cache": _DISK.get(_words(p.get("disk_cache", "")), ""),
            }
            out.append({"controller": str(cid), "vd": num, "device": p.get("device", ""), "has": has})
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
        settings = {**cfg["vd"], **(cfg["vds"][names[0]] if names else {})}
        for name, value in settings.items():
            if d["has"].get(name) != value:
                out.append((d, name, d["has"].get(name) or "unknown", value))
    unmatched = sorted(set(cfg["vds"]) - matched)
    if unmatched:
        raise CannotRun(f"vds names {', '.join(unmatched)}: no virtual drive has that number or device")
    return out


def _line(d, name, has, wants):
    device = f" ({d['device']})" if d["device"] else ""
    return f"/c{d['controller']}/v{d['vd']}{device} {name}: {has}, wanted {wants}"


def check(cfg):
    """Each setting that differs, one line; AT_RISK if any."""
    differ = wanted(cfg, drives(cfg["storcli"]))
    for item in differ:
        print(_line(*item))
    return AT_RISK if differ else 0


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
    differ = wanted(cfg, drives(cfg["storcli"]))
    for item in differ:
        print(f"still {_line(*item)}", file=sys.stderr)
    return AT_RISK if differ else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {"apply": apply, "check": check}
    if len(argv) != 2 or argv[0] not in commands:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return CANNOT_RUN
    return run_main("raid-policy", lambda: commands[argv[0]](load_config(argv[1])))


if __name__ == "__main__":
    sys.exit(main())
