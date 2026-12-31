"""usage storage: a person's space, folders and shared data, and the disk rule for them."""

import os
import random

import stub
import world
from cases import disk_report
from cases.disk_report import EXPORTS, G, T, folder, person, project
from judge import NOW
from person import ASKED, BROKEN, SITE, asked

HOME = "n2:/home"
SCRATCH = {"stale_days": 60, "grace_days": 7}
SPACE = {
    "used": ("disk_quota_used_bytes", ""), "warn": ("disk_quota_limit_bytes", ', kind="warn"'), "hard": ("disk_quota_limit_bytes", ', kind="hard"'), "files": ("disk_quota_used_inodes", ""), "file_warn": ("disk_quota_limit_inodes", ', kind="warn"'),
    "file_hard": ("disk_quota_limit_inodes", ', kind="hard"'), "starts": ("disk_quota_limit_from_timestamp_seconds", ""), "factor": ("disk_quota_exception_factor", ""), "since": ("disk_quota_exception_from_timestamp_seconds", ""),
    "until": ("disk_quota_exception_until_timestamp_seconds", ""), "more": ("disk_quota_increase_bytes", ""), "more_until": ("disk_quota_increase_until_timestamp_seconds", ""), "rest_bytes": ("disk_folder_rest_bytes", ""),
    "rest_files": ("disk_folder_rest_files", ""), "rest_folders": ("disk_folder_rest_folders", ""),
}  # fmt: skip
PATHS = {"clean_bytes": "disk_cleanup_candidate_bytes", "clean_days": "disk_cleanup_candidate_unused_days", "bytes": "disk_folder_bytes", "files": "disk_folder_files"}  # fmt: skip


def held(places=None, paths=(), parts=(), scans=(), user="ann", shared=(HOME,)):
    """PLACES {"host:/fs": figures of SPACE}; PATHS [(place, path, {figure of PATHS: value})]; PARTS
    [(place, project, part, bytes)]; SCANS [(place, time)]."""
    pick = f'user="{user}"'
    out = {f"max by (host, filesystem) ({m}{{{pick}{more}}})": [] for m, more in SPACE.values()}
    out |= {f"max by (host, filesystem, path) ({m}{{{pick}}})": [] for m in PATHS.values()}

    def where(place):
        host, _, filesystem = place.partition(":")
        return {"host": host, "filesystem": filesystem}

    for place, figures in (places or {}).items():
        for name, value in figures.items():
            metric, more = SPACE[name]
            out[f"max by (host, filesystem) ({metric}{{{pick}{more}}})"].append(
                stub.sample(str(value), **where(place))
            )
    for place, path, figures in paths:
        for name, value in figures.items():
            out[f"max by (host, filesystem, path) ({PATHS[name]}{{{pick}}})"].append(stub.sample(str(value), **where(place), path=path))  # fmt: skip
    query = (
        f'max by (host, filesystem, project, part) (disk_quota_project_part_bytes{{{pick}, held="person"}})'
    )
    out[query] = [
        stub.sample(str(v), **where(p), project=project, part=part) for p, project, part, v in parts
    ]
    out["max by (host, filesystem) (disk_cleanup_scan_timestamp_seconds)"] = [stub.sample(str(t), **where(p)) for p, t in scans]  # fmt: skip
    out[EXPORTS] = [stub.sample("1", export=e) for e in shared]
    return out


