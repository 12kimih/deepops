"""slack: what the one client asks of Slack, in which order, and what it does with each answer.

The calls go through the crate's driver to a Slack of the judge's own (judge/slack_stub.py), so
every request is compared as it was sent, its waits by the clock the sleeps move. The cases hold
what tests/cluster-tools-lib/test_slack.py, test_slack_kept.py and test_slack_posts.py hold, and
the failures those cannot make: an answer cut short, a connection reset, a page of a list lost."""

import itertools
import json
import random

from cases.rich import WRITTEN, lines, stored_block, texts
from judge import NOW, Case
from slack_stub import Fault, World, message

KEPT, RECORD, LOGGED = "cluster_kept", "cluster_record", "cluster_dm_logged"
TELLS = {"tells": True}
DAY = "2026-12-26"
MASKS = (
    (r"PID \d+", "PID N", "a process's own number"),
    (r'"sent": "[0-9a-f]{32}"', '"sent": "MARK"', "a post's own mark is random"),
)
RICH = [
    {
        "type": "rich_text",
        "elements": [{"type": "rich_text_section", "elements": [{"type": "text", "text": "**x** 잡"}]}],
    }
]


def kept(key, part=0, **about):
    return {"event_type": KEPT, "event_payload": {"key": key, "part": part, **about}}


def record(key, part=0):
    return {"event_type": RECORD, "event_payload": {"key": key, "part": part}}


def ts(ago):
    return f"{NOW - ago}.000100"


def flood(count, **more):
    """COUNT top-level messages of the bot's within the hour."""
    return [message(f"m{i}", ago=100 + i, **more) for i in range(count)]


def post(
    channel="#admin",
    text="**hello** 세계",
    blocks=None,
    thread=None,
    metadata=None,
    cls="answer",
    key=None,
    attachments=None,
):
    return ["post", channel, text, blocks, thread, metadata, cls, key, attachments]


def dm(
    member="U1",
    text="your job `42` ended",
    blocks=None,
    kind="io",
    login="kim",
    log=True,
    thread=None,
    events=None,
):
    return ["dm", member, text, blocks, kind, login, log, thread, events]


def keep(
    key="items",
    text="1 items",
    blocks=None,
    thread=(),
    record="last",
    ending="",
    pin=False,
    about=None,
    channel="#admin",
):
    return [
        "keep",
        channel,
        key,
        text,
        blocks or RICH,
        thread if thread is None else list(thread),
        record,
        ending,
        pin,
        about,
    ]


TLS = ((r"(?<=<urlopen error ).*?(?=>)", "TLS", "OpenSSL's words and rustls' differ"),)


class Cases:
    def __init__(self):
        self.found = []

    def add(self, name, calls, options=None, world=None, files=None, env=None, client=True, masks=()):
        """CALLS on a client with OPTIONS, talking to WORLD; the clock is the file "now"."""
        world = world or World()
        calls = [["client", options or {}], *calls] if client else calls
        self.found.append(
            Case(
                name=name,
                program="slack",
                driver="ct-notify",
                stdin=lines(calls),
                server=world,
                files={"now": str(NOW), **(files or {})},
                env={**world.env, "JUDGE_NOW": "{dir}/now", **(env or {})},
                masks=(*MASKS, *masks),
            )
        )


