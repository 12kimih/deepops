"""disk_report: the daily disk usage report, from the disk quota metrics.

    data = collect(prometheus, now)        -> what every counted filesystem holds, or None
    (text, blocks), thread = render(data, people=...)
    over_warn(data)                        -> the people past a warn level, with figures
    row_key(row)                           -> the key of a person's notices (cluster_tools.notices)
    at_hard(key)                           -> whether that key is of a hard limit, the one told
    purge = collect_purge(prometheus)      -> each person's files the scratch cleanup lists
    purge_key(user, entry), purge_dm_text(user, entry)

For each of the people's filesystems (shown(): those whose users' space has a level,
roles/disk_quota; a filesystem only counted, such as a login node's own disk, is the
operators', watched by the alerts), the disk: how full, how much is
free and how that changed in a day, its largest users (top_group) and everyone past
a level; in the thread its users among PEOPLE (the roster's active logins), every one,
largest first, with their day's growth and their levels, and everyone else (root, the
services, people who left) in a table of their own; the projects (directory trees with
one limit). Everyone past a warn level is named: the
warn level only notifies, and the hard limit is the one the kernel enforces (over NFS the
refusal reaches a program at a later write, fsync or close: docs/deepops/disk-quota.md).
A person is told by DM at a hard limit the kernel enforces, when it starts and again
only after it cleared (usage_report disk_due, every 5 minutes), and never at a warn
level or a limit only announced; the card names everyone past a
level every day, as text, never a mention. How full a filesystem is shows on its gauge
alone: nobody is told of it (a second notice of the same people,
retired). The thread lists each
filesystem's folders worth cleaning (cluster_tools.cleanup's metrics: unused past the
stale period, the largest and longest unused first). It reads
Prometheus and changes nothing;
cluster_tools.usage_report --disk posts it.
Python 3.9 or newer, standard library only.
"""

import re
from collections import defaultdict
from datetime import datetime

from .i18n import tr
from . import cards, dates, rules
from .render import count, files, size
from .site import host_key
from .slack import bar, escape, pages

DAY = 86400
# The card's and the thread's titles, nouns (the glossary's title forms).
TITLE = cards.status_title("disk")  # the card's header (cluster_bot.restyle knows the card by it)
PAST_TITLE = cards.TITLES["past_users"]
PROJECTS_TITLE = cards.TITLES["past_projects"]
CLEANUP_TITLE = cards.TITLES["cleanup"]
# Its table's header (cluster_bot.restyle carries an earlier one to it).
CLEANUP_COLUMNS = ("folder", "owner", "size", "unused")
OTHERS_TITLE = cards.TITLES["other_accounts"]
# The thread's table of each place's people (cluster_bot.restyle reads it back).
PEOPLE_TITLE = cards.TITLES["per_user"]
# When a host's usage is older than this, the report says so (the alert fires at an hour).
STALE = 3600
# The command that shows a person their own use, on any host (cluster_tools.disk_usage):
# every notice and refusal about disk use names it.
USAGE = rules.BY_ID["disk"].check

# The disks behind the counted filesystems: node_exporter's mount point is the quota
# metrics' filesystem.
_COUNTED = (
    "label_replace(count by (instance, filesystem) (disk_quota_used_bytes or disk_quota_project_used_bytes),"
    ' "mountpoint", "$1", "filesystem", "(.*)")'
)


def lately(metric):
    """METRIC, and of a host that does not report it now what it last did within a day: a
    host that is off keeps its place in the day's report, whose note says since when it is
    silent (render's stale). A host that reports now has its own series alone."""
    return f"({metric} or (last_over_time({metric}[1d]) unless on (instance) {metric}))"


def disk_query(metric):
    return f"max by (instance, host, mountpoint) ({metric}) and on (instance, mountpoint) {_COUNTED}"


def place_key(key):
    """The order of a (host, filesystem, ...) key: the hosts in the inventory's order."""
    return (host_key(key[0]), *key[1:])


def host_of(metric):
    """The host a series came from: its host label, else its instance without the port."""
    return metric.get("host") or metric.get("instance", "").rsplit(":", 1)[0]