def cases():
    out = []

    def add(name, args=(), given=None, rows=(), rule=None, **kw):
        series = None if "answer" in kw else {**disk_report.series_of(*rows), **(held() if given is None else given)}  # fmt: skip
        rules = {"disk": {"holds_on": True} if rule is None else rule, **kw.pop("rules", {})}
        out.append(asked("storage", "disk_usage", name, args, series, rules, **kw))

    full = {
        "used": 5 * G,
        "warn": 4 * G,
        "hard": 10 * G,
        "files": 123456,
        "file_warn": 100000,
        "file_hard": 200000,
    }
    folders = [(HOME, "/home/ann/a", {"clean_bytes": 5 * G, "clean_days": 100}), (HOME, "/home/ann/b", {"clean_bytes": 90 * G, "clean_days": 61.5}), ("n10:/", "/x y", {"clean_bytes": 1}), ("n10:/", "/z", {"clean_days": 70})]  # fmt: skip
    sizes = [(HOME, "/home/ann", {"bytes": 1000, "files": 3}), (HOME, "/home/ann/가", {"bytes": 7 * T, "files": 1234567}), (HOME, "/home/ann/e", {"files": 9}), ("n10:/", "/data/ann", {"bytes": 7 * T})]  # fmt: skip
    parts = [(HOME, "shared", f"set-{n}", n * G) for n in range(3)] + [("n10:/", "lab", "x", 2 * G)]
    scans = [(HOME, NOW - 86400), ("n10:/", NOW - 5), ("n9:/", NOW)]
    every = held({HOME: {**full, "rest_bytes": G, "rest_files": 5, "rest_folders": 1200}, "n10:/": {"used": 0}, "n9:/": {"used": 3 * T, "hard": 3 * T}}, folders + sizes, parts, scans)  # fmt: skip
    mine = [*person(HOME, "ann", 5 * G, warn=4 * G, hard=10 * G, inodes=123456, inode_warn=100000, inode_hard=200000), *person("n9:/", "ann", 3 * T, hard=3 * T)]  # fmt: skip
    for args in ASKED:
        add(f"arguments {args}", args, every, [mine])
    for args in (("--top", "1"), ("--top", "0"), ("--top", "x"), ("--top=2", "--json"), ("extra",)):
        add(f"asked for {args}", args, every, [mine])
    for name, given in {
        "nothing of theirs": held(), "space alone": held({HOME: {"used": 5 * G}}), "nothing used": held({HOME: {"used": 0, "warn": 0, "hard": 0, "files": 0}}), "levels without a use": held({HOME: {"warn": 5}}), "folders alone": held(paths=folders), "folders never scanned": held({HOME: full}, folders),
        "sizes alone": held(paths=sizes, scans=scans), "the rest alone": held({HOME: {"rest_folders": 3}, "n10:/": {"rest_bytes": 5}}), "shared data alone": held(parts=parts), "a node's own disk": held({"n1:/": full}, shared=()),
        "at the limit": held({HOME: {**full, "used": 10 * G, "files": 200000}}), "a file warned": held({HOME: {**full, "used": 1}}), "large counts": held({HOME: {"used": 2**60, "files": 12345678901, "file_hard": 1e12}}),
    }.items():  # fmt: skip
        for more in ((), ("--json",)):
            add(f"{name} {more}", more, given)
    for name, more in {
        "an announced limit": {"starts": 1798383600}, "an announced limit with a time": {"starts": 1798383660}, "an exception now": {"factor": 2, "since": NOW - 5, "until": NOW + 86400}, "an exception to come": {"factor": 1.5, "since": NOW + 1, "until": NOW + 864000},
        "an exception gone": {"factor": 2, "since": 0, "until": NOW}, "an exception without an end": {"factor": 2, "since": 0}, "an increase": {"more": 5 * G}, "an increase with an end": {"more": 5 * G, "more_until": NOW + 5000}, "an increase of nothing": {"more": 0, "more_until": NOW},
        "an end alone": {"more_until": NOW}, "all of them": {"starts": 1798383600, "factor": 3, "since": 0, "until": NOW + 5, "more": 1, "more_until": 0},
    }.items():  # fmt: skip
        for args in ((), ("--json",)):
            add(f"{name} {args}", args, held({HOME: {**full, **more}}))
            add(f"{name}, no file limit {args}", args, held({HOME: {"used": G, "hard": 2 * G, **more}}))
    for used in (4 * G - 1, 4 * G, 4 * G + 1, 10 * G - 1, 10 * G, 10 * G + 1):  # as only its colour tells
        add(
            f"the colour of {used}",
            ("--color", "always"),
            held(
                {
                    HOME: {
                        "used": used,
                        "warn": 4 * G,
                        "hard": 10 * G,
                        "files": used // G,
                        "file_warn": 4,
                        "file_hard": 10,
                    }
                }
            ),
        )
    rule(add)
    scratch(add, every, mine)
    for name, answer in BROKEN.items():
        add(f"Prometheus answers {name}", (), answer=answer)
    add("no Prometheus", rules={"prometheus_url": ""})
    add("no rules file", (), every, env={"CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/none.json"})
    add("no feature of the site", ("--help",), site={**SITE, "features": []})
    for cols in ("30", "60", "200"):
        add(f"{cols} columns", (), every, [mine], env={"COLUMNS": cols})
    for seed in range(30):
        r = random.Random(seed)
        whens = {"starts", "since", "until", "more_until"}
        figures = {place: {k: r.choice((0, NOW - 86400, NOW + 5, NOW + 864000) if k in whens else (0, 1, G, 4 * G, T)) for k in SPACE if k == "used" or r.random() < 0.4} for place in r.sample((HOME, "n1:/", "n10:/d", "가:/x"), r.randint(0, 4))}  # fmt: skip
        paths = [(r.choice((HOME, "n1:/")), f"/p{n}", {k: r.choice((0, 5, G, 100.5)) for k in PATHS if r.random() < 0.6}) for n in range(r.randint(0, 9))]  # fmt: skip
        add(f"made up {seed}", r.choice(((), ("--json",), ("--top", "2"))), held(figures, paths, parts[: r.randint(0, 4)], scans[: r.randint(0, 3)]))  # fmt: skip
    return out


