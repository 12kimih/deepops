"""submit-holds: who is held, by the disk figures and the ends of memberships, and what stays of
the last file where Prometheus does not answer."""

import json
import random

import stub
from judge import NOW, Case

DAY = 86400
G = 1 << 30
CONFIG = {
    "file": "{dir}/out/holds",
    "disk": True,
    "ends": {},
    "textfile": "{dir}/prom/submit-holds.prom",
    "max_age": 1800,
}
PASSWD = (
    "root:x:0:0::/root:/bin/bash\n"
    + "".join(f"user{n}:x:{5000 + n}:5000::/:/bin/bash\n" for n in range(1, 30))
    + "twin:x:5001:1::/:/x\n"
)
LAST = "generated 1\n5002 Your disk use on /home is 1T\n5003 Your membership ended on 2026-01-01. x\n5001 Your disk use on /data is 2T\n"
GOOD = "submit_holds_last_success_timestamp_seconds{{}} {}\n"
# A file replaced at once: the name of the new one beside it.
RENAMED = (r"/\.([^/\n]+)-[a-z0-9_]{5,}(: |$)", r"/.\1-random\2", "a temporary name is random")


def disk(users, *, reported=None, start=None, exports=()):
    """The quota metrics of USERS: {(host, filesystem, user): (bytes, warn, hard, files, warn, hard)}."""

    def at(key, **more):
        return {"host": key[0], "filesystem": key[1], "user": key[2], **more}

    def rows(n):
        return [stub.sample(str(v[n]), **at(k)) for k, v in users.items() if v[n] is not None]

    return {
        "disk_quota_used_bytes": rows(0), "disk_quota_used_inodes": rows(3),
        'disk_quota_limit_bytes{kind="warn"}': rows(1), 'disk_quota_limit_bytes{kind="hard"}': rows(2),
        'disk_quota_limit_inodes{kind="warn"}': rows(4), 'disk_quota_limit_inodes{kind="hard"}': rows(5),
        "disk_quota_limit_from_timestamp_seconds": [stub.sample(str(v), **at(k)) for k, v in (start or {}).items()],
        "disk_quota_last_success_timestamp_seconds": [stub.sample(str(v), host=h) for h, v in
                                                      ({"nas": NOW - 60, "login": NOW - 60} if reported is None else reported).items()],
        "count by (export) (node_mountstats_nfs_age_seconds_total)": [stub.sample("1", export=e) for e in exports],
    }  # fmt: skip


HOME = {("nas", "/home", "user1"): (10 * G, 8 * G, 10 * G, 100, 0, 0), ("nas", "/home", "user2"): (9 * G, 8 * G, 10 * G, 100, 0, 0),
        ("nas", "/home", "user3"): (G, 8 * G, 10 * G, 1000000, 900000, 1000000), ("login", "/tmp", "user1"): (51 * G, 40 * G, 50 * G, 5, 0, 0),
        ("login", "/tmp", "user4"): (12 * G, 40 * G, 50 * G, 5, 0, 5), ("nas", "/data", "gone"): (3 * G, 0, 2 * G, 1, 0, 0),
        ("nas", "/data", "user5"): (0, 0, 0, 0, 0, 0)}  # fmt: skip