def series(prom, expr, labels, at=None):
    """{(host, *LABELS' values): value} of the instant query EXPR."""
    return {
        (host_of(r["metric"]),) + tuple(r["metric"].get(name, "") for name in labels): float(r["value"][1])
        for r in prom.query(expr, at=at)
    }


def _usage(prom, now, used, limits, inode_used, inode_limits, labels, starts=""):
    """{key: {used, before, warn, hard, inodes, inode_warn, inode_hard, from}}: the bytes
    now and a day ago (None when it was not counted then), the levels (0 none) and, for
    a limit announced and not enforced yet, when it is (STARTS; 0 enforced)."""
    out = {}
    before = series(prom, used, labels, at=now - DAY)
    for k, v in series(prom, used, labels, at=now).items():
        out[k] = {"used": v, "before": before.get(k), "warn": 0, "hard": 0,
                  "inodes": 0, "inode_warn": 0, "inode_hard": 0, "from": 0}  # fmt: skip
    for field, expr in (
        ("from", starts),
        ("warn", f'{limits}{{kind="warn"}}'),
        ("hard", f'{limits}{{kind="hard"}}'),
        ("inodes", inode_used),
        ("inode_warn", f'{inode_limits}{{kind="warn"}}' if inode_limits else ""),
        ("inode_hard", f'{inode_limits}{{kind="hard"}}' if inode_limits else ""),
    ):
        if expr:
            for k, v in series(prom, expr, labels, at=now).items():
                if k in out:
                    out[k][field] = v
    return out


def shown(users, projects, reported=None):
    """The (host, filesystem) places the report shows: the people's, where anyone's space
    has a level (a person's or a project's); while no place has one (quotas only count,
    before limits are chosen), every counted place. A place REPORTED ({place: 0 or 1},
    disk_quota_filesystem_reported) says 0 for is left out either way: a guard on a host's
    own disk (roles/disk_quota report: false), shown to each person in `usage storage`."""
    guards = {k for k, v in (reported or {}).items() if not v}
    counted = {k[:2] for k in users} | {k[:2] for k in projects}
    limits = {k[:2] for k, e in (*users.items(), *projects.items()) if limited(e)} - guards
    return limits or (counted - guards)


class Lately:
    """PROM, every instant query of a metric asked as lately() has it (a query that is more
    than a metric's name and labels goes as it is)."""

    METRIC = re.compile(r"^[a-zA-Z_:][\w:]*(\{[^{}]*\})?$")

    def __init__(self, prom):
        self.prom = prom

    def query(self, expr, at=None):
        return self.prom.query(lately(expr) if self.METRIC.match(expr) else expr, at=at)


def collect(prom, now, quiet=False):
    """Everything the report shows as of NOW (a Unix time: every query is asked at it, so
    an earlier day's report is drawn from what Prometheus held then), or None when no disk
    usage is counted anywhere. "disks" holds the places shown (shown()), "hidden" those
    only counted, left out (cluster_bot.restyle takes them from the earlier cards too).
    QUIET: with the hosts silent for less than a day, as they last reported (Lately): for the
    report people read, never for a notice or a hold."""
    prom = Lately(prom) if quiet else prom
    users = _usage(
        prom, now, "disk_quota_used_bytes", "disk_quota_limit_bytes",
        "disk_quota_used_inodes", "disk_quota_limit_inodes", ("filesystem", "user"),
        "disk_quota_limit_from_timestamp_seconds",
    )  # fmt: skip
    projects = _usage(
        prom, now, "disk_quota_project_used_bytes", "disk_quota_project_limit_bytes",
        "", "", ("filesystem", "project"),
    )  # fmt: skip
    if not users and not projects:
        return None
    shared = exports(prom, at=now)
    for k, entry in [*users.items(), *projects.items()]:
        entry["shared"] = k[:2] in shared
    sizes = series(prom, disk_query("node_filesystem_size_bytes"), ("mountpoint",), at=now)
    avail = series(prom, disk_query("node_filesystem_avail_bytes"), ("mountpoint",), at=now)
    avail_before = series(prom, disk_query("node_filesystem_avail_bytes"), ("mountpoint",), at=now - DAY)
    reported = series(prom, "disk_quota_filesystem_reported", ("filesystem",), at=now)
    places = shown(users, projects, reported)
    hidden = ({k[:2] for k in users} | {k[:2] for k in projects}) - places
    disks = {
        k: {"size": sizes.get(k), "avail": avail.get(k), "avail_before": avail_before.get(k)}
        for k in sorted(places, key=place_key)
    }
    reported = {
        k[0]: v for k, v in series(prom, "disk_quota_last_success_timestamp_seconds", (), at=now).items()
    }
    cleanup = {k: v for k, v in collect_cleanup(prom, now).items() if k in places}
    owners = defaultdict(list)
    for host, filesystem, project, owner in sorted(
        series(prom, "disk_quota_project_owner", ("filesystem", "project", "owner"), at=now)
    ):
        owners[(host, filesystem, project)].append(owner)
    # A project's parts and whose each is (disk_quota_project_part_bytes: the shared
    # data's entries, by its ledger), the largest first.
    parts = defaultdict(list)
    for (host, filesystem, project, part, owner, held), held_bytes in series(
        prom, "disk_quota_project_part_bytes", ("filesystem", "project", "part", "user", "held"), at=now
    ).items():
        parts[(host, filesystem, project)].append(
            {"part": part, "owner": owner, "held": held, "bytes": held_bytes}
        )
    for found in parts.values():
        found.sort(key=lambda p: (-p["bytes"], p["part"]))
    return {"now": now, "disks": disks, "hidden": sorted(hidden, key=place_key), "users": users,
            "projects": projects, "owners": dict(owners), "parts": dict(parts), "reported": reported,
            "cleanup": cleanup,
            "shared": sorted(shared & (places | set(hidden)), key=place_key)}  # fmt: skip


