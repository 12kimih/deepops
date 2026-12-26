"""xlsx: the workbooks the bill is made of, their cells and the names of their sheets."""

import json
import random

from judge import Case

NAMES = ("요약", "a/b:c", "", "'quoted'", "'", 'a "b"', "x" * 40, "연구실별 CPU, GPU 합산 사용 비율", "<&>", "[]:*?/\\", "Sheet", "sheet", "SHEET", "İ", "ß", "ẞ", "a\x01b", "a\tb\n")  # fmt: skip
CELLS = (
    None, "", "a", " a ", "한글 😀", "<b>&amp;\"'", "a\nb\tc\r\n", "\x00\x01\x1f\x7f\x85", True, False, 0, -0.0, 1, -7, 10**15, 0.1, 1 / 3, 1e16, 1e-5, 123456789.123, 1e300, -2.5, 5e-324, "￾",
)  # fmt: skip


def cases():
    out = []

    def add(name, *sheets):
        out.append(Case(name, "xlsx", ("write", json.dumps([list(sheets)])), fakes="", driver="ct-reports"))

    add("nothing")
    add("an empty sheet", ["a", [], []])
    add(
        "every cell",
        [
            "cells",
            [["head", "b"], *[[cell, cell] for cell in CELLS], [], [None, None, "x"]],
            [10, 2.5, 1000000],
        ],
    )
    add("one row", ["a", [["x"]], []])
    add("every name", *[[name, [[name]], []] for name in (*NAMES, *NAMES)])
    add("names alike", *[["x" * 31, [], []]] * 12, *[["X" * 35, [], []]] * 3)
    add("a wide sheet", ["wide", [list(range(800))], list(range(30))])
    add("a long sheet", ["long", [[i, f"row {i}", i / 7] for i in range(1500)], [8, 20, 9]])
    r = random.Random(5)
    add("made up", *[["".join(r.choice("ab'\"/가 ") for _ in range(r.randint(0, 34))), [[r.choice(CELLS) for _ in range(r.randint(0, 8))] for _ in range(r.randint(0, 9))], [r.choice((1, 9, 14.5)) for _ in range(r.randint(0, 9))]] for _ in range(20)])  # fmt: skip
    out.append(Case("columns", "xlsx", ("columns", json.dumps([0, 1, 25, 26, 51, 52, 701, 702, 703, 16383, 18277, 18278])), fakes="", driver="ct-reports"))  # fmt: skip
    return out


BREAKS = [
    ("xlsx", "index, rest = divmod(index - 1, 26)", "index, rest = divmod(index, 26)"),
    ("xlsx", 'c in "\\t\\n\\r" or ord(c) >= 32', 'c.isprintable() or c in "\\t\\n\\r"'),
    ("xlsx", "    if value is None:\n        return \"\"\n", ""),
    ("xlsx", "isinstance(value, bool) or not", "not"),
    ("xlsx", "<v>{value!r}</v>", "<v>{value:g}</v>"),
    ("xlsx", '.replace(\'"\', "&quot;")', ""),
    ("xlsx", '.strip("\'")', ""),
    ("xlsx", "while name.lower() in {t.lower() for t in taken}:", "while name in taken:"),
    ("xlsx", "base[: _NAME_MAX - len(suffix)] + suffix", "base + suffix"),
    ("xlsx", "if rows else \"\"  # fmt: skip", "if True else \"\"  # fmt: skip"),
    ("xlsx", "1 if r == 1 else 0", "0"),
]  # fmt: skip
