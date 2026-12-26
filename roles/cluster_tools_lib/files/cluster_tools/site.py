"""site: what Slurm cannot know about this cluster (docs URL, dashboard URL, login host,
SSH port, system name), from the one file the cluster_tools_lib role renders from the
cluster_info setting. Every reader goes through info() or fact(), so each fact is written once.

    info(path)       what a command shows: {} where there is no file; one that is damaged or
                     cannot be read is said once on stderr, and the command goes on without it
    fact(key, path)  what a program decides by: a ConfigError where the fact is not known,
                     whatever the reason, never taken for a site that has none

Python 3.9 or newer, standard library only.
"""

import re
import sys
from functools import lru_cache

from .config import ConfigError, read

PATH = "/etc/cluster-tools/cluster.json"  # cluster_tools_lib_info_file


@lru_cache(maxsize=None)
def _read(path):
    """(the facts in PATH, None), or (None, the ConfigError that says why there are none)."""
    try:
        return read(path), None
    except ConfigError as e:
        return None, e


@lru_cache(maxsize=None)
def _say(why):
    print(f"site facts: {why}; going on without them", file=sys.stderr)


def info(path=None):
    """The site facts as a dict; {} when the file is absent, and when it is damaged or cannot
    be read, which is said. Keys with no value are absent, so `info().get("docs_url")` is
    the whole test. Without PATH, the module's PATH as it is at the call, so a test can
    point every reader elsewhere."""
    facts, why = _read(path or PATH)
    if why is not None and not isinstance(why.__cause__, FileNotFoundError):
        _say(str(why))
    return dict(facts or {})


def fact(key, path=None):
    """The site fact KEY, for a program that acts by it. A file that is absent, damaged or not
    to be read, and one without KEY (an older role's), raise a ConfigError: the role writes
    every fact it derives, an empty list too."""
    path = path or PATH
    facts, why = _read(path)
    if why is not None:
        raise ConfigError(str(why))
    if key not in facts:
        raise ConfigError(f"{path}: {key} is missing; rerun playbooks/slurm-cluster/cluster-tools.yml")
    return facts[key]


# The names a cluster goes by, one scheme for every cluster, all from
# cluster_info: the system ID `<org>-cluster` (name: its repositories <name>-config, -docs
# and -bot, its Slack app, the alerts' label), the name people see `<Org> cluster` (title:
# sq's header, the login banner), the same in Korean `<Org> 클러스터` and the user docs
# `<Org> 클러스터 사용 가이드` (their site_name and front page).
TITLE_SUFFIX = " cluster"
TITLE_SUFFIX_KO = " 클러스터"
GUIDE_SUFFIX_KO = " 사용 가이드"
ORG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")


def names(name="", title=""):
    """{"name", "title", "title_ko", "guide"} of a cluster whose cluster_info has NAME (the
    system ID) and TITLE; ValueError, naming the scheme, where they break it. An empty
    TITLE gives {} (a cluster that names itself nowhere); NAME is checked when set."""
    if not title:
        if name:
            raise ValueError(f"cluster_info.name {name!r} without a title: set title to '<Org> cluster'")
        return {}
    org = title[: -len(TITLE_SUFFIX)] if title.endswith(TITLE_SUFFIX) else ""
    if not ORG.fullmatch(org):
        raise ValueError(f"cluster_info.title {title!r} is not '<Org> cluster' (e.g. 'Lab cluster')")
    if name and name != f"{org.lower()}-cluster":
        raise ValueError(f"cluster_info.name {name!r} is not {org.lower()}-cluster, the title's system ID")
    korean = org + TITLE_SUFFIX_KO
    return {
        "name": name or f"{org.lower()}-cluster",
        "title": title,
        "title_ko": korean,
        "guide": korean + GUIDE_SUFFIX_KO,
    }


def natural(name):
    """A sort key that reads the numbers in NAME as numbers: gpu2 before gpu10."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", str(name)) if t]


def order_key(name, order=()):
    """A sort key that lists NAMEs as ORDER does (the site's accounts, its QoS), one it does
    not name after them, in natural order."""
    order = list(order or ())
    return (order.index(name), []) if name in order else (len(order), natural(name))


def host_key(name, path=None):
    """A sort key that lists hosts in the site's order (the site facts' hosts: the failover
    order, then the inventory's), so every message and command shows them alike; a host it does not name comes after them,
    in natural order."""
    order = info(path).get("hosts") or []
    return (0, order.index(name), []) if name in order else (1, 0, natural(name))
