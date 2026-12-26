"""notices: when a person is told, and what is recorded of the try."""

import random

from cases.rich import lines
from judge import NOW, Case

KINDS = ("ssh-block", "outbound-connections", "disk-hard", "tunnel", "gpu-outside-job", "process-outside-job", "login-leftovers", "login-load", "container-outside-slurm", "gpu-per-node", "unrunnable-job", "login-limits",
         "scratch-purge", "maintenance-cancel", "maintenance-cancelled", "maintenance-move", "other")  # fmt: skip
TIMES = (
    0,
    NOW,
    NOW - 899,
    NOW - 900,
    NOW - 901,
    NOW - 899.5,
    NOW + 5,
    1.5,
    None,
    True,
    False,
    "x",
    "1",
    [],
    {},
)


def cases():
    calls = [
        ["medium", v, where]
        for v in ("slack", "none", "mail", "", None, 3, "it's", ["x"])
        for where in ("/etc/x.json",)
    ]
    calls += (
        [["tells", v] for v in ("slack", "none")]
        + [["made", v, r] for v in ("slack", "none") for r in (True, False, "", "#alerts", None)]
        + [["kind", k] for k in KINDS]
    )
    calls += [["told_at", {"a": t}, key] for t in TIMES for key in ("a", "b")]
    calls += [
        ["due", ["a", "b"], {"a": t, "c": t}, NOW, clear, seen]
        for t in TIMES
        for clear in (900, None, 0)
        for seen in (True, False)
    ]
    outcomes = (
        None,
        ["Slack x failed: y", None],
        ["dry", "dry_run"],
        ["nobody", "unlinked"],
        ["off", "off"],
        ["", None],
    )
    tries = [
        ["attempt", key, NOW + i, outcome, token, delivered]
        for i, (key, outcome, token, delivered) in enumerate(
            (k, o, t, d)
            for k in ("a", "b")
            for d in (True, False)
            for t in (True, False, "")
            for o in (*outcomes, None)
        )
    ]
    found = [
        Case(name="written down", program="notices", driver="ct-notify", stdin=lines(calls)),
        Case(name="tries of two keys", program="notices", driver="ct-notify", stdin=lines(tries)),
    ]
    for seed in range(8):
        r = random.Random(seed)
        r.shuffle(tries)
        some = [
            [
                "due",
                r.sample("abcdef가", r.randint(0, 7)),
                {k: r.choice(TIMES) for k in r.sample("abcdefgh가", r.randint(0, 9))},
                NOW,
                r.choice((900, None, 0)),
                r.random() < 0.5,
            ]
            for _ in range(200)
        ]
        found.append(
            Case(name=f"made up {seed}", program="notices", driver="ct-notify", stdin=lines(tries + some))
        )
    return found


BREAKS = [
    ("notices", "now - at >= clear", "now - at > clear"),
    ("notices", "and not isinstance(at, bool)", ""),
    ("notices", "if at is None or (clear is not None", "if (at is not None and clear is not None"),
    ("notices", "if told_at(told, key) is not None:\n                told[key] = now", "if key in told:\n                told[key] = now"),
    ("notices", "(error is None or not delivered)", "error is None"),
    ("notices", "if told_at(times, key) is None and", "if"),
    ("notices", 'if getattr(e, "code", None) == "dry_run":', "if False:"),
    ("notices", "missed.pop(key, None)", "pass"),
    ("notices", 'missed[key] = OFF if getattr(error, "code", None) == OFF else str(error)', "missed[key] = str(error)"),
    ("notices", "return tells(value) or bool(record)", "return tells(value)"),
    ("notices", '"scratch-purge": EVENT', '"scratch-purge": ACTION'),
]  # fmt: skip
