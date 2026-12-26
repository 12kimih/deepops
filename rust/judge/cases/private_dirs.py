"""login-private-dirs: the way back as the command has it, and the moves and the switch that a
maintenance window calls (through crates/ct-storage/judge/driver.py)."""

import json

import world
from judge import Case

PASSWD = """root:x:0:0:root:/root:/bin/bash
daemon:x:2:2::/:/usr/sbin/nologin
alice:x:1001:2001::/home/alice:/bin/bash
bob:x:1002:2002::/home/bob:/bin/zsh
carol:x:1003:2003::/home/carol:/sbin/nologin
dave:x:1004:2004::/home/dave:/bin/false
svc:x:22078:22078::/:/bin/bash
Ab.c-d_1:x:1005:2005::/home/abc:/bin/bash
nobody:x:65534:65534::/:/bin/bash
"""
GROUP = "root:x:0:\nalice:x:2001:\nlab:x:3000:bob,alice\n"
SITE = json.dumps({"service_uids": [22078, "22079"]})
BOTH = ["/tmp", "/var/tmp"]
# Which descriptor a lent directory has.
DESCRIPTOR = (r"(?<=/proc/self/fd/)\d+", "N", "each opens what it needs in its own order")
TOOLS = {
    "PATH": "/usr/sbin:/usr/bin"
}  # the host's own, which copy between filesystems and run between two steps
PARENTS = [["/tmp-inst", "dir", {"uid": 0, "mode": 0}], ["/var/tmp-inst", "dir", {"uid": 0, "mode": 0}]]
# The instances on a filesystem of their own.
APART = [["/tmp-inst", "mount", {}], ["/tmp-inst", "dir", {"mode": 0}]]
NESTED = "/tmp/enroot-data"


def one(name, uid=1001, kind="file", **more):
    return [
        name,
        kind,
        {
            "uid": uid,
            "gid": uid + 1000,
            **({"text": name} if kind == "file" and "size" not in more else {}),
            **more,
        },
    ]


def swap(name, uid=1002):
    return f"rm -rf {name}; echo another > {name}; chown {uid} {name}"


