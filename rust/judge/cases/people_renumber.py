"""people-renumber: the plan and its refusals, and the whole move on a host of the case's own:
real owners, processes, ACLs, capabilities and several filesystems."""

import json
import struct

import world
from judge import Case

PASSWD = """root:x:0:0:root:/root:/bin/bash
# a comment
alice:x:1001:1001:Alice:/home/alice:/bin/bash
bob:x:1002:1002:Bob:/home/bob:/bin/bash

carol:x:1003:1003:한글 이름:/home/carol:/bin/bash
svc:x:22078:22078::/:/usr/sbin/nologin
"""
GROUP = "root:x:0:\nalice:x:1001:\nbob:x:1002:alice\ncarol:x:1003:\nlab:x:3000:alice,bob\nsvc:x:22078:\n"
SUBIDS = "alice:10000:1000\nbob:11000:1000\n# x\nsvc:30000:100\n"
FILES = {"passwd": PASSWD, "group": GROUP, "subuid": SUBIDS, "subgid": SUBIDS}
# alice and bob swap, carol gets a new number.
PEOPLE = {
    "alice": {"uid": 1002, "gid": 1002},
    "bob": {"uid": 1001, "gid": 1001},
    "carol": {"uid": 1500, "gid": 1600},
    "nobody-here": {"uid": 1700, "gid": 1700},
}
SUBS = {"alice": {"start": 11000, "count": 1000}, "bob": {"start": 10000, "count": 1000}}
CONFIG = {"people": PEOPLE, "subids": SUBS, "record": "/var/lib/renumber"}
MOUNTS = "22 1 8:1 / / rw,relatime - ext4 /dev/a rw\n"
ONE_LINE = (
    r'(?m)^\{"[^\n]*": \[\d+, \d+\]\}\n',
    "",
    "how far the walk is, said while it runs: none where it ends before the first look",
)


def acl(*entries):
    """The attribute of an ACL: (tag, permissions, number)."""
    return (struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)).hex()


NONE = 0xFFFFFFFF
NAMED = acl(
    (1, 6, NONE),
    (2, 6, 1001),
    (2, 4, 1003),
    (2, 7, 4242),
    (4, 4, NONE),
    (8, 5, 1002),
    (8, 5, 1003),
    (8, 5, 3000),
    (16, 7, NONE),
    (32, 0, NONE),
)
PLAIN = acl((1, 6, NONE), (2, 6, 4242), (4, 4, NONE), (16, 7, NONE), (32, 0, NONE))
CAPABLE = "01000002" + "0020000000000000" + "0000000000000000"  # cap_net_raw=ep


def one(path, uid=1001, kind="file", **more):
    return [path, kind, {"uid": uid, "gid": uid, **({"text": path} if kind == "file" else {}), **more}]


TREE = [
    one("/home/alice/deep/er/file"), one("/home/alice/deep/er", kind="dir"), one("/home/alice/deep", kind="dir", mode=0o2750), one("/home/alice", kind="dir", mode=0o700), one("/home/bob/x", 1002), one("/home/bob", 1002, "dir"),
    one("/home/alice/link", kind="link", to="/home/bob/x"), one("/home/bob/broken", 1002, "link", to="nowhere"), one("/home/alice/pipe", kind="fifo"), one("/home/alice/socket", kind="socket"),
    one("/home/alice/n1"), one("/home/bob/n2", kind="hard", to="/home/alice/n1"), one("/home/bob/n3", kind="hard", to="/home/alice/n1"), one("/srv/tool", 1001, mode=0o6755, mtime=1000), one("/srv/tool-of-bob", 0, gid=1002, mode=0o2755),
    one("/srv/capable", 1003, xattrs={"security.capability": CAPABLE}), one("/srv/capable-root", 0, xattrs={"security.capability": CAPABLE}), one("/srv/acl", 1003, xattrs={"system.posix_acl_access": NAMED, "user.note": "6869"}),
    one("/srv/acl-of-root", 0, xattrs={"system.posix_acl_access": NAMED}), one("/srv/acl-others", 0, xattrs={"system.posix_acl_access": PLAIN}), one("/srv/shared/x", 1001, gid=3000), one("/srv/shared", 0, "dir", gid=3000, xattrs={"system.posix_acl_default": NAMED, "system.posix_acl_access": NAMED}),
    one("/srv/of-container", 10033), one("/srv/last-of-range", 11999, gid=10999), one("/srv/past-it", 12000), one("/srv/unknown", 4242), one("/srv/a\nb"), one("/srv/\udcff"), one("/srv/한글"), one("/srv/cache", 1003, kind="dir", mode=0o1777),
]  # fmt: skip
DIRS = [one(f"/var/lib/x/user-{u}/{u}", u) for u in (1001, 1002, 1003, 1500)] + [
    one(f"/var/lib/x/user-{u}", u, "dir") for u in (1001, 1002, 1003, 1500)
]