def pure(add):
    """The functions that ask Slack nothing."""
    outside = [t for t in WRITTEN if len(t) < 200]
    for seed in range(12):
        r = random.Random(seed)
        some = texts(r, 60) + outside
        calls = []
        for text in some:
            calls += [
                ["escape", text],
                ["escape", text, True],
                ["unmentioning", r.choice(("", "<!here> ", "<@U1|k> ", "<!subteam^S1>")) + text],
                ["said", text, None],
            ]
        for _ in range(40):
            blocks, other = ([stored_block(r) for _ in range(r.randint(0, 5))] for _ in range(2))
            who = r.choice(("", "<!here>", "<@U1>", "<!subteam^S1>", "plain"))
            text = r.choice(some)
            calls += [["mentioning", who, text, r.choice((blocks, None, []))], ["said", text, blocks], ["shows_alike", blocks, r.choice((blocks, other, None))],
                      ["mentions", {"text": text, "blocks": blocks, "attachments": [{"text": r.choice(some), "fields": [{"value": r.choice(some)}]}]}],
                      ["mentions", {"text": text, "blocks": []}], ["pages", "title", blocks], ["copies", "`x` **kim**", [{"text": text, "blocks": blocks}, {"text": None}]],
                      ["dm_log_entry", "disk", r.choice(some), {"text": text, "blocks": blocks}, r.choice(("", "https://x/p1")), r.random() < 0.7]]  # fmt: skip
            rows = [
                [
                    r.choice((*some, 3, 2.5))
                    if r.random() < 0.5
                    else r.choice(("alice", "사용자", "x" * 30, 1))
                    for _ in range(3)
                ]
                for _ in range(r.randint(0, 5))
            ]
            calls.append(["table", ["사용자", "GPU", ""], rows, r.choice(([], [1], [0, 2]))])
            calls.append(
                [
                    "bar",
                    r.choice((None, 0, 100, 99.4, 99.5, 95, 5, 4.9, 50, 45, 55, -3, 140, r.uniform(0, 100))),
                    r.choice((10, 10, 3, 20)),
                ]
            )
        closing = [
            RICH[0],
            {
                "type": "rich_text",
                "elements": [
                    {
                        "type": "rich_text_section",
                        "elements": [
                            {"type": "text", "text": "a\nb\nc"},
                            {"type": "emoji", "name": "x"},
                            {"type": "text", "text": "d"},
                        ],
                    }
                ],
            },
            {"type": "divider"},
        ]
        for blocks in (closing, closing[2:], [], [{"type": "rich_text", "elements": []}], [{"type": "rich_text", "elements": [{"type": "rich_text_quote", "elements": []}]}],
                       [{"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [{"type": "text", "text": "\n"}, {"type": "text", "text": "ask"}]}]}],
                       [{"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [{"type": "text", "text": "end\n", "style": {"bold": True}}]}]}]):  # fmt: skip
            calls += [["mentioning_closing", who, blocks] for who in ("", "<!here>", "<@U1> <@U2>")]
        add(f"without a client {seed}", calls, client=False)
    big = [
        {
            "type": "rich_text",
            "elements": [{"type": "rich_text_section", "elements": [{"type": "text", "text": "y" * n}]}],
        }
        for n in (11999, 1, 1, 12001, 5, *[10] * 100)
    ]
    add(
        "pages at their limits",
        [
            ["pages", "t", big],
            ["pages", "t", big[:1]],
            ["pages", "t", []],
            ["sections", "\n".join(["y" * 90] * 100)],
        ],
        client=False,
    )
    marks = [{}, {"metadata": None}, {"metadata": {}}, {"metadata": {"event_type": KEPT}}, {"metadata": kept("k")}, {"metadata": kept("k", 2, lacks=["a"])}, {"metadata": record("r 1")},
             {"metadata": {"event_type": "other", "event_payload": {"key": "z"}}}, {"metadata": {"event_type": RECORD, "event_payload": None}}]  # fmt: skip
    calls = [[name, m] for m in marks for name in ("kept_about", "key_of", "recorded", "is_page")]
    calls += [["marked", "k", 0, {"lacks": [], "at": 7, "x": ""}], ["marked", "k", 3, {}]]
    calls += [
        ["fold_text", language, NOW + 3600 * h] for language in ("en", "ko") for h in range(0, 24, 5)
    ] + [["fold_text", "en", NOW + 3600 * 16]]
    add("marks and folds", calls, client=False)


# Every way of the Web API's that this package or a tool to come may use, and where it goes.
METHODS = ("chat.postMessage", "chat.update", "chat.delete", "chat.getPermalink", "chat.postEphemeral", "chat.scheduleMessage", "chat.meMessage", "chat.", "chat.unfurl", "conversations.open",
           "conversations.openx", "conversations.history", "views.open", "views.publish", "views.push", "viewsx", "auth.test", "pins.add", "users.lookupByEmail", "reactions.add", "", "conversations.invite", "conversations.list", "conversations.info", "files.completeUploadExternal",
           "files.info", "reminders.add", "bookmarks.add", "canvases.edit", "canvases.create", "canvases.access.set", "usergroups.list", "apps.manifest.update", "apps.connectManager", "a.methodOfNextYear")  # fmt: skip
USER = {
    "type": "rich_text",
    "elements": [{"type": "rich_text_section", "elements": [{"type": "user", "user_id": "U1"}]}],
}
# What a message in a channel holds: whether it mentions a person, or may.
HOLDS = (
    {"text": "<@U1> x"}, {"text": "<@W1|kim>"}, {"text": "`<@U1>`"}, {"text": "&lt;@U1&gt;"}, {"text": "<@u1> <@> <U1>"}, {"text": "<!here> <!subteam^S1>"}, {"text": "x", "blocks": json.dumps([USER])},
    {"blocks": json.dumps(USER)}, {"blocks": "null"}, {"blocks": '"<@U1>"'}, {"blocks": "[cut"}, {"blocks": ""}, {"blocks": json.dumps([{"type": "section", "text": {"type": "mrkdwn", "text": "<@U1>"}}])},
    {"blocks": json.dumps([{"type": "section", "text": {"type": "plain_text", "text": "<@U1>"}}])}, {"attachments": json.dumps([{"text": "<@U1>"}])}, {"attachments": json.dumps([{"fields": [{"value": "<@U1>"}]}])},
    {"attachments": "{"}, {"link_names": "true"}, {"parse": "none"}, {"markdown_text": "x"}, {"thread_ts": "1", "ts": "1", "metadata": "{}", "unfurl_links": "false", "unfurl_media": "false"}, {"user_ids": '["U1"]'},
    {"user_ids": ""}, {"channel_ids": '["C1"]'},
)  # fmt: skip
PLACES = (
    "C1",
    "#admin",
    "D1",
    "DX9",
    "U1",
    "W1",
    "G1",
    "D",
    "U",
    "d1",
    "D1 ",
    "D1x",
    "@kim",
    "@",
    "@a\nb",
    "",
    None,
    "CD1",
    "U1\n",
    "@김",
)


def tells_nobody(add):
    """A client that tells nobody refuses whatever would reach a person before any request
    leaves: the world's record of these cases is what the judge compares, and it is empty but
    for what goes to a channel."""
    add(
        "who a call reaches",
        [
            ["reaches_person", m, {} if p is None else {"channel": p}]
            for m, p in itertools.product(METHODS, PLACES)
        ]
        + [
            ["reaches_person", m, {**({} if p is None else {"channel_id": p}), key: json.dumps(said)}]
            for m in ("canvases.create", "canvases.edit", "conversations.canvases.create")
            for p in (None, "C1", "G1", "D1", "U1", "")
            for key in ("document_content", "changes", "title")
            for said in (
                "",
                "# x",
                "![](#C1)",
                "a ![](@U1)",
                "![kim](@U1)",
                "![](#C1) ![](@U1)",
                "![a![b](@U1)",
                "![a] (@U1)",
                "[](@U1)",
                "![\n](@U1)",
                "![](",
                "![]",
            )
        ]
        + [
            ["reaches_person", m, {"channel": "C1", **held}]
            for m in ("chat.postMessage", "chat.update", "canvases.access.set", "pins.add")
            for held in HOLDS
        ],
        client=False,
    )
    private = ("D1", "DX9", "U1", "W1", "@kim", "D1ABC")
    calls = [
        ["call", m, {"channel": p, "text": "x", "ts": ts(600)}]
        for m in (
            "chat.postMessage",
            "chat.update",
            "chat.postEphemeral",
            "chat.scheduleMessage",
            "chat.meMessage",
        )
        for p in private
    ]
    calls += [
        ["call", "conversations.open", {"users": "U1"}],
        ["call", "views.open", {"trigger_id": "1"}],
        ["call", "views.publish", {"user_id": "U1"}],
        ["call", "conversations.invite", {"channel": "C1", "users": "U1"}],
        ["call", "files.completeUploadExternal", {"channel_id": "C1", "files": "[]"}],
        ["call", "reminders.add", {"text": "x", "user": "U1"}],
        ["call", "canvases.access.set", {"canvas_id": "F1", "access_level": "read", "user_ids": '["U1"]'}],
        ["call", "a.methodOfNextYear", {"channel": "C1"}],
        ["call", "chat.postMessage", {"channel": "C1", "text": "<@U1> x"}],
        ["call", "chat.update", {"channel": "C1", "ts": ts(600), "text": "x", "blocks": json.dumps([USER])}],
        ["call", "chat.postMessage", {"channel": "C1", "text": "@kim", "link_names": "true"}],
        ["dm_channel", "U1"],
    ]
    calls += [["update", p, ts(600), "x", None, None, None] for p in private] + [
        post(channel="U1"),
        dm(log=False),
        dm(),
        dm(member=""),
    ]
    calls += [
        ["member", "kim", {}, "example.org"],
        ["member", "kim", {"kim": "k@example.org"}, ""],
        ["member", "lee", {"lee": "U7"}, ""],
    ]
    for name, options in (
        ("by default", {}),
        ("by its maker", {"tells": False}),
        ("in a dry run", {"dry_run": True}),
        ("with no token", {"token": ""}),
    ):
        add(f"tells nobody {name}", calls, options, World(users={"kim@example.org": "U1"}, silent=True))
    # What it reads on the way to a refusal is no message: the post itself never leaves.
    late = [*(post(channel=p, cls=cls) for p in private for cls in ("answer", "log", "action")), *(post(channel=p, thread=ts(600)) for p in private), ["revise", "D1", ts(600), "x", None, None, "k", None, None],
            ["append", "D1", ts(600), [["a", None]], "k"], keep(channel="D1", record=None), keep(channel="D1", record={"channel": "D1", "ts": ts(600)}, thread=None)]  # fmt: skip
    for name, options in (("tells nobody", {}), ("tells", TELLS)):
        add(
            f"{name}, asked to post in a DM",
            late,
            options,
            World(messages=[message("x", channel="D1", metadata=kept("items"))]),
        )
    everyone = World(
        users={"kim@example.org": "U1", "k@example.org": "U2"}, messages=[message("x", channel="D1")]
    )
    add("the same calls of a client that tells", calls, TELLS, everyone)
    add(
        "the same calls of a dry run that would tell",
        calls,
        {**TELLS, "dry_run": True},
        World(users={"kim@example.org": "U1"}),
    )
    log = {
        "log": "#alerts",
        "counts": ["n.prom", "judge"],
        "ledger": ["state/ledger.json", "actions.prom", 7],
    }
    three = [
        dm(events=[["gpu-idle", "7"]], kind="idle-cancelled"),
        dm(member="", login="lee"),
        dm(kind="disk"),
        ["record", "tunnel", "park", "ended `x`", None],
        ["wait", 86400],
        dm(text="next day"),
    ]
    add("tells nobody and keeps the record", three, log)
    add("tells and keeps the record", three, {**TELLS, **log})
    add("a dry run of the record", three, {**log, "dry_run": True})
    add("a dry run of messages", three, {**log, **TELLS, "dry_run": True})


def of_groups(add):
    """Where nobody is told, one group is called, the administrators', and in their channel alone;
    an edit of a message's look mentions nobody the message did not."""
    admins = "<!subteam^S1>"
    texts = (f"{admins} x", "<!subteam^S1|@admins> x", f"{admins} <!subteam^S2> x", "<!subteam^S2> x", f"{admins} <!here>", "<!here> x", "<@U1> x", "<!channel>", "<!everyone> x", f"{admins} <@U1>", "<!subteam^>", "<!hereby> <!date^1^x|y>", "x")  # fmt: skip
    channels = ("admin", "news", "status")
    calls = [
        ["call", m, {"channel": c, "text": t, "ts": ts(600)}]
        for m in ("chat.postMessage", "chat.update")
        for c in ("#admin", "CADMIN", "#news", "CNEWS", "CX", "D1", "#nope")
        for t in texts
    ]
    calls += [post(text=t, cls="action", key=f"k{i}", channel=c) for c in ("#admin", "#news") for i, t in enumerate(texts)]  # fmt: skip
    calls += [post(text=t, cls="notice", channel="#news") for t in texts]
    places = {"#admin": "admin", "#news": "announce"}
    for name, options in (
        ("their group", {"admins": admins}),
        ("their group, by the channel's ID", {"admins": admins, "places": {"CADMIN": "admin"}}),
        ("no group", {}),
        ("everyone in its place", {"admins": "<!here>"}),
        ("a person in its place", {"admins": "<@U1>"}),
        ("a bare ID", {"admins": "S1"}),
        ("a place that is not seen", {"admins": admins, "places": {"#gone": "admin", "CX": "admin"}}),
        ("a client that tells", {"admins": admins, "tells": True}),
    ):
        add(f"groups: {name}", calls, {"places": places, **options}, World([message("p")], channels=channels))
    olds = [
        {"ts": ts(600), "text": t, "blocks": b, **more}
        for t, b, more in (
            ("<!here> <@U1> x", [], {}),
            ("x", [USER], {}),
            ("x", None, {"attachments": [{"text": "<!subteam^S1> x"}]}),
            ("x", [], {}),
        )
    ]
    news = [(t, None, None) for t in (*texts, "<@U1> x", "<@W2> <@U1> <!here>")] + [("x", [USER], None), ("x", None, [{"text": "<!here>"}]), ("x", None, [{"text": "<!subteam^S1> y"}])]  # fmt: skip
    looks = [["update_look", "CADMIN", old, t, b, None, a] for old in olds for t, b, a in news]
    for name, options in (("tells", TELLS), ("tells nobody", {"admins": admins, "places": places})):
        add(f"looks: {name}", looks, options, World([message("p")], channels=channels))


def calls_that_fail(add):
    """The waits and the tries of one call."""
    read, write, once = (
        ["call", "conversations.list", {"limit": 3}],
        ["call", "pins.add", {"channel": "CADMIN", "timestamp": ts(600)}],
        ["call", "auth.revoke", {}],
    )
    hello = [message("hi")]
    for name, fault in (
        ("429 then well", {"status": 429, "headers": {"Retry-After": "7"}}),
        ("429 with no wait", {"status": 429, "headers": {"Retry-After": "0"}}),
        ("429 past the timeout", {"status": 429, "headers": {"Retry-After": "45"}}),
        ("429 at the most", {"status": 429, "headers": {"Retry-After": "60"}}),
        ("429 too long", {"status": 429, "headers": {"Retry-After": "61"}}),
        ("429 unnamed", {"status": 429}),
        ("429 in words", {"status": 429, "headers": {"Retry-After": "soon"}}),
        ("429 below none", {"status": 429, "headers": {"Retry-After": "-1"}}),
        ("429 spaced", {"status": 429, "headers": {"Retry-After": " 1_0 "}}),
        ("400", {"status": 400, "body": b"no"}),
        ("404", {"status": 404}),
        ("500", {"status": 500, "body": b"<html>"}),
        ("503", {"status": 503}),
        ("not JSON", {"body": b"<html>oops</html>"}),
        ("an empty answer", {"body": b""}),
        ("a list", {"body": b"[1]"}),
        ("a null", {"body": b"null"}),
        ("not UTF-8", {"body": b'{"ok": "\xff"}'}),
        ("half a character", {"body": b'{"ok": true, "x": "\xea\xb0'}),
        ("with a BOM", {"body": b'\xef\xbb\xbf{"ok": true}'}),
        ("cut short", {"how": "cut", "body": b'{"ok": '}),
        ("gone", {"how": "gone"}),
        ("reset", {"how": "reset"}),
        ("ok missing", {"body": b"{}"}),
        ("a refusal", {"error": "invalid_auth"}),
        ("a refusal with a word", {"body": b'{"ok": false, "error": "invalid_arguments", "response_metadata": {"messages": ["[ERROR] missing \\"x\\""], "n": 1.0}}'}),
        ("a refusal without one", {"body": b'{"ok": false}'}),
        ("nobody of that address", {"error": "users_not_found"}),
    ):  # fmt: skip
        for at, when in ((1, "once"), (0, "always")):
            faults = [Fault(m, at, **fault) for m in ("conversations.list", "pins.add", "chat.postMessage")]
            add(f"{name}, {when}", [read, write, post(thread=ts(600))], world=World(hello, faults))
    seen = [
        Fault("conversations.list", 1, how="gone"),
        Fault("conversations.list", 2, status=502),
        Fault("conversations.list", 3, body=b"{"),
    ]
    add("three failures of three kinds, then well", [read], world=World(hello, seen))
    add("429, a failure, 429 again", [read], world=World(hello, [Fault("conversations.list", 1, status=429, headers={"Retry-After": "2"}), Fault("conversations.list", 2, how="gone"),
                                                                 Fault("conversations.list", 3, status=429, headers={"Retry-After": "2"})]))  # fmt: skip
    add(
        "no answer in time",
        [read, post(thread=ts(600))],
        {"timeout": 1},
        World(
            hello,
            [
                Fault("conversations.list", 1, how="silent"),
                Fault("chat.postMessage", 1, how="silent", done=True),
            ],
        ),
    )
    add("a certificate whose time is over", [read], world=World(hello, certificate="old"), masks=TLS)
    add("nobody there", [read, once, post(thread=ts(600))], env={"https_proxy": "http://127.0.0.1:9"})
    add(
        "unknown",
        [once, ["call", "auth.test", {"a b": "x&y=z/é~*가 +", "n": 3, "f": 1.5, "b": True, "none": None}]],
    )
    methods = ("users.list", "conversations.history", "conversations.replies", "bots.info", "auth.test", "users.lookupByEmail", "chat.getPermalink", "chat.update", "chat.delete", "pins.add", "pins.remove",
               "views.publish", "conversations.open", "chat.postMessage", "conversations.join", "views.open", "apps.manifest.update", "x.listed", "list", "a1.list", "usergroups.users.list", ".list")  # fmt: skip
    add("which calls are sent again", [["call", m, {"channel": "CADMIN", "ts": ts(1), "users": "U1", "message_ts": ts(1), "email": "x", "timestamp": ts(1)}] for m in methods], TELLS,
        World(faults=[Fault(m, 0, status=500) for m in methods]))  # fmt: skip
    late = [Fault("conversations.list", 0, status=500)]
    for budget in (1, 5, 9, 100):
        add(
            f"a budget of {budget}",
            [read, ["wait", 3], read, post(thread=ts(600))],
            {"budget": budget},
            World(hello, late),
        )
    add(
        "a budget shorter than a 429 asks",
        [read, read],
        {"budget": 5},
        World(faults=[Fault("conversations.list", 1, status=429, headers={"Retry-After": "30"})]),
    )
    for name, world in (("granted", World()), ("odd", World(scopes=" chat:write, commands,,pins:write ,")), ("none said", World(scopes=None)), ("none granted", World(scopes="")),
                        ("refused", World(faults=[Fault("auth.test", 0, error="invalid_auth")])), ("500", World(faults=[Fault("auth.test", 0, status=500)])),
                        ("a list", World(faults=[Fault("auth.test", 0, body=b"[1]")])), ("not JSON", World(faults=[Fault("auth.test", 0, body=b"")]))):  # fmt: skip
        add(f"scopes: {name}", [["granted_scopes"]], world=world)
    add("scopes: no time left", [["granted_scopes"]], {"budget": 0})


def posts(add):
    """What a post may say, where, and how often."""
    group, person = "<!subteam^S1> disk full", "<@U1> hello"
    calls = [post(cls=None), post(cls="chatter"), post(cls=None, thread=ts(600)), post(text=person), post(text=person, thread=ts(600)), post(text=group), post(text=group, cls="notice"),
             post(text=group, cls="notice", channel="#news"), post(text=group, cls="action"), post(text=group, cls="action", key="k1"), post(text=group, cls="action", key="k1"), post(text=group, cls="action", key="k2"),
             post(cls="action", key="k3", metadata=kept("x")), post(text="`<!here>` \\<@U1>", cls="report"), post(attachments=[{"text": "x <!here>", "fields": [{"value": "v"}]}]),
             post(attachments=[{"text": "x", "footer": "f"}], thread=ts(600)), post(channel="#nope"), post(channel="U1ABC"), post(channel="UBAD "), post(text=""), post(text="x", blocks=[]),
             post(blocks=[{"type": "divider"}, *RICH, {"type": "divider"}, {"type": "divider"}]), post(blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": "<!channel> x"}}]),
             post(blocks=[{"type": "section", "text": {"type": "plain_text", "text": "<!channel> x"}}]), post(metadata={"event_type": "e", "event_payload": {"key": "가", "n": 1}}), post(metadata={"event_type": "e"})]  # fmt: skip
    places = {
        "places": {"#admin": "admin", "#news": "announce", "#status": "status", "CX": "help"},
        "counts": ["n.prom", "judge"],
    }
    channels = ("admin", "news", "status", "alerts")
    add("each kind of post", calls, places, World([message("p")], channels=channels))
    add("each kind of post, a dry run", calls, {**places, "dry_run": True}, World(channels=channels))
    add("counts that cannot be written", [post()], {"counts": ["none/n.prom", "judge"]})
    add(
        "a role by the channel's ID",
        [["language", c] for c in ("#admin", "CADMIN", "CNEWS", "CX", "CZ", "#x")] * 2,
        places,
        World(channels=channels),
    )
    add(
        "a role whose channel is not seen",
        [["language", c] for c in ("CADMIN", "CX", "CADMIN")],
        places,
        World(channels=("status",)),
    )
    add(
        "no role where no channel is seen",
        [["language", c] for c in ("CADMIN", "CNEWS")],
        {"places": {"#admin": "admin"}},
        World(channels=("status",)),
    )
    acted = [
        message(
            "done", ago=age, metadata={"event_type": "cluster_action", "event_payload": {"key": "k"}}, bot=bot
        )
        for age, bot in ((61 * 86400, "B1"), (500, "B9"))
    ]
    add(
        "an action too old and one of another's",
        [post(cls="action", key="k"), post(cls="action", key="k")],
        world=World(acted),
    )
    add(
        "an action where the history is refused",
        [post(cls="action", key="k")],
        world=World(faults=[Fault("conversations.history", 0, error="missing_scope")]),
    )
    several = ["#admin", "CADMIN"]
    for count in (19, 20, 25):
        add(
            f"after {count} posts in the hour",
            [post(channel=c) for c in several] + [post(cls="log"), post(thread=ts(100))],
            places,
            World(flood(count), channels=channels),
        )
    add(
        "folded in Korean",
        [post(channel="CX"), post(channel="CX", text="둘")],
        {"places": {"CX": "help"}},
        World(flood(20, channel="CX"), channels=("x",)),
    )
    mixed = [
        *flood(12),
        *flood(9, bot="B9"),
        *[message("r", ago=50 + i, thread=100) for i in range(9)],
        *[message("old", ago=3601 + i) for i in range(9)],
    ]
    add("only the bot's own top-level posts of the hour count", [post(), post()], world=World(mixed))
    sent_too = [message("r", ago=40 + i, thread=100, subtype="thread_broadcast") for i in range(9)]
    add("replies sent to the channel too do not count", [post()], world=World([*flood(12), *sent_too]))
    standing = [*flood(19), message("fold", ago=40, metadata=kept(f"fold {DAY} 07"))]
    add("this hour's fold stands", [post(), post()], world=World(standing))
    add("the next hour's fold", [post(), ["wait", 900], post()], world=World(standing))
    add(
        "folds not read",
        [post()],
        world=World(standing, [Fault("conversations.history", 0, error="not_in_channel")]),
    )
    add(
        "the fold refused",
        [post()],
        world=World(flood(20), [Fault("chat.postMessage", 1, error="restricted_action")]),
    )
    for name, faults in (
        ("landed", [Fault("chat.postMessage", 1, how="gone", done=True)]), ("lost", [Fault("chat.postMessage", 1, how="gone")]), ("lost for good", [Fault("chat.postMessage", 0, status=503)]),
        ("landed at the third", [Fault("chat.postMessage", 1, status=500), Fault("chat.postMessage", 2, status=500), Fault("chat.postMessage", 3, how="cut", done=True, body=b"{")]),
        ("not read again", [Fault("chat.postMessage", 1, how="gone"), Fault("conversations.history", 3, error="missing_scope"), Fault("conversations.replies", 1, error="missing_scope")]),
        ("no ts", [Fault("chat.postMessage", 0, body=b'{"ok": true}')]), ("an empty ts", [Fault("chat.postMessage", 0, body=b'{"ok": true, "ts": ""}')]),
        ("rate limited", [Fault("chat.postMessage", 1, status=429, headers={"Retry-After": "3"})]),
    ):  # fmt: skip
        add(
            f"a post {name}",
            [post(), post(thread=ts(600)), post(cls="action", key="k")],
            world=World([message("p")], faults),
        )


def people(add):
    """Messages to a person, the record of them, and who a login is."""
    options = {**TELLS, "log": "#alerts", "counts": ["n.prom", "judge"]}
    long = "Your disk use is high.\n" + "y" * 500 + "\n" + "\n".join(f"- `{i}` 폴더" for i in range(200))
    calls = [
        dm(),
        dm(member=""),
        dm(member="U2", login="l_e*e", kind="disk", text=long),
        dm(log=False),
        dm(thread=ts(600)),
        dm(blocks=[*RICH, {"type": "divider"}]),
        ["ran", 1700000000],
        ["ran", None],
        ["log_failed", "x"],
    ]
    add("messages and their record", calls, options)
    add("messages with no record", calls[:5], TELLS)
    add("a dry run of each", calls[:6], {**options, "dry_run": True})
    add(
        "fifty blocks",
        [
            dm(
                blocks=[
                    {"type": "divider"},
                    *[{"type": "header", "text": {"type": "plain_text", "text": f"h{i}"}} for i in range(50)],
                ]
            )
        ],
        options,
    )
    for name, faults in (
        ("refused", [Fault("conversations.open", 0, error="user_not_found")]), ("lost", [Fault("chat.postMessage", 0, status=500)]), ("without a link", [Fault("chat.getPermalink", 0, error="x")]),
        ("not recorded", [Fault("conversations.history", 0, error="missing_scope")]), ("no channel to record in", [Fault("conversations.list", 0, body=b'{"ok": true, "channels": null}')]),
        ("not counted", [Fault("chat.update", 0, error="ratelimited")]),
    ):  # fmt: skip
        add(f"a message {name}", [dm(), dm(login="lee")], options, World(faults=faults))
        add(
            f"a message {name}, telling nobody",
            [dm(), dm(login="lee")],
            {**options, "tells": False},
            World(faults=faults),
        )
    day = message("Notices to people", ago=3000, channel="CALERTS", metadata=kept(f"dm-log {DAY}"))

    def entry(i, login, kind):
        return message(
            "e",
            ago=2000 - i,
            channel="CALERTS",
            thread=3000,
            metadata={"event_type": LOGGED, "event_payload": {"part": 0, "kind": kind, "login": login}},
        )

    entries = [entry(i, f"user{i % 23}", ("io", "disk", "tunnel")[i % 3]) for i in range(60)]
    odd = [
        message("no payload", ago=500, channel="CALERTS", thread=3000, metadata={"event_type": LOGGED}),
        message("a person's", ago=400, channel="CALERTS", thread=3000, bot="B9"),
    ]
    add("a day with many people", [dm()], options, World([day, *entries, *odd]))
    add("a day over two pages", [dm()], options, World([day, *entries, *odd], page=20))
    twice = [
        day,
        message("the same day", ago=2500, channel="CALERTS", metadata=kept(f"dm-log {DAY}")),
        message("another's", ago=3500, channel="CALERTS", bot="B9", metadata=kept(f"dm-log {DAY}")),
    ]
    add("a day begun twice", [dm()], options, World(twice))
    add("midnight between two", [dm(), ["wait", 58500], dm(), ["wait", 100], dm()], options)
    add("Los Angeles", [dm()], options, env={"TZ": "America/Los_Angeles"})
    entry = [
        ["`x`", RICH, {"origin": {"by": "kim"}}],
        ["y", RICH, {"attachments": [{"text": "z"}]}],
        ["z", None],
    ]
    add(
        "other logs",
        [
            ["daily", "#admin", "delete-log", "cluster_deleted", entry, None],
            ["daily", "CADMIN", "data-log", "d", entry[:1], NOW - 86400 * 3],
            ["daily", "#admin", "delete-log", "cluster_deleted", entry[:1], None],
        ],
    )
    ledger = {**options, "ledger": ["a/ledger.json", "b/actions.prom", 7]}
    acts = [
        dm(events=[["gpu-idle", "7"], ["tunnel", "n1"]]),
        dm(events=[["gpu-idle", "7"]]),
        dm(member="", login="lee", events=[["disk", 5]]),
    ]
    add("actions kept", acts, ledger)
    add(
        "actions that cannot be kept",
        acts[:1],
        {**options, "ledger": ["file/x", "b/actions.prom", 7]},
        files={"file": ""},
    )
    users = {"b@example.org": "U2", "c@x.org": "U3"}
    who = [["member", "a", {"a": "U1"}, ""], ["member", "b", {}, "example.org"], ["member", "b", {}, "example.org"], ["member", "c", {"c": "c@x.org"}, "example.org"], ["member", "d", {}, "example.org"], ["member", "d", {}, "example.org"],
           ["member", "d", {"d": "U4"}, "example.org"], ["member", "e", {}, ""], ["member", "f", {"f": "none"}, ""], ["member", "g", {"g": ""}, "example.org"], ["wait", 86400], ["member", "b", {}, "example.org"], ["member", "a", {}, ""]]  # fmt: skip
    add("who a login is", who, TELLS, World(users=users))
    add("who a login is, with no token", who, {**TELLS, "token": ""}, World(users=users))
    add("who a login is, in a dry run", who, {**TELLS, "dry_run": True}, World(users=users))
    add(
        "a lookup refused",
        who[1:3],
        TELLS,
        World(faults=[Fault("users.lookupByEmail", 0, error="invalid_auth")]),
    )


def newest_pins(add):
    """What a channel's pins show: of each kind the newest, a person's pin left alone."""

    def head(title):
        return [{"type": "header", "text": {"type": "plain_text", "text": title}}]

    def of(kind, day, ago, bot="B1", **more):
        return message(f"{kind} of {day}", ago=ago, metadata=kept(f"{kind} {day}"), bot=bot, **more)

    kinds = [["gpu-day", True, []], ["disk-day", True, []], ["gpu-week", True, []]]
    off = [["gpu-day", True, []], ["disk-day", False, []], ["gpu-week", True, []]]
    shown = ["history", "CADMIN", None]
    channel = [
        of("gpu-day", "2026-12-24", 900),
        of("gpu-day", "2026-12-26", 800),
        of("gpu-day", "2026-12-25", 700),  # drawn again after the next day's
        of("disk-day", "2026-12-25", 650),
        of("disk-day", "2026-12-26", 640),
        of("disk-day", "2026-12-26", 630),  # two of one day
        of("disk-day", "2026-12-27", 620, bot="B9"),
        of("gpu-weekly", "2026-W52", 500),
        message("a person's", ago=400, bot=""),
        message("nobody's kind", ago=300),
    ]
    for name, pins in {
        "nothing pinned": (),
        "the right ones": (800, 630),
        "the old ones": (900, 650, 400, 300),
        "every one": (900, 800, 700, 650, 640, 630, 620, 500, 400, 300),
    }.items():
        for which, given in (("on", kinds), ("one off", off)):
            world = World(channel, pins=[ts(a) for a in pins])
            add(
                f"the newest pinned: {name}, {which}",
                [["pin_newest", "CADMIN", given, 0], shown],
                world=world,
            )
    asked = ["pin_newest", "CADMIN", kinds, 0]
    add("the newest pinned: twice", [asked, asked], world=World(channel, pins=[ts(900)]))
    add("the newest pinned: since then", [["pin_newest", "CADMIN", kinds, NOW - 750]], world=World(channel))
    add("the newest pinned: no kind", [["pin_newest", "CADMIN", [], 0]], world=World(channel, pins=[ts(900)]))
    by = [
        of("gpu-day", "2026-12-23", 950, pinned_info={"pinned_by": "UKIM", "pinned_ts": 1}),
        of("gpu-day", "2026-12-24", 900, pinned_info={"pinned_by": "UBOT"}),
        of("gpu-day", "2026-12-25", 850, pinned_info={}),
        of("gpu-day", "2026-12-26", 800),
    ]
    add("the newest pinned: a person's pin stays", [asked, shown], world=World(by, pins=[ts(a) for a in (950, 900, 850)]))  # fmt: skip
    titles = [["gpu-day", True, ["Daily GPU usage", "GPU usage"]], ["disk-day", False, ["Storage usage"]], ["gpu-week", True, ["Weekly GPU usage"]]]  # fmt: skip
    before = [
        message("GPU usage", ago=900, blocks=head(":bar_chart: GPU usage  2026-12-24 07:00")),
        message("GPU usage", ago=800, blocks=head(":bar_chart: GPU usage  2026-12-25 07:00")),
        message("GPU usage", ago=700, blocks=head("GPU usage 2026-12-26")),
        message("GPU usage", ago=690, blocks=head(":bar_chart: GPU usage  2026-12-26"), bot="B9"),
        message("Storage usage", ago=600, blocks=head(":bar_chart: Storage usage  2026-12-26")),
        message("Weekly", ago=500, blocks=[*RICH, *head(":bar_chart:  Weekly GPU usage  2026-W52 ")]),
        message("Weekly", ago=400, blocks=RICH, metadata=kept("other x")),
    ]
    add(
        "the newest pinned: from before their keys",
        [["pin_newest", "CADMIN", titles, 0], shown],
        world=World(before),
    )
    add("the newest pinned: one has a key", [["pin_newest", "CADMIN", titles, 0], shown], world=World([*before, of("gpu-day", "2026-12-01", 950)]))  # fmt: skip
    for name, fault in {
        "who the bot is": Fault("auth.test", 0, error="invalid_auth"),
        "the history": Fault("conversations.history", 0, error="missing_scope"),
        "a pin": Fault("pins.add", 1, error="too_many_pins"),
        "a pin taken off": Fault("pins.remove", 1, error="permission_denied"),
        "a key given": Fault("chat.update", 1, error="cant_update_message"),
        "every answer": Fault("pins.add", 0, status=503),
    }.items():
        some = [*before, *channel[3:6]]
        add(f"the newest pinned: refused {name}", [["pin_newest", "CADMIN", titles, 0], ["pin_newest", "CADMIN", kinds, 0]], world=World(some, [fault], pins=[ts(650), ts(640)]))  # fmt: skip


def kept_messages(add):
    """keep(), append(), revise() and what finds a message again."""

    def page(n, text="page"):
        return [f"{text} {n}", RICH]

    three = [page(1), page(2), page(3)]
    add(
        "posted, edited, left",
        [
            keep(pin=True),
            keep(text="2 items", pin=True),
            keep(text="2 items", pin=True),
            keep(text="2 items", thread=three),
            keep(text="2 items", thread=[page(1), page(2, "new")]),
            keep(text="2 items", thread=None),
            keep(text="3 items"),
        ],
    )
    mine = [message("1 items", ago=900, metadata=kept("items")), message("page 1", ago=890, thread=900, metadata=kept("items", 1)), message("at 02:00", ago=880, thread=900, metadata=record("items 02")),
            message("no mark", ago=870, thread=900), message("a person's", ago=860, thread=900, bot="")]  # fmt: skip
    newer = message("1 items", ago=300, metadata=kept("items"))
    others = [
        message("1 items", ago=200, metadata=kept("items"), bot="B9"),
        message("hello", ago=100, bot=""),
        message("other", ago=90, metadata=kept("others")),
    ]
    add("a lost record", [keep(record=None, pin=True, thread=three[:1])], world=World(mine))
    add("second copies", [keep(record=None), keep(text="2 items")], world=World([*mine, newer, *others]))
    add(
        "the recorded copy",
        [keep(record={"channel": "CADMIN", "ts": ts(900)}, thread=None)],
        world=World([*mine, newer, *others]),
    )
    add(
        "a recorded copy that is gone",
        [
            keep(
                record={"channel": "CADMIN", "ts": ts(1), "sums": {"card": "x"}, "replies": [ts(2)]},
                thread=three,
            )
        ],
        world=World([newer]),
    )
    add(
        "copies from before the marks",
        [keep(record=None, ending="items", pin=True)],
        world=World(
            [message("5 items", ago=900), message("6 items", ago=800, bot="B9"), message("x", ago=700)]
        ),
    )
    after = [keep(thread=three[:2])]
    for name, faults in (
        ("no scopes", [Fault("conversations.history", 0, error="missing_scope"), Fault("conversations.replies", 0, error="missing_scope")]),
        ("not in the channel", [Fault("conversations.history", 0, error="not_in_channel")]), ("a history that fails", [Fault("conversations.history", 0, error="internal_error")]),
        ("replies that fail", [Fault("conversations.replies", 0, error="internal_error")]), ("replies without scopes", [Fault("conversations.replies", 0, error="missing_scope")]),
        ("gone at its replies", [Fault("conversations.replies", 1, error="thread_not_found")]), ("not to be edited", [Fault("chat.update", 1, error="cant_update_message")]), ("an edit refused", [Fault("chat.update", 1, error="ratelimited")]),
        ("a page gone", [Fault("chat.update", 2, error="message_not_found")]), ("a page refused", [Fault("chat.update", 2, error="msg_too_long")]), ("a pin refused", [Fault("pins.add", 0, error="not_in_channel")]),
        ("a post refused", [Fault("chat.postMessage", 2, error="msg_too_long")]), ("a delete refused", [Fault("chat.delete", 1, error="cant_delete_message")]),
    ):  # fmt: skip
        again = [
            keep(text="2 items", thread=[page(1, "new"), page(2, "new")], pin=True),
            keep(text="3 items", thread=three[:1], pin=True),
        ]
        add(f"kept: {name}", [*after, *again], world=World(faults=faults))
        add(
            f"taken over: {name}",
            [keep(record=None, pin=True, thread=three[:2]), *again],
            world=World([*mine, newer], faults),
        )
    add(
        "deleted by hand",
        [
            keep(thread=three[:1]),
            ["call", "chat.delete", {"channel": "CADMIN", "ts": f"{NOW}.000001"}],
            keep(thread=three[:1]),
            keep(text="4 items", thread=three[:1]),
        ],
    )
    add(
        "deleted by hand, no replies",
        [
            keep(),
            ["call", "chat.delete", {"channel": "CADMIN", "ts": f"{NOW}.000001"}],
            keep(),
            keep(text="5 items", thread=None),
        ],
    )
    add("what it lacks", [keep(about={"lacks": ["srv2", "srv10"], "at": 7}), ["lacking", "CADMIN", 0], ["message_at", "CADMIN", f"{NOW}.000001", None], keep(text="2 items", about={"lacks": [], "at": 8}), ["lacking", "CADMIN", 0]],
        world=World([message("z", metadata=kept("z", lacks=["b"]), ago=50), message("y", metadata=kept("y", lacks=["a"]), ago=70), message("p", metadata=kept("p", 1, lacks=["a"]), ago=60), message("w", metadata=kept("w", lacks=["a"]), bot="B9")]))  # fmt: skip
    add(
        "replies appended",
        [
            [
                "append",
                "CADMIN",
                ts(900),
                [["a", None], ["b", RICH], ["c", None, [{"text": "x"}]], ["d", None, None]],
                "items 01",
            ],
            ["replies", "CADMIN", ts(900)],
        ],
        world=World(mine),
    )
    first = [
        message("first **x**", ago=900, blocks=RICH, **more)
        for more in (
            {},
            {"attachments": [{"text": "<!here> a", "footer": "Alertmanager"}]},
            {"edited": {"ts": "5.5"}},
            {"reply_count": 0},
        )
    ]

    def to(text, thread=None, at=900, attachments=None, channel="CADMIN"):
        return [
            "revise",
            channel,
            ts(at),
            text,
            RICH if text == "same" else None,
            None,
            "n1",
            thread,
            attachments,
        ]

    for i, m in enumerate(first):
        add(
            f"revised {i}",
            [to("second"), to("third"), to("third"), ["message_at", "CADMIN", ts(900), None]],
            {"places": {"#admin": "announce"}},
            World([m]),
        )
        add(
            f"revised, saying the same {i}",
            [to("<!here> first **x**"), to("same"), to("x", attachments=[])],
            world=World([m]),
        )
    add(
        "revised in a thread",
        [to("second", ts(900), 800), to("third", ts(900), 800), ["message_at", "CADMIN", ts(800), ts(900)]],
        world=World([message("p", ago=900), message("r", ago=800, thread=900)]),
    )
    add(
        "revised, not there",
        [
            to("second"),
            to("second", ts(900), 800),
            ["message_at", "CADMIN", ts(1), None],
            ["message_at", "CADMIN", ts(800), ts(900)],
        ],
        world=World([message("p", ago=900)]),
    )
    add(
        "an edit tried again",
        [to("second"), to("second")],
        world=World([message("first", ago=900)], [Fault("chat.update", 1, error="ratelimited")]),
    )
    pins = [
        message("disk", ago=age, metadata=kept(f"{family} {age}"), bot=bot)
        for age, family, bot in (
            (900, "disk-day", "B1"),
            (800, "gpu-day", "B1"),
            (700, "disk-day", "B9"),
            (600, "disk-day", "B1"),
            (500, "disk-day", "B1"),
        )
    ] + [message("no key", ago=400)]
    pinned = World(pins, pins=[ts(a) for a in (900, 800, 700, 600, 400)])
    add(
        "a pin taken off",
        [
            ["unpin", "CADMIN", ts(600)],
            ["unpin", "CADMIN", ts(600)],
            ["unpin", "CADMIN", ts(5)],
        ],
        world=pinned,
    )
    add(
        "a pin refused",
        [["unpin", "CADMIN", ts(900)]],
        world=World(pins, [Fault("pins.remove", 0, error="permission_denied")], pins=[ts(900)]),
    )
    newest_pins(add)
    ask = [
        ["find", "CADMIN", "items", None],
        ["find", "CADMIN", "items", NOW - 500],
        ["history", "CADMIN", None],
        ["history", "CADMIN", NOW - 500.25],
        ["replies", "CADMIN", ts(900)],
        ["replies", "CADMIN", ts(5)],
        ["own_user"],
        ["channels"],
        ["channel_id", "#status"],
        ["channel_id", "#none"],
        ["channel_id", "CX"],
    ]
    for page_size in (0, 1, 2):
        add(f"read in pages of {page_size or 200}", ask, world=World([*mine, newer, *others], page=page_size))
    again = json.dumps({"ok": True, "channels": [], "response_metadata": {"next_cursor": "n1"}}).encode()
    add(
        "a next page that is the one before",
        [["channels"], ["channel_id", "#a"]],
        world=World(mine, [Fault("conversations.list", 0, body=again)]),
    )
    add(
        "a page of a list lost",
        ask,
        world=World(
            [*mine, newer, *others],
            [
                Fault("conversations.history", 2, error="invalid_cursor"),
                Fault("conversations.history", 4, how="cut", body=b"{"),
            ],
            page=2,
        ),
    )
    add(
        "a bot with no ID",
        [["own_user"], ["find", "CADMIN", "items", None], ["own_user"]],
        world=World(mine, [Fault("auth.test", 0, body=b'{"ok": true, "user_id": null}')]),
    )
    gone = [
        ["delete", "CADMIN", ts(900), True, False],
        ["delete", "CADMIN", ts(900), True, True],
        ["delete", "CADMIN", ts(900), False, True],
        ["delete", "CADMIN", ts(200), False, True],
    ]
    add("deletes", [*gone, ["history", "CADMIN", None]], world=World([*mine, *others]))


def cases():
    found = Cases()
    for group in (pure, tells_nobody, of_groups, calls_that_fail, posts, people, kept_messages):
        group(found.add)
    return found.found


BREAKS = [
    ("slack", "if self.tells or not reaches_person(method, params):", "if self.tells or method != \"conversations.open\":"),
    ("slack", "tells=False, ledger=None,", "tells=True, ledger=None,"),
    ("slack", "return method not in REACHES_NOBODY", 'return method == "conversations.open" or method.startswith(("chat.", "views."))'),
    ("slack", 'CHANNEL = re.compile(r"#.+|[CG][A-Z0-9]+")', 'CHANNEL = re.compile(r"#.+|[CGD][A-Z0-9]+")'),
    ("slack", "or not POST_PARAMS.issuperset(params)", ""),
    ("slack", 'return not mentioned({"text": params.get("text") or "", **said}) <= spared', "return False"),
    ("slack", 'or self._role(params.get("channel") or "") != "admin"', ""),
    ("slack", "or reaches_person(method, params, called)", ""),
    ("slack", 'if self.admins.startswith("<!subteam^") else', "if self.admins else"),
    ("slack", "- mentioned(old)", "- set()"),
    ("slack", "            if new:\n", "            if False:\n"),
    ("slack", 'return bool(params.get("user_ids"))', "return False"),
    ("slack", "time.sleep(self._within(seconds, method))", "time.sleep(min(self.timeout, self._within(seconds, method)))"),
    ("slack", "if not slack.tells and not MEMBER.fullmatch(target):", "if False:"),
    ("slack", "TRANSIENT_WAIT = 2", "TRANSIENT_WAIT = 3"),
    ("slack", "TRANSIENT_WAIT * 2 ** (tries - 1), method", "TRANSIENT_WAIT * tries, method"),
    ("slack", "RETRY_MAX = 60", "RETRY_MAX = 59"),
    ("slack", "limited = True", "pass"),
    ("slack", '"unfurl_links": "false"', '"unfurl_links": "true"'),
    ("slack", "|pins\\.(?:add|remove)|", "|"),
    ("slack", "if self.dry_run or tries >= TRANSIENT_TRIES:", "if self.dry_run or tries >= 1:"),
    ("slack", "SENT_SKEW = 120", "SENT_SKEW = 119"),
    ("slack", "POST_BUDGET = 20", "POST_BUDGET = 21"),
    ("slack", 'm.get("thread_ts", m.get("ts")) == m.get("ts")]', "True]"),
    ("slack", 'if not thread_ts and cls != "log":', "if not thread_ts:"),
    ("slack", "ACTION_KNOWN = 60 * 86400", "ACTION_KNOWN = 90 * 86400"),
    ("slack", "if ts != kept:", "if False:"),
    ("slack", "delete(slack, cid, ts, ids, records=False)", "delete(slack, cid, ts, ids)"),
    ("slack", "for ts in have[len(done) :]:", "for ts in []:"),
    ("slack", "return min(found, key=float)", "return found[0]"),
    ("slack", "DM_LOG_RECOUNT = 3", "DM_LOG_RECOUNT = 1"),
    ("slack", "if filled == width and round(pct) < 100:", "if False:"),
    ("slack", 'return "```\\n" + "\\n".join([fmt(header)]', 'return "```\\n" + "\\n".join([fmt(header).lower()]'),
    ("slack", 'if not any(recorded(r) == version for r in thread):', "if True:"),
    ("slack", 'and hit["checked"] > time.time() - MEMBER_TTL', 'and hit["checked"] >= time.time() - MEMBER_TTL'),
    ("slack", 'cursor = (body.get("response_metadata") or {}).get("next_cursor") or ""', 'cursor = ""'),
    ("slack", "size + n > MAX_PAGE", "size + n >= MAX_PAGE"),
    ("slack", 'elif kind == "broadcast":', "elif False:"),
    ("slack", "        if cursor in read:\n            raise Error(f\"Slack {method} failed: its next page is one read before\")\n", "        if cursor in read:\n            return\n"),
    ("slack", 'timeout=self._within(self.timeout, "auth.test")', "timeout=self.timeout"),
    ("slack", "for kind in reversed(kinds):", "for kind in kinds:"),
    ("slack", "found.sort(key=lambda m: (key_of(m), float(m[\"ts\"])), reverse=True)", "found.sort(key=lambda m: float(m[\"ts\"]), reverse=True)"),
    ("slack", "who in (None, own_user(slack))", "True"),
    ("slack", "if pinned_by(slack, m):", "if m.get(\"pinned_to\"):"),
    ("slack", 'said.startswith(f"{title}  ")', "said.startswith(title)"),
    ("slack", "placed = method == \"canvases.edit\" or", "placed ="),
    ("slack", "return not placed or bool(CANVAS_MENTION.search(written))", "return not placed"),
]  # fmt: skip
