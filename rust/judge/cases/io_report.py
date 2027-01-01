"""Who loads a shared disk, by how much, and which of their sources a cancel takes (io_report)."""

import itertools
import json
import random

import stub
from judge import Case

_names = iter(range(10**9))
RECORDS = {
    "job": "job_mount:disk_seconds:rate5m", "proven": "job_mount:disk_seconds_proven:rate5m", "login": "host_user_mount:login_disk_seconds:rate5m", "node": "host_user_mount:unjobbed_disk_seconds:rate5m",
    "share": "user_mount:disk_share:ratio5m", "total": "mount:disk_seconds:rate5m", "busy": "mount:disk_busy:ratio5m", "slow_at": "mount:io_slow_seconds", "slow": "host_mount:io_slow",
}  # fmt: skip
OF_PEOPLE = ("job", "proven", "login", "node", "share")
HEAVY = "user_mount:disk_share:heavy"


def series_of(rows, minutes=15, window=86400, user=None):
    """ROWS: [(record, labels, value)]; held and lately are the time a person held a mount."""
    pick = f'{{user="{user}"}}' if user else ""
    queries = {
        n: f"avg_over_time({r}{pick if n in OF_PEOPLE else ''}[{minutes}m])" for n, r in RECORDS.items()
    }
    queries |= {name: f"count_over_time({HEAVY}{pick}[{seconds}s:60s]) * 60" for name, seconds in (("held", window), ("lately", 300))}  # fmt: skip
    series = {query: [] for query in queries.values()}
    for name, labels, value in rows:
        series[queries[name]].append(stub.sample(str(value), **labels))
    return series


def prometheus(*args):
    return stub.url(f"io-{next(_names)}", series=series_of(*args))


def at(host=None, user=None, mount="/home", **more):
    given = {"host": host, "user": user, "mountpoint": mount, **more}
    return {k: v for k, v in given.items() if v is not None}


def person(jobs=(), logins=(), nodes=(), share=0.5, proven=None, slow_at=0.1, seconds=None):
    total = sum(j[2] for j in jobs) + sum(s for _, s in (*logins, *nodes)) if seconds is None else seconds
    return {
        "user": "ann", "mount": "/home", "seconds": total, "share": share, "jobs": [list(j) for j in jobs], "proven": [list(j) for j in (jobs if proven is None else proven)],
        "logins": [list(g) for g in logins], "nodes": [list(g) for g in nodes], "slow_at": slow_at, "measure": "disk",
    }  # fmt: skip


