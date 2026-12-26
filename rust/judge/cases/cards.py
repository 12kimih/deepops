"""cards, emoji and earlier_titles: the titles, tables and parts every message is made of."""

import json
import random

from cases.rich import WRITTEN, lines, texts
from judge import NOW, Case

LABELS = ("Top users", "New bans: 3", "gpu8:/scratch", "3개 잡", "한도 (사용자)", "Users over 90%", "1.5 h", "1.5h", "v2", "12월 9일 점검", "a,1", "/1", "x 1,000", "3 명", "٣명", "٣", "node1", "1-2", "a.5", "5.", "", "h", "7일차", "10%", "2h left", "2hours", "대 2대", "-3", "x:3", "x: 3")  # fmt: skip
COLUMNS = ("user", "account", "project", "place", "server", "mount", "kind", "folder", "owner", "gpu", "qos", "top", "node", "state", "since", "by", "reason", "util", "used", "size", "full", "day", "warn", "limit", "unused",
           "gpus", "jobs", "wait", "hours", "total", "idle", "=/home", "=high")  # fmt: skip
TITLES = (
    "top",
    "past_users",
    "past_projects",
    "per_user",
    "per_project",
    "other_accounts",
    "cleanup",
    "idle_jobs",
    "cancelled",
    "down_nodes",
    "pending_jobs",
    "peak_pending_jobs",
    "running_jobs",
    "by_kind",
    "by_type",
    "open_alerts",
    "missing",
    "limits_ahead",
)
RULES = ("gpu-idle", "disk", "scratch-purge", "io-heavy", "login-limits", "ssh-rate", "container-outside-slurm", "container-cache", "tunnel", "gpu-outside-job", "process-outside-job", "login-leftovers", "login-load", "outbound-connections",
         "gpu-per-node", "unrunnable-job", "running-limits", "queued-jobs", "membership-end")  # fmt: skip
STATES = ("ok", "warn", "act", "off", "elsewhere", "?", "", "new")


def written():
    calls = [[name, label] for label in LABELS for name in ("title", "announcement")] + [
        ["title", label, "2026-12-26"] for label in LABELS
    ]
    calls += [["part", label, ["a", "", "b"]] for label in LABELS] + [
        ["sub", label, body] for label in LABELS for body in ("", "x")
    ]
    calls += [["facts", [[label, "1", "ok"]]] for label in LABELS]
    calls += [["mark", s] for s in STATES] + [
        ["titled", t, place] for t in TITLES for place in ("", "node1:/home")
    ]
    calls += [
        ["status", r, when]
        for r in ("usage", "weekly", "monthly", "disk")
        for when in ("", "2026-12-26 07:00")
    ] + [["status_titles", r] for r in ("usage", "weekly", "monthly", "disk")]
    calls += [
        ["day_log", key, "2026-12-26", n, more]
        for key in ("dm-log", "delete-log", "data-log", "data-would-log")
        for n in (0, 1, 2, 1000)
        for more in ([], [{"type": "divider"}])
    ]
    calls += (
        [["counted", n, "address", "addresses"] for n in (0, 1, 2, 1000)]
        + [["grid", [c], [["x"], [3]]] for c in COLUMNS]
        + [["top"]]
    )
    calls += [["notice", rule, "`42` **x**"] for rule in RULES] + [["note", t] for t in WRITTEN[:60]]
    calls += [["facts", [["Users", str(i), "warn"] for i in range(n)]] for n in (0, 1, 10, 11)]
    words = ("Planned for 2026-12-27 09:00", "Nobody can run jobs.", "*x*: `a` <b> & 3 GB.", "Run `x --y`.")
    for severity in ("critical", "warning", "info"):
        for left in range(16):
            said = ["" if left >> i & 1 else word for i, word in enumerate(words)]
            calls.append(["said_call", severity, "Work **stopped**, cluster closed", *said])
    calls += [
        ["missing", said] for said in ([], ["n1: last figures 2026-12-26 07:00"], ["a", "", "**b** `c`"])
    ]
    calls += [["dashboard", url] for url in ("", "https://grafana.example.org/d/x?a=1&b=2")]
    calls += [["pinned_reports"]] + [["days", NOW - ago, NOW] for ago in (0, 86400, 7 * 86400, 400 * 86400)]
    return calls