def collect_cleanup(prom, at=None):
    """{(host, filesystem): [{path, user, bytes, unused_days}]}, the most worth cleaning
    first (cluster_tools.cleanup's metrics, from whichever host scanned), now or AT."""
    nbytes = series(prom, "disk_cleanup_candidate_bytes", ("filesystem", "path", "user"), at=at)
    unused = series(prom, "disk_cleanup_candidate_unused_days", ("filesystem", "path", "user"), at=at)
    out = {}
    for k, v in nbytes.items():
        out.setdefault(k[:2], []).append(
            {"path": k[2], "user": k[3], "bytes": v, "unused_days": int(unused.get(k, 0))}
        )
    for rows in out.values():
        rows.sort(key=lambda c: (-(c["bytes"] * c["unused_days"]), c["path"]))
    return out


def past(entry):
    """What of ENTRY is past its levels: [(what, used, level, kind)], hard first."""
    out = []
    for kind in ("hard", "warn"):
        for what, used, level in (
            ("space", entry["used"], entry[kind]),
            ("files", entry["inodes"], entry[f"inode_{kind}"]),
        ):
            # At the hard limit the kernel has refused the write that would pass it.
            if level and (used >= level if kind == "hard" else used > level):
                if not any(w == what for w, _, _, _ in out):
                    out.append((what, used, level, kind))
    return out


def limited(entry):
    """Whether ENTRY has any level (a filesystem disk_quota only counts has none)."""
    return any(entry.get(k) for k in ("warn", "hard", "inode_warn", "inode_hard"))


def enforced(entry):
    """Whether ENTRY's hard limit is the kernel's now: else it is announced (its "from"),
    told about as if it were, and refuses nothing and holds no one yet."""
    return not entry.get("from")


def starts_at(entry):
    """The moment an announced limit starts, as every text says it: its day, "2026-12-09",
    and its time too where it is not the day's first minute, "2026-12-09 10:00" (a limit
    that starts in working hours, after a maintenance). The one reading of the limit's
    "from" (disk_quota_limit_from_timestamp_seconds, the time roles/disk_quota enforces
    it from), for every place a person reads it: the DM, `usage storage`, the card's note."""
    at = datetime.fromtimestamp(entry["from"])
    return dates.day(at) if (at.hour, at.minute) == (0, 0) else dates.minute(at)


def starts_text(entry):
    """When an announced limit starts: "2026-12-09부터"."""
    return tr("{day}부터").format(day=starts_at(entry))


# What an enforced hard limit means for the person at it, each said one way: the kernel
# refuses the write that would pass it (an NFS client learns of it when it writes back:
# at a later write, fsync or close, nfs(5)); the site holds their new jobs while its submit
# hold on disk is on (cluster_tools.submit_holds), until they are under it again.
REFUSED = "쓰기 거부"
HELD = "새 잡 제출 보류"
RELEASED = "한도 아래로 내려가면 해제"