def cases():
    out = []

    def add(name, *calls):
        lines = "".join(json.dumps(call, ensure_ascii=False) + "\n" for call in calls)
        out.append(Case(name, "io_report", stdin=lines, driver="ct-usage", files={"site.json": "{}"},
                        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"}))  # fmt: skip

    def report(
        name, rows, mounts=("/home", "/data"), minutes=15, window=86400, user=None, seconds=900, busy=0.9
    ):
        url = prometheus(rows, minutes, window, user)
        add(f"report: {name}", ["io", url, list(mounts), minutes, window, user, seconds, busy])

    one = [("job", at("n1", "ann", job_id="7"), 0.4), ("proven", at("n1", "ann", job_id="7"), 0.3), ("share", at(user="ann"), 0.55), ("held", at(user="ann"), 7200), ("lately", at(user="ann"), 60)]  # fmt: skip
    state = [("total", at(), 0.8), ("busy", at(), 0.97), ("slow_at", at(), 0.1), *(("slow", at(h, operation=o), 0.3) for h, o in (("n9", "READ"), ("n10", "READ"), ("n9", "WRITE")))]  # fmt: skip
    report("nothing", [])
    report("one person", one + state)
    report("no mount measured", one + state, mounts=())
    report("another mount", one + state, mounts=("/data",))
    report("a mount named twice", one + state, mounts=("/home", "/home"))
    report("of one person", one + state, user="ann")
    report("of a name to quote", one + state, user='a"b\\c')
    report("nothing asked of the window", one + state, window=0)
    report("another minute's mean", one + state, minutes=60, window=3600)
    for held, lately in ((899, 60), (900, 60), (901, 60), (900, 0), (900, None)):
        rows = one[:3] + [("held", at(user="ann"), held)] + ([("lately", at(user="ann"), lately)] if lately is not None else [])  # fmt: skip
        report(f"held {held} s, lately {lately}", rows + state)
    for busy in (0.89, 0.9, 1):
        report(f"a disk busy {busy}", one[:3] + [("busy", at(), busy), ("busy", at(mount="/data"), busy), ("busy", at(mount="/x"), 1)])  # fmt: skip
        report(
            f"a disk busy {busy}, held by one",
            one + [("busy", at(), busy), ("busy", at(mount="/data"), busy)],
        )
    report("rules without a proven part", [r for r in one if r[0] != "proven"])
    report("no job and no proven part", [("login", at("n1", "ann"), 0.2)])
    odd = [("job", at("n1", "root", job_id="1"), 5), ("job", at("n1", job_id="1"), 5), ("job", at("n1", "bob", job_id="2"), 0), ("job", at("n1", "cat"), 0.1), ("job", {"instance": "n3:9100", "user": "dan", "mountpoint": "/data", "job_id": "3"}, 0.1),
           ("login", at("n1", "eve"), 0.2), ("node", at("n4", "eve"), 0.3), ("job", at("n1", "neg", job_id="9"), -1), ("proven", at("n1", "only", job_id="5"), 1), ("job", at("n1", "zed", mount=None, job_id="4"), 1)]  # fmt: skip
    report("everyone odd", odd + state)
    several = [(kind, at(h, u, m, **({"job_id": j} if j else {})), v) for kind, h, u, m, j, v in (("job", "n1", "ann", "/home", "7", 0.1), ("job", "n2", "ann", "/home", "7", 0.3), ("job", "n2", "ann", "/home", "8", 0.2), ("job", "n2", "bob", "/home", "9", 0.2),
               ("login", "n1", "ann", "/home", None, 0.1), ("login", "n5", "ann", "/home", None, 0.4), ("node", "n6", "ann", "/home", None, 0.1), ("node", "n7", "ann", "/home", None, 0.2), ("job", "n2", "ann", "/data", "8", 0.2))]  # fmt: skip
    report("several people, sources and mounts", several + [("share", at(user=u, mount=m), s) for u, m, s in (("ann", "/home", 0.4), ("bob", "/home", 0.4), ("ann", "/data", 0.4))])  # fmt: skip
    for name, answer in {"refused": {"status": 422, "body": '{"status": "error", "error": "parse error"}'}, "no JSON": {"body": "{"}}.items():  # fmt: skip
        url = stub.url(f"io-{next(_names)}", **answer)
        add(f"Prometheus answers {name}", ["io", url, ["/home"], 15, 60, None, 1, 1], ["judged", url])
    for share, nodes in ((None, None), (0.4, None), (0.4, 3), (None, 3), (0, 0), ("0.35", "2.9")):
        rows = {f"max({name})": [stub.sample(str(v))] if v is not None else [] for name, v in (("deepops_io_heavy_share", share), ("deepops_io_heavy_slow_nodes", nodes))}  # fmt: skip
        add(f"judged by {share} and {nodes} nodes", ["judged", stub.url(f"io-{next(_names)}", series=rows)])
    for measure, loads in itertools.product(
        ("disk", "bytes", "meta"), ((), (("n5", 5e6),), (("n6", 2), ("n5", 3.25), ("n5", 1)))
    ):
        pick = 'user="ann",mountpoint="/home"'
        query = f"host_user_mount:login_read_bytes:rate5m{{{pick}}} + host_user_mount:login_write_bytes:rate5m{{{pick}}}" if measure == "disk" else f'host_user_mount_measure:fs_login_load:rate5m{{{pick},measure="{measure}"}}'  # fmt: skip
        url = stub.url(f"io-{next(_names)}", series={query: [stub.sample(str(v), host=h) for h, v in loads]})
        add(
            f"what a login does by {measure}, {len(loads)} rows",
            ["login_load", url, {**person(), "measure": measure}, "n5"],
        )
    judged = {
        "user_mount_measure:fs_share:judged": [
            stub.sample("1", user="ann", mountpoint="/home", measure="meta"),
            stub.sample("1", user="bob", mountpoint="/home"),
        ]
    }
    add(
        "a parallel filesystem's people",
        [
            "io",
            stub.url(f"io-{next(_names)}", series={**series_of(one + state), **judged}),
            ["/home"],
            15,
            86400,
            None,
            900,
            0.9,
        ],
    )
    add("the words of the rule", *(["io_words", s, n, a, lang] for s in (0.4, 0, 1, 0.005, 0.015, 0.125, 1.333) for n in (1, 3) for a in (None, 0, 0.1, 0.25, 2, 1234567) for lang in ("ko", "en")))  # fmt: skip
    add("quoted names", *(["quoted", s] for s in ("ann", "", 'a"b', "a\\b", '\\"', "가\n", "'")))
    cancels(add)
    for seed in range(60):
        made_up(report, add, seed, random.Random(seed))
    return out


def cancels(add):
    """Which sources go: the largest, until the share left is under the rule's."""

    def cancel(name, who, gone=(), ends=(), slow=("n1",)):
        add(f"cancel: {name}", *(["cancel", who, share, list(gone), list(ends), list(slow)] for share in (0, 0.1, 0.25, 0.4, 0.5, 0.51, 1)))  # fmt: skip

    two = [("n1", "7", 0.3), ("n2", "7", 0.1), ("n1", "8", 0.1)]
    cancel("one job", person([("n1", "7", 0.4)]))
    cancel(
        "a job on nodes whose numbers grow", person([(n, "7", 0.1) for n in ("n10", "n2", "n1", "x", "n9")])
    )
    cancel("two jobs", person(two))
    cancel("two jobs alike", person([("n1", "9", 0.2), ("n1", "10", 0.2)]))
    cancel("a job and a login alike", person([("n1", "7", 0.2)], logins=[("1n", 0.2)]))
    cancel("many small ones", person([("n1", str(n), 0.01 * n) for n in range(1, 12)]))
    cancel("a job by its proven part", person(two, proven=[("n1", "7", 0.05), ("n1", "8", 0.1)]))
    cancel("a job proven past its time", person(two, proven=[("n1", "7", 5), ("n1", "x", 1)]))
    cancel("nothing proven", person(two, proven=[]))
    cancel("logins alone", person(logins=[("n5", 0.4), ("n6", 0.1)]))
    cancel("logins one node ends", person(two, logins=[("n5", 0.4), ("n6", 0.1)]), ends=("n5",))
    cancel("logins both nodes end", person(two, logins=[("n5", 0.4), ("n6", 0.3)]), ends=("n5", "n6"))
    cancel("a login alone, a part of it", person(logins=[("n5", 0.4)]), ends=("n5",))
    cancel("a node without a job", person(two, nodes=[("n8", 0.5)]))
    cancel("one gone already", person(two, logins=[("n5", 0.2)], nodes=[("n8", 0.1)]), gone=("7", "n5 login ann /home", "n8 node ann /home"), ends=("n5",))  # fmt: skip
    cancel("all gone", person(two), gone=("7", "8"))
    cancel("one gone that is not theirs", person(two), gone=("99",))
    cancel("no time at all", person(share=0.6, seconds=0))
    cancel("no share", person(two, share=0))
    cancel("a share past one", person(two, share=1.7), slow=())
    cancel("no figure of slow", person(two, slow_at=None), slow=("n1", "n2", "n3"))


def made_up(report, add, seed, r):
    hosts, jobs = [f"n{n}" for n in range(1, 6)], [str(n) for n in range(1, 9)]
    rows = []
    for user in ("ann", "bob", "김"):
        for mount in ("/home", "/data"):
            rows += [("job", at(h, user, mount, job_id=j), r.uniform(0, 0.5)) for h in hosts for j in jobs if r.random() < 0.1]  # fmt: skip
            rows += [("proven", {**labels}, value * r.choice((0, 0.5, 1))) for kind, labels, value in rows if kind == "job" and labels["user"] == user and labels["mountpoint"] == mount]  # fmt: skip
            rows += [(kind, at(h, user, mount), r.uniform(0, 0.3)) for kind in ("login", "node") for h in hosts if r.random() < 0.15]  # fmt: skip
            rows += [("share", at(user=user, mount=mount), r.choice((0.1, 0.4, r.random()))), ("held", at(user=user, mount=mount), r.choice((0, 900, 5000))), ("lately", at(user=user, mount=mount), r.choice((0, 60)))]  # fmt: skip
    report(f"made up {seed}", rows)
    given = [(r.choice(hosts), r.choice(jobs), r.uniform(0, 0.5)) for _ in range(r.randint(0, 8))]
    who = person(
        given, [(h, r.uniform(0, 0.4)) for h in r.sample(hosts, r.randint(0, 2))], [(h, r.uniform(0, 0.4)) for h in r.sample(hosts, r.randint(0, 2))], r.random(), [(h, j, s * r.choice((0, 0.5, 1, 2))) for h, j, s in given],
    )  # fmt: skip
    gone = r.sample(jobs, r.choice((0, 0, 1, 2))) + r.choice(([], [f"{hosts[0]} login ann /home"]))
    add(f"cancel: made up {seed}", *(["cancel", who, share, gone, r.sample(hosts, 1), ["n1"]] for share in (0.05, 0.2, 0.4)))  # fmt: skip


FEWER = (26, 25, "what a part of a login leaves ends the search as the whole of it would: nothing to see")
BREAKS = [
    ("io_report", 'sorted(got["hosts"], key=order.host)', 'sorted(got["hosts"])'),
    ("io_report", "MATERIAL = 0.2", "MATERIAL = 0.25"),
    ("io_report", "if left < share or source[by]", "if left <= share or source[by]"),
    ("io_report", "source[by] < MATERIAL * share", "source[by] <= MATERIAL * share"),
    ("io_report", 'min(got["proven"], got["seconds"])', 'got["proven"]'),
    ("io_report", 'logins, "proven")', 'logins, "share")'),
    ("io_report", "left = sum(s[by] for s in parts(item, gone))", "left = sum(s[by] for s in parts(item))"),
    ("io_report", "/ source[by] + 0.01)", "/ source[by])"),
    ("io_report", 'source["share"] * r["part"]', 'source["share"]'),
    ("io_report", 'by.get((who, mount), DISK)', 'DISK'),
    ("io_report", 'if host_of(r["metric"]) == host)', ")"),
    ("io_report", "LOGIN_LOAD.get(measure, LOGIN_FS_LOAD)", "LOGIN_LOAD[DISK]"),
    ("io_report", 'if "job" in s and source_id(s) not in taken)', 'if "job" in s)'),
    ("io_report", 'elif source.get("login") in logins:', 'elif "login" in source:'),
    ("io_report", 'p["now"] and p["held"] >= seconds', 'p["held"] >= seconds'),
    ("io_report", 'p["now"] and p["held"] >= seconds', 'p["now"] and p["held"] > seconds'),
    ("io_report", 'd["busy"] >= busy and', 'd["busy"] > busy and'),
    ("io_report", 'or who == "root"', ""),
    ("io_report", "or seconds <= 0:", ":"),
    ("io_report", "bool(proven_rows) or not job_rows", "bool(proven_rows)"),
    ("io_report", 'and host_of(r["metric"]) not in slow', ""),
    ("io_report", '"job" not in s,', '"job" in s,'),
    ("io_report", "if rows else 1}", "if rows else 2}"),
    ("io_report", '.replace("\\\\", "\\\\\\\\")', ""),
    ("io_report", 'max(item["share"] - sum(j["share"] for j in jobs), 0.0)', 'item["share"] - sum(j["share"] for j in jobs)'),
]  # fmt: skip
