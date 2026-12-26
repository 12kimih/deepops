"""alert_acknowledged: what is acknowledged in the config against what an Alertmanager holds."""

import json

from judge import Case
from slack_stub import SECURE, Fault, World, ca

DAY_END = "2027-01-02T15:00:00Z"  # the end of 2027-01-02 in Seoul
ENTRY = {
    "alert": "RaidCacheUnprotected",
    "matchers": {"host": "host1"},
    "until": "2027-01-02",
    "reason": "part on order",
}
COMMENT = "part on order (alertmanager_acknowledged, until 2027-01-02)"


def matcher(name, value, **more):
    return {"name": name, "value": value, "isRegex": False, "isEqual": True, **more}


def silence(ident="s1", ends=DAY_END, by="deepops", comment=COMMENT, state="active", matchers=None, **more):
    matchers = (
        [matcher("host", "host1"), matcher("alertname", "RaidCacheUnprotected")]
        if matchers is None
        else matchers
    )
    return {
        "id": ident,
        "status": {"state": state},
        "matchers": matchers,
        "endsAt": ends,
        "startsAt": "2026-12-01T00:00:00Z",
        "createdBy": by,
        "comment": comment,
        **more,
    }


class Cases:
    def __init__(self):
        self.found = []

    def add(
        self,
        name,
        entries=(ENTRY,),
        silences=(),
        actions=(("apply",), ("apply", "--check"), ("metrics",)),
        world=None,
        config=None,
        files=None,
        env=None,
        text=None,
        masks=(),
    ):
        for action in actions:
            stand = World(silences=silences, **(world or {}))
            url = (config or {}).get("alertmanager_url", stand.url)
            given = {
                "alertmanager_url": url,
                "acknowledged": list(entries),
                "max_days": 60,
                "textfile": "{dir}/a.prom",
                **(config or {}),
            }
            self.found.append(Case(name=f"{name}: {' '.join(action)}", program="alert_acknowledged", args=("{dir}/c.json", *action), server=stand, masks=masks,
                                   files={"c.json": json.dumps(given) if text is None else text, **(files or {})}, env={**stand.env, **(env or {})}))  # fmt: skip


def entries(add):
    add("nothing acknowledged", ())
    add("one to make")
    add("one that stands", silences=[silence()])
    second = {"alert": "DiskFull", "until": "2026-12-26", "reason": " 디스크 교체  대기 \n", "matchers": None}
    add("two, one made", (ENTRY, second), [silence()])
    for name, changed in (("its day", {"until": "2027-01-03"}), ("its reason", {"reason": "waiting"}), ("its labels", {"matchers": {"host": "host2"}}), ("no labels", {"matchers": {}}), ("spaces", {"reason": " part on order "}),
                          ("a day in words", {"until": " 2027-01-02 "}), ("a label more", {"matchers": {"host": "host1", "a": "b\"\\\n"}})):  # fmt: skip
        add(f"changed: {name}", ({**ENTRY, **changed},), [silence(), silence("s2", state="expired")])
    add(
        "no longer listed",
        (),
        [silence(), silence("s2", matchers=[]), silence("s3", matchers=None, comment="")],
    )
    add("twice the same", silences=[silence(), silence("s2")])
    for until in (
        "2026-12-25",
        "2026-12-26",
        "2026-12-27",
        "2027-02-24",
        "2027-02-25",
        "2028-02-29",
        "2027-02-29",
        "20270102",
        "2027-1-2",
        "",
        "x",
        None,
        5,
        "0001-01-01",
        "2027-W01-1",
    ):
        add(f"until {until!r}", ({**ENTRY, "until": until},), [silence()])
    add(
        "a day over, still held",
        (
            {**ENTRY, "until": "2026-12-20"},
            {**ENTRY, "until": "2026-12-21", "matchers": {"b": "c", "a": "b"}},
        ),
        [silence(ends="2026-12-20T15:00:00Z")],
    )
    for name, entry in (("no mapping", "x"), ("an unknown key", {**ENTRY, "zz": 1, "aa": 2}), ("no alert", {**ENTRY, "alert": " "}), ("an alert that is no text", {**ENTRY, "alert": 3}), ("labels that are a list", {**ENTRY, "matchers": ["x"]}),
                        ("labels that are no text", {**ENTRY, "matchers": {"a": 1}}), ("alertname a label", {**ENTRY, "matchers": {"alertname": "x"}}), ("no reason", {k: v for k, v in ENTRY.items() if k != "reason"}), ("an empty reason", {**ENTRY, "reason": "\n"})):  # fmt: skip
        add(f"an entry of {name}", (ENTRY, entry), actions=(("apply",),))
    add("listed twice", (ENTRY, {**ENTRY, "reason": "again"}), actions=(("apply",), ("metrics",)))
    add(
        "summer time",
        ({**ENTRY, "until": "2027-03-14"},),
        config={"max_days": 100},
        env={"TZ": "America/New_York"},
    )
    add("a config from standard input", actions=(("apply", "--check"),))


