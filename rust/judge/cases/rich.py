"""rich: the Markdown of every message, what Slack is sent for it and what is read back.

Each case is a batch of made-up texts through the crate's driver; the texts written down are
those tests/cluster-tools-lib/test_rich.py holds and what they came from."""

import json
import random

from judge import Case

# What a text is made of: every marker of the grammar, whole and broken, beside letters of the
# kinds that decide whether Slack would show it.
PIECES = (
    "**", "*", "_", "__", "`", "``", "```", "~~", "\\", "\\*", "\\_", "\\`", "\\\\", "\\<", "[", "]", "(", ")", "](", "<", ">", "|", "&", "&lt;", "&gt;", "&amp;", "&nbsp;",
    ":", ":red_circle:", ":+1:", ":12:", ":a b:", "::", "<@U123>", "<@W9|kim>", "<@u1>", "<!subteam^S123>", "<!subteam^S1|@team>", "<!here>", "<!channel>", "<!everyone|x>", "<!date^1^x|y>", "<#C123>",
    "<#C1|general>", "<#D1>", "https://example.org/a_b?c=1&d=2", "<https://example.org>", "<https://example.org|a *b*>", "<mailto:a@example.org|mail>", "<http:// x>", "[a](https://example.org/x_y)", "[a b](x)", "[](u)",
    "[a](b c)", "- ", "  - ", "   - ", "> ", ">", ">x", "\n", "\n", "\n", " ", " ", "  ", "\t", "a", "b1", "Z", "0", "가", "이", "3개", "잡", "의", "日本", "🙂", "é", "​", "　", "\x1b[0m", ".", ",", "!", "-", "/",
    "**굵게**", "**bold**", "_italic_", "_이탤릭_", "`code`", "`a\\`b`", "**`c`**", "_**x**_", "**_x_**", "`**x**`", "node_exporter_x", "a*b*c", "*one star*", "# head", "| a | b |", "|---|", "* item", "+ item", "\r\n", "\x85", " ",
)  # fmt: skip
WRITTEN = (
    "", " ", "\n", "\n\n", "x", "**3개**의 잡", "**bold** and _italic_ and `code`", "a\n- one\n  - two\n- three\n\nafter", "> quote\n> more\nrest", "```\n**not bold** <@U1>\n```", "```one line\nmore\n```",
    "```\nunclosed", "```", "``` \nx\n```", "```\n\n```", "text\n```\ncode\n```\nafter", "  - indented first", "-no item", "- ", "- \n- x", ">", "> ", ">\n>x", "\\*not bold\\*", "<!here> **이름**", "**a\nb**", "_a b_ _c_",
    "snake_case_name and _it_", "a _b_c", "**a _b_ c**", "_a **b** c_", "**a `b` c**", "****", "** **", "**a**b**c**", "`a``b`", "`\\`", "`a\\\\`", "[text](https://x)[t2](u2)", "[a]b](c)", "<https://x|>", "<https://x||y>", "x:red_circle:y",
    ":a::b:", ":a: :b:", ":a:b:", "가:a:", "a: b:c:", "1:30:15", ":1a:", "tail\\", "a\n\n\n", "\n\na", "- a\n\n- b", "- a\n    - deep\n- b", "**x**\n> **y**\n- **z**\n```\nw\n```", "&lt;!here&gt; &amp;amp;", "a & b", "\t- x", "* x *",
    "x" * 2891, "x" * 2892, "x" * 2893, "x" * 6000, "가" * 3000, "\n".join(["y" * 100] * 80), "```\n" + "\n".join(f"row {i:04d} " + "z" * 40 for i in range(200)) + "\n```", "```\n" + "x" * 9000 + "\n```\nend", "\n" * 3000,
    "- " + "i" * 3000, "> " + "q" * 3000, "**" + "b" * 3000 + "**",
)  # fmt: skip


def texts(r, count):
    return [
        "".join(r.choice(PIECES) for _ in range(r.randint(0, r.choice((3, 8, 25))))) for _ in range(count)
    ]


