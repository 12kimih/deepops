"""home-links: what each entry of a home is found to be, the moves run as the person, and what
stands in their way."""

import json

import world
from judge import Case

PASSWD = """root:x:0:0:root:/root:/bin/bash
alice:x:1001:2001::/home/alice:/bin/bash
bob:x:1002:2002::/home/bob:/bin/bash
nohome:x:1003:2003::/home/nohome:/bin/bash
svc:x:22078:22078::/home/svc:/bin/bash
far:x:1004:2004::/net/far:/bin/bash
"""
CONFIG = {"root": "/disk", "entries": [".cache", ".local"], "textfile": "/run/prom/home-links.prom"}
TOLD = ["/run/prom", "dir", {}]
WORK = ["/work", "dir", {}]


def mine(path, kind="file", uid=1001, **more):
    return [path, kind, {"uid": uid, "gid": uid + 1000, **({"text": path} if kind == "file" else {}), **more}]


HOME, DATA = mine("/home/alice", "dir", mode=0o700), ["/disk", "dir", {}]
CACHE = [
    mine("/home/alice/.cache/a/deep", mtime=1000),
    mine("/home/alice/.cache/a", "dir", mode=0o750),
    mine("/home/alice/.cache/b", mode=0o600),
    mine("/home/alice/.cache", "dir", mode=0o700, mtime=2000),
]
PLACE = [mine("/disk/alice", "dir", mode=0o700), mine("/disk/alice/.cache", "dir")]
MOUNTS = (
    "22 1 259:2 / / rw,relatime - ext4 /dev/a rw\n90 22 0:51 / /home rw,relatime - nfs4 server:/home rw\n"
)
# A directory's account, which no list names: found by its home beside the others.
UNLISTED = "carol:x:1005:2005::/home/carol:/bin/bash\n"
SETPRIV = "/usr/bin/setpriv"
TOOLS = {"PATH": "/usr/sbin:/usr/bin"}  # for what is run between two steps