def made_up(seed):
    r = random.Random(seed)
    some = texts(r, 30)
    logins, kinds = (
        [f"user{i}" for i in range(30)] + ["김", "a_b"],
        ("io", "disk", "tunnel", "idle-cancelled"),
    )
    for _ in range(30):
        people = [
            [r.choice(logins[: r.randint(1, 32)]), r.choice(kinds)]
            for _ in range(r.choice((0, 1, 5, 40, 200)))
        ]
        yield ["by_person", people]
        columns = r.sample(COLUMNS, r.randint(1, 6))
        yield [
            "grid",
            columns,
            [[r.choice((*some, 1, 2.5, "잡", "1.2T")) for _ in columns] for _ in range(r.randint(0, 6))],
        ]
        yield ["facts", [["Users", r.choice(some), r.choice(STATES)] for _ in range(r.randint(0, 10))]]
        yield ["part", "Users", [r.choice(some) for _ in range(r.randint(0, 4))]]
        yield [
            "notices",
            [[r.choice(RULES[: r.randint(1, 19)]), r.choice(some)] for _ in range(r.randint(1, 6))],
        ]


def cases():
    def case(name, calls, **more):
        return Case(name=name, program="cards", driver="ct-notify", stdin=lines(calls), **more)

    found = [case("written down", written())] + [case(f"made up {seed}", made_up(seed)) for seed in range(12)]
    for top in (5, 0, -1, True, "5", None, 2.0):
        facts = {
            "files": {"site.json": json.dumps({"status_top": top})},
            "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
        }
        found.append(case(f"a site's top {top!r}", [["top"]], **facts))
    return found


BREAKS = [
    ("cards", "|h\\b)|", "|h)|"),
    ("cards", "(?<![\\w./:-])\\d[\\d,.]*(?![\\w./:-])", "(?<![\\w./-])\\d[\\d,.]*(?![\\w./-])"),
    ("cards", "TOP = 10\n", "TOP = 11\n"),
    ("cards", "PEOPLE_SHOWN = 20", "PEOPLE_SHOWN = 21"),
    ("cards", "return -item[1], item[0]", "return item[0]"),
    ("cards", "key=lambda p: (-sum(p[1].values()), p[0])", "key=lambda p: p[0]"),
    ("cards", 'body = "\\n\\n".join(p for p in pieces if p)', 'body = "\\n\\n".join(pieces)'),
    ("cards", "return [DIVIDER, *rich.blocks(", "return [*rich.blocks("),
    ("cards", '"wait": ("Longest wait", True)', '"wait": ("Longest wait", False)'),
    ("cards", "if n == 1 else many", "if n <= 1 else many"),
    ("cards", 'by_rule.setdefault(rule_id, []).append(text)', 'by_rule[rule_id] = [text]'),
    ("cards", "if len(pairs) > MAX_FACTS:", "if len(pairs) >= MAX_FACTS:"),
    ("earlier_titles", '"GPU 사용 현황", "일간 GPU 사용"', '"GPU 사용 현황"'),
    ("emoji", '"warn": ":large_orange_circle:"', '"warn": ":small_orange_diamond:"'),
    ("cards", '("Effect", effect), ("Now", now), ("To do", todo)', '("Effect", effect), ("To do", todo), ("Now", now)'),
    ("cards", '"info": "Notice"', '"info": "Info"'),
    ("cards", 'PINNED_REPORTS = ("usage", "disk", "weekly", "monthly")', 'PINNED_REPORTS = ("usage", "weekly", "disk", "monthly")'),
    ("dates", "_local(end) - timedelta(days=1)", "_local(end)"),
    ("emoji", '"info": ":large_blue_circle:"', '"info": ":large_orange_circle:"'),
]  # fmt: skip