def consequences(holds):
    """What a hard limit does once enforced, with HOLDS (the site's submit hold on disk):
    "쓰기 거부, 새 잡 제출 보류 (한도 아래로 내려가면 해제)", or the refusal alone."""
    return f"{tr(REFUSED)}, {tr(HELD)} ({tr(RELEASED)})" if holds else tr(REFUSED)


def level_text(kind, used, level, hard, figure, enforced_now=True):
    """Where a person or project at USED stands, as a noun phrase: "한도 10T 도달" at an
    enforced hard limit, "한도 10T 초과" past it (what was there before the limit came) or
    past one announced (nothing stops at it yet), "경고 수준 9T 초과, 한도 10T" past a
    warning level; FIGURE writes the amounts, and two it writes alike are equal."""
    if kind == "hard":
        at = enforced_now and (used <= level or figure(used) == figure(level))
        return (tr("한도 {level} 도달") if at else tr("한도 {level} 초과")).format(level=figure(level))
    text = tr("경고 수준 {level} 초과").format(level=figure(level))
    return text + (tr(", 한도 {hard}").format(hard=figure(hard)) if hard else "")


def over_warn(data):
    """[(host, filesystem, user, entry, past)] for everyone past a level, worst first."""
    rows = [(*k, e, past(e)) for k, e in data["users"].items() if past(e)]
    return sorted(rows, key=lambda r: (r[4][0][3] != "hard", -r[3]["used"], place_key(r[:3])))


def projects_past(data):
    """Lines for the card: each project past a level (the shared data's budget among
    them, cluster_tools.shared_data), the hard limit first."""
    rows = sorted(
        ((k, e, past(e)[0]) for k, e in data["projects"].items() if past(e)),
        key=lambda r: (r[2][3] != "hard", -r[1]["used"], place_key(r[0])),
    )
    lines = []
    for (host, fs, project), entry, (_, used, level, kind) in rows:
        state = level_text(kind, used, level, entry["hard"], size, enforced(entry))
        lines.append(
            f"- {cards.mark(state_of(kind))}{project} ({where(host, fs, entry.get('shared'))}): {size(used)}, {state}"
        )
    return lines


def projects_owned(data, owner=None):
    """[(host, filesystem, project, entry, past, owner)] for every project past a level,
    once per owner of it (disk_quota_project_owner: the people who answer for the tree;
    only OWNER's when given), the hard limit first: the rows the owners' DMs and their
    `usage storage` are written from. A project without an owner has no row: its alert is
    the administrators'."""
    rows = [
        (*k, e, past(e), who)
        for k, e in data["projects"].items()
        if past(e)
        for who in data.get("owners", {}).get(k, [])
        if owner is None or who == owner
    ]
    return sorted(rows, key=lambda r: (r[4][0][3] != "hard", -r[3]["used"], place_key(r[:3]), r[5]))


def project_key(row):
    """A row of projects_owned's key in the notices' record, as row_key's: " hard" at a
    hard limit (at_hard reads it)."""
    host, filesystem, project, _, levels, owner = row
    return f"{host} {filesystem} project {project} {owner}" + (" hard" if levels[0][3] == "hard" else "")


# The parts of a project a DM lists, the largest: the rest is a count.
PARTS_SHOWN = 10


def parts_of(data, key, owner):
    """OWNER's parts of the project KEY (host, filesystem, project), the largest first:
    the parts a person holds themselves (held "person")."""
    return [p for p in data.get("parts", {}).get(key, []) if p["owner"] == owner and p["held"] == "person"]


def part_lines(found):
    """FOUND (parts_of) a bullet each, PARTS_SHOWN at most and the rest counted."""
    lines = [f"- `{p['part']}`: {size(p['bytes'])}" for p in found[:PARTS_SHOWN]]
    if len(found) > PARTS_SHOWN:
        lines.append(f"- 외 {len(found) - PARTS_SHOWN}개")
    return lines