# {name: (tree, what of the config is otherwise, etc, spec beside it, host.c, further words)}
APPLIED = {
    "everything": (TREE, {}, {}, {}, (), ()),
    "with one worker": (TREE, {"workers": 1}, {}, {}, (), ()),
    # The directories by number on a file server that is gone (world.py, dead).
    "directories on a server that is gone": ([*TREE[:6], *DIRS], {"uid_dirs": ["/var/lib/x/user-{uid}", "/dead/{uid}"]}, {}, {"dead": ["/dead"], "mounts_of": MOUNTS + "90 22 0:51 / /dead rw - nfs4 server:/ rw\n"}, (), ()),
    "a share that is gone in the tree": (TREE, {}, {}, {"dead": ["/srv/gone"], "mounts_of": MOUNTS + "90 22 0:51 / /srv/gone rw - nfs4 server:/ rw\n"}, (), ()),
    "directories by number": ([*TREE[:6], *DIRS], {"uid_dirs": ["/var/lib/x/user-{uid}", "/nowhere/{uid}"]}, {}, {}, (), ()),
    "a directory kept from an earlier time": ([*DIRS, ["/var/lib/x/user-1500.before-renumber/x", "file", {}]], {"uid_dirs": ["/var/lib/x/user-{uid}"]}, {}, {}, (), ()),
    "a shared group moves too": ([one("/srv/x", 0, gid=3000), one("/srv/y", 0, gid=1002)], {"groups": {"lab": 3500, "absent": 9}}, {}, {}, (), ()),
    "groups alone": ([one("/srv/x")], {"people": {"alice": {"uid": 1001, "gid": 1700}}, "subids": {}}, {}, {}, (), ()),
    "ranges alone": ([one("/srv/x", 10001)], {"people": {}, "subids": {"alice": {"start": 50000, "count": 2000}}}, {}, {}, (), ()),
    "nothing to do": (TREE[:4], {"people": {"alice": {"uid": 1001, "gid": 1001}}, "subids": {}}, {}, {}, (), ()),
    "an apply that stopped": ([["/var/lib/renumber/state.json", "file", {"text": json.dumps({"state": "walking", "started": "2026-12-25T10:00:00+09:00"})}], *TREE[:4]], {}, {}, {}, (), ()),
    "an apply that stopped, undated": ([["/var/lib/renumber/state.json", "file", {"text": '{"state": "walking"}'}], *TREE[:4]], {}, {}, {}, (), ()),
    "an apply that was done": ([["/var/lib/renumber/state.json", "file", {"text": '{"state": "done"}'}], ["/var/lib/renumber", "dir", {"mode": 0o755}], *TREE[:4]], {}, {}, {}, (), ()),
    "the record cannot be made": ([["/var/lib", "file", {}]], {}, {}, {}, (), ()),
    "logins closed by a run that was killed": ([["/run/nologin", "file", {"text": "Accounts are being renumbered; logins are back in a few minutes.\n"}], *TREE[:4]], {}, {}, {}, (), ()),
    "logins closed without a word": ([["/run/nologin", "file", {"text": ""}], *TREE[:4]], {}, {}, {}, (), ()),
    "a directory where the logins are closed": ([["/run/nologin", "dir", {}], *TREE[:4]], {}, {}, {}, (), ()),
    "logins closed already": ([["/run/nologin", "file", {"text": "a longer text by an administrator, who is at something else here\n"}], *TREE[:4]], {}, {}, {}, (), ()),
    "no ranges here": (TREE[:6], {}, {"subuid": None, "subgid": None}, {}, (), ()),
    "files of other modes": ([["/etc/group", "file", {"text": GROUP, "mode": 0o600, "mtime": 5000, "atime": 6000}], *TREE[:4]], {}, {}, {}, (), ()),
    "an ACL alone": ([one("/srv/x", 0, xattrs={"system.posix_acl_access": NAMED})], {}, {}, {}, (), ()),
    "a tree of many": ([one(f"/srv/d{i % 40}/e{i % 7}/f{i}", 1001 + i % 3) for i in range(1500)], {}, {}, {}, (), ()),
    "processes end": (TREE[:6], {}, {}, {"processes": [
        {"uid": 1001}, {"uid": 1002, "term": "ignore"}, {"uid": 1003, "cwd": "/home"}, {"uid": 4242}, {"uid": 10500}, {}, {"uid": 1001, "gid": 0},
    ]}, (), ()),
    "processes of two numbers end": (TREE[:6], {}, {}, {"processes": [  # as a setuid program's: one of theirs is enough
        {"uid": 1001, "uids": [1001, 0, 0]}, {"uid": 1002, "uids": [0, 0, 1002]}, {"uid": 0, "uids": [0, 4242, 0]},
    ]}, (), ()),
    "a session is spared": (TREE[:6], {}, {}, {"processes": [{"uid": 1001}, {"uid": 1001}, {"uid": 1002}]}, (), ("--spare", "3")),
    "spared, one that is not": (TREE[:4], {}, {}, {"processes": [{"uid": 1001}]}, (), ("--spare", "0")),
    "spared, one that never was": (TREE[:4], {}, {}, {"processes": [{"uid": 1001}]}, (), ("--spare=99999",)),
    "several filesystems": ([*TREE[:6], ["/home/alice/mnt", "mount", {}], one("/home/alice/mnt/x"), ["/media/a b", "mount", {}], one("/media/a b/y", 1002), ["/media/tmp", "mount", {}], one("/media/tmp/z")], {}, {}, {
        "mounts_of": MOUNTS + "23 22 8:2 / /media/a\\040b rw - xfs /dev/b rw\n24 22 8:2 /in /mnt/bind rw - xfs /dev/b rw\n25 22 0:9 / /media/tmp rw - tmpfs tmpfs rw\n",
    }, (), ()),
    "no local filesystem": (TREE[:4], {}, {}, {"mounts_of": "22 1 8:1 / / rw - nfs4 h:/x rw\n"}, (), ()),
    "an owner that cannot change": ([one("/srv/x"), one("/srv/y")], {"workers": 1}, {}, {}, ["at chown x 1 errno 5"], ()),
    "a directory nobody can list": ([one("/srv/dead/x"), one("/srv/dead", kind="dir"), one("/srv/y")], {"workers": 1}, {}, {}, ["at list dead 1 errno 5"], ()),
    "another entry comes for one that moves": ([one("/srv/x"), one("/srv/y"), ["/other", "file", {"uid": 0, "text": "root"}]], {"workers": 1}, {}, {}, ["at open x 1 run mv -f /other /srv/x"], ()),
    "one that moves comes for another": ([one("/srv/x"), one("/srv/y"), ["/other", "file", {"uid": 1002, "text": "bob"}]], {"workers": 1}, {}, {}, ["at open x 1 run mv -f /other /srv/x"], ()),
    "an entry nobody can look at": ([one("/srv/dead"), one("/srv/y")], {"workers": 1}, {}, {}, ["at stat dead 1 errno 107"], ()),
    "a rename of a directory that fails": ([*DIRS], {"uid_dirs": ["/var/lib/x/user-{uid}"]}, {}, {}, ["at rename user-1500 1 errno 5"], ()),
    "an account file that cannot be written": ([*TREE[:4]], {}, {}, {}, ["at rename subuid 1 errno 28"], ()),
    "its place aside is taken": ([*DIRS, ["/var/lib/x/user-1001.renumbering", "dir", {}]], {"uid_dirs": ["/var/lib/x/user-{uid}"]}, {}, {}, (), ()),
    "the account files are locked": (TREE[:4], {}, {}, {"processes": [{"records": ["/etc/.pwd.lock"]}]}, (), ()),
    "a range that only grows": ([one("/srv/x", 10001)], {"people": {}, "subids": {"alice": {"start": 10000, "count": 1500}}}, {"subuid": "alice:10000:1000\n", "subgid": "alice:10000:1000\n"}, {}, (), ()),
    "two ranges that start together": ([one("/srv/x", 10001)], {"people": {}, "subids": {"alice": {"start": 50000, "count": 2000}}}, {"subuid": "alice:10000:1000\nzed:10000:5\n"}, {}, (), ()),
    "the logins cannot be closed": (TREE[:4], {}, {}, {}, ["at rename nologin 1 errno 28"], ()),
}  # fmt: skip
# {name: (what of the config is otherwise, etc)}
PLANNED = {
    "swapped": ({}, {}), "nobody": ({"people": {}, "subids": {}}, {}), "all as wanted": ({"people": {"alice": {"uid": 1001, "gid": 1001}}, "subids": {"alice": {"start": 10000, "count": 1000}}}, {}),
    "a service holds the UID": ({"people": {"carol": {"uid": 22078, "gid": 1003}}}, {}), "a service's group holds the GID": ({"people": {"carol": {"uid": 1003, "gid": 22078}, "alice": {"uid": 1001, "gid": 22078}}}, {}),
    "two want one UID": ({"people": {"carol": {"uid": 1002, "gid": 1003}, "alice": {"uid": 1002, "gid": 1001}}}, {}),
    "one GID of two groups": ({}, {"group": GROUP + "twin:x:1001:\n"}), "one UID of two accounts": ({}, {"passwd": PASSWD + "twin:x:1001:1001::/:/bin/sh\n"}),
    "one GID of two groups that stay": ({}, {"group": GROUP + "svc-too:x:22078:\n"}), "a person twice": ({}, {"passwd": PASSWD + "alice:x:1009:1009::/:/bin/sh\n"}), "a range over one not moved": ({"subids": {"alice": {"start": 29950, "count": 1000}, "bob": {"start": 30099, "count": 1000}}}, {}),
    "a range beside one not moved": ({"subids": {"alice": {"start": 29000, "count": 1000}, "bob": {"start": 30100, "count": 1000}}}, {}), "a range smaller than what there is": ({"subids": {"alice": {"start": 40000, "count": 999}}}, {}),
    "a larger range": ({"subids": {"alice": {"start": 10000, "count": 2000}}}, {}), "two ranges of one person": ({}, {"subuid": "alice:10000:1000\nalice:20000:5\n"}),
    "a shared group": ({"groups": {"lab": 1003}}, {}), "a shared group moves away": ({"groups": {"lab": 3500}, "people": {"alice": {"uid": 1001, "gid": 3000}}}, {}),
    "no files": ({}, {"subuid": None, "subgid": None, "group": None}), "empty files": ({}, {"subuid": "", "subgid": "\n\n", "group": "#\n"}),
    "a range that grows into another's": ({"people": {}, "subids": {"alice": {"start": 10000, "count": 21000}}}, {}), "characters that end no line": ({}, {"passwd": PASSWD.replace("Bob", "B\x0co\u2028b\x85")}), "a line without its numbers": ({}, {"passwd": PASSWD + "+::::::\n"}), "a line cut short": ({}, {"group": GROUP + "wheel\n"}), "a range without its count": ({}, {"subgid": "it's:5\n"}),
    "no newline at the end": ({}, {"passwd": PASSWD.rstrip("\n")}), "carriage returns": ({}, {"group": GROUP.replace("\n", "\r\n")}), "numbers written oddly": ({}, {"group": "alice:x: 1001 :\nbob:x:+1_002:\n"}),
}  # fmt: skip
WRONG = {
    "people is a list": {"people": []}, "a person without a GID": {"people": {"a": {"uid": 1}}}, "a UID in quotes": {"people": {"a": {"uid": "1", "gid": 1}, "b": {"uid": 1, "gid": 1}, "c": 5, "d": None}},
    "a UID with a fraction": {"people": {"a": {"uid": 1.0, "gid": 1}}}, "a range without its count": {"subids": {"한글": {"start": 1}}}, "the record is relative": {"record": "x"}, "the record is empty": {"record": ""},
    "a group that is a person's": {"groups": {"zed": "x", "alice": 5, "lab": 3}}, "a group of no number": {"groups": {"lab": None}}, "workers in quotes": {"workers": "3"},
    "a directory without its number": {"uid_dirs": ["/var/lib/x/user", "/a/{uid}/b", "x/{uid}", 5, "/ok/{uid}"]}, "an unknown key": {"x": 1}, "no record": {"record": None},
}  # fmt: skip