def silences(add):
    hand = [
        silence("h1", by="admin", comment=" look later \n", matchers=[matcher("z", "1"), matcher("a", 'q"')]),
        silence("h2", by="", comment="", state="pending"),
        silence("h3", by="x", state="expired"),
    ]
    add("by hand", silences=[*hand, silence()])
    odd = [
        {"id": "o1", "status": {"state": "active"}, "matchers": None, "endsAt": DAY_END},
        {"id": "o2", "status": None},
        {"id": "o3"},
    ]
    add("without what one has", silences=odd)
    for ends in (
        "2027-01-02T15:00:00.000Z",
        "2027-01-02T15:00:00.123456789Z",
        "2027-01-03T00:00:00+09:00",
        "2027-01-03T00:00:00.5+09:00",
        "2027-01-02T15:00:01Z",
        "2027-01-02T10:00:00.25-05:00",
    ):
        add(f"ending {ends}", silences=[silence(ends=ends)])
    add(
        "a matcher of a pattern",
        silences=[
            silence(
                matchers=[
                    matcher("host", "host1", isRegex=True),
                    matcher("alertname", "RaidCacheUnprotected"),
                ]
            )
        ],
    )
    add(
        "a matcher of an old release",
        silences=[
            silence(
                matchers=[
                    {"name": "host", "value": "host1"},
                    {"name": "alertname", "value": "RaidCacheUnprotected", "isRegex": None},
                ]
            )
        ],
    )
    add(
        "a matcher of all but one",
        silences=[
            silence(
                matchers=[
                    matcher("host", "host1", isEqual=False),
                    matcher("alertname", "RaidCacheUnprotected"),
                ]
            )
        ],
    )


