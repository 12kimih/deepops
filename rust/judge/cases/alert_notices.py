"""alert_notices: rounds of the service over a Slack channel and an Alertmanager.

A round is one run with "once"; the service itself runs its rounds against the clock its sleeps
move, until the time that ends it (JUDGE_END), so what it keeps between rounds is judged too."""

import json

from judge import NOW, Case
from slack_stub import SECURE, Fault, World, message

KEPT = "cluster_kept"
CRITICAL, WARNING = ":red_circle: Critical: {}", ":large_orange_circle: Warning: {}"
INFO = ":large_blue_circle: Notice: {}"
SIGINT, SIGTERM = 2, 15


def notice(title, ago=600, text="<!subteam^S1> *n1 is down* (since 07:00)", footer="", **more):
    """An alert group's message as Alertmanager posts it."""
    attachment = {
        "color": "danger",
        "title": title,
        "title_link": "https://am.example.org/#/alerts",
        "text": text,
        "fallback": title,
        "footer": footer if footer != "" else f"Alertmanager: {title.split(': ')[-1].split(' ')[0]}",
        "mrkdwn_in": ["text"],
    }
    return message(
        more.pop("said", ""),
        ago,
        attachments=[{k: v for k, v in attachment.items() if v is not None}],
        **more,
    )


def copy(ago, thread):
    ts = f"{NOW - thread}.000100"
    return message(
        "First notice, as posted",
        ago,
        thread=thread,
        metadata={"event_type": "cluster_record", "event_payload": {"key": f"alert-first {ts}", "part": 0}},
    )


def group(name="HostDown", *labels, receiver="slack", start="2026-12-23T18:48:10.123Z"):
    """A group as Alertmanager's API gives it."""
    alerts = [
        {"labels": {"alertname": name, **x}, "startsAt": x.pop("start", start) if "start" in x else start}
        for x in map(dict, labels or ({"host": "n1", "severity": "critical"},))
    ]
    return {"labels": {"alertname": name}, "receiver": {"name": receiver}, "alerts": alerts}


class Cases:
    def __init__(self):
        self.found = []

    def add(
        self,
        name,
        messages=(),
        groups=None,
        args=("{dir}/c.json", "once"),
        config=None,
        faults=(),
        files=None,
        env=None,
        text=None,
        world=None,
    ):
        """One round, or the service; GROUPS None: a config that names no Alertmanager."""
        stand = World(
            messages,
            faults,
            groups=groups or [],
            alerts=[a for g in groups or [] for a in g["alerts"]],
            **(world or {}),
        )
        given = {
            "channel": "#alerts",
            "token_file": "{dir}/token",
            **({} if groups is None else {"alertmanager_url": stand.url}),
            **(config or {}),
        }
        self.found.append(Case(name=name, program="alert_notices", args=args, server=stand,
                               files={"c.json": json.dumps(given) if text is None else text, "token": "xoxb-1\n", "now": str(NOW), **(files or {})},
                               env={**stand.env, "JUDGE_NOW": "{dir}/now", **(env or {})}))  # fmt: skip