def host(lines):
    """The lines of host.c's settings: its words are apart by a tab."""
    return ["\t".join(line.split(" ", 5 if " run " in line else -1)) for line in lines]


def text(changes):
    return json.dumps({k: v for k, v in {**CONFIG, **changes}.items() if v is not None})


def cases():
    out = []

    def add(name, args, tree, changes, etc, spec, lines=(), **more):
        spec = dict(spec)
        mounts = spec.pop("mounts_of", MOUNTS)
        whole = {
            "ids": "range",
            "root": True,
            "etc": {**FILES, **etc},
            "tree": [["/home/mounts", "file", {"text": mounts}], *tree],
            **spec,
        }
        files = world.files(whole, **{"c.json": text(changes)})
        out.append(Case(name, "people_renumber", args, files=files, fakes="", through=world.THROUGH,
                        host=host(["?chown real", "?path /proc/self/mountinfo /home/mounts", *lines]), masks=(ONE_LINE,), env={"PATH": "/usr/sbin:/usr/bin", **({"JUDGE_PACE": "10"} if "dead" in spec else {})}, **more))  # fmt: skip

    for name, args in {
        "help": ("-h",), "no action": (), "an unknown action": ("move",), "spare is no number": ("apply", "--spare", "x"), "spare without a value": ("apply", "--spare"), "no config": ("plan", "--config", "{dir}/none"),
    }.items():  # fmt: skip
        out.append(Case(name, "people_renumber", args, fakes=""))
    for name, changes in WRONG.items():
        out.append(
            Case(
                f"config: {name}",
                "people_renumber",
                ("plan", "--config", "{dir}/c.json"),
                fakes="",
                files={"c.json": text(changes)},
            )
        )
    for name, (changes, etc) in PLANNED.items():
        whole = {"ids": "range", "root": True, "etc": {**FILES, **etc}, "tree": []}
        out.append(
            Case(
                f"plan: {name}",
                "people_renumber",
                ("plan", "--config", "{dir}/c.json"),
                files=world.files(whole, **{"c.json": text(changes)}),
                fakes="",
                through=world.THROUGH,
            )
        )
        if name in (
            "a service holds the UID",
            "one GID of two groups",
            "a range over one not moved",
            "all as wanted",
        ):
            out.append(
                Case(
                    f"apply: {name}",
                    "people_renumber",
                    ("apply", "--config", "{dir}/c.json"),
                    files=world.files(whole, **{"c.json": text(changes)}),
                    fakes="",
                    through=world.THROUGH,
                )
            )
        elif name in (
            "a person twice",
            "numbers written oddly",
            "carriage returns",
            "no newline at the end",
            "two ranges of one person",
            "empty files",
        ):
            add(f"apply: {name}", ("apply", "--config", "{dir}/c.json"), [], changes, etc, {})
    for name, (tree, changes, etc, spec, lines, words) in APPLIED.items():
        add(name, ("apply", "--config", "{dir}/c.json", *words), tree, changes, etc, spec, lines)
    return out


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ("people_renumber", "wanted = [path + ASIDE]", "wanted = []"),
    ("people_renumber", "wanted.append(target + KEPT)", "pass"),
    ("people_renumber", "if int(f[2]) not in uids and int(f[2]) in uids.values():", "if False:"),
    ("people_renumber", "if gid in gids and len(names) > 1:", "if len(names) > 1:"),
    ("people_renumber", "if new < start + count and start < new + n:", "if new <= start + count and start < new + n:"),
    ("people_renumber", 'if count > int(want["count"]):', 'if count >= int(want["count"]):'),
    ("people_renumber", "if start <= number < start + count:", "if start <= number <= start + count:"),
    ("people_renumber", "if best is None or len(root) < len(best[0]):", "if True:"),
    ("people_renumber", "tag == ACL_USER else gid(number) if tag == ACL_GROUP", "tag == ACL_USER else uid(number) if tag == ACL_GROUP"),
    ("people_renumber", "                if st.st_ino in self.links:  # one filesystem: the inode number is the file\n                    return 0\n", ""),
    ("people_renumber", "st.st_mode & (stat.S_ISUID | stat.S_ISGID):", "st.st_mode & stat.S_ISUID:"),
    ("people_renumber", "            if caps is not None:\n                os.setxattr(path, CAPABILITY, caps)\n", ""),
    ("people_renumber", "(ACL_ACCESS, ACL_DEFAULT) if directory else (ACL_ACCESS,)", "(ACL_ACCESS,)"),
    ("people_renumber", "if st.st_dev != self.device:", "if False:"),
    ("people_renumber", "return any(uids(int(u)) is not None for u in said.split())", "return bool(said) and uids(int(said.split()[3])) is not None"),
    ("people_renumber", "return self.fix_held(fd, os.fstat(fd))", "return self.fix_held(fd, st)"),
    ("people_renumber", "for sig in (signal.SIGTERM, signal.SIGKILL):", "for sig in (signal.SIGKILL,):"),
    ("people_renumber", "ancestors(spare or os.getpid()) | ancestors(os.getpid())", "ancestors(os.getpid())"),
    ("people_renumber", '    if earlier.get("state") == "walking":', '    if earlier.get("state") == "stopped":'),
    ("people_renumber", '                os.rename(path, path + ASIDE)\n                aside.append((path, template.format(uid=new)))', '                os.rename(path, template.format(uid=new))'),
    ("people_renumber", 'os.rename(target, target + KEPT)', "__import__(\"shutil\").rmtree(target)"),
    ("people_renumber", "        mode = stat.S_IMODE(os.stat(path).st_mode)\n", "        mode = 0o644\n"),
    ("people_renumber", '        if _nologin() == CLOSED:\n', '        if _nologin() is not None:\n'),
    ("people_renumber", '        if _nologin() is None:\n', '        if True:\n'),
    ("people_renumber", '            os.unlink(NOLOGIN)', '            pass'),
    ("people_renumber", "shutil.copy2(src,", "shutil.copy(src,"),
    ("people_renumber", 'if getattr(e, "errno", None) == errno.ENOENT:', "if True:"),
]  # fmt: skip
