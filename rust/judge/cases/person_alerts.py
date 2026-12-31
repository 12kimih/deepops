"""The alerts that name a person (person_alerts): which are theirs, and what each says."""

import itertools
import json
import random

import stub
from judge import Case

_names = iter(range(10**9))
RULES = ("container-outside-slurm", "tunnel", "gpu-outside-job", "process-outside-job", "login-leftovers", "login-load", "outbound-connections", "gpu-per-node", "unrunnable-job", "login-limits")  # fmt: skip
OUTCOMES = (None, "ended", "refused", "cancelled", "", "of a newer rule")
CONTAINERS = 'sum by (host, user) (host_evidence_docker_unmanaged_stale{state="running", user!=""})'
OUTSIDE = "sum by (host, user) (host_evidence_outside_job_processes)"
JOB_GPUS = 'count by (job_id, node) (host_device:slurm_gpu_allocated:max{user!="root"})'
OWN, EVERYONE = "host_evidence_user_memory_max_bytes", "host_evidence_people_memory_max_bytes"
RATE, BURST = "egress_policy_connection_user_limit", "egress_policy_connection_user_burst"
MASK = "deepops_slurm_gpus_per_node_allowed_mask"


def alert(rule, user="ann", host="n1", **labels):
    given = {"alertname": "X", "alertstate": "firing", "user_rule": rule, "user": user, "host": host, "process": "p", "device": "nvidia0", "job_id": "7", "node": "n1", **labels}  # fmt: skip
    return stub.sample("1", **{k: v for k, v in given.items() if v is not None})


def figures(host="n1", user="ann", containers=None, outside=None, gpus=None, own=None, everyone=None, rate=None, burst=None, per="minute"):  # fmt: skip
    at = {"host": host, "user": user}
    rows = {CONTAINERS: (at, containers), OUTSIDE: (at, outside), JOB_GPUS: ({"job_id": "7", "node": "n1"}, gpus), OWN: (at, own), EVERYONE: ({"host": host}, everyone),
            RATE: ({"host": host, "per": per}, rate), BURST: ({"host": host}, burst)}  # fmt: skip
    return {query: [stub.sample(str(value), **labels)] for query, (labels, value) in rows.items() if value is not None}  # fmt: skip


def firing(user=None):
    return 'ALERTS{alertstate="firing", user_rule!=""' + (f', user="{user}"' if user else "") + "}"


