"""What every filesystem holds and whose it is (disk_report): the figures, who is past a level, and
the words of the notices. The daily report's cards are judged on the same places."""

import json
import random

import stub
from judge import NOW, Case

DAY = 86400
G, T = 2**30, 2**40
SITE = json.dumps({"hosts": ["n9", "n2", "n10"]})
_names = iter(range(10**9))
EXPORTS = "count by (export) (node_mountstats_nfs_age_seconds_total)"


def of_disks(metric):
    return (
        f"max by (instance, host, mountpoint) ({metric}) and on (instance, mountpoint) "
        "label_replace(count by (instance, filesystem) (disk_quota_used_bytes or disk_quota_project_used_bytes),"
        ' "mountpoint", "$1", "filesystem", "(.*)")'
    )


SIZE, AVAIL = of_disks("node_filesystem_size_bytes"), of_disks("node_filesystem_avail_bytes")


def lately(metric):
    return f"({metric} or (last_over_time({metric}[1d]) unless on (instance) {metric}))"


def person(place, user, used, before=None, **levels):
    """The series of what USER holds at PLACE ("host:/path")."""
    host, _, path = place.partition(":")
    at = {"host": host, "filesystem": path, "user": user}
    names = {
        "warn": 'disk_quota_limit_bytes{kind="warn"}', "hard": 'disk_quota_limit_bytes{kind="hard"}', "inodes": "disk_quota_used_inodes",
        "inode_warn": 'disk_quota_limit_inodes{kind="warn"}', "inode_hard": 'disk_quota_limit_inodes{kind="hard"}', "starts": "disk_quota_limit_from_timestamp_seconds",
    }  # fmt: skip
    rows = [("disk_quota_used_bytes", at, used)] + [(names[k], at, v) for k, v in levels.items()]
    return rows + ([(("disk_quota_used_bytes", str(NOW - DAY)), at, before)] if before is not None else [])


def project(place, name, used, before=None, owners=(), parts=(), **levels):
    host, _, path = place.partition(":")
    at = {"host": host, "filesystem": path, "project": name}
    rows = [("disk_quota_project_used_bytes", at, used)]
    rows += [(f'disk_quota_project_limit_bytes{{kind="{k}"}}', at, v) for k, v in levels.items()]
    rows += [("disk_quota_project_owner", {**at, "owner": owner}, 1) for owner in owners]
    rows += [("disk_quota_project_part_bytes", {**at, "part": part, "user": user, "held": how}, size) for part, user, how, size in parts]  # fmt: skip
    return rows + (
        [(("disk_quota_project_used_bytes", str(NOW - DAY)), at, before)] if before is not None else []
    )


def disk(place, size=None, avail=None, before=None):
    host, _, path = place.partition(":")
    at = {"instance": f"{host}:9100", "mountpoint": path}
    figures = ((SIZE, size), (AVAIL, avail), ((AVAIL, str(NOW - DAY)), before))
    return [(query, at, value) for query, value in figures if value is not None]


def folder(place, path, user, size, unused=None):
    host, _, filesystem = place.partition(":")
    at = {"host": host, "filesystem": filesystem, "path": path, "user": user}
    rows = [("disk_cleanup_candidate_bytes", at, size)]
    return rows + ([("disk_cleanup_candidate_unused_days", at, unused)] if unused is not None else [])


def series_of(*groups, quiet=False, since=str(NOW - DAY)):
    """What a Prometheus with these rows answers; QUIET: asked for what was said lately; SINCE: the
    time what was held before is asked at, as its server has it."""
    series = {}
    for query, labels, value in (row for group in groups for row in group):
        if isinstance(query, tuple):
            key = (lately(query[0]) if quiet and " " not in query[0] else query[0], since)
        else:
            key = lately(query) if quiet and " " not in query else query
        series.setdefault(key, []).append(stub.sample(str(value), **labels))
    # A day ago nothing was counted, but for what the rows say of it.
    for metric in ("disk_quota_used_bytes", "disk_quota_project_used_bytes", AVAIL):
        series.setdefault((lately(metric) if quiet and " " not in metric else metric, since), [])
    return series


def prometheus(*groups, quiet=False):
    return stub.url(f"disk-{next(_names)}", series=series_of(*groups, quiet=quiet))