def project_dm_text(row, data=None):
    """The note to an owner of a project at its hard limit (no other is told), facts
    only: where, which project, how much, the limit, and the parts of it that are theirs (DATA's
    parts: the shared data's entries they asked for)."""
    place, amount, state, _ = describe(row[:5])
    mine = parts_of(data or {}, row[:3], row[5])
    lines = [f"`{place}` 프로젝트 `{row[2]}` 사용량 {amount}: {state}"]
    if mine:
        lines += [f"내 폴더 {len(mine)}개 {size(sum(p['bytes'] for p in mine))}:", *part_lines(mine)]
    return "\n".join(lines)


def state_of(kind):
    """The mark of a level reached (cluster_tools.rules states): a hard limit acts, a
    warning level warns."""
    return "act" if kind == "hard" else "warn"


def row_key(row):
    """A row of over_warn's key in the notices' record: "host filesystem user" past a warn
    level, with " hard" at a hard limit (at_hard reads it)."""
    return " ".join(row[:3]) + (" hard" if row[4][0][3] == "hard" else "")


def at_hard(key):
    """Whether a row_key or project_key is of a hard limit."""
    return key.endswith(" hard")


def told_of(row, key):
    """Whether the person of ROW (over_warn's or projects_owned's) is told of it by DM,
    KEY its key: at a hard limit the kernel enforces, the one level a DM is of (notices
    kind disk-hard). A warn level and an announced limit are shown, never sent (no notice ahead of a limit)."""
    return at_hard(key) and enforced(row[3])


# The NFS exports the clients mount, as their mounts name them ("server:/path",
# node_mountstats' export label): a place shared by every node.
EXPORTS = "count by (export) (node_mountstats_nfs_age_seconds_total)"


def exports(prom, at=None):
    """{(host, filesystem)} of the places the nodes mount over NFS (EXPORTS)."""
    out = set()
    for r in prom.query(EXPORTS, at=at) if at is not None else prom.query(EXPORTS):
        host, _, path = r["metric"].get("export", "").partition(":")
        if host and path:
            out.add((host, path))
    return out


def where(host, filesystem, shared=False):
    """A place as every message names it: a SHARED filesystem by its
    path alone ("/home": the same on every node), a node's own disk with its host
    ("master:/")."""
    return filesystem if shared else f"{host}:{filesystem}"


def named(data, key):
    """The place KEY (host, filesystem) of DATA (collect) as where() names it."""
    return where(*key[:2], tuple(key[:2]) in {tuple(k) for k in data.get("shared", ())})


def change(now, before):
    """A day's change of a usage: +3.2G, -512M, 0, or new (not counted a day ago)."""
    if before is None:
        return "new"
    d = now - before
    return "0" if abs(d) < 1024**2 else ("+" if d > 0 else "") + size(d)


def _level(entry, kind):
    return size(entry[kind]) if entry[kind] else "-"


def amounts(row):
    """(where, what, used, level, kind, hard limit) of a row of over_warn, in no language:
    WHAT is space (bytes) or files, KIND warn or hard (announced or enforced: enforced()
    of the row's entry). The notices word them (describe), and so does the submit hold
    (cluster_tools.submit_holds)."""
    host, filesystem, _, entry, levels = row
    what, used, level, kind = levels[0]
    return (
        where(host, filesystem, entry.get("shared")),
        what,
        used,
        level,
        kind,
        entry["hard"] if what == "space" else entry["inode_hard"],
    )


def describe(row):
    """(where, how much, how it stands, at the hard limit) for a row of over_warn, the
    state as level_text writes it. The state is only where the person stands: when a
    limit starts is said once, by the card's note and the DM."""
    place, what, used, level, kind, hard = amounts(row)
    figure = size if what == "space" else files
    return place, figure(used), level_text(kind, used, level, hard, figure, enforced(row[3])), kind == "hard"


def past_line(row):
    """A person past a level on the card, named as text (a record never mentions), its
    state's mark first: an orange circle past a warning level, a red one at a limit."""
    _, amount, state, hard = describe(row)
    return f"- {cards.mark(state_of('hard' if hard else 'warn'))}{escape(row[2])}: {amount} ({state})"


