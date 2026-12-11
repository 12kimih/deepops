"""site: what Slurm cannot know about this cluster (docs URL, dashboard URL, login host,
SSH port, system name), from the one file the cluster_tools_lib role renders from the
cluster_info setting. Every reader goes through info(), so each fact is written once.
Python 3.9 or newer, standard library only.
"""

import json
import re
from functools import lru_cache

PATH = "/etc/cluster-tools/cluster.json"  # cluster_tools_lib_info_file


@lru_cache(maxsize=None)
def _read(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def info(path=None):
    """The site facts as a dict; {} when the file is absent or unreadable. Keys with no
    value are absent, so `info().get("docs_url")` is the whole test. Without PATH, the
    module's PATH as it is at the call, so a test can point every reader elsewhere."""
    return dict(_read(path or PATH))


def natural(name):
    """A sort key that reads the numbers in NAME as numbers: gpu2 before gpu10."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", str(name)) if t]


def host_key(name, path=None):
    """A sort key that lists hosts in the inventory's order (the site facts' hosts), so
    every message and command shows them alike; a host it does not name comes after them,
    in natural order."""
    order = info(path).get("hosts") or []
    return (0, order.index(name), []) if name in order else (1, 0, natural(name))
