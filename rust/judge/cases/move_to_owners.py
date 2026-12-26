"""move-to-owners: its command line, its config's refusals, and its moves."""

import json
import os

import world
from judge import Case

ME = str(os.getuid())
GOOD = {
    "source": "/judge/data",
    "home_root": "/judge/home",
    "subdir": "from-data",
    "logins": {ME: "alice"},
    "home_mode": "0750",
}
# {name of the case: what of GOOD is otherwise}; None takes the key away.
WRONG = {
    "no source": {"source": None}, "source is a number": {"source": 1}, "source is relative": {"source": "data"},
    "source is the root": {"source": "/"}, "source ends in a slash": {"source": "/judge/data/"}, "source with a newline": {"source": "/a\nb"},
    "source is empty": {"source": ""}, "subdir is a path": {"subdir": "a/b"}, "subdir is a dot file": {"subdir": ".x"},
    "subdir is empty": {"subdir": ""}, "subdir is Korean": {"subdir": "데이터"}, "subdir ends in a newline": {"subdir": "a\n"},
    "mode without its zero": {"home_mode": "750"}, "mode of a sticky directory": {"home_mode": "1777"}, "mode is a number": {"home_mode": 750},
    "mode is no octal": {"home_mode": "0980"}, "mode ends in a newline": {"home_mode": "0750\n"}, "logins is a list": {"logins": []},
    "a login that is a number": {"logins": {ME: "1234"}}, "a login that is null": {"logins": {ME: None}}, "a login that is an int": {"logins": {ME: 5}},
    "a login of a path": {"logins": {ME: "../root"}}, "a login too long": {"logins": {ME: "a" * 33}}, "a login of 32": {"logins": {ME: "a" * 32}},
    "a UID that is a name": {"logins": {"alice": "alice"}}, "a UID below zero": {"logins": {"-1": "alice"}}, "a UID that is empty": {"logins": {"": "alice"}},
    "the second login is wrong": {"logins": {ME: "alice", "2000": "-x"}}, "remove_source is a word": {"remove_source": "yes"},
    "an unknown key": {"colour": 1}, "two unknown keys": {"zeta": 1, "alpha": 2}, "a comment": {"_comment": "why"},
}  # fmt: skip
TEXTS = {
    "empty": "", "a list": "[]", "null": "null", "cut short": '{"source": "/a"', "a comma too many": '{"source": "/a",}',
    "one quote": "{'source': 1}",
}  # fmt: skip


def config(**changes):
    return json.dumps({k: v for k, v in {**GOOD, **changes}.items() if v is not None})


def cases():
    out = []

    def add(name, args, **more):
        out.append(Case(name, "move_to_owners", args, fakes="", **more))

    for name, args in {
        "no words": (), "one word": ("plan",), "three words": ("plan", "a", "b"), "no such action": ("move", "c.json"),
        "help": ("--help",), "an option for the action": ("--plan", "c.json"), "an empty action": ("", "c.json"),
    }.items():  # fmt: skip
        add(name, args)
    add("no config", ("plan", "{dir}/none.json"))
    add("a directory as config", ("plan", "{dir}"))
    for name, text in TEXTS.items():
        add(f"config: {name}", ("plan", "{dir}/c.json"), files={"c.json": text})
    for name, change in WRONG.items():  # the source is nowhere: what is taken has nothing to move
        for action in ("plan", "apply"):
            add(f"{name}, {action}", (action, "{dir}/c.json"), files={"c.json": config(**change)})
    add("from standard input", ("plan", "-"), stdin=config())
    add("nothing on standard input", ("plan", "-"))
    return [*out, *gone(), *trees()]


# The people of the moves below; UID 9000 has a login in the config and no account here.
PASSWD = """root:x:0:0:root:/root:/bin/bash
alice:x:1001:2001::/judge/home/alice:/bin/bash
bob:x:1002:2002::/judge/home/bob:/bin/bash
carol:x:1003:2003::/judge/home/carol:/bin/bash
"""
PEOPLE = {"1001": "alice", "1002": "bob", "1003": "carol", "9000": "guest"}
HOMES = [
    ["/judge/home/alice", "dir", {"uid": 1001, "mode": 0o700}],
    ["/judge/home/bob", "dir", {"uid": 1002, "mode": 0o755}],
]
TOOLS = {"PATH": "/usr/sbin:/usr/bin"}  # for what is run between two steps
SWAP = "rm -rf /judge/data/x && echo another > /judge/data/x && chown 1002 /judge/data/x"