def failures(add):
    whole = (("apply",), ("metrics",))
    for name, fault in (("401", {"status": 401, "body": b"Unauthorized\n"}), ("500 without words", {"status": 500}), ("500 at length", {"status": 500, "body": "긴 말 ".encode() * 200}), ("502 in bytes", {"status": 502, "body": b"\xff\xfe x"}),
                        ("no JSON", {"body": b"<html>"}), ("nothing", {"body": b" \n"}), ("a mapping", {"body": b"{}"}), ("cut short", {"how": "cut", "body": b"["}), ("gone", {"how": "gone"}), ("reset", {"how": "reset"})):  # fmt: skip
        add(f"silences: {name}", world={"faults": [Fault("v2/silences", 0, **fault)]}, actions=whole)
    add(
        "one refused",
        (ENTRY, {**ENTRY, "alert": "B"}),
        world={"faults": [Fault("v2/silences", 2, status=400, body=b'"bad matcher"')]},
        actions=whole[:1],
    )
    add(
        "an end refused",
        (),
        [silence(), silence("s2")],
        world={"faults": [Fault("v2/silence/s2", 1, status=404, body=b"silence s2 not found")]},
        actions=whole[:1],
    )
    for url in (
        "http://127.0.0.1:9",
        "http://127.0.0.1:9/",
        "http://no-such-host.invalid:9093",
        "http://127.0.0.1:9//",
    ):
        add(f"at {url}", config={"alertmanager_url": url}, actions=whole[:1])
    add("a / at the end", config={"alertmanager_url": "http://127.0.0.1:9/x/"}, actions=whole[:1])
    auth = {"world": {"auth": "Basic a2ltOnDDpHNz"}, "config": {"auth_file": "{dir}/auth"}, "actions": whole}
    for name, text in (
        ("right", "kim:päss\nmore\n"),
        ("wrong", "kim:x"),
        ("without a colon", "kim\n"),
        ("empty", ""),
    ):
        add(f"signed, {name}", files={"auth": text}, **auth)
    add("signed, no file", **auth)
    add("not signed", world={"auth": "Basic x"}, config={"auth_file": "", "ca_file": ""}, actions=whole)
    secure = {"alertmanager_url": SECURE, "ca_file": "{dir}/ca.pem"}
    with open(ca(), encoding="utf-8") as f:
        pem = f.read()
    add(
        "over HTTPS",
        silences=[silence()],
        config=secure,
        files={"ca.pem": pem},
        env={"SSL_CERT_FILE": None},
        actions=whole,
    )
    words = (("(?<=slack.com/alertmanager: ).*", "TLS", "OpenSSL's words and rustls' differ"),)
    add(
        "over HTTPS, not trusted",
        config={"alertmanager_url": SECURE, "ca_file": ""},
        env={"SSL_CERT_FILE": "/dev/null"},
        actions=whole,
        masks=words,
    )
    add(
        "over HTTPS, its time over",
        config=secure,
        files={"ca.pem": pem},
        env={"SSL_CERT_FILE": None},
        actions=whole,
        world={"certificate": "old"},
        masks=words,
    )
    add("a CA that is not there", config=secure, actions=whole)
    add(
        "a CA that is none",
        config=secure,
        files={"ca.pem": "x"},
        actions=whole,
        masks=((r"(?<=with: ).*", "TLS", "OpenSSL's words and rustls' differ"),),
    )


def calls(add):
    for args in (
        (),
        ("apply", "--check", "x"),
        ("metrics", "--check"),
        ("apply", "--chec"),
        ("other",),
        ("--check", "apply"),
    ):
        add(f"called with {args}", actions=(args,))
    for name, text in (("broken", "{"), ("a list", "[]"), ("empty", "")):
        add(f"config {name}", text=text, actions=(("apply",),))
    for key, value in (
        ("max_days", "60"),
        ("max_days", True),
        ("max_days", 0),
        ("max_days", -1),
        ("acknowledged", {}),
        ("auth_file", None),
        ("extra", 1),
        ("textfile", "{dir}/none/a.prom"),
    ):
        add(f"config with {key} {value!r}", config={key: value}, actions=(("apply",), ("metrics",)))


def cases():
    found = Cases()
    for group in (entries, silences, failures, calls):
        group(found.add)
    given = next(c for c in found.found if c.name.startswith("a config from"))
    given.args, given.stdin, given.files = ("-", "apply", "--check"), given.files["c.json"], {}
    return found.found


BREAKS = [
    ("alert_acknowledged", "if ends <= now:", "if ends < now - 86400:"),
    ("alert_acknowledged", 'HOLDING = ("active", "pending")', 'HOLDING = ("active",)'),
    ("alert_acknowledged", "matchers, unix(silence[\"endsAt\"]), silence", 'matchers, silence["endsAt"], silence'),
    ("alert_acknowledged", 'm.get("isEqual", True)', 'm.get("isEqual")'),
    ("alert_acknowledged", 'if s["id"] not in kept:', "if not kept:"),
    ("alert_acknowledged", "steps.insert(", "(lambda at, step: steps.append(step))("),
    ("alert_acknowledged", 'if s.get("createdBy") == CREATOR]', "]"),
    ("alert_acknowledged", "[:200] or e.reason", "or e.reason"),
    ("alert_acknowledged", "if not check:", "if True:"),
    ("alert_acknowledged", "if until > today", "if until >= today"),
    ("alert_acknowledged", 'if c in "+-"', 'if c in "+"'),
    ("alert_acknowledged", '"startsAt": rfc3339(int(time.time()))', '"startsAt": rfc3339(0)'),
    ("alert_acknowledged", "self.tls = ssl.create_default_context(cafile=ca) if ca else None", "self.tls = None"),
    ("alert_acknowledged", "{entry['reason'].strip()} (", "{entry['reason']} ("),
]  # fmt: skip
