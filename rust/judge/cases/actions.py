"""actions: each person's record of what the rules did, and its counts."""

import json

from cases.rich import lines
from judge import NOW, Case, unreadable

LEDGER = ["state/ledger.json", "actions.prom", 7]
DAY = 86400
# The lock file says who held it last, by its number.
MASKS = ((r"PID \d+", "PID N", "a process's own number"),)


def entry(rule="gpu-idle", key="7", first=NOW - 100, last=NOW - 100, **more):
    return {"rule": rule, "key": key, "t": first, "last": last, **more}


def held(people, **more):
    return json.dumps({"schema": 1, "people": people, **more})


def shut(path):
    path.write_text(held({"kim": [entry()]}))
    path.chmod(0)


def cases():
    found = []

    def add(name, calls, held=None, ledger=LEDGER, files=None):
        calls = [[c[0], ledger, *c[1:]] for c in calls]
        text = lines(calls)
        found.append(
            Case(
                name=name,
                program="actions",
                driver="ct-notify",
                stdin=text,
                masks=MASKS,
                files={**({"state/ledger.json": held} if held is not None else {}), **(files or {})},
            )
        )

    one = ["ledger_add", "kim", [["gpu-idle", "7"], ["tunnel", 'n"1\n']], NOW]
    add("the first", [one])
    add(
        "the same again",
        [
            one,
            ["ledger_add", "kim", [["gpu-idle", 7]], NOW + 899.9],
            ["ledger_add", "kim", [["gpu-idle", "7"]], NOW + 1799],
            ["ledger_add", "kim", [["gpu-idle", "7"]], NOW + 2700],
        ],
    )
    add("no event", [["ledger_add", "kim", [], NOW]])
    add(
        "odd keys",
        [
            [
                "ledger_add",
                "김",
                [
                    ["disk", 5],
                    ["disk", 1.5],
                    ["disk", None],
                    ["disk", True],
                    ["disk", ""],
                    ["disk", "학습  "],
                ],
                NOW + 0.75,
            ]
        ],
    )
    for age in (6 * DAY, 7 * DAY, 7 * DAY + 1, 8 * DAY):
        add(
            f"one {age} s old",
            [["ledger_publish", NOW], ["ledger_add", "lee", [["disk", "x"]], NOW]],
            held({"kim": [entry(first=NOW - age), entry(first=NOW - age + 5, rule="disk")], "a": []}),
        )
    for last in (NOW - 899, NOW - 900, NOW - 901):
        add(
            f"tried {NOW - last} s ago",
            [["ledger_add", "kim", [["gpu-idle", "7"]], NOW]],
            held({"kim": [entry(first=NOW - 5000, last=last), entry(key="8"), entry(rule="disk")]}),
        )
    add(
        "two the same",
        [["ledger_add", "kim", [["gpu-idle", "7"]], NOW]],
        held({"kim": [entry(first=NOW - 50), entry(first=NOW - 40)]}),
    )
    people = {
        "zed": [entry(first=NOW - 3), entry(first=NOW - 9), entry(rule='a"b')],
        "김": [entry()],
        "Al": [entry(note="kept", first=NOW - 0.5)],
    }
    add("many people", [["ledger_publish", NOW]], held(people))
    for text in (
        "",
        "{",
        "[]",
        "null",
        "{}",
        '{"people": []}',
        '{"people": null}',
        held({"kim": "x", "lee": [1, {}, {"rule": "x"}, entry()]}),
        held({"kim": {}}),
        '{"people": {"kim": []}, "schema": 9, "x": 1}',
    ):
        add(f"a ledger of {text[:50]!r}", [["ledger_publish", NOW], one], text)
    add(
        "a ledger that cannot be read",
        [["ledger_publish", NOW], one],
        files={"state/ledger.json": unreadable},
    )
    add(
        "a ledger of no permission, which a rename would replace",
        [["ledger_publish", NOW], one],
        files={"state/ledger.json": shut},
    )
    for days in (0, 1, 365):
        add(f"{days} days", [one, ["ledger_publish", NOW + 1]], ledger=[*LEDGER[:2], days])
    add("no directory for the ledger", [one], ledger=["file/x.json", *LEDGER[1:]], files={"file": ""})
    add("no directory for the counts", [one], ledger=[LEDGER[0], "file/x.prom", 7], files={"file": ""})
    of = [
        {},
        {"actions_file": "/a"},
        {"actions_file": "/a", "actions_textfile": ""},
        {"actions_file": "/a", "actions_textfile": "/b"},
        {"actions_file": "/a", "actions_textfile": "/b", "actions_days": 30},
        {"actions_file": None, "actions_textfile": "/b"},
    ]
    found.append(
        Case(
            name="named by a config",
            program="actions",
            driver="ct-notify",
            stdin=lines([["ledger_of", cfg] for cfg in of]),
        )
    )
    return found


BREAKS = [
    ("actions", "key = str(key)", "pass"),
    ("actions", 'a["last"] >= now - notices.CLEARED', 'a["last"] > now - notices.CLEARED'),
    ("actions", 'same[-1]["last"] = int(now)', 'same[0]["last"] = int(now)'),
    ("actions", 'if (kept := [a for a in got if a["t"] >= since])', 'if (kept := [a for a in got if a["t"] > since])'),
    ("actions", "sorted(people.items())", "people.items()"),
    ("actions", "keys <= set(a)", "True"),
    ("actions", "mode=0o700, exist_ok=True)", "exist_ok=True)"),
    ("actions", "mode=0o600)", "mode=0o644)"),
    ("actions", "values[last] = max(values.get(last, 0), a[\"t\"])", 'values[last] = a["t"]'),
    ("actions", "int(days) * 86400", "int(days) * 86401"),
    ("actions", 'cfg.get("actions_days", 7)', 'cfg.get("actions_days", 8)'),
    ("actions", 'return f"{WINDOW} {window}\\n" + prom', "return prom"),
    ("actions", 'files.damaged(self.path, "actions", "people is not an object", "starting afresh", True)', "pass"),
    ("files", "    except FileNotFoundError:\n        return None\n", "    except OSError:\n        return None\n"),
]  # fmt: skip
