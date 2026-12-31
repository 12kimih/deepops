"""The login banner: every form, flavour and colour, texts of any width, and settings it refuses."""

import json
import random

from judge import Case

ROW = {"name": "sq", "text": "the Slurm queue, who holds what, and what each partition pool has left"}
LINKS = [{"name": "guide", "text": "https://docs.example.org/cluster/"},
         {"name": "AI agents", "text": "https://organisation.example.org/organisation-cluster-docs/policy/ai-agents/"}]  # fmt: skip
SITE = {"title": "Lab cluster", "scratch_root": ""}


def case(name, settings, *, files=None, **env):
    text = settings if isinstance(settings, str) else json.dumps(settings)
    return Case(name=name, program="banner", stdin=text, fakes="", files=files or {}, env=env)


def made_up(rng):
    words = [
        "queue",
        "노드",
        "a",
        "https://example.org/x/y?z=1,2",
        "4,096",
        "x" * 90,
        "GPU를",
        "and/or",
        "$HOME",
        "`id`",
        "",
        "é",
        "日本語",
        "-",
    ]
    text = lambda most: " ".join(rng.choice(words) for _ in range(rng.randrange(most)))  # noqa: E731
    row = lambda: {"name": text(3), "text": text(24)}  # noqa: E731
    return {"title": text(4), "commands": [row() for _ in range(rng.randrange(5))],
            "links": [row() for _ in range(rng.randrange(4))], "color": rng.random() < 0.3,
            "flavour": rng.choice(["mocha", "latte", "FRAPPÉ", "Macchiato"])}  # fmt: skip


def cases():
    whole = {
        "title": "Lab cluster",
        "commands": ["sq", "qos", "usage", ROW, {"name": "sinfo", "text": "nodes"}],
        "links": LINKS,
    }
    found = [case("the whole banner", whole)]
    for name, more in (
        ("without colour", {"color": False}), ("in latte", {"flavour": "latte"}),
        ("in frappé, spelled so", {"flavour": "Frappé"}), ("no links", {"links": []}), ("no commands", {"commands": []}),
        ("a comment", {"_comment": "by the role"}), ("the same command twice", {"commands": ["sq", "sq"]}),
        ("no terminal's settings count", {}),
    ):  # fmt: skip
        env = {"NO_COLOR": "1", "COLUMNS": "40", "CLUSTER_THEME": "latte"} if not more else {}
        found.append(case(name, {**whole, **more}, **env))
    found += [
        case("a title alone", {"title": "x"}),
        case("nothing in it", {"title": ""}),
        case("a title past the width", {"title": "a cluster " * 20, "color": False}),
        case("the terminator as a name", {"title": "BANNER", "commands": [{"name": "BANNER", "text": "BANNER"}]}),
        case("what a shell would run", {"title": "it's $HOME and `id` and $(whoami) \\", "color": False}),
        case("a name past the width", {"title": "t", "commands": [{"name": "n" * 90, "text": "one two three four five six"}]}),
        case("a name that leaves twenty columns", {"title": "t", "commands": [{"name": "n" * 55, "text": "one two three four five six"}]}),
        case("a name that leaves twenty-one", {"title": "t", "commands": [{"name": "n" * 54, "text": "one two three four five six"}]}),
        case("Korean", {"title": "학습 클러스터", "color": False, "commands": [
            {"name": "안내", "text": "작업을 제출하고, 상태를 확인하고, 결과를 내려받는 방법을 처음부터 끝까지 차례로 설명하는 문서입니다"},
            {"name": "é", "text": "e\u0301"}]}),
        case("more keys in a row", {"title": "t", "commands": [{"name": "a", "text": "b", "why": 1}]}),
        case("a site that says little", {"title": "t", "commands": ["usage", "qos"]}, files={"site.json": json.dumps(SITE)},
             CLUSTER_TOOLS_SITE="{dir}/site.json"),
    ]  # fmt: skip
    for number, settings in enumerate((
        "", "{", "[]", "null", "{}", {"title": 5}, {"title": None}, {"title": "t", "commands": {}}, {"title": "t", "links": "x"},
        {"title": "t", "color": 1}, {"title": "t", "color": None}, {"title": "t", "flavour": None}, {"title": "t", "form": "text"},
        {"title": "t", "colour": True, "a": 1}, {"title": "t", "links": [{"name": 5, "text": ""}]},
        {"title": "t", "flavour": "solarized"}, {"title": "t", "flavour": ""}, {"title": "t", "flavour": "it's"},
        {"title": "a\nBANNER"}, {"title": "a\x1b[31m"}, {"title": "a\u200bb"}, {"title": "a\tb"},
        {"title": "t", "commands": [{"name": "sq", "text": "q\nBANNER\necho RAN"}]},
        {"title": "t", "links": [{"name": "s\nq", "text": "q"}]},
        {"title": "a\n", "flavour": "none", "commands": ["gone"]},
        {"title": "a\n", "flavour": "none"},
        {"title": "t", "commands": ["render"]}, {"title": "t", "commands": ["no-such-command"]}, {"title": "t", "links": ["gone"]},
        {"title": "t", "commands": [""]}, {"title": "t", "commands": [5]}, {"title": "t", "commands": [None, "x"]},
        {"title": "t", "commands": [["sq"]]}, {"title": "t", "commands": [True]}, {"title": "t", "commands": [1.5]},
        {"title": "t", "commands": [ROW, {"name": "x"}]}, {"title": "t", "commands": [{"text": "x"}]},
        {"title": "t", "commands": [{"name": 5, "text": "it's \"x\""}]}, {"title": "t", "commands": [{}]},
        {"title": "t", "commands": ["gone"], "links": ["gone"]},
    )):  # fmt: skip
        found.append(case(f"refused {number}: {settings!r}"[:90], settings))
    rng = random.Random(20261226)
    found += [case(f"made up {n}", made_up(rng)) for n in range(120)]
    return found


