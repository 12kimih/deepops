"""Whether a host's disks are fit for a reboot, from what the host already says of them.

    {{ mdstat.content | b64decode | mdstat_problems }}
    {{ prom.content | b64decode | raid_metrics_problems(now_seconds, max_age_seconds) }}

Each returns the problems as lines, [] when there are none. A reboot of a host whose
array is degraded or rebuilding restarts the rebuild at best and, with one more disk
lost, does not boot; roles/maintenance (ready.yml) refuses one.

mdstat_problems reads Linux software RAID's /proc/mdstat (Documentation/admin-guide/
md.rst): an array whose member map ("[UU_]") has a missing member, one that is not
active, or one recovering, resyncing or reshaping. A check or repair ("check =") is
the periodic scrub and is no problem.

raid_metrics_problems reads the node_exporter textfile cluster_tools.raid_metrics writes
for a MegaRAID controller (roles/raid_metrics): a controller or virtual drive not
optimal, a drive failed or rebuilding, a part storcli answered without what is read
from it (its state is then unknown), and a measurement older than MAX_AGE or missing.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import prom  # noqa: E402

_ARRAY = re.compile(r"^(md\S*) : (\S+)")
_MEMBERS = re.compile(r"\[([U_]+)\]\s*$")
_SYNC = re.compile(r"\b(recovery|resync|reshape)\s*=")
_DELAYED = re.compile(r"\b(resync|recovery)=(DELAYED|PENDING)\b")


def mdstat_problems(text):
    out, array = [], None
    for line in (text or "").splitlines():
        head = _ARRAY.match(line)
        if head:
            array = head.group(1)
            if head.group(2) != "active":
                out.append(f"{array} is {head.group(2)}")
            continue
        # An array's other lines are indented; anything else ends it.
        if not line[:1].isspace() or not line.strip():
            array = None
        if array is None:
            continue
        members = _MEMBERS.search(line)
        if members and "_" in members.group(1):
            out.append(f"{array} is degraded [{members.group(1)}]")
        sync = _SYNC.search(line) or _DELAYED.search(line)
        if sync:
            out.append(f"{array} runs a {sync.group(1)}: {line.strip()}")
    return out


def _labels(key):
    return dict(key[1])


def raid_metrics_problems(text, now, max_age):
    values = prom.parse(text or "")
    out = []
    measured = [
        float(v) for (name, _), v in values.items() if name == "raid_metrics_last_success_timestamp_seconds"
    ]
    if not measured:
        out.append("raid_metrics_last_success_timestamp_seconds is missing: the controller was never read")
    elif float(now) - max(measured) > float(max_age):
        out.append(
            f"the controller was last read {int(float(now) - max(measured))} s ago (more than {int(max_age)} s)"
        )
    for key, value in sorted(values.items()):
        name, labels = key[0], _labels(key)
        bad = float(value) != (1 if name in ("raid_controller_optimal", "raid_vd_optimal") else 0)
        if not bad:
            continue
        c = labels.get("controller", "")
        if name == "raid_controller_optimal":
            out.append(f"controller {c} is not optimal")
        elif name == "raid_vd_optimal":
            out.append(f"controller {c} virtual drive {labels.get('vd', '')} is not optimal")
        elif name == "raid_pd_failed":
            out.append(f"controller {c} drive {labels.get('slot', '')} has failed")
        elif name == "raid_pd_rebuilding":
            out.append(f"controller {c} drive {labels.get('slot', '')} is rebuilding")
        elif name == "raid_metrics_part_unread":
            out.append(
                f"controller {c}: storcli's {labels.get('part', '')} was not understood, so its state is unknown"
            )
    return out


class FilterModule:
    def filters(self):
        return {"mdstat_problems": mdstat_problems, "raid_metrics_problems": raid_metrics_problems}