def first_notices(add):
    channel = {"channel": "CALERTS"}
    down = notice(CRITICAL.format("HostDown on n1"), **channel)
    add("a first notice", [down])
    add("a first notice kept already", [down, {**copy(500, 600), **channel}])
    add("a thread without it", [down, message("a person", 500, thread=600, bot="", **channel)])
    add(
        "one edited first",
        [
            notice(WARNING.format("DiskFull"), edited={"ts": "1", "user": "UBOT"}, **channel),
            notice("x", 700, edited={"ts": "1"}, **channel),
        ],
    )
    others = [
        message("the bot's own", 100, **channel),
        notice("y", 200, bot="B9", **channel),
        notice("z", 300, footer="Grafana", **channel),
        notice("w", 3700, **channel),
        message("reply", 90, thread=100, **channel),
    ]
    add("what is none", others)
    add(
        "several",
        [
            notice(CRITICAL.format(f"A{i}"), 100 + i, text=t, **channel)
            for i, t in enumerate(
                ("", None, "<!here> all", "on n1 <@U1|k> look <!channel>", "한글 *x* & <https://x|y>")
            )
        ],
    )
    footers = ("Alertmanager", "Alertmanager: HostDown", "Alertmanager: ", "Alertmanager:HostDown", "Alertmanagers", "alertmanager: x", None)  # fmt: skip
    add(
        "footers of every form",
        [notice(INFO.format("a host is down"), 100 + i, footer=f, **channel) for i, f in enumerate(footers)],
    )
    fields = [{"title": "Host", "value": "<!here> n1", "short": True}, {"title": "x"}]
    odd = message(
        "",
        50,
        attachments=[
            {
                "footer": "Alertmanager: HostDown",
                "pretext": "<!channel>",
                "fields": fields,
                "actions": [{"type": "button", "text": "Silence"}],
            },
            {"text": "second", "id": 9},
        ],
        **channel,
    )
    add("attachments of every shape", [odd])
    add("a channel by its ID", [notice("x", channel="CX")], config={"channel": "CADMIN"})
    for name, faults in (("a copy refused", [Fault("chat.postMessage", 1, error="msg_too_long")]), ("a copy unanswered", [Fault("chat.postMessage", 1, how="gone", done=True)]), ("the channel not read", [Fault("conversations.history", 0, error="missing_scope")]),
                         ("no such channel", [Fault("conversations.list", 0, body=b'{"ok": true, "channels": []}')]), ("Slack down", [Fault("auth.test", 0, status=503)])):  # fmt: skip
        add(name, [down], faults=faults)


def open_alerts(add):
    channel = {"channel": "CALERTS"}
    add("nothing open", groups=[])
    add("one open", groups=[group()])
    many = [
        group(
            f"Alert{i % 45:02d}",
            {"host": f"n{i}", "severity": "warning" if i % 3 else "critical"},
            receiver="slack-page" if i % 2 else "slack",
        )
        for i in range(90)
    ]
    add("many open", groups=many)
    hosts = [{"host": f"gpu{i}", "severity": "warning"} for i in (10, 9, 2, 1, 3, 4, 5, 6, 7, 8, 1)]
    site = {"site.json": json.dumps({"hosts": ["gpu9", "gpu10"]})}
    add(
        "many hosts",
        groups=[group("Many", *hosts)],
        files=site,
        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
    )
    odd = [group("No<b>host_x", {"severity": "critical"}, {"peer": "p1"}, {"host": "", "peer": ""}), group("Heartbeat", receiver="deadman"), {"labels": None, "receiver": {"name": "slack"}, "alerts": [{"labels": None, "startsAt": "2026-12-23T18:48:10+09:00"}]},
           {"labels": {"alertname": "None"}, "receiver": None, "alerts": [{"startsAt": "2026-12-23T00:00:00Z"}]}, {"labels": {}, "receiver": {"name": "slack"}, "alerts": []},
           group("Two", {"host": "a", "start": "2026-12-26T03:00:00Z"}, {"host": "b", "start": "2026-12-25T03:00:00.5Z"})]  # fmt: skip
    add("groups of every shape", groups=odd)
    places = [
        {"host": "h1", "node": "n2", "target": "t"},
        {"host": "h1", "target": "t1", "peer": "p"},
        {"client": "c1", "host": "h1"},
        {"node": "", "peer": "p1"},
        {"severity": "info"},
    ]
    told = group("Placed", *places)
    told["alerts"][1]["annotations"] = {"title": "A host & its <disk> are gone", "summary": "x"}
    told["alerts"][2]["annotations"] = {"title": "another title"}
    told["alerts"][0]["annotations"] = {"title": ""}
    ranks = [group(f"R{i}", *({"host": f"n{i}", "severity": s} for s in said)) for i, said in enumerate((("info",), ("info", "warning"), ("info", "critical"), ("none",), ("",), ("warning", "critical")))]  # fmt: skip
    for alike in ranks[2], ranks[5]:
        alike["alerts"][0]["annotations"] = {"title": "One title"}
    add("alerts told by their titles", groups=[told, *ranks])
    listed = message(
        "Open alerts: 1",
        5000,
        metadata={"event_type": KEPT, "event_payload": {"key": "alerts-open", "part": 0}},
        **channel,
    )
    add("the list taken over", [listed], groups=[group()])
    add(
        "signed",
        groups=[group()],
        config={"auth_file": "{dir}/auth"},
        files={"auth": "kim:x"},
        world={"auth": "Basic a2ltOng="},
    )
    add(
        "signed wrongly",
        [notice("x", **channel)],
        groups=[group()],
        config={"auth_file": "{dir}/auth"},
        files={"auth": "kim:y"},
        world={"auth": "Basic a2ltOng="},
    )
    add("no auth file", groups=[group()], config={"auth_file": "{dir}/auth"})
    add("over HTTPS", groups=[group()], config={"alertmanager_url": SECURE})
    for name, fault in (
        ("down", {"status": 503, "body": b"starting"}),
        ("no list", {"body": b"{}"}),
        ("cut", {"how": "cut", "body": b"["}),
    ):
        add(
            f"Alertmanager {name}",
            [notice("x", **channel)],
            groups=[group()],
            faults=[
                Fault("v2/alerts/groups?active=true&silenced=false&inhibited=false", 0, **fault),
                Fault("v2/alerts/groups", 0, **fault),
            ],
        )