def one(uid=1001, name="x", **more):
    return [f"/judge/data/{name}", "file", {"uid": uid, "text": "x", **more}]


# {name: (the tree, what of the config is otherwise, what host.c does meanwhile)}
TREES = {
    "nothing there": ([], {}, ()),
    "an empty source": ([["/judge/data", "dir", {}], *HOMES], {}, ()),
    "an empty source removed": ([["/judge/data", "dir", {}], *HOMES], {"remove_source": True}, ()),
    "every kind of entry": ([
        *HOMES, one(name="file", mode=0o4755, mtime=1000), one(name="dir/deep/file"), ["/judge/data/dir", "dir", {"uid": 1001, "mode": 0o2770}],
        ["/judge/data/link", "link", {"uid": 1001, "to": "/etc/passwd"}], ["/judge/data/broken", "link", {"uid": 1002, "to": "nowhere"}],
        ["/judge/data/link-to-dir", "link", {"uid": 1002, "to": "/etc"}], ["/judge/data/pipe", "fifo", {"uid": 1001}], ["/judge/data/socket", "socket", {"uid": 1002}],
        ["/judge/data/names", "file", {"uid": 1002, "text": "two"}], ["/judge/data/names-too", "hard", {"to": "/judge/data/names"}],
    ], {}, ()),
    "names nobody expects": ([
        *HOMES, *(one(name=n) for n in ("-rf", " ", "a\nb", "한글 이름", "\udcff\udcfe", "\udce2\udc82", "😀", "힣", "\U0010fffe", "\U0010fffeff", "'\"\\", "x" * 255, ".hidden", "\x1b[31m", "zz")),
    ], {}, ()),
    "whose is whose": ([
        *HOMES, one(0, "of-root"), one(1002, "of-bob"), one(1003, "no-home"), one(4242, "unknown"), one(1001, "of-alice"),
        ["/judge/home/guest", "dir", {"uid": 9000, "gid": 7}], one(9000, "of-guest"),
    ], {"remove_source": True}, ()),
    "all of it moves and the source goes": ([*HOMES, one(), one(1002, "y")], {"remove_source": True}, ()),
    "all of it moves and the source stays": ([*HOMES, one(), one(1002, "y")], {"remove_source": False}, ()),
    "a mode the umask cuts": ([*HOMES, one()], {"home_mode": "0777"}, ()),
    "the destination is there": ([
        *HOMES, one(), one(name="y"), one(name="z"), ["/judge/home/alice/from-data", "dir", {"uid": 1001, "mode": 0o711}],
        ["/judge/home/alice/from-data/x", "file", {"uid": 1001}], ["/judge/home/alice/from-data/y", "link", {"uid": 1001, "to": "nowhere"}],
    ], {"remove_source": True}, ()),
    "a home that is a link": ([one(), ["/judge/other", "dir", {"uid": 1001}], ["/judge/home/alice", "link", {"uid": 1001, "to": "/judge/other"}]], {}, ()),
    "a home that is a file": ([one(), ["/judge/home/alice", "file", {"uid": 1001}]], {}, ()),
    "a home that is another's": ([one(), ["/judge/home/alice", "dir", {"uid": 1002}]], {}, ()),
    "a subdirectory that is a link": ([*HOMES, one(), ["/judge/home/alice/from-data", "link", {"uid": 1001, "to": "/etc"}]], {}, ()),
    "a subdirectory that is a file": ([*HOMES, one(), ["/judge/home/alice/from-data", "file", {"uid": 1001}]], {}, ()),
    "a subdirectory that is another's": ([*HOMES, one(), ["/judge/home/alice/from-data", "dir", {"uid": 0}]], {}, ()),
    "a source that is a link": ([*HOMES, ["/judge/real/x", "file", {"uid": 1001}], ["/judge/data", "link", {"to": "/judge/real"}]], {"remove_source": True}, ()),
    "a source that is a file": ([*HOMES, ["/judge/data", "file", {}]], {"remove_source": True}, ()),
    "a source reached through a link": ([*HOMES, ["/judge/real/data/x", "file", {"uid": 1001}], ["/judge/way", "link", {"to": "/judge/real"}]], {"source": "/judge/way/data"}, ()),
    "no homes at all": ([one()], {"home_root": "/judge/nowhere"}, ()),
    "a source on another filesystem": ([*HOMES, ["/judge/data", "mount", {}], one()], {}, ()),
    "a mount point among the entries": ([*HOMES, one(), one(1003, "z0"), one(name="z"), ["/judge/data/m", "mount", {}], ["/judge/data/m", "dir", {"uid": 1001}]], {"remove_source": True}, ()),
    "a home on another filesystem": ([["/judge/home/alice", "mount", {}], ["/judge/home/alice", "dir", {"uid": 1001}], *HOMES[1:], one(), one(1002, "y")], {}, ()),
    "a thousand entries": ([*HOMES, *(one(1001 + i % 3, f"n{i * 7919 % 1000}") for i in range(1000))], {}, ()),
    # What a person, or the disk, does between two steps.
    "the entry changes hands before its rename": ([*HOMES, one(), one(name="y")], {}, ["at rename x 1 run " + SWAP]),
    "the new name is made before the rename": ([*HOMES, one(), one(name="y")], {"remove_source": True}, ["at rename x 1 run for d in /judge/home/alice/*/; do echo theirs > ${d}x; done"]),
    "the entry goes before its rename": ([*HOMES, one(), one(name="y")], {"remove_source": True}, ["at rename x 1 run rm /judge/data/x"]),
    "the entry goes before it is held": ([*HOMES, one(), one(name="y")], {}, ["at open x 1 run rm /judge/data/x"]),
    "the entry is another's when it is held": ([*HOMES, one(), one(name="y")], {}, ["at open x 1 run " + SWAP]),
    "a link comes where the subdirectory is made": ([*HOMES, one()], {}, ["at mkdir from-data 1 run ln -s /etc /judge/home/alice/from-data"]),
    "a link comes for the subdirectory just made": ([*HOMES, one()], {}, ["at list from-data 1 run rmdir /judge/home/alice/from-data; ln -s /etc /judge/home/alice/from-data"]),
    "a link to their own comes for the subdirectory there": ([*HOMES, one(), ["/judge/home/alice/from-data", "dir", {"uid": 1001}], ["/judge/other", "dir", {"uid": 1001}]], {}, ["at list from-data 1 run rmdir /judge/home/alice/from-data; ln -s /judge/other /judge/home/alice/from-data"]),
    "another's directory comes for the subdirectory just made": ([*HOMES, one(), ["/judge/other", "dir", {"uid": 1002, "mode": 0o711}], ["/judge/other/theirs", "file", {"uid": 1002}]], {}, ["at list from-data 1 run rmdir /judge/home/alice/from-data; mv /judge/other /judge/home/alice/from-data"]),
    "another's empty one comes for the subdirectory just made": ([*HOMES, one(), ["/judge/other", "dir", {"uid": 1002, "mode": 0o711}]], {}, ["at list from-data 1 run rmdir /judge/home/alice/from-data; mv /judge/other /judge/home/alice/from-data"]),
    "a full one of root's comes for the subdirectory just made": ([*HOMES, one(), ["/judge/other", "dir", {"uid": 0, "mode": 0o700}], ["/judge/other/roots", "file", {"uid": 0}]], {}, ["at list from-data 1 run rmdir /judge/home/alice/from-data; mv /judge/other /judge/home/alice/from-data"]),
    "the home becomes a link": ([*HOMES, one()], {}, ["at list alice 1 run mv /judge/home/alice /judge/home/old; ln -s /etc /judge/home/alice"]),
    "the home becomes another's": ([*HOMES, one()], {}, ["at list alice 1 run chown 1002 /judge/home/alice"]),
    "a rename that fails": ([*HOMES, one(), one(name="y")], {"remove_source": True}, ["at rename x 1 errno 5"]),
    "a full disk": ([*HOMES, one(), one(1002, "y")], {}, ["at mkdir from-data 1 errno 28"]),
    "an entry nobody can look at": ([*HOMES, one(), one(name="dead")], {"remove_source": True}, ["at stat dead 1 errno 107"]),
}  # fmt: skip


