"""dcgm_diag: hosts of one GPU model and of several, and a dcgmi that fails at each step."""

import json
import random

from devices import ENV, answers, by_arguments
from judge import Case

LINE = "+--------+----------------------------------------------------------------------+"


def discovery(*models, tail=""):
    rows = [
        f"{len(models)} GPUs found.",
        LINE,
        "| GPU ID | Device Information                                                   |",
        LINE,
    ]
    for number, name in enumerate(models):
        rows += [
            f"| {number:<6} | Name: {name:<62} |",
            "|        | PCI Bus ID: 00000000:17:00.0                                         |",
            LINE,
        ]
    return "\n".join([*rows, "0 NvSwitches found.", "+-----------+", "| Switch ID |", "+-----------+", tail])


H100, A40 = "NVIDIA H100 80GB HBM3", "NVIDIA A40"
LISTING = f"{H100}, 700.00\n{H100}, 650.50\n{A40}, 300.00\n"
RESULT = (
    '{"version": "4.2", "DCGM Diagnostic": {"tests": [{"name": "메모리", "ok": true, "x": 1.0, "e": 1e-7}]}}'
)


def cases():
    out = []

    def add(name, args=("-r", "1"), found=discovery(H100, H100, A40), listing=LISTING, diag=RESULT, **kw):
        smi = (
            "echo asked; exit 9"
            if listing is None
            else by_arguments(
                {"--query-gpu=name,enforced.power.limit --format=csv,noheader,nounits": listing}
            )
        )
        dcgmi = f'if [ "$1" = discovery ]; then {by_arguments({"discovery -l": found, "discovery --host n1:5555 -l": found})}\nfi\n'
        dcgmi += diag if diag.startswith("#") else by_arguments({}, other=f"cat <<'EOF'\n{diag}\nEOF\nexit 0")
        out.append(
            Case(
                name,
                "dcgm_diag",
                args,
                {**ENV, **kw.pop("env", {})},
                answers(nvidia_smi=smi, dcgmi=dcgmi),
                fakes=kw.pop("fakes", "devices"),
                **kw,
            )
        )

    for args in ((), ("-h",), ("--help",), ("-r",), ("-r", "x"), ("-r", "1", "extra"), ("--level", "1"), ("-r", "1", "--ho", "n1:5555"), ("-r1",), ("-j",), ("-r", " 2 "), ("-r", "1_0"), ("-r", "-1"),
                 ("-r=3",), ("-r", "3.0"), ("--host=n1:5555", "-r", "2", "-j"), ("-jr", "1"), ("--host", "", "-r", "1"), ("-r", "9" * 30), ("-r", "٣")):  # fmt: skip
        add(f"arguments {args}", args)
    add("narrow help", ("-h",), env={"COLUMNS": "40"})
    for level in ("1", "2", "3", "4", "0"):
        add(f"level {level}", ("-r", level))
        add(f"level {level} as JSON", ("-r", level, "-j"))
    for name, listing in {
        "no limit": f"{H100}, [N/A]\n{A40}, 300.00\n", "one without a limit": f"{H100}, 700.00\n{H100}, [N/A]\n{A40}, 299.01\n", "whole watts": f"{H100}, 700\n{A40}, 300.4", "nothing": "", "no nvidia-smi answer": None,
        "a comma in the name": f"A, B, 5\n{H100},  71.5 \n", "odd lines": f"x\n\n,3\n{H100}, inf\n", "a limit of nothing": f"{H100}, 0\n{A40}, -3.5", "NaN": f"{A40}, nan\n", "Korean": f"{H100}, 칠백\n",
    }.items():  # fmt: skip
        add(f"limits with {name}", ("-r", "3"), listing=listing)
    add("limits printed by an nvidia-smi that fails", ("-r", "3"), listing=(9, LISTING, "lost a GPU"))
    add("a model with a comma in its name", ("-r", "3"), discovery("A, B"), "A, B, 5.5\nA, 700\n")
    add("one model", ("-r", "3"), discovery(A40, A40))
    for name, found in {
        "no GPU": discovery(), "nothing": "", "an error": (3, "", "Error: unable to establish a connection to the specified host: 연결 거부"), "both": (3, "one", "two"), "a status and GPUs": (1, discovery(A40), "warning"),
        "GPUs after the switches": "| Switch ID |\n| 0 | Name: X |", "odd lines": "|0|Name:X|\n| x | Name: Y |\n| 2 | Name:  |\n| 3 | Name: Z | extra |\n|  12  |  Name:  가나 다  |  \n| 7 | Bus: 1 |",
        "models in turns": discovery(A40, H100, A40, H100, "", A40), "a large number": "| 0012345678901 | Name: X |", "other digits": "| ٣ | Name: X |",
    }.items():  # fmt: skip
        add(f"discovery gives {name}", ("-r", "1"), found)
        add(f"discovery gives {name}, as JSON", ("-r", "3", "-j"), found)
    ends = {
        "fails": "# x\necho 'Fail 실패'; echo 'why' >&2; exit 226", "fails for one": f"# x\ncase \"$*\" in *0,1*) echo bad; exit 5;; esac\necho '{RESULT}'", "fails otherwise for each": "# x\ncase \"$*\" in *0,1*) exit 5;; esac\nexit 6",
        "says a word first": f"# x\necho warning; echo '{RESULT}'", "says more after": f"# x\necho '{RESULT} trailing'", "says a broken object": "# x\necho 'x {\"a\": '; echo err >&2", "says nothing": "# x\nexit 0",
        "says only an error": "# x\necho only >&2", "is killed": "# x\nkill -9 $$", "says bytes": "# x\nprintf '\\xff\\xfe{}\\n'", "says numbers": "# x\necho '{\"a\": 12345678901234567890123, \"b\": NaN, \"c\": -0.0, \"d\": \"\\ud55c\\n\"}'",
    }  # fmt: skip
    for name, script in ends.items():
        # Its own status is the program's, that of a signal too.
        why = "dcgmi ends so" if name in ("fails", "is killed") else ""
        add(f"a run {name}", diag=script, abrupt=why)
        add(f"a run {name}, as JSON", ("-r", "3", "-j"), diag=script, abrupt=why)
    add("no dcgmi", fakes="")
    for seed in range(30):
        r = random.Random(seed)
        models = [r.choice((A40, H100, "Tesla V100-SXM2-32GB", "x | y")) for _ in range(r.randint(1, 10))]
        listing = "\n".join(
            f"{m}, {r.choice((r.uniform(100, 800), r.randint(100, 800), '[Not Supported]'))}"
            for m in models
            if r.random() < 0.95
        )
        add(
            f"made up {seed}",
            ("-r", str(r.randint(1, 4)), *r.choice(((), ("-j",)))),
            discovery(*models),
            listing,
            diag=r.choice((RESULT, json.dumps({"a": [r.random() * 10 ** r.randint(-9, 20)]}))),
        )
    return out