def cases():
    out = []

    def add(name, *calls):
        lines = "".join(json.dumps(call, ensure_ascii=False) + "\n" for call in calls)
        out.append(Case(name, "disk_report", stdin=lines, driver="ct-usage", files={"site.json": SITE},
                        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json", "TZ": "Asia/Seoul"}))  # fmt: skip

    def report(name, *groups, user="ann"):
        quiet = prometheus(*groups, quiet=True)
        add(
            f"report: {name}",
            ["disk", prometheus(*groups), NOW, None, user],
            ["disk", quiet, NOW, NOW - DAY, user],
        )
        add(f"card: {name}", ["disk_card", quiet, NOW, NOW - DAY, "2026-12-25", [], 60], ["disk_card", quiet, NOW, NOW - DAY, "2026-12-25", ["ann", "bob", "김"], 90])  # fmt: skip

    home = "n2:/home"
    mounted = [(EXPORTS, {"export": home}, 1)]
    report("nothing counted")
    report("a disk alone", disk(home, 10 * T, T))
    for name, levels in {
        "under every level": {"warn": 9 * G, "hard": 10 * G}, "at the warning level": {"warn": 5 * G}, "past the warning level": {"warn": 5 * G - 1}, "past it, with a limit": {"warn": 4 * G, "hard": 10 * G}, "at the limit": {"warn": G, "hard": 5 * G},
        "past the limit": {"hard": 4 * G}, "past the limit by nothing one sees": {"hard": 5 * G - 5000}, "a limit just ahead": {"hard": 5 * G + 1}, "past an announced limit": {"hard": 4 * G, "starts": 1799000000}, "at an announced limit": {"hard": 5 * G, "starts": 1798383600},
        "an announced limit with a time": {"warn": G, "hard": 9 * G, "starts": 1798383660}, "an announcement of nothing": {"starts": 1798383600}, "no level": {}, "levels of nought": {"warn": 0, "hard": 0}, "no files": {"warn": G, "inode_warn": 100},
        "too many files": {"inodes": 1234567, "inode_warn": 1000000}, "files at their limit": {"inodes": 1000000, "inode_warn": 900000, "inode_hard": 1000000}, "files past their limit": {"inodes": 150000001, "inode_hard": 100000000},
        "both past": {"warn": G, "hard": 4 * G, "inodes": 50000, "inode_warn": 10, "inode_hard": 40000}, "files at the limit, space warned": {"warn": G, "inodes": 7, "inode_hard": 7}, "files alone announced": {"inodes": 9, "inode_hard": 8, "starts": 1798383600},
    }.items():  # fmt: skip
        for before in (None, 5 * G, 4 * G):
            report(f"{name}, {before} before", person(home, "ann", 5 * G, before, **levels), disk(home, 10 * T, 4 * T, 5 * T), mounted)  # fmt: skip
        report(f"{name}, on a node's own disk", person("n1:/", "김", 5 * G, **levels))
    several = [
        *person(home, "ann", 5 * T, 4 * T, warn=4 * T, hard=6 * T), *person(home, "bob", 6 * T, 6 * T, warn=4 * T, hard=6 * T), *person(home, "cat", 7 * T, warn=4 * T, hard=6 * T), *person(home, "dan", 0),
        *person("n10:/", "ann", 9 * G, warn=8 * G), *person("n9:/", "ann", 9 * G, warn=8 * G, hard=20 * G, starts=1798383600), *person("n1:/", "eve", 9 * G, warn=8 * G, hard=20 * G, starts=1798383600), *person("n1:/", "bob", G, hard=20 * G, starts=1798400000),
        *person("n3:/scratch", "ann", T), *person("n1:/var", "ann", 1),
    ]  # fmt: skip
    disks = [*disk(home, 100 * T, 20 * T, 21 * T), *disk("n10:/", 100 * G), *disk("n9:/", 100 * G, 5 * G), *disk("n5:/", 1, 1)]  # fmt: skip
    report("several people and places", several, disks, mounted)
    for value in (0, 1):
        guards = [("disk_quota_filesystem_reported", {"host": h, "filesystem": f}, value) for h, f in (("n9", "/"), ("n2", "/home"))]  # fmt: skip
        report(f"places reported as {value}", several, disks, mounted, guards)
    counted = [*person("n1:/", "ann", 1), *person("n2:/", "ann", 1)]
    report("places only counted", counted)
    report("a guard among places only counted", counted, [("disk_quota_filesystem_reported", {"host": "n1", "filesystem": "/"}, 0)])  # fmt: skip
    for export in ("n2:/home", "n2:", ":/home", "/home", "", "n2:/home:x"):
        report(f"an export {export}", person(home, "ann", G, warn=1), [(EXPORTS, {"export": export}, 1)])
    report("an export without a name", person(home, "ann", G, warn=1), [(EXPORTS, {}, 1)])
    report("a host by its instance", [("disk_quota_used_bytes", {"instance": "n7:9100", "filesystem": "/", "user": "ann"}, 5)])  # fmt: skip
    report("a series without labels", [("disk_quota_used_bytes", {}, 5), ('disk_quota_limit_bytes{kind="warn"}', {}, 1)])  # fmt: skip
    parts = [(f"set-{n:02}", "ann", "person", n * G) for n in range(14)] + [("set-x", "ann", "person", 5 * G), ("of a service", "ann", "service", T), ("of bob", "bob", "person", 3)]  # fmt: skip
    projects = [
        *project(home, "shared", 5 * T, 5 * T, owners=("bob", "ann"), parts=parts, warn=4 * T, hard=5 * T), *project(home, "small", G, owners=("ann",), warn=2 * G), *project(home, "nobody's", 3 * T, warn=T),
        *project("n1:/data", "가", 3 * T, owners=("ann",), parts=parts[:3], hard=T), *project("n1:/data", "warned", 9 * T, owners=("ann",), warn=T, hard=10 * T),
    ]  # fmt: skip
    report("projects", projects, mounted)
    alike = [row for n in ("n10", "n2", "n1", "x") for row in project(f"{n}:/data", "lab", 3 * T, owners=("bob", "ann"), warn=T, hard=2 * T)]  # fmt: skip
    report("projects alike on hosts whose numbers grow", alike)
    report("projects of bob", projects, person(home, "ann", 1), user="bob")
    report("projects of nobody", projects, user="zoe")
    folders = [
        *folder(home, "/home/ann/a", "ann", 5 * G, 100), *folder(home, "/home/ann/b", "ann", 10 * G, 50), *folder(home, "/home/bob/a", "bob", G, 700.9), *folder(home, "/home/bob/new", "bob", 90 * G), *folder("n1:/", "/x", "ann", G, 90),
    ]  # fmt: skip
    report("folders worth cleaning", person(home, "ann", G, warn=1), folders)
    stale = [("disk_quota_last_success_timestamp_seconds", {"host": h}, t) for h, t in (("n1", NOW - 10), ("n2", NOW - 7200.5), ("n<3>&_x_", NOW - 90000))]  # fmt: skip
    report("when each host reported", person(home, "ann", G, warn=1), stale)
    for name, answer in {"refused": {"status": 422, "body": '{"status": "error", "error": "parse error"}'}, "no JSON": {"body": "{"}, "words": {"body": "starting"}}.items():  # fmt: skip
        url = stub.url(f"disk-{next(_names)}", **answer)
        add(f"Prometheus answers {name}", ["disk", url, NOW, None, "ann"], ["purge", url, 0, NOW], ["removed", url, []])  # fmt: skip
    words(add)
    purges(add)
    crowd = [row for n in range(400) for row in person(home, f"user{n:03}", (n + 1) * G, n * G, warn=200 * G, hard=390 * G)]  # fmt: skip
    report("a crowd", crowd, disk(home, 100 * T, 20 * T), mounted)
    report("a place no title may have", person("n1:/data (old) 3 disks", "ann", 5 * G, warn=G))
    for seed in range(60):
        made_up(report, seed, random.Random(seed))
    return out


def words(add):
    figures = (0, 1, 1023, 1048575, 1048576, 999.6 * 1024**2, 5 * G, 5 * G + 1048575, 1.5 * T, 2000 * T, 5000000 * T)  # fmt: skip
    calls = [["disk_words", holds, 1798383600 + 60 * n, used, before, lang]
             for lang in ("ko", "en") for n, (used, before) in enumerate((u, b) for u in figures for b in (*figures, None)) for holds in (n % 2 == 0,)]  # fmt: skip
    add("the words of levels and changes", *calls)


def purges(add):
    def row(name, host, value, user="ann"):
        return (f"scratch_space_purge_{name}", {"host": host, **({"user": user} if user else {})}, value)

    listed = [row("due_files", "n1", 5), row("due_bytes", "n1", 7 * G), row("next_timestamp_seconds", "n1", NOW + 3 * DAY)]  # fmt: skip
    options = {
        "the least": [], "every figure": [row("deferred_files", "n1", 20000), row("listed_timestamp_seconds", "n1", NOW - 100), row("stale_days", "n1", 60, None), row("enforced", "n1", 1, None)],
        "on report": [row("enforced", "n1", 0, None)], "two people": [row("due_files", "n1", 1, "김"), row("next_timestamp_seconds", "n1", NOW, "김")], "one without a date": [row("due_files", "n1", 1, "bob")],
        "one with no file": [row("due_files", "n1", 0, "bob"), row("next_timestamp_seconds", "n1", NOW, "bob")], "listed long ago": [row("listed_timestamp_seconds", "n1", NOW - 30 * DAY)],
    }  # fmt: skip
    for name, more in options.items():
        url = prometheus(listed, more)
        add(f"purge: {name}", *(["purge", url, last, NOW] for last in (None, 0, NOW - 100, NOW - 101, NOW - 7 * DAY, NOW - 7 * DAY + 1, NOW - 30 * DAY, NOW - 40 * DAY)))  # fmt: skip
    gone = [row("user_removed_timestamp_seconds", "n1", NOW - 5.5), row("user_removed_files", "n1", 12345), row("user_removed_bytes", "n1", 3 * T)]  # fmt: skip
    odd = [row("user_removed_timestamp_seconds", "n1", NOW, "bob"), row("user_removed_timestamp_seconds", "n1", NOW, "cat"), row("user_removed_files", "n1", 0, "cat")]  # fmt: skip
    for n in (0, 1, 10, 11, 25):
        add(f"removed: {n} units", ["removed", prometheus(gone, odd), [{"part": f"/scratch/ann/{i}", "bytes": i * G} for i in range(n)]])  # fmt: skip
    records = {
        "nothing": {}, "two dates": {"purge n1 ann 2026-12-01": 5, "purge n1 ann 2026-12-09": 9.5, "purge n1 bob 2026-12-09": 3}, "a later one first": {"purge n1 ann 2026-12-01": 9, "purge n1 ann 2026-12-09": 5},
        "keys of others": {"purge-report n1 ann 2026-12-01": 5, "purged n1 ann 5": 5, "purge n1 ann": 5, "purge n1 ann 2026-12-01 x": 5, "disk": 5, "": 1}, "times of no number": {"purge n1 ann 2026-12-01": "5", "purge n1 bob 2026-12-01": None, "purge n1 cat 2026-12-01": True},
        "a time before 1970": {"purge n1 ann 2026-12-01": -5}, "names to escape": {'purge n"1 a\\b 2026-12-01': 5}, "a double space": {"purge  ann 2026-12-01": 5},
    }  # fmt: skip
    for name, record in records.items():
        add(f"told: {name}", *(["told", record, missed] for missed in ([], ["purge n1 zoe 2026-12-01", "purge n1 ann 2026-12-01", "purged x"])))  # fmt: skip


def made_up(report, seed, r):
    places = ["n1:/", "n2:/home", "n9:/data", "n10:/data", "가:/x"]
    rows = []
    figures = (0, 1, G, 4 * G, 5 * G, 5 * G, T, 3 * T)
    for place in r.sample(places, r.randint(1, 5)):
        for user in r.sample(("ann", "bob", "cat", "root", "김", "zoe"), r.randint(0, 6)):
            levels = {name: r.choice(figures) for name in ("warn", "hard") if r.random() < 0.6}
            levels |= {
                name: r.choice((0, 5, 1000, 50000)) for name in ("inodes", "inode_warn", "inode_hard") if r.random() < 0.4
            }  # fmt: skip
            if r.random() < 0.2:
                levels["starts"] = r.choice((1798383600, 1798383660, 0))
            rows += person(place, user, r.choice(figures), r.choice((None, *figures)), **levels)
        if r.random() < 0.4:
            parts = [(f"p{n}", r.choice(("ann", "bob")), r.choice(("person", "service")), r.choice(figures)) for n in range(r.randint(0, 15))]  # fmt: skip
            rows += project(place, r.choice(("shared", "lab")), r.choice(figures), owners=r.sample(("ann", "bob", "cat"), r.randint(0, 3)), parts=parts, warn=r.choice(figures), hard=r.choice(figures))  # fmt: skip
        rows += disk(place, r.choice((None, 0, T)), r.choice((None, 0, G)), r.choice((None, G, 2 * G)))
        rows += [(EXPORTS, {"export": place}, 1)] if r.random() < 0.5 else []
        host, _, path = place.partition(":")
        rows += [("disk_quota_filesystem_reported", {"host": host, "filesystem": path}, r.choice((0, 1)))] if r.random() < 0.4 else []  # fmt: skip
        for n in range(r.randint(0, 5)):
            rows += folder(place, f"/f{n}", "ann", r.choice(figures), r.choice((None, 90, 100, 200)))
    report(f"made up {seed}", rows)


BREAKS = [
    ("disk_report", '-r[3]["used"], place_key(r[:3])))', '-r[3]["used"], r[:3]))'),
    ("disk_report", '-r[1]["used"], place_key(r[0]))', '-r[1]["used"], r[0])'),
    ("disk_report", '-r[3]["used"], place_key(r[:3]), r[5]))', '-r[3]["used"], r[:3], r[5]))'),
    ("disk_report", 'if data["now"] - t > STALE', 'if data["now"] - t >= 0'),
    ("disk_report", "mine = [r for r in everyone if not people or r[0] in people]", "mine = everyone"),
    ("disk_report", "line += f\", used {change(used, disk['size'] - disk['avail_before'])} in a day\"", "pass"),
    ("disk_report", 'return "act" if kind == "hard" else "warn"', 'return "warn"'),
    ("disk_report", ": {amount} ({state})\"\n\n\ndef announced_note", ": {amount}\"\n\n\ndef announced_note"),
    ("disk_report", 'size(sum(e["used"] for _, e in others))', 'size(len(others))'),
    ("disk_report", "card += cards.missing(stale)", "pass"),
    ("disk_report", "card += cards.part(cards.TITLES[\"limits_ahead\"], ahead)", "pass"),
    ("disk_report", "{escape(h)}: last figures", "{h}: last figures"),
    ("disk_report", 'for (h, f, p), e in sorted(data["projects"].items(), key=lambda r: place_key(r[0]))', 'for (h, f, p), e in data["projects"].items()'),
    ("disk_report", 'used >= level if kind == "hard" else used > level', 'used > level if kind == "hard" else used > level'),
    ("disk_report", 'used >= level if kind == "hard" else used > level', "used >= level"),
    ("disk_report", 'for kind in ("hard", "warn"):\n        for what', 'for kind in ("warn", "hard"):\n        for what'),
    ("disk_report", "if not any(w == what for w, _, _, _ in out):", "if True:"),
    ("disk_report", 'return not entry.get("from")', "return True"),
    ("disk_report", "== (0, 0) else", "== (0, 1) else"),
    ("disk_report", "or figure(used) == figure(level))", ")"),
    ("disk_report", "- guards\n    return limits", "\n    return limits"),
    ("disk_report", "return limits or (counted - guards)", "return limits or counted"),
    ("disk_report", "return at_hard(key) and enforced(row[3])", "return at_hard(key)"),
    ("disk_report", 'and p["held"] == "person"', ""),
    ("disk_report", "PARTS_SHOWN = 10", "PARTS_SHOWN = 11"),
    ("disk_report", "abs(d) < 1024**2", "abs(d) <= 1024**2"),
    ("disk_report", 'if v > 0 and nxt.get(k)', "if nxt.get(k)"),
    ("disk_report", "now - last >= PURGE_AGAIN", "now - last > PURGE_AGAIN"),
    ("disk_report", 'entry["listed"] > last and', 'entry["listed"] >= last and'),
    ("disk_report", 'bool(enforced.get(k[0]))', 'bool(enforced.get(k[0], 1))'),
    ("disk_report", 'len(words) == 4 and words[0] == "purge"', 'words[0] == "purge" and len(words) > 3'),
    ("disk_report", 'max(out.get((words[1], words[2]), 0), at)', "at"),
    ("disk_report", "before = series(prom, used, labels, at=since)", "before = series(prom, used, labels, at=now)"),
    ("disk_report", "prom = Lately(prom) if since is not None else prom", "pass"),
    ("disk_report", "return filesystem if shared else", "return filesystem if False else"),
    ("disk_report", 'found.sort(key=lambda p: (-p["bytes"], p["part"]))', 'found.sort(key=lambda p: p["part"])'),
    ("disk_report", '(-(c["bytes"] * c["unused_days"]), c["path"])', '(-c["bytes"], c["path"])'),
    ("disk_report", "if owner is None or who == owner", "if True"),
    ("disk_report", '(order.host(key[0]), *key[1:])', "tuple(key)"),
    ("disk_report", "f\"({metric} or (last_over_time({metric}[1d]) unless on (instance) {metric}))\"", "metric"),
]  # fmt: skip