def element(r):
    """A rich text element, as Slack holds one or ours."""
    style = r.choice(({}, {}, {"style": {"bold": True}}, {"style": {"code": True}}, {"style": {"italic": True, "bold": True}}, {"style": {}},
                      {"style": {"code": True, "italic": True}}, {"style": {"strike": True}}, {"style": {"bold": False}}))  # fmt: skip
    kind = r.choice(
        ("text", "text", "text", "link", "user", "usergroup", "broadcast", "channel", "emoji", "date")
    )
    own = {
        "text": {"text": "".join(r.choice(PIECES) for _ in range(r.randint(0, 5)))},
        "link": {"url": "https://example.org/x", **r.choice(({}, {"text": "a **b**"}, {"text": ""}, {"text": "https://example.org/x"}))},
        "user": {"user_id": "U1"}, "usergroup": {"usergroup_id": "S1"}, "broadcast": {"range": r.choice(("here", "channel"))},
        "channel": {"channel_id": "C1"}, "emoji": {"name": "tada", **r.choice(({}, {"unicode": "1f389"}))}, "date": {"timestamp": 1},
    }[kind]  # fmt: skip
    return {"type": kind, **own, **style}


def stored_block(r):
    """A block of any kind, with what Slack adds to one."""
    ident = r.choice(({}, {"block_id": r.choice(("a1", "b2"))}))
    kind = r.choice(
        (
            "rich_text",
            "rich_text",
            "rich_text",
            "section",
            "header",
            "context",
            "divider",
            "divider",
            "actions",
            "image",
        )
    )

    def some():
        return [element(r) for _ in range(r.randint(0, 5))]

    if kind == "rich_text":
        parts = []
        for _ in range(r.randint(0, 4)):
            part = r.choice(
                (
                    "rich_text_section",
                    "rich_text_section",
                    "rich_text_list",
                    "rich_text_preformatted",
                    "rich_text_quote",
                )
            )
            if part == "rich_text_list":
                items = [{"type": "rich_text_section", "elements": some()} for _ in range(r.randint(0, 3))]
                parts.append(
                    {
                        "type": part,
                        "style": "bullet",
                        "indent": r.randint(0, 3),
                        "elements": items,
                        **r.choice(({}, {"border": 0})),
                    }
                )
            elif part == "rich_text_preformatted":
                parts.append(
                    {
                        "type": part,
                        "elements": [{"type": "text", "text": t} for t in texts(r, r.randint(0, 3))],
                    }
                )
            else:
                parts.append({"type": part, "elements": some()})
        return {"type": kind, **ident, "elements": parts}

    def mrkdwn():
        return {
            "type": r.choice(("mrkdwn", "mrkdwn", "plain_text")),
            "text": texts(r, 1)[0],
            **r.choice(({}, {"verbatim": False})),
        }

    own = {
        "section": {**r.choice(({"text": mrkdwn()}, {}, {"text": None})), **r.choice(({}, {"fields": [mrkdwn(), mrkdwn()]})),
                    **r.choice(({}, {"accessory": {"type": "button", "text": mrkdwn(), "value": "<@U1>"}}))},
        "header": {"text": {"type": "plain_text", "text": texts(r, 1)[0], "emoji": True}},
        "context": {"elements": [r.choice((mrkdwn(), {"type": "image", "alt_text": "x"})) for _ in range(r.randint(0, 3))]},
        "divider": {}, "actions": {"elements": [{"type": "button", "text": mrkdwn(), "action_id": "z"}]}, "image": {"alt_text": "<!here>", "image_url": "u"},
    }[kind]  # fmt: skip
    return {"type": kind, **ident, **own}