BREAKS = [
    ('dcgm_diag', 'all(map(math.isfinite, w))', 'math.nan not in w'),
    ("dcgm_diag", "POWER_LEVEL = 3", "POWER_LEVEL = 4"),
    ("dcgm_diag", "math.ceil(limits[name]) - 1", "math.floor(limits[name]) - 1"),
    ("dcgm_diag", "name: min(w)", "name: max(w)"),
    ("dcgm_diag", "status = status or rc", "status = rc"),
    ("dcgm_diag", 'if "NvSwitch" in line or "Switch ID" in line:', 'if "Switch ID" in line:\n            continue\n        if "never" in line:'),
    ("dcgm_diag", 'for t in (out, err) if t', "for t in (out, err)"),
    ("dcgm_diag", "limits = power_limits(out) if rc == 0 else {}", "limits = power_limits(out)"),
    ("dcgm_diag", 'name, _, watts = line.rpartition(",")', 'name, _, watts = line.partition(",")'),
    ("dcgm_diag", "found.setdefault(m.group(2), []).append(int(m.group(1)))", "found.setdefault(m.group(2), []).append(len(found))"),
    ("dcgm_diag", 'result = json.loads(out[start:]) if start >= 0', "result = json.loads(out) if start >= 0"),
    ("dcgm_diag", "(exit {rc}): {(out + err).strip()}", "(exit {rc}): {out.strip()}"),
]  # fmt: skip
