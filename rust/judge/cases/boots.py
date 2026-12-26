"""boots: the ends of a host's boots counted from its journal and from what it wrote down itself."""

import json
import random

from hosts import Host, journal, said
from judge import NOW, Case, unreadable

NAME = "boots"
RECORD = "var/lib/deepops/boots.json"
HOUR = 3600
SELF = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
HERE = SELF.replace("-", "")


class Cases(list):
    def add(self, name, h, args=("unclean",), **more):
        self.append(Case(name, NAME, args, **h.case(**more)))


def host(*ends, record=None, uptime=1800.5, boot=SELF + "\n", **more):
    """A host up for UPTIME, whose journal has a boot for each of ENDS (hours ago it began, whether
    it shut down) and this one; RECORD: what it wrote down before."""
    h = Host(uptime)
    journal(h, *((NOW - ago * HOUR, clean) for ago, clean in ends), (NOW - uptime, False), **more)
    if boot is not None:
        h.put("proc/sys/kernel/random/boot_id", boot)
    if record is not None:
        h.put(RECORD, record)
    return h


def cases():
    out = Cases()
    for args in ((), ("-h",), ("clean",), ("unclean", "x"), ("unclean", "--hours"), ("unclean", "--hours", "x"), ("unclean", "--h", "3"), ("--hours=2", "unclean"),
                 ("unclean", "--hours", "-1"), ("unclean", "--hours", "1e400"), ("unclean", "--hours", "nan"), ("unclean", "--hours", " 7 ")):  # fmt: skip
        out.add(
            f"called with {' '.join(args) or 'nothing'}", host((9, False), (5, False), (1.5, False)), args
        )
    for name, ends in {
        "three crashes": [(9, False), (5, False), (3, False)], "shut down each time": [(9, True), (5, True), (3, True)], "one of three": [(9, False), (5, True)],
        "crashes of days ago": [(99, False), (60, False), (40, False)], "this boot alone": [], "at one moment": [(5, True), (5, False), (5, True)],
        "a clock set back": [(3, False), (7, True), (1, False)], "ahead of now": [(-2, False), (-1, True)],
    }.items():  # fmt: skip
        out.add(name, host(*ends))
    # A boot is back within the hours, or it is not.
    for hours in (3, 2.999, 3.001):
        out.add(
            f"back three hours ago, of {hours}",
            host((9, False), (3, True)),
            ("unclean", "--hours", str(hours)),
        )
    for seconds in (10799, 10800.5, 10802):
        out.add(
            f"back {seconds} s ago, of 3 h",
            host((9, False), (seconds / HOUR, True)),
            ("unclean", "--hours", "3"),
        )
    since = {f"lost{ago}": NOW - ago * HOUR for ago in (12, 10, 5, 4, 3, 0.2)}
    for name, record in {
        "boots the journal lost": since, "one the journal has too": {"b0": NOW - 20 * HOUR, "b1": 5, "x": NOW - 2 * HOUR}, "this one": {HERE: NOW - 700, "x": NOW - 5 * HOUR},
        "this one, no number": {HERE: "x", "y": NOW - 5 * HOUR}, "nothing": {}, "odd values": {"a": None, "b": "5", "c": True, "d": [1], "e": NOW - 5 * HOUR + 0.25, "f": False},
        "the journal's first and last moments": {"x": NOW - 9 * HOUR, "y": NOW - 1800.5, "z": NOW - 9 * HOUR + 1}, "no JSON": "{", "no object": "[1]", "half a file": '{"a": 1', "nothing at all": "",
        "odd bytes": b'{"\xff": 1}', "nobody can read": unreadable,
        "two hundred and more": {f"n{n}": NOW - 8 * HOUR + n for n in range(260)}, "just two hundred": {f"n{n}": 1000 - n for n in range(200)}, "one less": {f"n{n}": n for n in range(199)},
    }.items():  # fmt: skip
        out.add(f"a record of {name}", host((9, True), (1.5, False), record=record))
    # A file of the journal that journalctl leaves out: it says so and succeeds.
    gone = "Journal file /var/log/journal/x/system.journal is truncated, ignoring file.\n"
    for name, says in {
        "one": gone, "two": gone + "Journal file /y corrupted, ignoring file.\n", "one, told twice": gone * 2, "none, but for blanks": "\n\n", "one with blanks about it": f"\n  {gone}\n",
        "one of an odd name": "Journal file /a\x0bb\x1cc 가\r\n is truncated\rx\n", "one without its line's end": gone.strip(),
    }.items():  # fmt: skip
        out.add(
            f"files left out: {name}", host((9, True), (1.5, False), record={"x": NOW - 5 * HOUR}, says=says)
        )
    out.add("files left out, and no boot in the rest", host(says=gone, listed="echo '[]'"))
    out.add("files left out, and then it fails", host((9, False), says=gone, down="exit 1"))
    h = host((9, False))
    h.put("var/lib/deepops", "a file")
    out.add("a file for the record's directory", h)
    h = host((9, False), record={"x": NOW - 2 * HOUR})
    h.spec["modes"]["var/lib/deepops"] = 0o555
    out.add("a directory others cannot write", h)
    for name, more in {
        "in memory": {"kept": False}, "that fails": {"listed": "echo no >&2; exit 1"}, "that says nothing": {"listed": ":"}, "without a boot": {"listed": "echo '[]'"}, "that is no JSON": {"listed": "echo {"},
        "of two answers": {"listed": "echo '[] []'"}, "whose shutdowns fail": {"down": "exit 2"}, "whose shutdowns are no JSON": {"down": "echo x"}, "whose shutdowns have an empty line": {"down": "echo"},
        "whose shutdowns name no boot": {"down": "echo '{\"MESSAGE\": 1}'"}, "whose shutdowns are of a boot it has not": {"down": 'echo \'{"_BOOT_ID": "x"}\''},
        "that is killed": {"listed": "kill -9 $$"},
    }.items():  # fmt: skip
        out.add(f"a journal {name}", host((9, False), (5, True), **more))
        out.add(f"a journal {name}, with a record", host((9, False), record=since, **more))
    one = {"index": 0, "boot_id": "a", "first_entry": NOW * 10**6}
    for key in one:
        out.add(
            f"a boot without its {key}",
            host(listed=said(json.dumps([one, {k: v for k, v in one.items() if k != key}]) + "\n")),
        )
    mixed = [{**one, "index": n, "boot_id": name, "first_entry": (NOW - ago * HOUR) * 10**6}
             for n, name, ago in ((0, "this", 1), (-2, "old", 9), (-1, "mid", 5), (-3, "mid", 12))]  # fmt: skip
    out.add(
        "boots in no order, one twice",
        host(listed=said(json.dumps(mixed) + "\n"), down=said('{"_BOOT_ID": "old"}\n')),
    )
    out.add(
        "a time that is a fraction",
        host(
            listed=said(
                json.dumps(
                    [
                        {**one, "index": -1, "boot_id": "b", "first_entry": 1e15},
                        {**one, "first_entry": NOW * 1e6 + 0.5},
                    ]
                )
                + "\n"
            )
        ),
    )
    h = host((9, False))
    h.program("journalctl", "sleep 40")
    out.add("a journal that hangs", h, env={"JUDGE_PACE": "10"})
    h = host((9, False))
    del h.spec["programs"]["journalctl"]
    out.add("no journalctl", h)
    for name, text in {
        "no newline": SELF,
        "spaces": f"  {SELF} \n",
        "nothing": "",
        "no such file": None,
    }.items():
        out.add(f"a boot id of {name}", host((9, False), boot=text))
    for name, text in {"nothing": "", "another's": "another\n", "a file": None}.items():
        h = host((9, False))
        if text is None:
            del h.files["etc/machine-id"]
        else:
            h.put("etc/machine-id", text)
        out.add(f"a machine id of {name}", h)
    for uptime in (0.25, 0.5, 1.5, 123456.75):
        out.add(f"up for {uptime}", host((40, False), uptime=uptime))
    for seed in range(40):
        r = random.Random(seed)
        at = sorted((r.uniform(1, 60) for _ in range(r.randint(0, 7))), reverse=True)
        ends = [(ago, r.random() < 0.5) for ago in at]
        record = {f"r{n}": NOW - r.uniform(0, 70) * HOUR for n in range(r.randint(0, 6))}
        record.update({f"b{n}": NOW - ago * HOUR for n, ago in enumerate(at) if r.random() < 0.5})
        out.add(
            f"made up {seed}", host(*ends, record=record), ("unclean", "--hours", str(r.choice((6, 24, 48))))
        )
    return out


