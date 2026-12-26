"""site_usage: the status messages of a site whose clusters each keep their own Prometheus
(usage_report's sources: several standalone Slurm clusters, or another cluster's share of
a team), the whole site in the message and each source in its thread.

    sources = load(cfg_sources, path)               -> [Source], checked
    rows = hours(sources, threshold, start, end)    -> usage_report.collect_hours rows of
                                                       every source, each with its source
    held = gpus_now(sources, failures, idle)         -> {source: {held, configured, util,
                                                        outside, waiting, down, idle}}
    disks = collect_disks(sources, mounts)           -> [{source, mount, kind, size, used}]
    people = collect_people(sources, disks, names)   -> {(source, mount): [(user, used)]}

A source is a Prometheus by its URL, with a bearer token where it asks for one (another
cluster's, behind its web gateway), a label match that takes that cluster's share (a
team's accounts) and a QoS rename into this site's (high_t1 -> high). Every message shows
the sources as every list has the site's servers (cluster_tools.order), another site's
share after them. A source with a
match is a share of a cluster that is not this site's: its GPU-hours count, its GPUs
and disks do not. A source that does not answer keeps its place in the message, which
says so (NO_ANSWER), and the message is drawn again once it does (usage_report.complete). Reads Prometheus and changes nothing. Python 3.9 or newer, standard library only.
"""

import re
from collections import namedtuple

from . import cards, dates, order
from .config import ConfigError, without
from .prometheus import Prometheus
from .render import size
from .slack import bar

Source = namedtuple("Source", "name url token match qos")
SOURCE_KEYS = {"name": str, "url": str, "token": str, "match": str, "qos": dict}
SOURCE_RETIRED = {"mounts": "2026-12-24"}  # every mount is shown now
# A label match as PromQL writes one inside braces: account=~"t1|t1[0-9]+", user!="root".
MATCH = re.compile(r'^\s*(?:[a-zA-Z_]\w*\s*(?:=|!=|=~|!~)\s*"(?:[^"\\]|\\.)*"\s*(?:,\s*|$))*$')
# What a mount that holds data is on, by the disk's own flag (node_disk_info rotational),
# or by the drives behind a RAID controller's volume (raid_media).
KINDS = {"0": "SSD", "1": "HDD"}
OTHER_KIND = "other"
# The partition a filesystem is on, to its disk: nvme0n1p1 -> nvme0n1, sda1 -> sda.
PARTITION = re.compile(
    r"^(?:.*/)?((?:nvme\d+n\d+|mmcblk\d+|md\d+|nbd\d+|loop\d+)(?=p\d+$)|(?:[shv]d|xvd)[a-z]+(?=\d+$)|[^/]+$)"
)
# Each GPU used outside Slurm now (rules/slurm.yml user_device:outside_gpu_util_ratio:max),
# once a card however many use it.
OUTSIDE_GPUS = "max by (host, device) (user_device:outside_gpu_util_ratio:max)"
# What gpus_now asks of a site's own cluster alone.
OWN = {
    "configured": "sum(slurm_gpu_configured)",
    "outside": f"count({OUTSIDE_GPUS})",
    "jobs": "max(slurm_waiting_jobs)",
    "gpus": "max(slurm_waiting_gpus)",
    "down": "count(max by (node) (slurm_node_out_since_seconds))",
}
# The filesystems that hold nobody's data.
PSEUDO = "tmpfs|devtmpfs|overlay|squashfs|vfat|efivarfs|ramfs|nsfs|fuse.*"
# What stands in the place of a source that did not answer, and of one that did and holds
# nothing for that time (it was off).
NO_ANSWER = "No answer. Its figures follow once it is back."
NO_FIGURES = "No figures for this time."
# A source's figures of now while it does not answer (gpus_now): a node of the site is out.
SILENT = {"held": 0, "configured": None, "util": None, "outside": 0, "waiting": (0, 0), "down": 1, "idle": []}


def load(entries, path):
    """ENTRIES (the config's sources) as [Source]; ConfigError naming what is wrong."""
    out = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not isinstance(e.get("url"), str):
            raise ConfigError(f"{path}: sources[{i}] needs a name and a url")
        e = without(e, SOURCE_RETIRED)
        bad = [k for k, v in e.items() if k not in SOURCE_KEYS or not isinstance(v, SOURCE_KEYS[k])]
        if bad:
            raise ConfigError(f"{path}: sources[{i}] ({e['name']}): {', '.join(sorted(bad))}: not "
                              f"{', '.join(SOURCE_KEYS)} of their types")  # fmt: skip
        if not MATCH.match(e.get("match", "")):
            raise ConfigError(f'{path}: sources[{i}] ({e["name"]}): match is label matchers, account=~"t1.*"')
        qos = e.get("qos", {})
        if not all(isinstance(v, str) for v in qos.values()):
            raise ConfigError(f"{path}: sources[{i}] ({e['name']}): qos maps a QoS to this site's name")
        out.append(Source(e["name"], e["url"], e.get("token", ""), e.get("match", "").strip(), qos))
    if len({s.name for s in out}) != len(out):
        raise ConfigError(f"{path}: sources: each name once")
    return sorted(out, key=lambda s: order.host(s.name))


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