# {name: (tree, what of the config is otherwise, spec beside it, what host.c does)}
SCENES = {
    "nobody here": ([], {}, {}, ()),
    "an empty home": ([HOME], {}, {}, ()),
    "a directory moves": ([HOME, *CACHE], {}, {}, ()),
    "two people, a service and one far away": ([
        HOME, *CACHE, mine("/home/bob", "dir", 1002), mine("/home/bob/.local/bin/x", uid=1002, mode=0o755), mine("/home/bob/.local/bin", "dir", 1002), mine("/home/bob/.local", "dir", 1002), mine("/home/svc", "dir", 22078), mine("/net/far", "dir", 1004),
    ], {}, {"site": {"service_uids": [22078]}}, ()),
    "facts that do not say who is a service": ([HOME, *CACHE], {}, {"site": {}}, ()),
    "facts that are no object": ([HOME, *CACHE], {}, {"site": []}, ()),
    "linked already": ([HOME, *PLACE, mine("/disk/alice/.local", "dir"), mine("/home/alice/.cache", "link", to="/disk/alice/.cache"), mine("/home/alice/.local", "link", to="/disk/alice/.local/")], {}, {}, ()),
    "linked by another way": ([HOME, *PLACE, ["/way", "link", {"to": "/disk/alice"}], mine("/home/alice/.cache", "link", to="../../way/.cache")], {"entries": [".cache"]}, {}, ()),
    "linked, its place gone": ([HOME, mine("/home/alice/.cache", "link", to="/disk/alice/.cache")], {}, {}, ()),
    "linked, its place another's": ([HOME, mine("/disk/alice", "dir"), mine("/disk/alice/.cache", "dir", 1002), mine("/home/alice/.cache", "link", to="/disk/alice/.cache")], {}, {}, ()),
    "a link elsewhere": ([HOME, mine("/srv/x", "dir"), mine("/home/alice/.cache", "link", to="/srv/x"), mine("/home/alice/.local", "link", to="nowhere")], {}, {}, ()),
    "a link to itself": ([HOME, mine("/home/alice/.cache", "link", to=".cache"), mine("/home/alice/.local", "link", to="/home/alice/.cache/x")], {}, {}, ()),
    "no directory": ([HOME, mine("/home/alice/.cache"), mine("/home/alice/.local", "fifo")], {}, {}, ()),
    "the person's place is another's": ([HOME, *CACHE, mine("/disk/alice", "dir", 1002)], {}, {}, ()),
    "the person's place is a link": ([HOME, *CACHE, mine("/disk/alice", "link", to="/etc")], {}, {}, ()),
    "the person's place is a file": ([HOME, *CACHE, mine("/disk/alice")], {}, {}, ()),
    "the entry's place is a link": ([HOME, *CACHE, mine("/disk/alice", "dir"), mine("/disk/alice/.cache", "link", to="/etc"), mine("/disk/alice/.local", "link", to="/etc")], {}, {}, ()),
    "the entry's place is another's": ([HOME, *CACHE, mine("/disk/alice", "dir"), mine("/disk/alice/.cache", "dir", 0), mine("/disk/alice/.local", "dir", 0)], {}, {}, ()),
    "onto an earlier copy": ([
        HOME, *CACHE, *PLACE, mine("/disk/alice/.cache/b", text="older", mtime=500), mine("/disk/alice/.cache/a/deep", text="newer", mtime=1500), mine("/disk/alice/.cache/only-there", mtime=700), mine("/disk/alice/.cache/a", "dir"),
    ], {}, {}, ()),
    "every kind of entry": ([
        HOME, mine("/home/alice/.cache/l", "link", to="/etc/passwd"), mine("/home/alice/.cache/p", "fifo"), mine("/home/alice/.cache/s", "socket"), mine("/home/alice/.cache/n1", mtime=9), mine("/home/alice/.cache/n2", "hard", to="/home/alice/.cache/n1"),
        mine("/home/alice/.cache/big", size=300000), mine("/home/alice/.cache/\udcff"), mine("/home/alice/.cache/a\nb"), mine("/home/alice/.cache/-rf", "dir"), mine("/home/alice/.cache/한글"), mine("/home/alice/.cache", "dir"),
    ], {}, {}, ()),
    "an entry of another's in it": ([HOME, *CACHE, mine("/home/alice/.cache/of-root", uid=0, mode=0o600)], {}, {}, ()),
    "an earlier try left its copy": ([HOME, *CACHE, mine("/disk/alice", "dir"), mine("/disk/alice/.cache.home-links-new/half"), mine("/disk/alice/.cache.home-links-new", "dir")], {}, {}, ()),
    "cut short with its place set aside": ([HOME, *CACHE, mine("/disk/alice", "dir"), mine("/disk/alice/.cache.home-links-was/only-there", mtime=5), mine("/disk/alice/.cache.home-links-was", "dir"), mine("/disk/alice/.cache.home-links-new/half"), mine("/disk/alice/.cache.home-links-new", "dir")], {}, {}, ()),
    "cut short with its place set aside and taken": ([HOME, *CACHE, *PLACE, mine("/disk/alice/.cache/b", mtime=9), mine("/disk/alice/.cache.home-links-was/only-there", mtime=5), mine("/disk/alice/.cache.home-links-was/b", mtime=5), mine("/disk/alice/.cache.home-links-was", "dir")], {}, {}, ()),
    "cut short, the entry gone since": ([HOME, mine("/disk/alice", "dir"), mine("/disk/alice/.cache.home-links-was/only-there", mtime=5), mine("/disk/alice/.cache.home-links-was", "dir")], {}, {}, ()),
    "cut short after the swap, its place set aside": ([HOME, *PLACE, mine("/disk/alice/.cache.home-links-was/x"), mine("/disk/alice/.cache.home-links-was", "dir"), mine("/home/alice/.cache.home-links-old/a", mtime=5), mine("/home/alice/.cache.home-links-old", "dir")], {}, {}, ()),
    "cut short after the swap": ([HOME, *PLACE, mine("/disk/alice/.cache/a", mtime=5), mine("/home/alice/.cache.home-links-old/a", mtime=5), mine("/home/alice/.cache.home-links-old/late", mtime=9), mine("/home/alice/.cache.home-links-old", "dir")], {}, {}, ()),
    "cut short, linked": ([HOME, *PLACE, mine("/home/alice/.cache", "link", to="/disk/alice/.cache"), mine("/home/alice/.cache.home-links-old/late", mtime=9), mine("/home/alice/.cache.home-links-old", "dir")], {}, {}, ()),
    "cut short, still used": ([HOME, *PLACE, mine("/home/alice/.cache.home-links-old/late"), mine("/home/alice/.cache.home-links-old", "dir")], {}, {"processes": [{"uid": 1001, "opens": ["/home/alice/.cache.home-links-old/late"]}]}, ()),
    "used": ([HOME, *CACHE, mine("/home/alice/.local/x"), mine("/home/alice/.local", "dir"), mine("/home/alice/.localother/x")], {}, {
        "processes": [{"uid": 1001, "cwd": "/home/alice/.cache/a"}, {"uid": 1002}, {"opens": ["/home/alice/.cache/b", "/home/alice/.localother/x"]}],
    }, ()),
    "used and removed": ([HOME, *CACHE], {}, {"processes": [{"uid": 1001, "opens": ["/home/alice/.cache/b"]}]}, ["at stat .cache 1 run rm /home/alice/.cache/b"]),
    # A container: a process with mounts of its own, which names a file by where it is bound.
    "a home bound into a container, used there": ([HOME, *CACHE, WORK, mine("/home/alice/.local/x"), mine("/home/alice/.local", "dir")], {}, {"processes": [{"uid": 1001, "private": {"/work": "/home/alice"}, "cwd": "/work/.cache/a"}]}, ()),
    "an entry bound into a container": ([HOME, *CACHE, WORK], {}, {"processes": [{"private": {"/work": "/home/alice/.cache"}}]}, ()),
    "a directory below an entry bound into a container": ([HOME, *CACHE, WORK], {}, {"processes": [{"private": {"/work": "/home/alice/.cache/a"}}]}, ()),
    "a container with a directory of its own at the same path": ([HOME, *CACHE, mine("/srv/other/.cache/a", "dir"), mine("/srv/other/.cache", "dir"), mine("/srv/other", "dir")], {}, {"processes": [{"private": {"/home/alice": "/srv/other"}, "cwd": "/home/alice/.cache/a"}]}, ()),
    "a container's place with a space, a tab and a backslash": ([HOME, *CACHE, ["/w \\ \t한글", "dir", {}]], {}, {"processes": [{"private": {"/w \\ \t한글": "/home/alice"}, "cwd": "/w \\ \t한글/.cache/a"}]}, ()),
    "two mounts on one place, the home last": ([HOME, *CACHE, WORK, mine("/srv/other/.cache/a", "dir")], {}, {"processes": [{"private": {"/work": "/srv/other", "/work/": "/home/alice"}, "cwd": "/work/.cache/a"}]}, ()),
    "two mounts on one place, the home first": ([HOME, *CACHE, WORK, mine("/srv/other/.cache/a", "dir")], {}, {"processes": [{"private": {"/work": "/home/alice", "/work/": "/srv/other"}, "cwd": "/work/.cache/a"}]}, ()),
    "removed while a container is in it": ([HOME, *CACHE, WORK], {}, {"processes": [{"uid": 1001, "private": {"/work": "/home/alice"}, "cwd": "/work/.cache/a"}]}, ["at stat .cache 1 run rm -r /home/alice/.cache/a"]),
    "whose own mounts cannot be read": ([HOME, *CACHE, WORK], {}, {"processes": [{"private": {"/work": "/home/alice"}, "cwd": "/work/.cache/a"}, {"cwd": "/home/alice/.cache/a"}]}, ["path /proc/self/ns /nowhere"]),
    "another filesystem with the home's names, bound into a container": ([["/home", "mount", {}], HOME, *CACHE, WORK, ["/srv/m", "mount", {}], mine("/srv/m/alice/.cache/a", "dir")], {}, {"processes": [{"private": {"/work": "/srv/m"}, "cwd": "/work/alice/.cache/a"}]}, ()),
    "removed under a process and made again": ([HOME, *CACHE], {}, {"processes": [{"uid": 1001, "cwd": "/home/alice/.cache"}]}, ["at list proc 1 run rm -r /home/alice/.cache; mkdir /home/alice/.cache; chown 1001:2001 /home/alice/.cache"]),
    # A file server that is gone (world.py, dead): what is on it is not looked at, and where that
    # is what homes stand in, the run ends with its name.
    "a home on a file server that is gone": ([HOME, *CACHE], {}, {"dead": ["/net/far"]}, ()),
    "a share that is gone in what moves": ([HOME, *CACHE], {}, {"dead": ["/home/alice/.cache/m"], "setpriv": ""}, ()),
    "the homes' file server is gone": ([HOME, *CACHE], {}, {"dead": ["/net"]}, ()),
    "links to a file server that is gone": ([HOME, *PLACE, mine("/home/alice/.cache", "link", to="/gone/x/.cache"), mine("/home/alice/.local", "link", to="../../way/.local"), ["/way", "link", {"to": "/gone"}]], {}, {"dead": ["/gone"]}, ()),
    "the root on a file server that is gone": ([HOME, *CACHE], {"root": "/gone/disk"}, {"dead": ["/gone"]}, ()),
    "the way to the root by one that is gone": ([HOME, *CACHE, ["/way", "link", {"to": "/gone/disk"}]], {"root": "/way"}, {"dead": ["/gone"]}, ()),
    "no room": ([["/disk", "mount", {"size": 1 << 20}], HOME, mine("/home/alice/.cache/x", text="x" * 1200000), mine("/home/alice/.cache", "dir"), *CACHE[:0]], {}, {}, ()),
    "room but for the reserve": ([["/disk", "mount", {"size": 1 << 20}], HOME, mine("/home/alice/.cache/x", text="x" * 600000), mine("/home/alice/.cache", "dir")], {"reserve": 0.5}, {}, ()),
    "room with that reserve": ([["/disk", "mount", {"size": 1 << 20}], HOME, mine("/home/alice/.cache/x", text="x" * 400000), mine("/home/alice/.cache", "dir")], {"reserve": 0.5}, {}, ()),
    "a disk full of names": ([["/disk", "mount", {"inodes": 6}], HOME, *CACHE], {}, {}, ()),
    "everything kept in reserve": ([HOME, *CACHE], {"reserve": 1.0}, {}, ()),
    "another filesystem in it": ([HOME, *CACHE, mine("/home/alice/.cache/m", "mount"), mine("/home/alice/.cache/m/x", text="x" * 100000)], {}, {}, ()),
    "a home on another host's disk": ([HOME, *CACHE, ["/etc/mounts", "file", {"text": MOUNTS}]], {}, {}, ["path /proc/self/mountinfo /etc/mounts"]),
    "the root on another host's disk": ([HOME, *CACHE, ["/etc/mounts", "file", {"text": MOUNTS}]], {"root": "/home"}, {}, ["path /proc/self/mountinfo /etc/mounts"]),
    "a home that no list names": ([HOME, *CACHE, mine("/home/carol", "dir", 1005), mine("/home/carol/.cache/x", uid=1005), mine("/home/carol/.cache", "dir", 1005), ["/etc/all", "file", {"text": PASSWD + UNLISTED}]], {}, {}, ["?passwd /etc/all"]),
    "that one's own disk, the homes beside it another host's": ([HOME, *CACHE, mine("/home/carol", "dir", 1005), mine("/home/carol/.cache/x", uid=1005), mine("/home/carol/.cache", "dir", 1005), ["/etc/all", "file", {"text": PASSWD + UNLISTED}], ["/etc/mounts", "file", {"text": MOUNTS + "91 90 259:3 / /home/carol rw,relatime - ext4 /dev/c rw\n"}]], {}, {}, ["path /proc/self/mountinfo /etc/mounts", "?passwd /etc/all"]),
    "no root": ([HOME, *CACHE], {"root": "/nowhere"}, {}, ()),
    "the root is a file": ([HOME, *CACHE, ["/file", "file", {}]], {"root": "/file"}, {}, ()),
    "nowhere for the metrics": ([HOME], {"textfile": "/nowhere/x.prom"}, {}, ()),
    "other names": ([HOME, mine("/home/alice/한글 x/f"), mine("/home/alice/한글 x", "dir"), mine("/home/alice/-n/f"), mine("/home/alice/-n", "dir")], {"entries": ["한글 x", "-n", "$(id)"]}, {}, ()),
    "another run moves": ([HOME, *CACHE, ["/run/home-links.lock", "file", {"text": "`home-links run`, PID 7, since 2026-12-26 07:00\n"}]], {}, {"processes": [{"locks": ["/run/home-links.lock"]}]}, ()),
    "another run says nothing": ([HOME, *CACHE, ["/run/home-links.lock", "file", {}]], {}, {"processes": [{"locks": ["/run/home-links.lock"]}]}, ()),
    "an old lock": ([HOME, ["/run/home-links.lock", "file", {"text": "somebody long ago, longer than what is written there now, by far"}]], {}, {}, ()),
    "a person's place that cannot be made": ([HOME, *CACHE], {}, {}, ["at mkdir alice 1 errno 28"]),
    "somebody makes the person's place first": ([HOME, *CACHE], {}, {}, ["at mkdir alice 1 run ln -s /etc /disk/alice"]),
    "an entry nobody can look at": ([HOME, *CACHE], {}, {}, ["at stat .local* 1 errno 107", *["?at stat .local* 1 errno 107"] * 5]),
    # setpriv as a stand-in: what it was given, and how it can fail.
    "as whom": ([HOME, *CACHE], {}, {"setpriv": ""}, ()),
    "it fails in words": ([HOME, *CACHE], {}, {"setpriv": "echo '  cp: cannot open: Permission denied  ' >&2; echo more >&2; exit 1"}, ()),
    "it fails in silence": ([HOME, *CACHE], {}, {"setpriv": "exit 3"}, ()),
    "it is killed": ([HOME, *CACHE], {}, {"setpriv": "kill -KILL $$"}, ()),
    "it says a line of nothing": ([HOME, *CACHE], {}, {"setpriv": "echo >&2; exit 1"}, ()),
    "it speaks and does well": ([HOME, *CACHE], {}, {"setpriv": "echo hello; echo warning >&2"}, ()),
}  # fmt: skip
WRONG = {
    "an entry twice": {"entries": ["a", "a"]}, "a path": {"entries": ["a/b"]}, "dots": {"entries": [".."]}, "a dot": {"entries": ["."]}, "nothing": {"entries": [""]}, "a number": {"entries": [".cache", 5, None]},
    "a Korean path": {"entries": ["한글/a"]}, "a relative root": {"root": "data"}, "an empty root": {"root": ""}, "no root": {"root": None}, "entries is a text": {"entries": "x"}, "reserve is whole": {"reserve": 1},
    "reserve is a text": {"reserve": "x"}, "an unknown key": {"x": 1, "reserve": 1}, "no entries": {"entries": []},
}  # fmt: skip


