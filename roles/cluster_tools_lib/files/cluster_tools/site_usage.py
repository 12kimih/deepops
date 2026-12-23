"""site_usage: the status messages of a site whose clusters each keep their own Prometheus
(usage_report's sources: several standalone Slurm clusters, or another cluster's share of
a team), the whole site in the message and each source in its thread.

    sources = load(cfg_sources, path)               -> [Source], checked
    rows = hours(sources, threshold, start, end)    -> usage_report.collect_hours rows of
                                                       every source, each with its source
    held = gpus_now(sources)                         -> {source: {held, configured, util,
                                                        outside}}
    disks = collect_disks(sources, mounts)           -> [{source, mount, kind, size, used}]
    people = collect_people(sources, names)          -> {(source, mount): [(user, used)]}

A source is a Prometheus by its URL, with a bearer token where it asks for one (another
cluster's, behind its web gateway), a label match that takes that cluster's share (a
team's accounts), a QoS rename into this site's (high_t1 -> high), and the mounts whose
largest users the storage message names (its system disk, its main data disk). Every
message shows the sources in the order the config lists them, the site's failover order.
A source with a
match is a share of a cluster that is not this site's: its GPU-hours count, its GPUs
and disks do not. A source that does not answer is said in the message, and the rest is
shown. Reads Prometheus and changes nothing. Python 3.9 or newer, standard library only.
"""

import re
from collections import namedtuple

from . import cards, dates
from .config import ConfigError
from .prometheus import Prometheus
from .render import size

Source = namedtuple("Source", "name url token match qos mounts")
SOURCE_KEYS = {"name": str, "url": str, "token": str, "match": str, "qos": dict, "mounts": list}
# A label match as PromQL writes one inside braces: account=~"t1|t1[0-9]+", user!="root".
MATCH = re.compile(r'^\s*(?:[a-zA-Z_]\w*\s*(?:=|!=|=~|!~)\s*"(?:[^"\\]|\\.)*"\s*(?:,\s*|$))*$')
# What a mount that holds data is on, by the disk's own flag (node_disk_info rotational).
KINDS = {"0": "SSD", "1": "HDD"}
OTHER_KIND = "기타"
# The partition a filesystem is on, to its disk: nvme0n1p1 -> nvme0n1, sda1 -> sda.
PARTITION = re.compile(
    r"^(?:.*/)?((?:nvme\d+n\d+|mmcblk\d+|md\d+|nbd\d+|loop\d+)(?=p\d+$)|(?:[shv]d|xvd)[a-z]+(?=\d+$)|[^/]+$)"
)
# Each GPU used outside Slurm now (rules/slurm.yml user_device:outside_gpu_util_ratio:max),
# once a card however many use it.
OUTSIDE_GPUS = "max by (host, device) (user_device:outside_gpu_util_ratio:max)"
# The filesystems that hold nobody's data.
PSEUDO = "tmpfs|devtmpfs|overlay|squashfs|vfat|efivarfs|ramfs|nsfs|fuse.*"


def load(entries, path):
    """ENTRIES (the config's sources) as [Source]; ConfigError naming what is wrong."""
    out = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not isinstance(e.get("url"), str):
            raise ConfigError(f"{path}: sources[{i}] needs a name and a url")
        bad = [k for k, v in e.items() if k not in SOURCE_KEYS or not isinstance(v, SOURCE_KEYS[k])]
        if bad:
            raise ConfigError(f"{path}: sources[{i}] ({e['name']}): {', '.join(sorted(bad))}: not "
                              f"{', '.join(SOURCE_KEYS)} of their types")  # fmt: skip
        if not MATCH.match(e.get("match", "")):
            raise ConfigError(f'{path}: sources[{i}] ({e["name"]}): match is label matchers, account=~"t1.*"')
        qos = e.get("qos", {})
        if not all(isinstance(v, str) for v in qos.values()):
            raise ConfigError(f"{path}: sources[{i}] ({e['name']}): qos maps a QoS to this site's name")
        mounts = e.get("mounts", [])
        if not all(isinstance(m, str) and m.startswith("/") for m in mounts):
            raise ConfigError(f"{path}: sources[{i}] ({e['name']}): mounts are the mounts' paths")
        out.append(Source(e["name"], e["url"], e.get("token", ""), e.get("match", "").strip(), qos,
                          tuple(mounts)))  # fmt: skip
    if len({s.name for s in out}) != len(out):
        raise ConfigError(f"{path}: sources: each name once")
    return out