BREAKS = [
    ("boots", "if line and line not in told]", "if line]"),
    ("boots", "if line and line not in told]", "if line not in told]"),
    ("boots", "dict.fromkeys(done.stderr.splitlines())", "done.stderr.splitlines()"),
    ("boots", 'print(f"boots: {line}", file=sys.stderr)', "pass"),
    ("boots", "if clean is False and back >= since]", "if clean is False and back > since]"),
    ("boots", "if clean is False and back >= since]", "if clean is True and back >= since]"),
    ("boots", "for (_, clean), (back, _) in zip(boots, boots[1:])", "for back, clean in boots"),
    ("boots", 'key=lambda b: b["index"]', 'key=lambda b: b["first_entry"]'),
    ("boots", "if k not in began and first < v < began[this]", "if k not in began and first <= v < began[this]"),
    ("boots", "if k not in began and first < v < began[this]", "if k not in began and v < began[this]"),
    ("boots", "if k not in began and first < v < began[this]", "if k not in began and first < v"),
    ("boots", "{**began, **lost}.items() if k != this", "{**began, **lost}.items()"),
    ("boots", "sorted((v, k in ended)", "list((v, k in ended)"),
    ("boots", '.strip().replace("-", "")', ".strip()"),
    ("boots", "    if this in known:\n        return\n", ""),
    ("boots", "[1 - KEPT :]", "[-KEPT:]"),
    ("boots", "known = recorded(path, holding=True)", "known = recorded(path)"),
    ("boots", "if isinstance(v, (int, float))}", "if isinstance(v, int)}"),
    ("boots", "        write_down()\n", ""),
    ("boots", 'journal("--list-boots", command=command, told=told) or "[]"', 'journal("--list-boots", command=command, told=told)'),
    ("boots", "args.hours * 3600", "args.hours * 3601"),
    ("boots", "this: round(began)", "this: int(began)"),
]  # fmt: skip