def announced_note(data):
    """The card's one line on limits announced but not yet enforced: from when which
    filesystems' limits start ("Limits start 2026-12-09 10:00 (login:/)", starts_at),
    "" when none is. Said once for the card, never per person."""
    moments = {}
    for (host, filesystem, _), e in data["users"].items():
        if (e["hard"] or e["inode_hard"]) and not enforced(e):
            moments.setdefault((e["from"], starts_at(e)), set()).add((host, filesystem))
    return "\n".join(
        f"Limits start {said} ({', '.join(named(data, k) for k in sorted(places, key=place_key))})"
        for (_, said), places in sorted(moments.items())
    )


def disk_line(disk):
    """A disk's gauge and figures on one line: how full, what is free of its size, the
    day's change; "no figures" without node_exporter's figures."""
    if not disk["size"] or disk["avail"] is None:
        return f"`{bar(None)}` no figures"
    used = disk["size"] - disk["avail"]
    line = f"`{bar(100 * used / disk['size'])}` {size(disk['avail'])} free of {size(disk['size'])}"
    if disk["avail_before"] is not None:
        line += f", {change(used, disk['size'] - disk['avail_before'])} in a day"
    return line


def fill_of(disk):
    """How full DISK is (0-1), None without figures."""
    if not disk["size"] or disk["avail"] is None:
        return None
    return (disk["size"] - disk["avail"]) / disk["size"]


def top_group(rows):
    """A place's largest users on the card, the group cards.sub writes: ROWS [(user, its
    size as shown)], largest first; "" for none. cluster_bot.restyle writes it into an
    earlier card from the thread's table of the same people."""
    first = list(rows)[: cards.top()]
    return cards.sub(cards.TOP_TITLE, cards.grid(("user", "used"), first)) if first else ""


def users_of(data, key, people=()):
    """([(user, entry)] of PEOPLE, [(user, entry)] of everyone else) on the place KEY,
    largest first; with no PEOPLE (no roster) every user is one of the people."""
    everyone = sorted(
        ((u, e) for (h, f, u), e in data["users"].items() if (h, f) == tuple(key)),
        key=lambda r: (-r[1]["used"], r[0]),
    )
    mine = [r for r in everyone if not people or r[0] in people]
    return mine, [r for r in everyone if people and r[0] not in people]


@cards.in_status
def render(data, *, people=(), stale_days=0):
    """The summary card (text, blocks) and the thread [(text, blocks)]. The card has a
    part per filesystem: its gauge, its largest users (top_group, among PEOPLE) and
    everyone past a level there, each a bullet named as text: the status channel is a
    public record and never mentions anyone (decision 12, 2026-11-28; the people at a hard
    limit are told by DM, and the DM alone says what it means for their jobs). Then the projects past a level. The thread holds each
    filesystem's people, every one, everyone else, the projects and the folders worth
    cleaning. With no PEOPLE (no roster) every user is ranked."""
    stamp = dates.day(data["now"])
    rows = over_warn(data)
    full = [
        f"{named(data, k)} {100 * f:.0f}%" for k, d in data["disks"].items() if (f := fill_of(d)) is not None
    ]
    text = f"{TITLE} {stamp}: " + (", ".join(full) or "no figures")
    if rows:
        text += f", {len(rows)} over the warning level"
    card = [cards.status("disk", stamp)]
    for key, disk in data["disks"].items():
        mine = [r for r in rows if tuple(r[:2]) == tuple(key)]
        past_rows = cards.sub(PAST_TITLE, "\n".join(past_line(r) for r in mine)) if mine else ""
        top = top_group((u, size(e["used"])) for u, e in users_of(data, key, people)[0])
        card += cards.part(named(data, key), disk_line(disk), top, past_rows)
    shared = projects_past(data)
    if shared:
        card += cards.part(PROJECTS_TITLE, "\n".join(shared))
    stale = [
        f"{h} (last {dates.minute(t)})"
        for h, t in sorted(data["reported"].items(), key=lambda r: host_key(r[0]))
        if data["now"] - t > STALE
    ]
    notes = [announced_note(data)] if announced_note(data) else []
    if stale:
        notes.append(f"No recent report: {', '.join(stale)}")
    notes.append(f"{PEOPLE_TITLE} and {CLEANUP_TITLE.lower()} in the thread.")
    card.append(cards.note("\n".join(notes)))

    detail = []
    for key in data["disks"]:
        mine, others = users_of(data, key, people)
        if not mine and not others:
            continue
        if mine:
            body = [
                (u, size(e["used"]), change(e["used"], e["before"]), _level(e, "warn"), _level(e, "hard"))
                for u, e in mine
            ]
            detail += cards.part(
                cards.titled("per_user", named(data, key)),
                cards.grid(("user", "used", "day", "warn", "limit"), body),
            )
        if others:
            body = [(u, size(e["used"]), change(e["used"], e["before"])) for u, e in others]
            total = size(sum(e["used"] for _, e in others))
            detail += cards.part(
                cards.titled("other_accounts", named(data, key)), cards.grid(("account", "used", "day"), body)
            )
            detail.append(cards.note(f"{OTHERS_TITLE}: root, services, ended accounts. Total {total}"))
    if data["projects"]:
        body = [
            (
                p,
                named(data, (h, f)),
                size(e["used"]),
                change(e["used"], e["before"]),
                _level(e, "warn"),
                _level(e, "hard"),
            )
            for (h, f, p), e in sorted(data["projects"].items(), key=lambda r: place_key(r[0]))
        ]
        detail += cards.part(
            cards.TITLES["per_project"],
            cards.grid(("project", "place", "used", "day", "warn", "limit"), body),
        )
        detail.append(cards.note("Project: a directory whose people share one limit."))
    for key, rows_ in sorted((data.get("cleanup") or {}).items(), key=lambda r: place_key(r[0])):
        body = [(c["path"], c["user"], size(c["bytes"]), f"{c['unused_days']}d") for c in rows_]
        detail += cards.part(cards.titled("cleanup", named(data, key)), cards.grid(CLEANUP_COLUMNS, body))
        detail.append(
            cards.note(f"Folders unused for over {stale_days} days, the largest and longest unused first.")
        )
    thread = pages(f"{TITLE} details", detail)
    return (text, card), thread