def client(source, timeout=None):
    """The Prometheus client of SOURCE."""
    kw = {"timeout": timeout} if timeout else {}
    return Prometheus(source.url, token=source.token, **kw)


def own(sources):
    """The sources that are this site's own clusters (no match): their GPUs and disks are
    the site's."""
    return [s for s in sources if not s.match]


def hours(sources, threshold, start, end, collect, failures, timeout=None):
    """COLLECT (usage_report.collect_hours) of every source from START to END, each row
    with its source and its QoS renamed (Source.qos); a source that does not answer is
    named in FAILURES and left out. The QoS a series lacks is looked up (collect's own
    qos_of) for the site's own clusters alone: a share of another cluster is in another
    accounting database."""
    rows = []
    for s in sources:
        try:
            share = {"qos_of": None} if s.match else {}
            got = collect(client(s, timeout), threshold, start, end, match=s.match, **share)
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            continue
        rows += [{**r, "qos": s.qos.get(r["qos"], r["qos"]), "source": s.name} for r in got]
    return rows


def of(rows, source):
    """ROWS of SOURCE alone."""
    return [r for r in rows if r.get("source") == source]


def gpus_now(sources, failures):
    """{source: {held, configured, util, outside}}: the GPUs its jobs hold now, its GPUs
    (none for a share of another cluster), the mean utilisation of those held and of those
    used outside Slurm (None without one), and how many are used outside Slurm (0 for a
    share)."""
    out = {}
    for s in sources:
        sel = f"{{{s.match}}}" if s.match else ""
        used = f"max by (host, device) (job_device:dcgm_gpu_util_ratio:max{sel})"
        try:
            prom = client(s)
            held = prom.query(f"count(max by (node, gpu) (slurm_gpu_allocated{sel}))")
            util = prom.query(f"avg({used})" if s.match else f"avg({used} or {OUTSIDE_GPUS})")
            conf = [] if s.match else prom.query("sum(slurm_gpu_configured)")
            outside = [] if s.match else prom.query(f"count({OUTSIDE_GPUS})")
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            continue
        out[s.name] = {
            "held": int(float(held[0]["value"][1])) if held else 0,
            "configured": int(float(conf[0]["value"][1])) if conf else None,
            "util": float(util[0]["value"][1]) if util else None,
            "outside": int(float(outside[0]["value"][1])) if outside else 0,
        }
    return out


def disk_of(device):
    """The disk DEVICE (a filesystem's, /dev/nvme0n1p1) is on: nvme0n1."""
    m = PARTITION.match(device)
    return m.group(1) if m else device


def collect_disks(sources, mounts, failures, at=None):
    """[{source, mount, kind, size, used}] of every own source's filesystems whose mount
    point MOUNTS (a regex) matches, one row a device (the first mount point by name: a
    bind mount of the same is not counted twice); kind SSD or HDD by the disk's flag. AT:
    as of that time (default now)."""
    rows = []
    sel = f'{{mountpoint=~"{mounts}", fstype!~"{PSEUDO}"}}'
    for s in own(sources):
        try:
            prom = client(s)
            sizes = prom.query(f"max by (device, mountpoint) (node_filesystem_size_bytes{sel})", at=at)
            avail = prom.query(f"max by (device, mountpoint) (node_filesystem_avail_bytes{sel})", at=at)
            disks = prom.query("max by (device, rotational) (node_disk_info)", at=at)
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            continue
        kind = {
            d["metric"].get("device"): KINDS.get(d["metric"].get("rotational"), OTHER_KIND) for d in disks
        }
        free = {(r["metric"]["device"], r["metric"]["mountpoint"]): float(r["value"][1]) for r in avail}
        seen = set()
        for r in sorted(sizes, key=lambda r: r["metric"]["mountpoint"]):
            device, mount = r["metric"]["device"], r["metric"]["mountpoint"]
            if device in seen:
                continue
            seen.add(device)
            total = float(r["value"][1])
            rows.append({"source": s.name, "mount": mount, "kind": kind.get(disk_of(device), OTHER_KIND),
                         "size": total, "used": total - free.get((device, mount), total)})  # fmt: skip
    return rows