def silent(failures):
    """The names of the sources that did not answer, of FAILURES ("name: why")."""
    return sorted({f.split(":", 1)[0] for f in failures}, key=order.host)


def answers(source):
    """Whether SOURCE answers now."""
    try:
        client(source, 10).query("vector(1)")
    except (RuntimeError, OSError, ValueError):
        return False
    return True


def of(rows, source):
    """ROWS of SOURCE alone."""
    return [r for r in rows if r.get("source") == source]


def _number(result):
    """The one figure a query gave, 0 for none."""
    return int(float(result[0]["value"][1])) if result else 0


def gpus_now(sources, failures, idle=lambda prom: []):
    """{source: {held, configured, util, outside, waiting, down, idle}}: the GPUs its jobs
    hold now, its GPUs (none for a share of another cluster), the mean utilisation over ten
    minutes of those held and of those used outside Slurm (None without one), how many are
    used outside Slurm, its waiting (jobs, GPUs), its nodes out, and the jobs leaving their
    GPUs idle (IDLE(prometheus), usage_report's rule); a share has its held and its
    utilisation alone. A source that does not answer is named in FAILURES, one of the
    site's own with SILENT's figures."""
    out = {}
    for s in sources:
        sel = f"{{{s.match}}}" if s.match else ""
        used = f"max by (host, device) (job_device:dcgm_gpu_util_ratio:max{sel})"
        try:
            prom = client(s)
            held = prom.query(f"count(max by (node, gpu) (slurm_gpu_allocated{sel}))")
            used = used if s.match else f"({used} or {OUTSIDE_GPUS})"
            util = prom.query(f"avg(avg_over_time({used}[10m:1m]) and on (host, device) {used})")
            own = {} if s.match else {k: _number(prom.query(q)) for k, q in OWN.items()}
            leaving = [] if s.match else idle(prom)
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            if not s.match:
                out[s.name] = dict(SILENT)
            continue
        out[s.name] = {
            "held": _number(held),
            "configured": own.get("configured") or None,
            "util": float(util[0]["value"][1]) if util else None,
            "outside": own.get("outside", 0),
            "waiting": (own.get("jobs", 0), own.get("gpus", 0)),
            "down": own.get("down", 0),
            "idle": leaving,
        }
    return out


def disk_of(device):
    """The disk DEVICE (a filesystem's, /dev/nvme0n1p1) is on: nvme0n1."""
    m = PARTITION.match(device)
    return m.group(1) if m else device


def raid_media(prom, at=None):
    """{device: SSD or HDD} of each volume of a RAID controller, by its drives
    (cluster_tools.raid_metrics): Linux sees the volume as one disk and calls it
    rotational whatever it is made of. HDD where one drive is."""
    drives = {}
    for r in prom.query("max by (controller, dg, media) (raid_pd_info)", at=at):
        m = r["metric"]
        drives.setdefault((m.get("controller"), m.get("dg")), set()).add(m.get("media"))
    out = {}
    for r in prom.query("max by (controller, dg, device) (raid_vd_info)", at=at):
        m = r["metric"]
        media = drives.get((m.get("controller"), m.get("dg")), set())
        if m.get("device") and media and media <= set(KINDS.values()):
            out[m["device"].rpartition("/")[2]] = "HDD" if "HDD" in media else "SSD"
    return out


def collect_disks(sources, mounts, failures, at=None):
    """[{source, mount, kind, size, used}] of every own source's filesystems whose mount
    point MOUNTS (a regex) matches, one row a device (the first mount point by name: a
    bind mount of the same is not counted twice); kind SSD or HDD by the disk's flag, a RAID
    volume's by its drives. AT: as of that time (default now)."""
    rows = []
    sel = f'{{mountpoint=~"{mounts}", fstype!~"{PSEUDO}"}}'
    for s in own(sources):
        try:
            prom = client(s)
            sizes = prom.query(f"max by (device, mountpoint) (node_filesystem_size_bytes{sel})", at=at)
            avail = prom.query(f"max by (device, mountpoint) (node_filesystem_avail_bytes{sel})", at=at)
            disks = prom.query("max by (device, rotational) (node_disk_info)", at=at)
            volumes = raid_media(prom, at)
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            continue
        kind = {
            d["metric"].get("device"): KINDS.get(d["metric"].get("rotational"), OTHER_KIND) for d in disks
        }
        kind.update(volumes)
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