def cases():
    out = []

    def add(name, *calls):
        lines = "".join(json.dumps(call, ensure_ascii=False) + "\n" for call in calls)
        out.append(Case(name, "person_alerts", stdin=lines, driver="ct-usage", files={"site.json": "{}"},
                        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"}))  # fmt: skip

    def alerts(name, found, series=None, user=None):
        url = stub.url(f"alerts-{next(_names)}", series={firing(user): found, **(series or {})})
        add(f"alerts: {name}", ["alerts", url, user])

    every = figures(containers=3, outside=12, gpus=6, own=8 * 2**30, everyone=100 * 2**30, rate=30, burst=60)
    for rule, outcome in itertools.product(RULES, OUTCOMES):
        for name, series in (("every figure", every), ("no figure", {}), ("figures of nought", figures(containers=0, outside=0, gpus=0, own=0, everyone=0, rate=0, burst=0))):  # fmt: skip
            alerts(f"{rule}, {outcome}, {name}", [alert(rule, outcome=outcome)], series)
    for kind in (
        "former",
        "stopped",
        "ide",
        "multiplexer",
        "idle",
        "zombie",
        "polling",
        "tree-size",
        "new",
        "",
        None,
    ):
        for mode, outcome in itertools.product((None, "report", "enforce"), (None, "ended")):
            alerts(f"a program judged {kind}, {mode}, {outcome}", [alert(rule, kind=kind, mode=mode, outcome=outcome) for rule in ("login-leftovers", "login-load")])  # fmt: skip
    alerts("everyone's memory alone", [alert("login-limits")], figures(everyone=2**40))
    alerts("another host's figures", [alert(rule, host="n2") for rule in RULES], every)
    alerts("another person's figures", [alert(rule, "bob") for rule in RULES], every)
    for per in ("second", "minute", "hour", "day", "week", ""):
        alerts(
            f"connections a {per}", [alert("outbound-connections")], figures(rate=1234567.5, burst=5, per=per)
        )
    alerts("connections without a burst", [alert("outbound-connections")], figures(rate=30))
    for name in (
        "`x`",
        "a\\b",
        "a\nb",
        "<!channel>",
        "&amp; &",
        "가나다",
        "",
        "a  b",
        "\x1b[31mred",
        "*b* _i_",
    ):
        alerts(f"a process called {name!r}", [alert(rule, process=name, host=r"h`1", job_id=name) for rule in RULES])  # fmt: skip
    for left, outcome in itertools.product(("yes", "", None), OUTCOMES):
        alerts(f"a change left behind {left!r}, {outcome}", [alert(rule, left_by_change=left, outcome=outcome) for rule in ("unrunnable-job", "gpu-per-node")])  # fmt: skip
    alerts("no process named", [alert(rule, process=None, device=None, job_id=None) for rule in RULES])
    alerts("a rule nobody knows", [alert("new-rule"), alert(""), alert(None), alert("tunnel")])
    alerts("nobody named", [alert("tunnel", None), alert("tunnel", "")])
    alerts("one that waits", [alert("tunnel", alertstate="pending"), alert("tunnel", "bob", alertstate=None)])
    alerts("an instance for a host", [alert("tunnel", host=None, instance="n7:9100")])
    alerts("of one person", [alert("tunnel"), alert("tunnel", "bob")], user="ann")
    alerts("in order", [alert(r, u, h, process=p) for r, u, h, p in itertools.product(("tunnel", "gpu-outside-job"), ("bob", "ann"), ("n10", "n2"), ("b", "a"))])  # fmt: skip
    for name, answer in {"refused": {"status": 422, "body": '{"status": "error", "error": "parse error"}'}, "no JSON": {"body": "{"}}.items():  # fmt: skip
        url = stub.url(f"alerts-{next(_names)}", **answer)
        add(f"Prometheus answers {name}", ["alerts", url, None], ["limits", url, "ko"])
    limits(add)
    for seed in range(40):
        r = random.Random(seed)
        found = [alert(r.choice(RULES), r.choice(("ann", "bob", "김")), r.choice(("n1", "n2")), outcome=r.choice(OUTCOMES), process=r.choice(("a", "b`", "가")), kind=r.choice(("ide", "polling", None)), job_id=r.choice(("7", "8"))) for _ in range(r.randint(1, 20))]  # fmt: skip
        some = figures(**{k: v for k, v in {"containers": 1, "outside": 2, "gpus": 3, "own": 5 * 2**30, "everyone": 2**37, "rate": 0.5, "burst": 3}.items() if r.random() < 0.6})  # fmt: skip
        alerts(f"made up {seed}", found, some)
    return out


def limits(add):
    def each(name, series):
        url = stub.url(f"alerts-{next(_names)}", series=series)
        add(f"limits: {name}", ["limits", url, "ko"], ["limits", url, "en"])

    add("limits: no Prometheus", ["limits", None, "ko"], ["limits", None, "en"])
    each("nothing published", {})
    for masks in ((0b100010100,), (0b10,), (0,), (0b10, 0b10), (0b10, 0b100), (0b10, 0), (1,), (0b11,), (2**40,), ("2.9",)):  # fmt: skip
        each(
            f"the counts of {masks}",
            {MASK: [stub.sample(str(m), partition=str(n)) for n, m in enumerate(masks)]},
        )
    for name, rows in {"one host": (("n1", 30, "minute", 60),), "hosts alike": (("n1", 30, "minute", 60), ("n2", 30, "minute", 60)), "another rate": (("n1", 30, "minute", 60), ("n2", 31, "minute", 60)),
                       "another burst": (("n1", 30, "minute", 60), ("n2", 30, "minute", 61)), "another time": (("n1", 30, "minute", 60), ("n2", 30, "hour", 60)), "one with no burst": (("n1", 30, "minute", 60), ("n2", 9, "hour", None))}.items():  # fmt: skip
        each(f"connections, {name}", {RATE: [stub.sample(str(v), host=h, per=p) for h, v, p, _ in rows], BURST: [stub.sample(str(b), host=h) for h, _, _, b in rows if b is not None]})  # fmt: skip


BREAKS = [
    ("person_alerts", 'QUIET = {"unrunnable-job"}', "QUIET = set()"),
    ("person_alerts", 'if item["rule"] in QUIET and not item["labels"].get(LEFT):', 'if item["rule"] in QUIET:'),
    ("person_alerts", 'if m.get(LEFT) else ""', 'if m.get(LEFT) and not m.get(OUTCOME) else ""'),
    ("person_alerts", 'REFUSES = {"outbound-connections"}', "REFUSES = set()"),
    ("person_alerts", 'if forbids(item["rule"]) and not item["labels"].get(OUTCOME) else ""', 'if forbids(item["rule"]) else ""'),
    ("person_alerts", 'if m.get("alertstate", "firing") != "firing" or', "if"),
    ("person_alerts", 'm.get(LABEL) not in TEXTS or not m.get("user")', "m.get(LABEL) not in TEXTS"),
    ("person_alerts", 'if user and m["user"] != user:', "if False:"),
    ("person_alerts", "if len(masks) == 1 else 0", "if masks else 0"),
    ("person_alerts", "range(1, mask.bit_length())", "range(mask.bit_length())"),
    ("person_alerts", "if len(same) == 1 else", "if same else"),
    ("person_alerts", "if host in burst and per in PER:", "if per in PER:\n            burst.setdefault(host, 0)"),
    ("person_alerts", 'elif m[LABEL] == "process-outside-job" and not m.get(OUTCOME):', "elif False:"),
    ("person_alerts", 'if m.get("mode") == "report":', "if False:"),
    ("person_alerts", "    elif everyone:\n", "    elif False:\n"),
    ("person_alerts", '("process", "device", "job_id", "kind", OUTCOME)', '("process", "device", "job_id", "kind")'),
    ("person_alerts", 'out.sort(key=lambda i: (i["rule"], order.host(i["host"]), i["user"], fact(i)))', 'out.sort(key=lambda i: (i["rule"], order.host(i["host"]), i["user"]))'),
    ("person_alerts", 'order.host(i["host"]), i["user"], fact(i)', 'i["host"], i["user"], fact(i)'),
    ("person_alerts", "escape(m.get(label, \"\"), code=True)", "m.get(label, \"\")"),
    ("person_alerts", "ended = m.get(OUTCOME) == ENDED", "ended = bool(m.get(OUTCOME))"),
]  # fmt: skip