def cases():
    found = []

    def add(name, prom=None, config=None, files=None, args=("{dir}/c.json",), whole=None, host=(), **more):
        settings = {k: v for k, v in {**CONFIG, **(config or {})}.items() if v is not None}
        answer = prom if prom and ("body" in prom or "status" in prom) else {"series": prom or {}}
        settings.setdefault("prometheus_url", stub.url(f"holds-{len(found)}", **answer))
        given = {
            "c.json": json.dumps(settings) if whole is None else whole,
            "passwd": PASSWD,
            "out/keep": "",
            "prom/keep": "",
            **(files or {}),
        }
        found.append(
            Case(
                name=name,
                program="submit_holds",
                args=args,
                files=given,
                fakes="",
                host=("?passwd\t{dir}/passwd", *host),
                masks=(RENAMED,),
                **more,
            )
        )

    whole = disk(HOME)
    add("people at their limits", whole)
    add("no limit holds here", whole, {"disk": False})
    add("no longest age in the config", whole, {"max_age": None})
    add(
        "over an older file",
        whole,
        files={"out/holds": LAST, "prom/submit-holds.prom": GOOD.format(NOW - 60)},
    )
    add("nothing counted anywhere", {})
    add("a shared filesystem by its path", disk(HOME, exports=("nas:/home",)))
    for age in (3599, 3600, 3601, None):
        add(
            f"figures {age} seconds old",
            disk(HOME, reported={"nas": NOW - age, "login": NOW} if age else {"login": NOW}),
        )
    add(
        "limits announced",
        disk(HOME, start={("nas", "/home", "user1"): NOW + DAY, ("nas", "/home", "user3"): NOW - DAY}),
    )
    add("a limit enforced from the start", disk(HOME, start={("nas", "/home", "user1"): 0}))
    ends = {"user9": {"ends": "2026-12-25", "login_expires": "2027-01-25"}, "user8": {"ends": "2026-12-26", "login_expires": "2027-01-26"},
            "user1": {"ends": "2025-01-01", "login_expires": "2025-02-01"}, "gone2": {"ends": "2026-01-01", "login_expires": "x"},
            "user7": {"ends": "", "login_expires": ""}, "user6": {}, "twin": {"ends": "2024-01-01", "login_expires": "a  b\nc"}}  # fmt: skip
    for name, config in (("ends", {}), ("ends alone", {"disk": False})):
        add(f"{name} of memberships", whole, {"ends": ends, **config})
        add(f"{name}, the day after", whole, {"ends": ends, **config}, env={"JUDGE_NOW": str(NOW + DAY)})
        add(
            f"{name}, where it is another day",
            whole,
            {"ends": ends, **config},
            env={"TZ": "Pacific/Honolulu"},
        )
    for name, answer in (
        ("fails", {"status": 500, "body": "no"}),
        ("refuses", {"status": 400, "body": '{"status":"error","error":"bad"}'}),
        ("says nonsense", {"body": "{"}),
    ):
        for age in (60, 1800, 1801, None):
            files = {
                "out/holds": LAST,
                **({} if age is None else {"prom/submit-holds.prom": GOOD.format(NOW - age)}),
            }
            add(
                f"a Prometheus that {name}, the last good read {age} seconds ago",
                answer,
                {"ends": ends},
                files,
            )
        add(
            f"a Prometheus that {name}, no longest age",
            answer,
            {"max_age": None},
            {"out/holds": LAST, "prom/submit-holds.prom": GOOD.format(NOW - 1801)},
        )
        add(
            f"a Prometheus that {name}, a longer age",
            answer,
            {"max_age": 9000},
            {"out/holds": LAST, "prom/submit-holds.prom": GOOD.format(NOW - 9000)},
        )
        add(
            f"a Prometheus that {name}, nobody holds by the disk",
            answer,
            {"disk": False},
            {"out/holds": LAST},
        )
    down = {"prometheus_url": "http://127.0.0.1:9"}
    good = {"prom/submit-holds.prom": GOOD.format(NOW - 5)}
    add("nobody at the address", None, down, {"out/holds": LAST, **good})
    for number, last in enumerate(
        (
            "",
            "generated 1",
            "generated 1\n\nx\n5002\n 5002 a\n-3 b\n5002  two  spaces \n07 c\n5004 d",
            "5001 first line\n5002 second\n",
        )
    ):
        add(f"an odd last file {number}", None, down, {"out/holds": last, **good})
    add("no last file", None, down, good)
    add(
        "a last file nobody may read",
        None,
        down,
        {"out/holds": LAST, **good},
        host=("at\topen\tholds\t1\terrno\t13",),
    )
    add(
        "metrics nobody may read",
        None,
        down,
        {"out/holds": LAST, **good},
        host=("at\topen\tsubmit-holds.prom\t1\terrno\t13",),
    )
    named = {"user9": {"ends": "2026-01-01", "login_expires": "2026-02-01"}, "nobody-here": {"ends": "2026-01-01", "login_expires": "2026-02-01"}}  # fmt: skip
    stand = (
        LAST
        + "7001 Your disk use on /home is 3T\n7002 Your membership ended on 2026-01-01. y\n99999999999 z\n"
    )
    for name, ends in {"some without an account": named, "all with one": {"user9": named["user9"]}}.items():
        add(f"holds of numbers without a name, {name}", disk({}), {"ends": ends}, {"out/holds": stand})
        add(f"holds of numbers without a name, {name}, Prometheus away", None, {**down, "ends": ends}, {"out/holds": stand, **good})  # fmt: skip
    add("no place for the file", whole, {"file": "{dir}/gone/holds"})
    add("no place for the metrics", whole, {"textfile": "{dir}/gone/x.prom"})
    add("a file for the directory", whole, {"file": "{dir}/passwd/holds"})
    for number, text in enumerate(("", "{", "[]", json.dumps({k: v for k, v in CONFIG.items() if k != "ends"}),
                                   *(json.dumps({**CONFIG, "prometheus_url": "", **more}) for more in ({"disk": 1}, {"ends": []}, {"max_age": 1.5}, {"disk_from": "x"}, {"new": 1})))):  # fmt: skip
        add(f"a config of no use {number}", whole=text)
    add("a config from before", whole, {"disk_from": 0, "_comment": "x"})
    for args in ((), ("a", "b"), ("{dir}/none.json",), ("--help",)):
        add(f"called {args}", args=args)
    rng = random.Random(5)
    for number in range(80):
        users = {}
        for _ in range(rng.randrange(1, 14)):
            key = (
                rng.choice(("nas", "login", "n1")),
                rng.choice(("/home", "/data", "/tmp")),
                f"user{rng.randrange(1, 9)}",
            )
            level = lambda most: rng.choice((0, 0, rng.randrange(1, most)))  # noqa: E731
            users[key] = (
                rng.randrange(1 << 42),
                level(1 << 41),
                level(1 << 41),
                rng.randrange(5000000),
                level(3000000),
                level(3000000),
            )
        starts = {k: rng.choice((0, NOW + 9)) for k in users if rng.random() < 0.3}
        held = {
            f"user{n}": {"ends": f"2026-12-{rng.randrange(20, 31)}", "login_expires": "2027-01-31"}
            for n in range(rng.randrange(4))
        }
        add(
            f"made up {number}",
            disk(
                users,
                start=starts,
                reported={h: NOW - rng.choice((5, 5, 5, 4000)) for h in ("nas", "login", "n1")},
            ),
            {"ends": held},
        )
    return found