# What of the config is on a file server that is gone (world.py, dead).
GONE = {"the source": {"source": "/dead/data"}, "the homes": {"home_root": "/dead/home"}, "both": {"source": "/dead/data", "home_root": "/gone/home"}}  # fmt: skip


def gone():
    """Nothing is looked at there: a run says which server it is."""
    for name, changes in GONE.items():
        spec = {"ids": "range", "root": True, "etc": {"passwd": PASSWD}, "tree": [*HOMES, one()], "dead": ["/dead", "/gone"]}  # fmt: skip
        files = world.files(spec, **{"c.json": config(**{"logins": PEOPLE, **changes})})
        for action in ("plan", "apply"):
            yield Case(f"{name} on a server that is gone, {action}", "move_to_owners", (action, "{dir}/c.json"), files=files, fakes="",
                       through=world.THROUGH, env={**TOOLS, "JUDGE_PACE": "10"})  # fmt: skip


def trees():
    """A plan, then the moves, of each tree, on a host of its own."""
    for name, (tree, changes, meanwhile) in TREES.items():
        for action in ("plan", "apply"):
            if action == "plan" and meanwhile and "dead" not in name + str(meanwhile):
                continue
            spec = {"ids": "range", "root": True, "etc": {"passwd": PASSWD}, "tree": tree}
            files = world.files(spec, **{"c.json": config(**{"logins": PEOPLE, **changes})})
            host = (
                [
                    "\t".join(line.split(" ", 5 if " run " in line else -1))
                    for line in ("?chown real", *meanwhile)
                ]
                if meanwhile
                else None
            )
            yield Case(f"{name}, {action}", "move_to_owners", (action, "{dir}/c.json"), files=files, fakes="",
                       through=world.THROUGH, host=host, env=TOOLS if host else {})  # fmt: skip


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ("move_to_owners", 'r"/.*[^/]"', 'r"/.*"'),
    ("move_to_owners", 'r"0[0-7]{3}"', 'r"[0-7]{3,4}"'),
    ("move_to_owners", "if len(argv) != 2 or argv[0] not in commands:", "if len(argv) < 2 or argv[0] not in commands:"),
    ("move_to_owners", "if blockdev.device_number(source) != blockdev.device_number(home_root):", "if False:"),
    ("move_to_owners", "        if login is None:\n            out[\"kept\"]", "        if login is None:\n            out[\"blocked\"]"),
    ("move_to_owners", "if not _own_dir(home, uid) or", "if"),
    ("move_to_owners", "or _own_dir(sub, uid) is False or", "or"),
    ("move_to_owners", " or os.path.lexists(to):", ":"),
    ("move_to_owners", "os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC", "os.O_DIRECTORY | os.O_CLOEXEC"),
    ("move_to_owners", "        if os.fstat(home).st_uid != uid:\n            return False\n", ""),
    ("files", "        os.fchmod(fd, mode)\n", ""),
    ("files", "if os.fstat(fd).st_uid != os.geteuid() or os.listdir(fd):", "if os.listdir(fd):"),
    ("files", "if os.fstat(fd).st_uid != os.geteuid() or os.listdir(fd):", "if os.fstat(fd).st_uid != os.geteuid():"),
    ("move_to_owners", "uid, _group(uid), mode, dir_fd=home", "uid, 0, mode, dir_fd=home"),
    ("move_to_owners", "return rename_seen(name, name, seen, src_dir_fd=source_fd, dst_dir_fd=sub)", "return not os.rename(name, name, src_dir_fd=source_fd, dst_dir_fd=sub)"),
    ("move_to_owners", "if seen.st_uid != uid or _there(name, sub):", "if _there(name, sub):"),
    ("move_to_owners", 'elif os.path.lexists(move["path"]):', "else:"),
    ("move_to_owners", 'if cfg.get("remove_source") and', "if"),
    ("move_to_owners", '"blocked": sorted(blocked)', '"blocked": blocked'),
    ("files", "        rename_new(dst, src, dst_dir_fd, src_dir_fd)\n    except", "        pass\n    except"),
    ("files", "    rename_new(src, dst, src_dir_fd, dst_dir_fd)\n    st", "    os.rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)\n    st"),
]  # fmt: skip
