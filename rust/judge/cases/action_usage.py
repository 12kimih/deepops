"""usage actions: what the rules did to a person lately, and the lines a login prints of it."""

import random

import stub
from judge import NOW
from person import ASKED, BROKEN, SITE, asked

DAY = 86400
WINDOW, COUNT, LAST = "max(cluster_rule_actions_window_seconds)", "sum by (rule) (cluster_rule_actions{{user=\"{}\"}})", "max by (rule) (cluster_rule_action_last_seconds{{user=\"{}\"}})"  # fmt: skip


def series(actions=(), window=30 * DAY, user="ann"):
    """ACTIONS: [(rule, count, last)], None for a figure nobody has."""
    return {
        WINDOW: [stub.sample(str(window))] if window is not None else [],
        COUNT.format(user): [stub.sample(str(n), rule=rule) for rule, n, _ in actions if n is not None],
        LAST.format(user): [stub.sample(str(last), rule=rule) for rule, _, last in actions if last is not None],
    }  # fmt: skip


def cases():
    out = []

    def add(name, args=(), given=None, **kw):
        out.append(asked("actions", "action_usage", name, args, series() if given is None and "answer" not in kw else given, **kw))  # fmt: skip

    some = [("gpu-idle", 3, NOW - 100), ("disk", 1, NOW - DAY), ("a-new-rule", 2, NOW - 3 * DAY - 0.5), ("unrunnable-job", 1000, NOW - 29 * DAY)]  # fmt: skip
    for args in ASKED:
        add(f"arguments {args}", args, series(some))
        add(f"arguments {args}, brief", (*args, "--brief"), series(some))
    for name, given in {
        "none": series(), "no window": series(some, None), "a window of nought": series(some, 0), "a day's window": series(some, DAY), "less than a day's": series(some, 5000), "a day and most of another": series(some, int(1.7 * DAY)), "one just outside": series([("disk", 1, NOW - DAY), ("tunnel", 1, NOW - DAY - 1)], DAY),
        "no count": series([("disk", None, NOW), ("tunnel", 0, NOW), ("ssh-rate", -1, NOW)]), "no time": series([("disk", 1, None), ("tunnel", 1, 0)]), "two at once": series([("tunnel", 1, NOW - 5), ("disk", 1, NOW - 5)]), "a part of one": series([("disk", 1.9, NOW - 5.75)]),
        "today and the day before": series([("disk", 1, NOW - 7 * 3600), ("tunnel", 1, NOW - 9 * 3600)]), "one to come": series([("disk", 1, NOW + DAY)]), "a rule without a name": {**series(), COUNT.format("ann"): [stub.sample("1")], LAST.format("ann"): [stub.sample(str(NOW))]},
        "several windows": {**series(some), WINDOW: [stub.sample("5"), stub.sample(str(30 * DAY))]},
    }.items():  # fmt: skip
        for args in ((), ("--brief",), ("--json",)):
            add(f"{name} {args}", args, given)
    add("of another person", ("-u", "김"), series(some, user="김"))
    for cols in ("20", "40", "200"):
        add(f"{cols} columns", (), series(some), env={"COLUMNS": cols})
        add(f"{cols} columns, brief", ("--brief",), series(some), env={"COLUMNS": cols})
    for name, site in {"no docs": {**SITE, "docs_url": ""}, "docs without a slash": {**SITE, "docs_url": "https://d.example"}, "no site": {}}.items():  # fmt: skip
        add(name, (), series(some), site=site)
    for args in ((), ("--brief",), ("--json",)):
        for name, answer in BROKEN.items():
            add(f"Prometheus answers {name} {args}", args, answer=answer)
        add(
            f"no rules file {args}", args, series(some), env={"CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/none.json"}
        )
        add(f"a broken rules file {args}", args, series(some), rules="{")
        add(f"no Prometheus {args}", args, rules={"prometheus_url": ""})
        add(f"Prometheus of the site {args}", args, rules={"prometheus_url": ""}, site={**SITE, "prometheus_url": stub.url("person-actions-site", series=series(some))})  # fmt: skip
        add(f"nobody reads it {args}", args, series(some), unread=True)
    add("a slow Prometheus, brief", ("--brief",), answer={"series": series(some), "delay": 2})
    add("three slow answers, brief", ("--brief",), answer={"series": series(some), "delay": 0.3})
    for seed in range(20):
        r = random.Random(seed)
        rules = ("gpu-idle", "disk", "tunnel", "io-heavy", "login-load", "x")
        found = [
            (rule, r.randint(0, 5), NOW - r.randint(0, 40 * DAY)) for rule in r.sample(rules, r.randint(0, 6))
        ]
        add(
            f"made up {seed}",
            r.choice(((), ("--brief",), ("--json",))),
            series(found, r.choice((DAY, 30 * DAY))),
        )
    return out


BREAKS = [
    ("action_usage", "if n > 0 and lasts.get(rule, 0) >= now - window", "if n > 0"),
    ("action_usage", "if n > 0 and lasts.get(rule, 0) >= now - window", "if lasts.get(rule, 0) >= now - window"),
    ("action_usage", "if n > 0 and lasts.get(rule, 0) >= now - window", "if n > 0 and lasts.get(rule, 0) > now - window"),
    ("action_usage", "key=lambda g: (-g[2], g[0])", "key=lambda g: -g[2]"),
    ("action_usage", "BRIEF_LIMIT = 0.5", "BRIEF_LIMIT = 9"),
    ("action_usage", "days = window // 86400", "days = round(window / 86400)"),
    ("action_usage", "return rules.document(\"usage actions\"", "return rules.document(\"usage\""),
    ("action_usage", "        if link:\n", "        if True:\n"),
    ("rules", "base.rstrip('/')", "base"),
]  # fmt: skip