def collect_people(sources, names, failures, at=None):
    """{(source, mount): [(user, bytes used)]} of the mounts each own source names, from its
    quota accounting (roles/disk_quota), the largest first: the people NAMES (the roster;
    every user without one). A mount nobody is counted on has none. AT as collect_disks'."""
    out = {}
    for s in own(sources):
        if not s.mounts:
            continue
        try:
            rows = client(s).query("max by (filesystem, user) (disk_quota_used_bytes)", at=at)
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            continue
        for mount in s.mounts:
            mine = [(r["metric"].get("user", ""), float(r["value"][1])) for r in rows
                    if r["metric"].get("filesystem") == mount]  # fmt: skip
            out[(s.name, mount)] = sorted(
                (r for r in mine if r[1] > 0 and (not names or r[0] in names)), key=lambda r: (-r[1], r[0])
            )
    return out


def share(used, total):
    return f"{used / total:.0%}" if total else "-"


def kind_facts(disks):
    """The facts of the disks' totals by kind (SSD, HDD, then any other), each its use of
    its size."""
    facts = []
    for k in [*KINDS.values(), OTHER_KIND]:
        mine = [d for d in disks if d["kind"] == k]
        if mine:
            used, total = sum(d["used"] for d in mine), sum(d["size"] for d in mine)
            facts.append((k, f"{size(used)} / {size(total)} ({share(used, total)})", ""))
    return facts


DISK_COLUMNS = ("server", "mount", "kind", "used", "size", "share")
# The thread's table of every server's every mount.
MOUNTS_TITLE = cards.TITLES["per_mount"]


def _usage(d):
    return f"{size(d['used'])} / {size(d['size'])} ({share(d['used'], d['size'])})"


def source_parts(disks, people):
    """A part for each source PEOPLE (collect_people) names mounts of, in its order: how
    full each of those mounts is, then its largest users (cards.top()), the mounts side by
    side in one table, so a server reads at a glance."""
    out = []
    for name in dict.fromkeys(source for source, _ in people):
        mounts = [m for source, m in people if source == name]
        full = {d["mount"]: d for d in disks if d["source"] == name}
        lines = [f"- `{m}` ({full[m]['kind']}): {_usage(full[m])}" for m in mounts if m in full]
        tops = [people[(name, m)][: cards.top()] for m in mounts]
        rows = max(map(len, tops), default=0)
        body = [
            [cell for t in tops for cell in ((t[i][0], size(t[i][1])) if i < len(t) else ("", ""))]
            for i in range(rows)
        ]
        columns = [key for m in mounts for key in (cards.Name(m), "used")]
        pieces = ["\n".join(lines)] if lines else []
        if body:
            pieces.append(cards.sub(cards.TOP_TITLE, cards.grid(columns, body)))
        if pieces:
            out += cards.part(name, *pieces)
    return out


def disk_message(now, disks, people=None, note=""):
    """(card, thread) of the site's storage status: the card the totals of every own
    source's disks by kind (SSD, HDD), then each server's main mounts with their largest
    users (source_parts of PEOPLE), NOTE (the sources that did not answer) under them;
    the thread each server's every mount, the servers in the sources' order."""
    stamp = dates.day(now)
    facts = kind_facts(disks)
    text = f"{cards.status_title('disk')} {stamp}: " + (
        ", ".join(f"{k} {v}" for k, v, _ in facts) or "스토리지 수치 없음"
    )
    blocks = [cards.status("disk", stamp)]
    if facts:
        blocks.append(cards.facts(facts))
    blocks += source_parts(disks, people or {})
    blocks.append(cards.note(" ".join(n for n in ("서버별, 마운트별 사용량: 스레드.", note) if n)))
    body = [
        (d["source"], d["mount"], d["kind"], size(d["used"]), size(d["size"]), share(d["used"], d["size"]))
        for d in disks  # collect_disks' order: the sources', each one's mounts by name
    ]
    thread = (
        [(f"{MOUNTS_TITLE} {stamp}", cards.part(MOUNTS_TITLE, cards.grid(DISK_COLUMNS, body)))]
        if body
        else []
    )
    return (text, blocks), thread