def overage(row):
    """How far past the level it names the person of a row of over_warn is, as text (""
    for not past it): the figure a notice states beside the usage and the level."""
    _, what, used, level, _, _ = amounts(row)
    figure = size if what == "space" else files
    return figure(used - level) if used > level else ""


def dm_text(row, holds=False):
    """The note to someone at an enforced hard limit (a row of over_warn told_of: no
    other is told), facts only, in figures: where,
    how much and the limit; under it how far past it (overage) and what the limit does
    now, with HOLDS the hold on new Slurm jobs too (consequences)."""
    place, amount, state, _ = describe(row)
    over = overage(row)
    facts = [f"`{place}` 사용량 {amount}: {state}"]
    if over:
        facts.append(f"- 초과량: {over}")
    if amounts(row)[5]:
        facts.append(f"- 현재: {consequences(holds)}")
    return "\n".join(facts)


# The scratch space's cleanup (cluster_tools.scratch_space): each person's files listed for
# removal, told once per removal date.


def collect_purge(prom):
    """{"due": {(host, user): {files, bytes, next, stale_days, deferred, listed, enforced}}};
    listed: when the person's newest entry was put on their list (None from an older
    tool); enforced: whether that host's cleanup removes (cluster_tools.enforcement; an
    older tool always did)."""
    files = series(prom, "scratch_space_purge_due_files", ("user",))
    nbytes = series(prom, "scratch_space_purge_due_bytes", ("user",))
    nxt = series(prom, "scratch_space_purge_next_timestamp_seconds", ("user",))
    held = series(prom, "scratch_space_purge_deferred_files", ("user",))
    listed = series(prom, "scratch_space_purge_listed_timestamp_seconds", ("user",))
    stale = {k[0]: v for k, v in series(prom, "scratch_space_purge_stale_days", ()).items()}
    enforced = {k[0]: v for k, v in series(prom, "scratch_space_purge_enforced", ()).items()}
    due = {
        k: {
            "files": int(v),
            "bytes": nbytes.get(k, 0),
            "next": nxt.get(k),
            "stale_days": int(stale.get(k[0], 0)),
            "deferred": int(held.get(k, 0)),
            "listed": listed.get(k),
            "enforced": bool(enforced.get(k[0], 1)),
        }
        for k, v in files.items()
        if v > 0 and nxt.get(k)
    }
    return {"due": due}


# How long a purge notice's key is kept once its date is no longer listed (cluster_tools.
# notices forget): past any scratch grace, so a date listed again is never told twice.
PURGE_FORGET = 90 * DAY