BREAKS = [
    ("banner", "COLUMNS = 80  #", "COLUMNS = 81  #"),
    ("banner", "columns - 5 - w, 20", "columns - 5 - w, 21"),
    ("banner", "width = 3 + w", "width = 2 + w"),
    ("banner", '"link": "info"', '"link": "part"'),
    ("banner", '"rule": "rule"}', '"rule": "sub"}'),
    ("banner", "(t.bold if part == \"title\" else \"\")", "(t.bold if part != \"title\" else \"\")"),
    ("banner", 'return "\\n".join(lines) + "\\n\\n"', 'return "\\n".join(lines) + "\\n"'),
    ("banner", "    if links:\n", "    if commands:\n"),
    ("banner", "for r in [*commands, *links] for k", "for r in [*commands] for k"),
    ("banner", "last = f\"cat <<'BANNER'", "last = f\"cat <<BANNER"),
    ("banner", "NARROW, STEP = 40, 10", "NARROW, STEP = 50, 10"),
    ("banner", "NARROW, STEP = 40, 10", "NARROW, STEP = 40, 20"),
    ("banner", "width = min(width, columns - 2)", "width = min(width, columns)"),
    ("banner", "if not out or banner != out[-1][1]:", "if True:"),
    ("banner", "return out[::-1]", "return out"),
    ("banner", "render.balanced(r[\"text\"], room)", "render.wrap(r[\"text\"], room)"),
    ("banner", "depth=24", "depth=8"),
    ("banner", "if isinstance(entry, dict):", "if entry:"),
    ("banner", "if not str(value).isprintable()", "if \"\\n\" in str(value)"),
    ("banner", "render.pad(r['name'], w)", "r['name'].ljust(w)"),
    ("banner", "flavour=render.DEFAULT_FLAVOUR, color=True, columns=COLUMNS):\n    \"\"\"The banner", "flavour=\"latte\", color=True, columns=COLUMNS):\n    \"\"\"The banner"),
]  # fmt: skip