def rule(add):
    """The disk rule for the person, by what the notices are made of."""
    mounted = [(EXPORTS, {"export": HOME}, 1)]
    levels = {
        "under": {"warn": 9 * G, "hard": 10 * G}, "warned": {"warn": 4 * G, "hard": 10 * G}, "at the limit": {"hard": 5 * G}, "past the limit": {"hard": 4 * G}, "past an announced one": {"hard": 4 * G, "starts": 1798383600}, "under an announced one": {"hard": 9 * G, "starts": 1798383600},
        "files warned": {"inodes": 7, "inode_warn": 5}, "files at their limit": {"warn": G, "inodes": 7, "inode_hard": 7}, "files past an announced limit": {"inodes": 20000, "inode_hard": 7, "starts": 1798383660}, "only counted": {},
    }  # fmt: skip
    for name, given in levels.items():
        for holds in ({"holds_on": True}, {"holds_on": False}):
            add(
                f"the rule: {name}, {holds}",
                (),
                rows=[person(HOME, "ann", 5 * G, **given), mounted],
                rule=holds,
            )
        add(f"the rule: {name}, as JSON", ("--json",), rows=[person(HOME, "ann", 5 * G, **given), person("n1:/", "ann", 5 * G, **given), person("n1:/", "bob", 9 * T, hard=1)])  # fmt: skip
    part = [("a", "ann", "person", G), ("b", "ann", "person", 2 * G), ("c", "ann", "service", T), ("d", "bob", "person", 3)]  # fmt: skip
    for name, given in {"answered for": {"owners": ("ann", "bob")}, "held a part of": {"parts": part}, "both": {"owners": ("ann",), "parts": part}, "of others": {"owners": ("bob",), "parts": part[2:]}}.items():  # fmt: skip
        for used in (G, 5 * T):
            add(f"the rule: a project {name}, {used}", (), rows=[project(HOME, "shared", used, warn=T, hard=5 * T, **given), project("n1:/d", "lab", used, hard=T, **given), mounted])  # fmt: skip
    add("the rule: every place", (), rows=[person(p, "ann", 5 * G, warn=G) for p in ("n10:/", "n2:/home", "n9:/", "가:/")] + [folder(HOME, "/x", "ann", 5)])  # fmt: skip
    add("the rule off", (), rule={})