def host(lines):
    """The lines of host.c's settings, its words apart by a tab; None where nothing is made up."""
    whole = ("?chown real", *lines) if lines else ()
    return ["\t".join(line.split(" ", 5 if " run " in line else -1)) for line in whole] or None


def cases():
    out = []
    for name, args in {
        "help": ("--help",), "an unknown action": ("move",), "two actions": ("run", "plan"), "an unknown option": ("--x",), "config without a value": ("run", "--config"), "no config": ("run", "--config", "{dir}/none"),
        "no JSON": ("plan", "--config={dir}/bad"),
    }.items():  # fmt: skip
        out.append(Case(name, "home_links", args, fakes="", files={"bad": "{"}))
    for name, change in WRONG.items():
        text = json.dumps({k: v for k, v in {**CONFIG, **change}.items() if v is not None})
        if name == "no entries":
            continue
        out.append(
            Case(
                f"config: {name}",
                "home_links",
                ("plan", "--config", "{dir}/c.json"),
                fakes="",
                files={"c.json": text},
            )
        )
    for name, (tree, changes, more, lines) in SCENES.items():
        more = dict(more)
        files = {
            "c.json": json.dumps({**CONFIG, **changes}),
            "site.json": json.dumps(more.pop("site", {"service_uids": []})),
        }
        mounts = {}
        if "setpriv" in more:
            script = world.STAND_IN.replace("${0##*/}", "setpriv") + more.pop("setpriv") + "\n"
            files["setpriv"], mounts = script, {SETPRIV: "setpriv"}
        spec = {
            "ids": "range",
            "root": True,
            "etc": {"passwd": PASSWD},
            "tree": [DATA, TOLD, *tree],
            "mounts": mounts,
            "modes": {"setpriv": 0o755} if mounts else {},
            **more,
        }
        for action in ("plan", "run"):
            if (
                action == "plan"
                and (lines or mounts)
                and "nobody can look" not in name
                and "disk" not in name
            ):
                continue
            out.append(Case(f"{name}, {action}", "home_links", (action, "--config", "{dir}/c.json"), files=world.files(spec, **files), fakes="",
                            through=world.THROUGH, host=host(lines), env={"CLUSTER_TOOLS_SITE": "{dir}/site.json", **(TOOLS if lines or "dead" in more else {}), **({"JUDGE_PACE": "10"} if "dead" in more else {})}))  # fmt: skip
    return out


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    # Homes on another host's disk left out unseen, and with them one's own disk among them.
    ("accounts", "names = os.listdir(parent)", 'names = os.listdir(parent) if __import__("cluster_tools.shares").shares.own(parent) else []'),
    ("home_links", "if own and space and space != own:", "if False:"),
    ("home_links", "if own and space and space != own:", "if space != own:"),
    ("home_links", "            paths |= {point for _, _, point in theirs}\n", ""),
    ("home_links", "            paths = {name for path in paths for name in here(path, theirs, ours)}", "            paths |= {name for path in paths for name in here(path, theirs, ours)}"),
    ("home_links", "max(reversed(held), key", "max(held, key"),
    ("home_links", "return [(f[2], unescape_mount(f[3]), unescape_mount(f[4]))", "return [(f[2], f[3], f[4])"),
    ("home_links", "if d == device and _below(inside, r) is not None]", "if _below(inside, r) is not None]"),
    ("home_links", 'path.removesuffix(" (deleted)") for path in paths', "path for path in paths"),
    ("home_links", 'or n in (".", "..")', ""),
    ("home_links", "return bool(found) and not network_fstype(found[1])", "return bool(found)"),
    ("home_links", 'links = [os.path.join(base, "cwd"), os.path.join(base, "root")]', 'links = [os.path.join(base, "root")]'),
    ("home_links", 'target.startswith(path.rstrip("/") + "/")', "target.startswith(path)"),
    ("home_links", "_blocks * 512\n\n    for _, st", "_blocks * 4096\n\n    for _, st"),
    ("home_links", "- need >= reserve * st.f_blocks", "- need > 0 * reserve * st.f_blocks"),
    ("home_links", "    if personal is False:", "    if personal is None:"),
    ("home_links", 'return ("linked", "") if _own_dir(dst, uid) else ("made", "the link\'s directory is made")', 'return ("linked", "")'),
    ("home_links", '    if not stat.S_ISDIR(os.lstat(src).st_mode):\n        return "conflict", "not a directory"\n    if os.path.lexists(dst) and not _own_dir(dst, uid):', '    if not stat.S_ISDIR(os.lstat(src).st_mode):\n        return "conflict", "not a directory"\n    if False:'),
    ("home_links", "made_directory(os.path.join(root, login), uid, gid)", "made_directory(os.path.join(root, login), 0, gid)"),
    ("home_links", '"--init-groups", "--reset-env",', '"--clear-groups", "--reset-env",'),
    ("home_links", '      cp -a -u -T -- "$dst" "$tmp"', '      cp -a -T -- "$dst" "$tmp"'),
    ("home_links", '    rm -rf -- "$tmp"\n', ""),
    ("home_links", '    back\n    rm -rf', "    rm -rf"),
    ("home_links", 'make)\n  back\n', "make)\n"),
    ("home_links", '      cp -a -u -T -- "$was" "$dst"\n', ""),
    ("home_links", '  rm -rf -- "$was"\n  rm -rf -- "$old"', '  rm -rf -- "$old"'),
    ("home_links", "with held_alone(lock, \"home-links run\", wait=0) as holder:\n        if holder:", "with held_alone(lock, \"home-links run\", wait=0) as holder:\n        if False:"),
    ("home_links", 'if state != "linked":', "if True:"),
]  # fmt: skip