HOLDER = one(NESTED, 0, "dir", mode=0o1777)
ONE = {"paths": ["/tmp"], "logins": ["alice"]}
OWN = one("/tmp-inst/alice", 1001, "dir", mode=0o700)
# {name: (tree, paths, excluded, nested, what host.c does)}
MIGRATED = {
    "nothing there": ([], BOTH, [], [], ()),
    "whose is whose": ([
        *(one(f"/tmp/of-{uid}", uid) for uid in (0, 2, 999, 1001, 1002, 1003, 1004, 1005, 4242, 22078, 22079, 60000, 60001)), one("/tmp/of-nobody", 65534, gid=1), one("/var/tmp/work/deep/x"), one("/var/tmp/work", 1001, "dir"),
    ], BOTH, ["bob"], [], ()),
    "every kind of entry": ([
        one("/tmp/file", mode=0o6755), one("/tmp/link", kind="link", to="/etc/passwd"), one("/tmp/pipe", kind="fifo"), one("/tmp/socket", kind="socket"), one("/tmp/dir/x", 1002),
        one("/tmp/dir", kind="dir", mode=0o2750), one("/tmp/a"), one("/tmp/a2", kind="hard", to="/tmp/a"), one("/tmp/a3", kind="hard", to="/tmp/a"),
    ], BOTH, [], [], ()),
    "names nobody expects": ([one(f"/tmp/{n}") for n in ("-rf", " ", "a\nb", "한글", "\udcff", "😀", "힣", "y" * 255, ".X11-unix", "\x1b[2J", "*")], ["/tmp"], [], [], ()),
    "the instance is there": ([
        OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/broken", kind="link", to="nowhere"), one("/tmp/x"), one("/tmp/broken"), one("/tmp/y"),
    ], ["/tmp"], [], [], ()),
    "the instance is a file": ([one("/tmp-inst/alice"), one("/tmp/x"), one("/tmp/y", 1002)], ["/tmp"], [], [], ()),
    "the instance is a link of root's": ([one("/tmp-inst/alice", 0, "link", to="/srv/alice"), one("/srv/alice", kind="dir"), one("/tmp/x")], ["/tmp"], [], [], ()),
    "the shared directory's own mode": ([one("/tmp", 0, "dir", mode=0o1770), one("/tmp/x")], ["/tmp"], [], [], ()),
    "a path with a slash behind": ([one("/tmp/x"), HOLDER, one(f"{NESTED}/user-1001")], ["/tmp/"], [], [NESTED + "/"], ()),
    "each person's in one directory": ([
        HOLDER, one(f"{NESTED}/user-1001/image/x"), one(f"{NESTED}/user-1001", kind="dir", mode=0o700), one(f"{NESTED}/user-1002", 1002), one(f"{NESTED}/user-0", 0), one(f"{NESTED}/user-1003", 1003),
        one("/tmp/enroot-data-not", 1001), one("/var/tmp/x", 1002),
    ], BOTH, [], [NESTED], ()),
    "each person's in a directory a person owns": ([one(NESTED, 1002, "dir", mode=0o777), one(f"{NESTED}/a"), one(f"{NESTED}/b", 1002)], ["/tmp"], [], [NESTED], ()),
    "each person's, no directory": ([one(NESTED, 1001), one("/tmp/x")], ["/tmp"], [], [NESTED], ()),
    "each person's, a link": ([one(NESTED, 1001, "link", to="/etc"), one("/tmp/x")], ["/tmp"], [], [NESTED], ()),
    "each person's, not there": ([one("/tmp/x")], ["/tmp"], [], [NESTED, "/tmp/other"], ()),
    "each person's, the instance has a link there": ([HOLDER, one(f"{NESTED}/a"), OWN, one("/tmp-inst/alice/enroot-data", kind="link", to="/etc")], ["/tmp"], [], [NESTED], ()),
    "each person's, the instance's is theirs": ([HOLDER, one(f"{NESTED}/a"), OWN, one("/tmp-inst/alice/enroot-data", kind="dir")], ["/tmp"], [], [NESTED], ()),
    "each person's, the name is taken": ([HOLDER, one(f"{NESTED}/a"), one(f"{NESTED}/b"), OWN, one("/tmp-inst/alice/enroot-data", 0, "dir"), one("/tmp-inst/alice/enroot-data/a")], ["/tmp"], [], [NESTED], ()),
    "each person's in two": ([HOLDER, one(f"{NESTED}/a"), one("/var/tmp/z", 0, "dir"), one("/var/tmp/z/a"), one("/tmp/b", 0, "dir"), one("/tmp/b/c", 1002)], BOTH, [], ["/var/tmp/z", NESTED, "/tmp/b", NESTED], ()),
    "nested elsewhere": ([one("/tmp/x")], ["/tmp"], [], ["/home/x"], ()),
    "nested too deep": ([one("/tmp/x")], BOTH, [], ["/tmp/a/b"], ()),
    "nested is relative": ([one("/tmp/x")], BOTH, [], ["tmp/a"], ()),
    "nested is the directory": ([one("/tmp/x")], BOTH, [], ["/tmp"], ()),
    "no parent": ([one("/tmp/x"), ["/nowhere/tmp", "dir", {}]], ["/tmp", "/nowhere/tmp"], [], [], ()),
    "no shared directory": ([one("/tmp/x"), ["/nowhere/tmp-inst", "dir", {"mode": 0}]], ["/tmp", "/nowhere/tmp"], [], [], ()),
    "a parent of another mode": ([one("/tmp/x"), one("/tmp-inst", 0, "dir", mode=0o755)], ["/tmp"], [], [], ()),
    "a parent of another's": ([one("/tmp/x"), one("/tmp-inst", 1001, "dir", mode=0)], ["/tmp"], [], [], ()),
    "a parent that is a link": ([one("/tmp/x"), ["/s", "dir", {}], ["/s/tmp-inst", "link", {"to": "/tmp-inst"}], ["/s/tmp", "dir", {}]], ["/s/tmp"], [], [], ()),
    "a parent that is a file": ([["/s/tmp", "dir", {}], ["/s/tmp-inst", "file", {"mode": 0}]], ["/s/tmp"], [], [], ()),
    "a parent on another filesystem": ([one("/s/tmp/x"), ["/s/tmp-inst", "mount", {}], ["/s/tmp-inst", "dir", {"mode": 0}]], ["/s/tmp"], [], [], ()),
    "a mount point among the entries": ([one("/tmp/m", kind="mount"), one("/tmp/a"), one("/tmp/z")], ["/tmp"], [], [], ()),
    "no paths": ([one("/tmp/x")], [], [], [], ()),
    # What a person, or the disk, does between two steps.
    "an entry changes hands before its rename": ([one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at rename x 1 run " + swap("/tmp/x")]),
    "an entry changes hands before it is held": ([one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at open x 1 run " + swap("/tmp/x")]),
    "an entry goes before it is held": ([one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at open x 1 run rm /tmp/x"]),
    "an entry goes before its rename": ([one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at rename x 1 run rm /tmp/x"]),
    "an entry nobody can hold": ([one("/tmp/dead"), one("/tmp/y")], ["/tmp"], [], [], ["at open dead 1 errno 107", "at open dead 1 errno 107"]),
    "an entry that cannot be held once": ([one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at open x 1 errno 5"]),
    "a rename that fails": ([one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at rename x 1 errno 28"]),
    "no room for an instance": ([one("/tmp/x"), one("/tmp/y"), one("/tmp/z", 1002)], ["/tmp"], [], [], ["at mkdir alice 1 errno 28"]),
    "a nested entry changes hands": ([HOLDER, one(f"{NESTED}/x"), one(f"{NESTED}/y")], ["/tmp"], [], [NESTED], ["at rename x 1 run " + swap(f"{NESTED}/x")]),
    "a nested entry goes": ([HOLDER, one(f"{NESTED}/x"), one(f"{NESTED}/y")], ["/tmp"], [], [NESTED], ["at rename x 1 run " + f"rm {NESTED}/x"]),
    "a link comes for the instance's directory": ([HOLDER, one(f"{NESTED}/x"), OWN], ["/tmp"], [], [NESTED], ["at mkdir enroot-data 1 run ln -s /etc /tmp-inst/alice/enroot-data"]),
    # Into another filesystem, as from a /tmp in memory: the entries are copied by their owners.
    "apart: every kind of entry": ([
        *APART, one("/tmp/file", mode=0o6755), one("/tmp/link", kind="link", to="/root/secret"), one("/tmp/pipe", kind="fifo"), one("/tmp/socket", kind="socket"), one("/root/secret", 0, mode=0o600),
        one("/tmp/dir/link", kind="link", to="/root/secret"), one("/tmp/dir/deep/x", mode=0o600), one("/tmp/dir/deep", kind="dir", mode=0o700), one("/tmp/dir/again", kind="hard", to="/tmp/dir/deep/x"), one("/tmp/dir/pipe", kind="fifo"),
        one("/tmp/dir", kind="dir", mode=0o2750), one("/tmp/bobs", 1002, mode=0o600), one("/tmp/roots", 0), one("/tmp/empty", kind="dir", mode=0o700),
    ], ["/tmp"], [], [], ()),
    "apart: sockets in directories": ([
        *APART, one("/tmp/tmux-1001/default", kind="socket"), one("/tmp/tmux-1001", kind="dir", mode=0o700), one("/tmp/ssh/in/agent", kind="socket"), one("/tmp/ssh/in", kind="dir", mode=0o700), one("/tmp/ssh", kind="dir", mode=0o700), one("/tmp/a"),
    ], ["/tmp"], [], [], ()),
    "apart: names nobody expects": ([*APART, *(one(f"/tmp/{n}") for n in ("-rf", "a\nb", "\udcff", "한글", "x" * 255, "*")), one("/tmp/-d/\udcfe"), one("/tmp/-d", kind="dir"), one("/tmp/\udcfd/x"), one("/tmp/\udcfd", kind="dir")], ["/tmp"], [], [], ()),
    "apart: another's file in a directory": ([*APART, one("/tmp/d/a"), one("/tmp/d/private", 1002, mode=0o600), one("/tmp/d", kind="dir", mode=0o777), one("/tmp/e/readable", 1002), one("/tmp/e", kind="dir", mode=0o777), one("/tmp/z")], ["/tmp"], [], [], ()),
    "apart: a directory its owner cannot read": ([*APART, one("/tmp/d/a"), one("/tmp/d", kind="dir", mode=0)], ["/tmp"], [], [], ()),
    "apart: no room": ([["/tmp-inst", "mount", {"size": 1 << 20}], ["/tmp-inst", "dir", {"mode": 0}], one("/tmp/big", size=3 << 20), one("/tmp/d/big", size=3 << 20), one("/tmp/d", kind="dir"), one("/tmp/x")], ["/tmp"], [], [], ()),
    "apart: each person's in one directory": ([*APART, HOLDER, one(f"{NESTED}/user-1001/x"), one(f"{NESTED}/user-1001", kind="dir", mode=0o700), one(f"{NESTED}/user-1002", 1002), one(f"{NESTED}/s", kind="socket")], ["/tmp"], [], [NESTED], ()),
    "apart: the name is taken": ([*APART, OWN, one("/tmp-inst/alice/x"), one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ()),
    "apart: changes hands before the copy": ([*APART, one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at mkdir *.moving 1 run " + swap("/tmp/x")]),
    "apart: goes before the copy": ([*APART, one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at mkdir *.moving 1 run rm /tmp/x"]),
    "apart: a link comes for a directory": ([*APART, one("/tmp/d", kind="dir"), one("/tmp/y")], ["/tmp"], [], [], ["at rename d 1 run rmdir /tmp/d; ln -s /etc /tmp/d"]),
    "apart: another directory comes": ([*APART, one("/tmp/d", kind="dir"), one("/tmp/y")], ["/tmp"], [], [], ["at rename d 1 run rmdir /tmp/d; mkdir /tmp/d; chown 1002 /tmp/d; echo > /tmp/d/theirs"]),
    "apart: the name is made meanwhile": ([*APART, OWN, one("/tmp/d/x"), one("/tmp/d", kind="dir"), one("/tmp/y")], ["/tmp"], [], [], ["at mkdir d 1 run ln -s /etc /tmp-inst/alice/d", "at rename y 2 run echo > /tmp-inst/alice/y"]),
    "the instance has the name by then": ([OWN, one("/tmp/x"), one("/tmp/y")], ["/tmp"], [], [], ["at rename x 1 run echo theirs > /tmp-inst/alice/x"]),
    "apart: a group not the owner's": ([*APART, one("/tmp/g/x", gid=5000), one("/tmp/g", kind="dir", gid=5000, mode=0o2770), one("/tmp/f", gid=5000)], ["/tmp"], [], [], ()),
    "the shared directory is a link": ([["/s/real", "dir", {"mode": 0o1777}], one("/s/real/x"), ["/s/tmp", "link", {"to": "real"}], ["/s/tmp-inst", "dir", {"mode": 0}]], ["/s/tmp"], [], [], ()),
}  # fmt: skip

NAMESPACE = """[ "$2" = umount ] || exit 9; exec /usr/bin/nsenter "$@" """
# {name: (tree, config, spec beside it, what host.c does)}: the command's plan and apply
GIVEN = {
    "nothing to give back": ([], {"paths": BOTH, "logins": ["alice", "bob"]}, {}, ()),
    "no logins": ([OWN, one("/tmp-inst/alice/x")], {"paths": BOTH, "logins": []}, {}, ()),
    "everything back": ([
        OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/d/e"), one("/tmp-inst/alice/link", kind="link", to="/etc"), one("/var/tmp-inst/alice", kind="dir"), one("/var/tmp-inst/alice/v", 1002), one("/tmp-inst/bob", 1002, "dir"),
        one("/tmp-inst/bob/keeps", 1002),
    ], {"paths": BOTH, "logins": ["alice"]}, {}, ()),
    "names taken": ([
        OWN, one("/tmp-inst/alice/x"), one("/tmp/x", 1002), one("/tmp-inst/alice/y"), one("/tmp/y"), one("/tmp/y.private"), one("/tmp/y.private.2"), one("/tmp-inst/alice/z"), one("/tmp/z", kind="link", to="/etc"),
    ], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "directories of both": ([
        OWN, one("/tmp-inst/alice/d/both"), one("/tmp-inst/alice/d", kind="dir"), one("/tmp-inst/alice/d/e/deep"), one("/tmp-inst/alice/d/e", kind="dir"), one("/tmp/d/both"), one("/tmp/d", kind="dir", mode=0o700),
        one("/tmp/d/e/other"), one("/tmp/d/e", kind="dir"), one("/tmp-inst/alice/f/x"), one("/tmp-inst/alice/f", kind="dir"), one("/tmp/f", 1002, "dir"), one("/tmp-inst/alice/g", kind="dir"), one("/tmp/g"),
    ], {"paths": ["/tmp/"], "logins": ["alice"]}, {}, ()),
    "a link in the shared directory": ([OWN, one("/tmp-inst/alice/d/x"), one("/tmp-inst/alice/d", kind="dir"), one("/tmp/d", kind="link", to="/etc")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "names nobody expects": ([OWN, *(one(f"/tmp-inst/alice/{n}") for n in ("-rf", "a\nb", "\udcff", "한글", "x" * 255)), one("/tmp/-rf", 0)], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "a name too long beside another": ([OWN, one("/tmp-inst/alice/" + "x" * 255), one("/tmp-inst/alice/y"), one("/tmp/" + "x" * 255, 0)], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "an instance that is a link": ([one("/tmp-inst/alice", kind="link", to="/srv"), one("/srv/x")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "an instance that is a file": ([one("/tmp-inst/alice")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "an entry on another filesystem": ([OWN, one("/tmp-inst/alice/m", kind="mount"), one("/tmp-inst/alice/a")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "a rename that fails once": ([OWN, one("/tmp-inst/alice/x")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ["at rename x 1 errno 5"]),
    "a rename that fails": ([OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/y")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ["at rename x 1 errno 5", "at rename x 1 errno 5"]),
    "an entry goes": ([OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/y")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ["at rename x 1 run rm /tmp-inst/alice/x"]),
    "written meanwhile": ([OWN, one("/tmp-inst/alice/x")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ["at rename x 1 run echo late > /tmp-inst/alice/a-late"]),
    "a directory taken for a link": ([OWN, one("/tmp-inst/alice/d", kind="dir"), one("/tmp-inst/alice/d/x"), one("/tmp/d", kind="dir")], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ["at list d 2 run rmdir /tmp/d; ln -s /etc /tmp/d"]),
    "another directory comes for one of both, shared": ([OWN, one("/tmp-inst/alice/d", kind="dir"), one("/tmp-inst/alice/d/x"), one("/tmp/d", kind="dir"), one("/srv/theirs", 1002, "dir"), one("/srv/theirs/y", 1002)], ONE, {}, ["at list d 2 run rmdir /tmp/d; mv /srv/theirs /tmp/d"]),
    "another directory comes for one of both, private": ([OWN, one("/tmp-inst/alice/d", kind="dir"), one("/tmp-inst/alice/d/x"), one("/tmp/d", kind="dir"), one("/srv/theirs", 1002, "dir"), one("/srv/theirs/y", 1002)], ONE, {}, ["at list d 1 run rm -r /tmp-inst/alice/d; mv /srv/theirs /tmp-inst/alice/d"]),
    "apart: another directory comes for the one made": ([*APART, OWN, one("/tmp-inst/alice/d/x"), one("/tmp-inst/alice/d", kind="dir"), one("/tmp/theirs", 1002, "dir"), one("/tmp/theirs/y", 1002)], ONE, {}, ["at list d 2 run rmdir /tmp/d; mv /tmp/theirs /tmp/d"]),
    "a name made meanwhile": ([OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/y")], ONE, {}, ["at rename x 1 run echo another > /tmp/x", "at rename x.private 1 run ln -s /etc /tmp/x.private"]),
    "apart: everything": ([*APART, OWN, one("/tmp-inst/alice/x", mode=0o600), one("/tmp-inst/alice/d/e"), one("/tmp-inst/alice/d", kind="dir"), one("/tmp-inst/alice/s", kind="socket"), one("/tmp-inst/alice/l", kind="link", to="/etc"), one("/tmp/x", 1002)], ONE, {}, ()),
    "apart: directories of both": ([*APART, OWN, one("/tmp-inst/alice/d/both"), one("/tmp-inst/alice/d/own/x"), one("/tmp-inst/alice/d/own", kind="dir"), one("/tmp-inst/alice/d", kind="dir"), one("/tmp/d/both"), one("/tmp/d", kind="dir")], ONE, {}, ()),
    "apart: no account of the number": ([*APART, OWN, one("/tmp-inst/alice/a"), one("/tmp-inst/alice/b", 4242, mode=0o600), one("/tmp-inst/alice/c/d", 4242), one("/tmp-inst/alice/c", 4242, "dir"), one("/tmp-inst/alice/r", 0, mode=0o600), one("/tmp-inst/alice/z")], ONE, {}, ()),
    "apart: a name made meanwhile": ([*APART, OWN, one("/tmp-inst/alice/x", mode=0o600), one("/tmp-inst/alice/y/z", mode=0o600), one("/tmp-inst/alice/y", kind="dir")], ONE, {}, ["at rename x 2 run echo another > /tmp/x; chmod 666 /tmp/x", "at mkdir y 1 run ln -s /srv /tmp/y"]),
    "apart: changes hands": ([*APART, OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/y")], ONE, {}, ["at mkdir *.moving 1 run " + swap("/tmp-inst/alice/x")]),
    "apart: who copies": ([*APART, OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/d", kind="dir"), one("/tmp-inst/alice/r", 0), ["/run/who", "file", {"mode": 0o666, "text": ""}]], ONE, {"programs": {t: f'echo "{t} $(id -u) $(id -g) $(id -G) $PWD" >> /run/who; exec /usr/bin/{t} "$@" ' for t in ("cp", "find")}}, ()),
    "apart: from a directory of root's": ([*APART, OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/d/e"), one("/tmp-inst/alice/d", kind="dir"), ["/root/in", "dir", {"mode": 0o700}]], ONE, {"cwd": "/root/in"}, ()),
    "apart: no program to change account": ([*APART, OWN, one("/tmp-inst/alice/x")], ONE, {"programs": {"setpriv": "exit 3"}}, ()),
    "apart: a copy that says two lines": ([*APART, OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/alice/d", kind="dir")], ONE, {"programs": {"cp": 'echo first >&2; echo "  the last  " >&2; exit 1'}}, ()),
    "apart: a copy that says nothing": ([*APART, OWN, one("/tmp-inst/alice/r", 0)], ONE, {"programs": {"cp": "exit 1"}}, ()),
    "no parent": ([], {"paths": ["/nowhere"], "logins": ["alice"]}, {}, ()),
    "a parent of another mode": ([one("/tmp-inst", 0, "dir", mode=0o700), OWN], {"paths": ["/tmp"], "logins": ["alice"]}, {}, ()),
    "open logins see the shared one again": ([OWN, one("/tmp-inst/alice/x"), one("/tmp-inst/bob", 1002, "dir")], {"paths": ["/tmp"], "logins": ["alice", "bob"]}, {
        "processes": [{"private": {"/tmp": "/tmp-inst/alice"}, "uid": 1001}, {"private": {"/tmp": "/tmp-inst/bob"}, "uid": 1002}, {"private": {"/tmp": "/tmp-inst/alice"}, "uid": 1001}, {"uid": 1001}],
        "programs": {"nsenter": NAMESPACE},
    }, ()),
    "an instance that stays on": ([OWN, one("/tmp-inst/alice/x")], {"paths": ["/tmp"], "logins": ["alice"]}, {
        "processes": [{"private": {"/tmp": "/tmp-inst/alice"}, "uid": 1001}], "programs": {"nsenter": "echo '  no permission  ' >&2; exit 32"},
    }, ()),
    "an instance that stays on in silence": ([OWN, one("/tmp-inst/alice/x")], {"paths": ["/tmp"], "logins": ["alice"]}, {
        "processes": [{"private": {"/tmp": "/tmp-inst/alice"}, "uid": 1001}], "programs": {"nsenter": "exit 7"},
    }, ()),
    "a separate filesystem for /var": ([
        ["/var", "mount", {}], ["/var/tmp", "dir", {"uid": 0, "mode": 0o1777}], PARENTS[1], one("/var/tmp-inst/alice", kind="dir"), one("/var/tmp-inst/alice/x"),
    ], {"paths": BOTH, "logins": ["alice"]}, {"processes": [{"private": {"/var/tmp": "/var/tmp-inst/alice"}, "uid": 1001, "more": 2}], "programs": {"nsenter": NAMESPACE}}, ()),
    "no nsenter here": ([OWN, one("/tmp-inst/alice/x")], {"paths": ["/tmp"], "logins": ["alice"]}, {"processes": [{"private": {"/tmp": "/tmp-inst/alice"}, "uid": 1001}]}, ()),
}  # fmt: skip
TEXTS = {
    "no paths": '{"logins": []}', "logins is a text": '{"paths": [], "logins": "alice"}', "an unknown key": '{"paths": [], "logins": [], "x": 1}',
    "no JSON": "{", "a list": "[]", "empty": "",
}  # fmt: skip
SWITCH = {
    "written": ("activate", ["/etc/x.conf", "a\nb\n"], []), "written already": ("activate", ["/etc/x.conf", "a"], [["/etc/x.conf", "file", {"text": "a", "mtime": 1000}]]),
    "changed": ("activate", ["/etc/x.conf", "한글\n"], [["/etc/x.conf", "file", {"text": "a", "mode": 0o600}]]), "nowhere to write": ("activate", ["/nowhere/x.conf", "a"], []),
    "a directory in its place": ("activate", ["/etc/x.conf", "a"], [["/etc/x.conf", "dir", {}]]), "taken back": ("deactivate", ["/etc/x.conf"], [["/etc/x.conf", "file", {}]]),
    "nothing to take back": ("deactivate", ["/etc/x.conf"], []), "a directory to take back": ("deactivate", ["/etc/x.conf"], [["/etc/x.conf", "dir", {}]]),
    "is on": ("active", ["/etc/x.conf"], [["/etc/x.conf", "file", {}]]), "is off": ("active", ["/etc/x.conf"], []), "is a directory": ("active", ["/etc"], []), "is a link": ("active", ["/l"], [["/l", "link", {"to": "/etc/hosts"}]]),
    **{f"stack {n}": ("in_login_stack", ["/s"], [["/s", "file", {"text": t}]]) for n, t in enumerate((
        "", "session required pam_namespace.so\n", "# pam_namespace.so\n", "session x # pam_namespace.so", "a\nsession [a=b] pam_namespace.so debug # x\n", "pam_namespace_so"))},
    "no stack": ("in_login_stack", ["/s"], []),
}  # fmt: skip
LOGINS = [
    "alice", "a.b", "Ab", "1ab", "_x", "a-", "a$", "", " ", "a b", "-x", ".x", "1234", "1_000", "1__0", "_1", "1_", "0x1f", "0X1F", "0x", "0xg", "0b101", "0b2", "0B1", "1e3", "a" * 32, "a" * 33, "한글", "a\n", "a/b", "٣", "²", "0", "00", "0_0", "nan", "1.5", "5.", "--", "..",
    None, True, False, 5, -5, 1.5, 1e16, [], ["a"], {}, {"a": 1}, 12345678901234567890123,
]  # fmt: skip


def host(lines):
    """The lines of host.c's settings, its words apart by a tab; None where nothing is made up."""
    whole = ("?chown real", *lines) if lines else ()
    return ["\t".join(line.split(" ", 5 if " run " in line else -1)) for line in whole] or None


def cases():
    out = []

    def add(name, args, tree=(), spec=None, lines=(), **more):
        whole = {
            "ids": "range",
            "root": True,
            "etc": {"passwd": PASSWD, "group": GROUP},
            "tree": [*PARENTS, *tree],
            **(spec or {}),
        }
        files = world.files(whole, **{"site.json": SITE, **more.pop("files", {})})
        out.append(Case(name, "private_dirs", args, files=files, fakes="", through=world.THROUGH, host=host(lines), masks=[DESCRIPTOR],
                        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json", **TOOLS}, **more))  # fmt: skip

    for name, args in {
        "no words": (),
        "one word": ("plan",),
        "no such action": ("x", "y"),
        "three": ("plan", "a", "b"),
        "help": ("-h",),
    }.items():
        out.append(Case(name, "private_dirs", args, fakes=""))
    out.append(Case("no config", "private_dirs", ("plan", "{dir}/none"), fakes=""))
    out.append(
        Case(
            "from standard input",
            "private_dirs",
            ("plan", "-"),
            fakes="",
            stdin='{"paths": ["/nowhere"], "logins": ["a"]}',
        )
    )
    for name, text in TEXTS.items():
        out.append(
            Case(
                f"config: {name}", "private_dirs", ("apply", "{dir}/c.json"), fakes="", files={"c.json": text}
            )
        )
    for name, (tree, paths, excluded, nested, lines) in MIGRATED.items():
        add(
            f"moved: {name}",
            ("migrate", json.dumps([paths, excluded, nested])),
            tree,
            None,
            lines,
            driver="ct-storage",
        )
    for name, (tree, config, spec, lines) in GIVEN.items():
        for action in ("plan", "apply") if not lines else ("apply",):
            add(
                f"given back: {name}, {action}",
                (action, "{dir}/c.json"),
                tree,
                spec,
                lines,
                files={"c.json": json.dumps(config)},
            )
    out.append(Case("logins", "logins", ("problem_each", json.dumps(LOGINS)), fakes="", driver="ct-storage"))
    for name, (function, given, tree) in SWITCH.items():
        add(f"switch: {name}", (function, json.dumps(given)), tree, driver="ct-storage")
    return out


BREAKS = [
    ("private_dirs", "(have.st_uid, stat.S_IMODE(have.st_mode)) != tuple(\n            owned or PARENT\n        )", "have.st_uid != 0"),
    ("private_dirs", "if uid < first or (last is not None and uid > last) or uid in service_uids():", "if uid < first or (last is not None and uid > last):"),
    ("private_dirs", "if account.pw_shell in NO_LOGIN or account.pw_name in excluded:", "if account.pw_name in excluded:"),
    ("private_dirs", "like.st_gid, stat.S_IMODE(like.st_mode)))", "like.st_gid))"),
    ("private_dirs", "        except FileNotFoundError:  # gone since the listing\n            return\n", "        except FileNotFoundError:\n            pass\n"),
    ("private_dirs", "if os.fstat(dst).st_uid != made.st_uid:", "if False:"),
    ("private_dirs", "return rename_seen(name, to, seen, src_dir_fd=source, dst_dir_fd=target)", "return not os.rename(name, to, src_dir_fd=source, dst_dir_fd=target)"),
    ("private_dirs", "        rename_new(name, to, source, target)\n    except FileExistsError:", "        os.rename(name, to, src_dir_fd=source, dst_dir_fd=target)\n    except FileExistsError:"),
    ("private_dirs", '        rename_new("entry", to, new, target)', '        os.rename("entry", to, src_dir_fd=new, dst_dir_fd=target)'),
    ("private_dirs", 'here, "-type", "s", "-print", "-quit"], (old,)):', 'here, "-maxdepth", "1", "-type", "s", "-print", "-quit"], (old,)):'),
    ("private_dirs", "    if stat.S_ISSOCK(seen.st_mode):\n        raise OSError(errno.EXDEV, SOCKET)\n", ""),
    ("private_dirs", "    if os.geteuid() == 0 and seen.st_uid != 0:", "    if False:"),
    ("private_dirs", '"--init-groups"\n', '"--clear-groups"\n'),
    ("private_dirs", 'group, others = seen.st_gid, "--clear-groups"', 'group, others = 0, "--clear-groups"'),
    ("private_dirs", 'pass_fds=fds, cwd="/"', "pass_fds=fds"),
    ("private_dirs", "        if not same(os.lstat(name, dir_fd=source), seen):\n            return False\n", ""),
    ("private_dirs", "        if not same(os.fstat(old), seen):\n            return False\n", ""),
    ("private_dirs", "                _empty(seen, new)\n                os.rmdir(to, dir_fd=target)\n                raise", "                raise"),
    ("private_dirs", "made_directory(to, seen.st_uid, seen.st_gid, dir_fd=target)", "made_directory(to, seen.st_uid, 0, dir_fd=target)"),
    ("private_dirs", "if not (same(os.fstat(inner), st) and same(os.fstat(into), there)):", "if not same(os.fstat(into), there):"),
    ("private_dirs", "if not (same(os.fstat(inner), st) and same(os.fstat(into), there)):", "if not same(os.fstat(inner), st):"),
    ("private_dirs", "raise OSError(errno.ESTALE, CHANGED) from None", "pass"),
    ("private_dirs", "            if entry in holders:  # never moved whole: its entries are, below\n                continue\n", ""),
    ("private_dirs", "stat.S_ISDIR(there.st_mode) and st.st_uid == there.st_uid:", "stat.S_ISDIR(there.st_mode):"),
    ("private_dirs", '(f".{n}" if n > 1 else "")', '(f".{n}")'),
    ("private_dirs", "return root != \"/\" and (theirs == root or theirs.endswith(root))", "return theirs == root"),
    ("private_dirs", "if space in out:", "if False:"),
    ("private_dirs", "_merge(source, target, theirs, path, {\"moved\": out[\"moved\"], \"failed\": []})", "_merge(source, target, theirs, path, out)"),
    ("private_dirs", "if not os.path.isdir(theirs) or os.path.islink(theirs):", "if not os.path.isdir(theirs):"),
    ("private_dirs", "if f.read() == conf_text:", "if False:"),
    ("private_dirs", 'line.split("#", 1)[0]', "line"),
]  # fmt: skip