def service(add):
    """The daemon: its rounds, what it closes, and how it ends."""
    channel = {"channel": "CALERTS"}

    def run(name, *args, minutes=20, signal=SIGTERM, env=None, **more):
        add(
            f"service: {name}",
            *args,
            args=("{dir}/c.json",),
            env={"JUDGE_END": f"{NOW + minutes * 60} {signal}", **(env or {})},
            **more,
        )

    down, full = (
        notice(CRITICAL.format("HostDown on n1"), 5000, **channel),
        notice(WARNING.format("DiskFull (2)"), 4000, said="disk", **channel),
    )
    run("nothing at all")
    run("ended by Ctrl-C", minutes=2, signal=SIGINT)
    run("nothing open any more", [down, full], [])
    run("all still open", [down, full], [group(), group("DiskFull", {"severity": "warning"})])
    plain = [
        notice(CRITICAL.format("a host does not answer"), 5000, footer="Alertmanager: HostDown", **channel),
        notice(INFO.format("a disk fills"), 4500, footer="Alertmanager: DiskFull", **channel),
        notice(INFO.format("a disk fills"), 4400, footer="Alertmanager: ", **channel),
        notice(INFO.format("DiskFull (3)"), 4300, **channel),
        notice(":large_blue_circle: Info: x", 4200, footer="Alertmanager: X", **channel),
    ]
    run("told in plain words, all over", plain, [])
    run("told in plain words, still open", plain, [group(), group("DiskFull", {"severity": "info"})])
    later = notice(CRITICAL.format("HostDown on n2"), 3000, **channel)
    run("a later message carries it", [down, later, full], [group()])
    run(
        "explained by another",
        [down, full],
        [group("SwitchDown")],
        faults=[Fault("v2/alerts", 0, body=[{"labels": {"alertname": "HostDown"}}, {"labels": None}, {}])],
    )
    run("what every alert is not told", [down], [], faults=[Fault("v2/alerts", 0, status=500)], minutes=17)
    run(
        "the same, with another severity",
        [notice(WARNING.format("HostDown on n1"), 5000, **channel)],
        [group()],
    )
    run(
        "one resolved, one a copy, one old",
        [
            notice(":white_check_mark: Resolved: X", 5000, **channel),
            notice(CRITICAL.format("Y"), 4900, thread=5000, **channel),
            notice(CRITICAL.format("Z"), 31 * 86400, **channel),
        ],
        [],
    )
    run("messages told by their cluster", [notice("[lab] " + CRITICAL.format("X"), 5000, **channel)], [])
    run(
        "a message without text",
        [
            notice(CRITICAL.format("X"), 5000, text=None, **channel),
            notice(CRITICAL.format("  X"), 4000, **channel),
        ],
        [],
    )
    mixed = group("HostDown", {"host": "n1", "severity": "critical"}, {"host": "n2", "severity": "warning"})
    run(
        "of two severities at once",
        [down, notice(WARNING.format("HostDown on n1"), 4500, **channel)],
        [mixed],
    )
    fresh = notice(CRITICAL.format("Short"), 1000, **channel)
    green = notice(":white_check_mark: Resolved: Short", 1000, edited={"ts": "2"}, **channel)
    resolves = {"later": [(200, fresh["ts"], green)]}
    run("a message that turns green while it runs", [fresh], [], world=resolves)
    run(
        "one Slack does not edit",
        [down, full],
        [],
        faults=[Fault("chat.update", 1, error="cant_update_message")],
    )
    run(
        "an edit refused, tried again",
        [down],
        [],
        faults=[Fault("chat.update", 1, error="ratelimited")],
        minutes=30,
    )
    run(
        "a round that fails now and then",
        [down],
        [group()],
        faults=[
            Fault("conversations.history", 2, error="fatal_error"),
            Fault("v2/alerts/groups", 4, how="gone"),
        ],
        minutes=10,
    )
    run(
        "Slack's answers slow to come",
        [down],
        [group()],
        faults=[Fault("conversations.history", 0, status=502)],
        minutes=3,
    )
    run(
        "a notice that comes while it runs",
        [notice(CRITICAL.format("Late"), -120, **channel)],
        [group("Late")],
        minutes=6,
    )
    run("no Alertmanager", [down], minutes=5)