def purge_key(k, entry):
    """A person is told once per removal date: a new date is a new notice. Only a cleanup
    that removes tells anyone (usage_report purge_notices); a record of one on report
    from before 2026-12-14 ("purge-report ...") is read by nothing (purge_told_at reads
    "purge" keys alone) and forgotten (PURGE_FORGET)."""
    return f"purge {k[0]} {k[1]} {dates.day(entry['next'])}"


# A person whose list grew since their last notice is told again, this far apart at
# least: the cleanup removes a file only once a notice reached its owner while the file
# was listed (cluster_tools.scratch_space), so entries listed later wait for this one.
PURGE_AGAIN = 7 * DAY
# When each person's latest notice first reached them, for the cleanup to read from
# Prometheus, and 1 for whom one has reached no one yet.
PURGE_TOLD = "slurm_usage_report_purge_told_timestamp_seconds"
PURGE_MISSED = "slurm_usage_report_purge_undelivered"


def purge_told_at(told):
    """{(host, user): when their latest notice first reached them} of the notices' record
    TOLD ({purge_key: time}; a key is "purge HOST USER DATE")."""
    out = {}
    for key_, at in told.items():
        words = key_.split(" ")
        if len(words) == 4 and words[0] == "purge" and isinstance(at, (int, float)):
            out[(words[1], words[2])] = max(out.get((words[1], words[2]), 0), at)
    return out


def purge_again(entry, last, now):
    """Whether a person told at LAST has entries listed since (ENTRY, collect_purge) and
    is due another notice by now."""
    return bool(
        entry.get("listed") and last is not None and entry["listed"] > last and now - last >= PURGE_AGAIN
    )


def purge_told_metrics(told, missed=()):
    """The textfile of the notices' record (PURGE_TOLD, PURGE_MISSED{scratch_host, user}),
    MISSED the keys of the notices nobody got yet."""
    from .prom import key as series_key
    from .prom import render

    last = purge_told_at(told)
    lost = purge_told_at(dict.fromkeys(missed, 0))
    values = {
        series_key(PURGE_TOLD, scratch_host=host, user=user): int(at)
        for (host, user), at in sorted(last.items())
    }
    values.update({series_key(PURGE_MISSED, scratch_host=host, user=user): 1 for host, user in sorted(lost)})
    return render(values)


def collect_removed(prom):
    """{(host, user): {files, bytes, at}}: what the scratch cleanup's last run removed of
    each person, and when (cluster_tools.scratch_space), as long as its textfile holds
    it: until its next run. No path: a metric names none of a person's files."""
    at = series(prom, "scratch_space_purge_user_removed_timestamp_seconds", ("user",))
    nfiles = series(prom, "scratch_space_purge_user_removed_files", ("user",))
    nbytes = series(prom, "scratch_space_purge_user_removed_bytes", ("user",))
    return {
        k: {"files": int(nfiles[k]), "bytes": nbytes.get(k, 0), "at": v}
        for k, v in at.items()
        if nfiles.get(k)
    }


def removed_key(k, entry):
    """The DM after a cleanup run that removed someone's files: once per run."""
    return f"purged {k[0]} {k[1]} {int(entry['at'])}"


def removed_dm_text(entry):
    """The DM after a cleanup run removed ENTRY's files (collect_removed): how many and how
    much, then, when the cleanup host's record of the run was read (ENTRY's parts,
    cluster_tools.scratch_space removed_units), the units it removed, largest first, as a
    project's parts are listed (part_lines)."""
    lines = [f"정리 완료: {files(entry['files'])} ({size(entry['bytes'])})"]
    return "\n".join(lines + part_lines(entry.get("parts") or []))


def purge_dm_text(k, entry):
    when = dates.day(entry["next"])
    unused = f"{entry['stale_days']}일 넘게 쓰지 않은 {files(entry['files'])} ({size(entry['bytes'])})"
    lines = [f"삭제 예정: {unused}, {when}부터"]
    if entry.get("deferred"):
        lines.append(
            f"그중 연기: {count(entry['deferred'])} (실행 중인 잡이 쓰는 파일, {entry['stale_days']}일 연기)"
        )
    return "\n".join(lines)