def calls_on_texts(r, written):
    button = {"type": "button", "text": {"type": "plain_text", "text": "Open"}, "value": "v"}
    for text in written:
        for name in ("blocks", "plain", "mrkdwn", "header", "quiet_text", "sections"):
            yield [name, text]
        yield ["message", text, None]
        yield ["section", text, None]
        yield ["section", text, button]
        yield ["problems", [{"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}], "here"]
        yield [
            "problems_of_pair",
            text,
            [
                {
                    "type": "rich_text",
                    "elements": [{"type": "rich_text_section", "elements": [{"type": "text", "text": text}]}],
                }
            ],
        ]
    for _ in range(len(written)):
        some = [r.choice(written) for _ in range(r.randint(0, 4))]
        yield ["context", some]
        yield ["fields", some]


def calls_on_blocks(r, count):
    for _ in range(count):
        blocks = [stored_block(r) for _ in range(r.randint(0, 6))]
        for name in ("read", "quiet", "dividers"):
            yield [name, blocks]
        yield ["message", texts(r, 1)[0], blocks]
        yield ["problems", blocks, "message"]
        yield ["problems", {"type": r.choice(("home", "modal", "section")), "blocks": blocks}, "view"]
        yield from (["markdown", b] for b in blocks if b["type"] == "rich_text")
        attachment = {"id": 1, "color": "danger", "text": texts(r, 1)[0], "title": texts(r, 1)[0], "footer": "x", "fallback": None, "mrkdwn_in": ["text"],
                      **r.choice(({}, {"fields": [{"title": "<@U1>", "value": "<@U1|k>"}, {"value": 3}, {}]}, {"fields": None}))}  # fmt: skip
        yield ["quiet_attachments", r.choice(([attachment], [attachment, {}], [], None))]
    yield ["read", None]


def lines(calls):
    return "".join(json.dumps(c) + "\n" for c in calls)


def cases():
    out = [
        Case(
            name="texts written down",
            program="rich",
            driver="ct-notify",
            stdin=lines(calls_on_texts(random.Random(0), WRITTEN)),
        )
    ]
    for seed in range(1, 25):
        r = random.Random(seed)
        out.append(
            Case(
                name=f"made-up texts {seed}",
                program="rich",
                driver="ct-notify",
                stdin=lines(calls_on_texts(r, texts(r, 80))),
            )
        )
        out.append(
            Case(
                name=f"made-up blocks {seed}",
                program="rich",
                driver="ct-notify",
                stdin=lines(calls_on_blocks(r, 60)),
            )
        )
    return out


BREAKS = [
    ("rich", 'para += ["```", *fence]', 'para += fence'),
    ("rich", 'if last.get("type") == "rich_text_list" and last["indent"] == indent:', 'if last.get("type") == "rich_text_list":'),
    ("rich", 'indent = len(item[1]) // 2', 'indent = len(item[1])'),
    ("rich", r"|(?<![\w:]):(?P<emoji>(?=[a-z0-9_+-]*[a-z])", r"|(?<![\w:]):(?P<emoji>(?=[a-z0-9_+-]*)"),
    ("rich", r'|(?<!\w)_(?P<italic>(?=\S)[^_\n]+?(?<=\S))_(?!\w)"', r'|_(?P<italic>(?=\S)[^_\n]+?(?<=\S))_"'),
    ("rich", "MAX_CHUNK = 2900", "MAX_CHUNK = 2901"),
    ("rich", 'cur = ["```"] if fenced else []', "cur = []"),
    ("rich", '_READ = re.compile(r"[*`~]|', '_READ = re.compile(r"[*`]|'),
    ("rich", 'before = lead[-1:] or (out[-1][-1:] if out else "")', 'before = lead[-1:]'),
    ("rich", 'out[-1].get("type") in ("divider", "header")', 'out[-1].get("type") == "divider"'),
    ("rich", 'if k != "block_id"}', "}"),
    ("rich", 'return out or [{"type": "text", "text": " "}]', "return out"),
    ("rich", "and e.get(\"style\") == out[-1].get(\"style\")", ""),
    ("rich", '"title", "text", "fallback", "footer")', '"text", "fallback", "footer")'),
    ("rich", r'|(?<!\*)\*(?=[^\s*])[^*\n]+?(?<=[^\s*])\*(?!\*)|(?<!\w)__\S|', r'|(?<!\w)__\S|'),
    ("rich", 'continue  # an identifier', 'pass  # an identifier'),
    ("rich", 'return out.replace("&", "&amp;") if ENTITY.search(text) else out', "return out"),
    ("rich", 'piece = f"_{piece}_"', "pass"),
]  # fmt: skip