def calls(add):
    for args in ((), ("{dir}/c.json", "twice"), ("{dir}/c.json", "once", "x"), ("once",)):
        add(f"called with {args}", args=args)
    for name, text in (("broken", "{"), ("empty", ""), ("a list", "[]")):
        add(f"config {name}", text=text)
    for key, value in (
        ("channel", "  "),
        ("channel", 3),
        ("token_file", "{dir}/none"),
        ("token_file", "{dir}"),
        ("alertmanager_url", ""),
        ("alertmanager_url", 3),
        ("extra", 1),
    ):
        add(f"config with {key} {value!r}", config={key: value})
    add("an empty token", files={"token": " \n"})


def cases():
    found = Cases()
    for part in (first_notices, open_alerts, service, calls):
        part(found.add)
    return found.found


BREAKS = [
    ("alert_notices", "WINDOW = 3600", "WINDOW = 3800"),
    ("alert_notices", "EVERY = 60", "EVERY = 61"),
    ("alert_notices", "SETTLE = 900", "SETTLE = 840"),
    ("alert_notices", "LOOKBACK = 30 * 86400", "LOOKBACK = 32 * 86400"),
    ("alert_notices", 'if ts in done or not is_notice(m, ids):', "if not is_notice(m, ids):"),
    ("alert_notices", "for k, v in a.items() if k not in ASSIGNED}", "for k, v in a.items()}"),
    ("alert_notices", 'if m.get("reply_count") and any(', "if any("),
    ("alert_notices", "OPEN_ROWS, OPEN_HOSTS = 40, 8", "OPEN_ROWS, OPEN_HOSTS = 40, 9"),
    ("alert_notices", '- {""}, key=order.host)', '- {""})'),
    ("alert_notices", "list(cards.SEVERITY).index(severity),", "0,"),
    ("alert_notices", "since = dates.minute(min(", "since = dates.minute(max("),
    ("alert_notices", "for ts in sorted(standing, key=float, reverse=True):", "for ts in sorted(standing, key=float):"),
    ("alert_notices", "critical = all((a", "critical = any((a"),
    ("alert_notices", 'a["color"] = "good"', "pass"),
    ("alert_notices", "standing.pop(m[\"ts\"], None)", "pass"),
    ("alert_notices", "status = UNKNOWN", "status = OK"),
    ("alert_notices", 'if key[0] in names:', "if False:"),
    ("alert_notices", "listed, pin=True)", "listed)"),
    ("alert_notices", 'WHERE = ("node", "target",', 'WHERE = ("target", "node",'),
    ("alert_notices", "next(filter(None, titles), None)", "next(titles, None)"),
    ("alert_notices", "if found and alert_name(a):", "if found:"),
    ("alert_notices", 'if footer.startswith(f"{FOOTER}: ") else None', 'if footer.startswith(FOOTER) else None'),
]  # fmt: skip