def scratch(add, every, mine):
    """The list of the scratch cleanup, which is in the person's own directory."""
    rows = "# a list\n# stale 60 days\n2026-12-30\t5368709120\t1\tann/a.bin\n-\t100\t1\tann/b\n"

    def rooted(top):
        for name in ("a.bin", "b"):
            path = top / "scratch/ann" / name
            path.write_bytes(b"x" * 100)

    files = {"scratch/ann/.purge-list": rows}
    head = "# stale_days=60 grace_days=14 mode={} clock=access above_fill={}\\n"
    long = "".join(
        f"2026-12-30\t{n}\t{n}\t{{dir}}/scratch/ann/a/long/way/down/to/a/folder/{n}/\n" for n in range(1, 14)
    )

    def stands(top):
        rooted(top)
        for n in range(1, 9):
            path = top / f"scratch/ann/a/long/way/down/to/a/folder/{n}"
            path.mkdir(parents=True)
            days = 1 if n == 3 else 400
            os.utime(path, (NOW - days * 86400, NOW - days * 86400))
        os.utime(top / "scratch/ann/b", (NOW - 400 * 86400, NOW - 400 * 86400))

    for mode, fill in (("enforce", "0.8"), ("report", ""), ("enforce", "x")):
        for args in ((), ("--json",), ("--top", "3"), ("--top", "30")):
            for cols in ("50", "100"):
                add(f"a scratch list on {mode}, {fill or 'no'} fill, {args} in {cols}", args, every, [mine], files={"scratch/ann/.purge-list": head.format(mode, fill) + long + "-\t9\t1\t{dir}/scratch/ann/b\n"}, prepare=stands, env={"COLUMNS": cols}, rules={"scratch": {**SCRATCH, "root": "{dir}/scratch"}})  # fmt: skip
    for args in ((), ("--json",), ("--top", "1")):
        add(f"a scratch space {args}", args, every, [mine], files=files, prepare=rooted, rules={"scratch": {**SCRATCH, "root": "{dir}/scratch"}})  # fmt: skip
    add("a scratch space with nothing listed", (), every, [mine], files={"scratch/ann/x": ""}, rules={"scratch": {**SCRATCH, "root": "{dir}/scratch"}})  # fmt: skip
    spec = {"beside": True, "dead": ["{dir}/scratch"], "programs": {"stat": 'exec /usr/bin/stat "$@"\n'}}
    for args in ((), ("--json",)):
        add(f"a scratch space whose file server is gone {args}", args, every, [mine], files=world.files(spec), through=world.THROUGH, env={"JUDGE_PACE": "10"}, rules={"scratch": {**SCRATCH, "root": "{dir}/scratch"}})  # fmt: skip
    add("a scratch space not here", (), every, [mine], rules={"scratch": {**SCRATCH, "root": "{dir}/none"}})
    add("a list that may not be read", (), every, [mine], files=files, prepare=lambda top: (top / "scratch/ann").chmod(0), rules={"scratch": {**SCRATCH, "root": "{dir}/scratch"}})  # fmt: skip


BREAKS = [
    ("disk_usage", "if hard and used >= hard:", "if hard and used > hard:"),
    ("disk_usage", 'return "warn" if warn and used > warn else "text"', 'return "warn" if warn and used >= warn else "text"'),
    ("disk_usage", "if len(exceptions.get(k, {})) == len(EXCEPTION) else", "if exceptions.get(k) else"),
    ("disk_usage", 'if now >= exc["until"]:', 'if now > exc["until"]:'),
    ("disk_usage", 'if now < exc["from"]:', "if False:"),
    ("disk_usage", 'if f["used"] is not None', "if True"),
    ("disk_usage", '"folders": kept[:top]', '"folders": kept'),
    ("disk_usage", '"shared": mine[:top]', '"shared": mine'),
    ("disk_usage", '(start if r["file_hard"] else "")', "start"),
    ("disk_usage", 'key=lambda c: (-(c["bytes"] * c["unused_days"]), c["path"])', 'key=lambda c: (-c["bytes"], c["path"])'),
    ("disk_usage", 'if s["where"] in shown]', "]"),
    ("disk_usage", "if increases.get(k, {}).get(\"bytes\") else", "if increases.get(k) else"),
    ("disk_usage", "    except PermissionError:\n        # The list", "    except KeyError:\n        # The list"),
    ("disk_usage", "it does not answer now", "it does not answer"),
    ("disk_usage", 'if entry["state"] == "spared":', "if False:"),
    ("disk_usage", "more = found[\"count\"] - len(entries)", "more = 0"),
    ("disk_usage", "    if not removes:\n        notes", "    if removes:\n        notes"),
    ("disk_usage", 'if found["above_fill"]:', "if True:"),
    ("scratch_space", "entry[\"state\"] = GOES if entry[\"date\"] else LISTED", "entry[\"state\"] = GOES"),
    ("scratch_space", "if top is None or len(found[\"rows\"]) < top:", "if True:"),
    ("rules", 'disk_report.consequences(bool(rule.get("holds_on")))', "disk_report.consequences(True)"),
    ("rules", "if user in data.get(\"owners\", {}).get(k, ()) or disk_report.parts_of(data, k, user)", "if user in data.get(\"owners\", {}).get(k, ())"),
    ("rules", "_disk_limit(entry, False), \"warn\"", "_disk_limit(entry), \"warn\""),
    ("rules", "k[2] == user and disk_report.limited(users[k])", "k[2] == user"),
    ("rules", "* bool(space or not inodes)", ""),
]  # fmt: skip