def collect_people(sources, disks, names, failures, at=None):
    """{(source, mount): [(user, bytes used)]} of every mount of DISKS (collect_disks'), from
    its server's quota accounting (roles/disk_quota), the largest first: the people NAMES
    (the roster; every user without one). A mount nobody is counted on has none. AT as
    collect_disks'."""
    out = {}
    for s in own(sources):
        mounts = [d["mount"] for d in disks if d["source"] == s.name]
        if not mounts:
            continue
        try:
            rows = client(s).query("max by (filesystem, user) (disk_quota_used_bytes)", at=at)
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"{s.name}: {e}")
            continue
        for mount in mounts:
            mine = [(r["metric"].get("user", ""), float(r["value"][1])) for r in rows
                    if r["metric"].get("filesystem") == mount]  # fmt: skip
            out[(s.name, mount)] = sorted(
                (r for r in mine if r[1] > 0 and (not names or r[0] in names)), key=lambda r: (-r[1], r[0])
            )
    return out


# How many of each mount's largest users a server's table names beside its largest over
# all its mounts: the one filling a small disk is seen there too.
OF_EACH_MOUNT = 3
DISK_COLUMNS = ("mount", "kind", "used", "size", "full")


def mounts_table(disks):
    """One server's DISKS (collect_disks' rows): each mount, its disk's kind, its use."""
    return cards.grid(
        DISK_COLUMNS,
        [(d["mount"], d["kind"], size(d["used"]), size(d["size"]), bar(100 * d["used"] / d["size"] if d["size"] else None))
         for d in disks],
    )  # fmt: skip


def people_table(mounts, tops, top=None):
    """One server's people by what they hold on each of MOUNTS and in all, the largest
    first: a row a person, a column a mount, so one table says who fills which disk. TOPS:
    {mount: collect_people's rows}. TOP: that many people, and OF_EACH_MOUNT of every
    mount's own (None: everyone). "" for nobody."""
    held = {}
    for mount in mounts:
        for user, used in tops.get(mount, ()):
            held.setdefault(user, {})[mount] = used
    ranked = sorted(held, key=lambda u: (-sum(held[u].values()), u))
    if top is not None:
        first = {u for m in mounts for u, _ in tops.get(m, ())[:OF_EACH_MOUNT]} | set(ranked[:top])
        ranked = [u for u in ranked if u in first]
    body = [
        (u, size(sum(held[u].values())), *(size(held[u][m]) if m in held[u] else "-" for m in mounts))
        for u in ranked
    ]
    return cards.grid(("user", "total", *map(cards.Name, mounts)), body) if body else ""


def shared_note(each):
    """Why the users of a mount add up to more than is used on it, where they do (EACH:
    servers' rows): files made by copying share their blocks (XFS reflinks, which cp makes
    by default), and the quota counts them whole for each. "" where none does."""
    places = [
        f"{name}:{d['mount']}"
        for name, mine, tops in each
        for d in mine
        if sum(used for _, used in tops.get(d["mount"], ())) > d["used"] > 0
    ]
    if not places:
        return ""
    return (
        f"{', '.join(places)}: copies of a file share its space there, but each counts in full for its owner."
    )


def servers(names, disks, people):
    """[(server, its DISKS' rows, {mount: its people})] of every one of NAMES, in order."""
    out = []
    for name in names:
        mine = [d for d in disks if d["source"] == name]
        out.append((name, mine, {d["mount"]: people.get((name, d["mount"]), []) for d in mine}))
    return out


def fullest(disks):
    """The mount of DISKS filled the most, as the notification says it: "/media/ssd 91%"."""
    if not disks:
        return "no figures"
    d = max(disks, key=lambda d: d["used"] / d["size"] if d["size"] else 0)
    return f"{d['mount']} {share(d['used'], d['size'])}"


def share(used, total):
    return f"{used / total:.0%}" if total else "-"


@cards.in_status
def disk_message(now, sources, disks, people=None, failures=()):
    """(card, thread) of the site's storage status: the card a part for each of the site's
    own SOURCES, in their order: its every mount, how full, then its largest users with what
    each holds on each mount (people_table of PEOPLE, collect_people's). A server without
    DISKS has its part too, which says why: it is in FAILURES (NO_ANSWER) or not
    (NO_FIGURES). The thread names each server's every person."""
    stamp = dates.day(now)
    quiet = silent(failures)
    each = servers([s.name for s in own(sources)], disks, people or {})
    text = f"{cards.status_title('disk')} {stamp}: " + (
        ", ".join(f"{name} {fullest(mine)}" for name, mine, _ in each) or "no figures"
    )
    blocks, thread = [cards.status("disk", stamp)], []
    for name, mine, tops in each:
        if not mine:
            blocks += cards.part(name, NO_ANSWER if name in quiet else NO_FIGURES)
            continue
        mounts = [d["mount"] for d in mine]
        first, everyone = people_table(mounts, tops, cards.top()), people_table(mounts, tops)
        blocks += cards.part(name, mounts_table(mine), cards.sub(cards.TOP_TITLE, first) if first else "")
        if everyone:
            thread.append((f"{name} {stamp}", cards.part(cards.titled("per_user", name), everyone)))
    notes = [f"{cards.TITLES['per_user']} in the thread." if thread else stamp, shared_note(each)]
    blocks.append(cards.note("\n".join(n for n in notes if n)))
    return (text, blocks), thread
