"""The functions of the storage package other programs call, for judge/probe.py: Storage Scale's
listings (Ansible's filters read them too), and what the usage command and the report ask of
the scratch space's cleanup."""

import json
import os
from pathlib import Path

from cluster_tools import bot_serve, scratch_space, storage_scale

NOW = 2_100_000_000
DAY = 86400
FIELDS = ("filesystemName", "quotaType", "id", "name", "blockUsage", "blockQuota", "blockLimit", "filesUsage", "filesQuota", "filesLimit",
          "remarks", "fieldName", "data", "filesetName", "status", "path", "inodeSpace", "isInodeSpaceOwner", "maxInodes", "allocInodes", "comment")  # fmt: skip
# What the fields of a record hold, encoded as the commands do, and near it.
VALUES = {
    "quotaType": ("USR", "USR", "GRP", "FILESET"),
    "remarks": ("e", "d_fsys", "i", ""),
    "status": ("Linked", "Unlinked"),
    "path": ("%2Fgpfs%2Ffs1", "--", "-", "", "%2fa%20b"),
    "isInodeSpaceOwner": ("0", "1", ""),
    "fieldName": ("blockSize", "", "x%3Ay"),
}
NUMBERS = ("block", "filesU", "filesQ", "filesL", "max", "alloc", "inode")
FIGURES = ("0", "7", "-64", "42949672960", "") * 4 + ("x", " 5 ", "1_0")
TEXTS = ("apps", "root", "%EC%9D%B4%20", "%ff", "a%zz", "100%", "", "학습")


def _show(root, login, now, name, top):
    text, status = scratch_space.show(scratch_space.Host(), root, login, now, name, top)
    return [text, status]


def _record(where, host):
    try:
        return scratch_space.removed_record(where, host)
    except OSError as e:
        raise ValueError(str(e)) from None


FUNCTIONS = {
    "scale_records": storage_scale.records,
    "filesets": storage_scale.filesets,
    "fileset_quota": storage_scale.fileset_quota,
    "filesystem_attributes": storage_scale.filesystem_attributes,
    "user_quotas": storage_scale.user_quotas,
    "client_argv": bot_serve.client_argv,
    "scratch_show": _show,
    "removed_units": scratch_space.removed_units,
    "removed_record": _record,
}


def listing(made):
    """A -Y listing: headers, records of the right and of other kinds, values encoded or odd."""
    r, lines = made.r, []
    names = r.sample(FIELDS, r.randint(4, len(FIELDS)))
    command = r.choice(("mmrepquota::", "mmlsquota:fileset:", "mmlsfs::"))
    if r.random() < 0.95:
        lines.append(command + "HEADER:version:reserved:" + ":".join(names) + r.choice((":", "", "::")))
    for _ in range(r.randint(0, 6)):
        values = [
            r.choice(VALUES.get(name) or (FIGURES if name.startswith(NUMBERS) else TEXTS)) for name in names
        ]
        lines.append(command + "0:1:" + ":".join(values[: r.choice((len(values),) * 9 + (2,))]) + ":")
    if r.random() < 0.1:
        lines.insert(
            r.randint(0, len(lines)), r.choice(("", "  ", "hello", "a:b", "other::0:1:x:", made.text()))
        )
    return r.choice(("\n", "\n", "\r\n")).join(lines) + r.choice(("", "\n"))


def shown(made):
    """A person's list file and what became of what it lists."""
    r = made.r
    made.files += 1
    root = Path(made.directory, f"scratch{made.files}")
    (root / "alice").mkdir(parents=True)
    if r.random() < 0.05:
        return [str(root), "alice", NOW, ".purge-list", None]
    head = ["# scratch space purge list", "# " + " ".join(r.sample((
        "stale_days=60", "stale_days=30", "stale_days=0", "mode=report", "mode=enforce", "clock=modification", "clock=access", "above_fill=0.8", "above_fill=x",
        "above_fill=0", "grace_days=3", "other", "mode=", "=5"), r.randint(0, 6)))]  # fmt: skip
    rows = []
    for n in range(r.randint(0, 9)):
        name = r.choice(
            (
                "a",
                "b c",
                "학습",
                "tab\there",
                "back\\slash",
                "new\nline",
                "cr\rx",
                "sep\u2028\x85y",
                "esc\x1b[1m",
                "\\x41\\u0041",
            )
        ) + str(n)
        path, folder = root / "alice" / name, r.random() < 0.4
        if r.random() < 0.8:
            path.mkdir() if folder else path.write_text("x")
            days = r.choice((1, 40, 70, 200))
            os.utime(path, (NOW - r.choice((1, days)) * DAY, NOW - days * DAY))
        shown = scratch_space.escape(str(path)) + ("/" if folder else "")
        rows.append(
            f"{r.choice(('-', '2036-08-01', '2036-07-01'))}\t{r.choice((0, 1, 5000, 10**10))}\t{r.choice((1, 1, 1500))}\t{shown}"
        )
    if r.random() < 0.1:
        rows.insert(
            0,
            r.choice(
                ("", "short\tline", "a\tb\tc\td", "# mode=off", "2036-08-01\t5\t1\t/x\\xzz\\u12\\q\\x7f\\")
            ),
        )
    (root / "alice/.purge-list").write_text("\n".join([*head, *rows]) + r.choice(("\n", "")))
    return [str(root), "alice", NOW + r.choice((0, 0.5)), ".purge-list", r.choice((None, None, 0, 1, 2, 5))]


def record(made):
    r = made.r
    rows = [[made.text(6), r.choice((0, 5, 5, 10**12, "7", 1.5)), r.randint(0, 9)][: r.choice((3,) * 9 + (2,))] for _ in range(r.randint(0, 5))]  # fmt: skip
    whole = {
        "at": r.choice((5, 5, 5.0, 6, "5")),
        "people": r.choice(({"alice": rows, "bob": []},) * 9 + (None,)),
    }
    return r.choice((whole,) * 12 + ({}, None, [], "x"))


def kept(made):
    """The record's file on this host, as the report's config names it."""
    r = made.r
    made.files += 1
    path = Path(made.directory, f"record{made.files}.json")
    if r.random() < 0.8:
        path.write_text(r.choice((json.dumps(record(made)), "{", "")))
    return [
        {"record": str(path), "hosts": {"here": ""}, "key": "/k", "user": "bot", "known_hosts": "/kh"},
        r.choice(("here", "here", "here", "elsewhere")),
    ]


def calls(made):
    """{function: a maker of its arguments}, as judge/probe.py has its own."""
    words = lambda: made.r.choice(("192.0.2.9", "/k", "cluster-bot", "a b", "", "scratch-cleanup removed"))  # noqa: E731
    return {
        **dict.fromkeys(("scale_records", "filesets", "fileset_quota", "filesystem_attributes", "user_quotas"), lambda: [listing(made)]),
        "client_argv": lambda: [words() for _ in range(5)],
        "scratch_show": lambda: shown(made),
        "removed_units": lambda: [record(made), made.r.choice(("alice", "alice", "bob", "carol")), made.r.choice((5, 5.9, 6))],
        "removed_record": lambda: kept(made),
    }  # fmt: skip