BREAKS = [
    ("submit_holds", '> FRESH:', '>= FRESH:'),
    ("submit_holds", 'if kind == "hard" and', 'if'),
    ("submit_holds", "and disk_report.enforced(row[3])", ""),
    ("submit_holds", "and row[2] not in out:", ":"),
    ("submit_holds", 'today > str(e["ends"])', 'today >= str(e["ends"])'),
    ("submit_holds", 'if cfg["disk"] and data is not None:\n        reasons.update(disk_holds(data))\n    reasons.update(ends_holds(cfg["ends"], now))',
     'reasons.update(ends_holds(cfg["ends"], now))\n    if cfg["disk"] and data is not None:\n        reasons.update(disk_holds(data))'),
    ("submit_holds", "if n is None:", "if not n:\n            n = 0\n        if n is None:"),
    ("submit_holds", "f.read().splitlines()[1:]", "f.read().splitlines()"),
    ("submit_holds", "and not why.startswith(ENDED)", ""),
    ("submit_holds", '<= cfg.get("max_age", MAX_AGE)', '< cfg.get("max_age", MAX_AGE)'),
    ("submit_holds", " or (unknown and accounts.unnamed(accounts.name_of(uid)))", ""),
    ("submit_holds", "(unknown and accounts.unnamed(accounts.name_of(uid)))", "unknown"),
    ("submit_holds", "MAX_AGE = 1800", "MAX_AGE = 1900"),
    ("submit_holds", "{**standing, **found}", "found"),
    ("submit_holds", "        if failed:\n            return UNKNOWN\n", ""),
    ("submit_holds", 'write_atomic(cfg["file"], text(held, now), mode=0o644)', 'write_atomic(cfg["file"], text(held, now), mode=0o600)'),
    ("submit_holds", "{' '.join(why.split())}", "{why}"),
    ("submit_holds", '    if "max_age" in cfg:\n', "    if True:\n        cfg = {\"max_age\": 1800, **cfg}\n"),
    ("submit_holds", '{n:,.0f} files', '{n:.0f} files'),
]  # fmt: skip
