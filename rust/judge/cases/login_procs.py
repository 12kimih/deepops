"""login_procs, a library of the I/O rule: whose a login process is, what each moved, whom it
names and whom it ends, asked through the crate's driver."""

import json
import random

from hosts import JOB, MOUNTS, SERVICE, WAITING, Host, login, manager, mountinfo
from judge import Case

G = 2**30
SERVER = "/home/user1/.vscode-server/cli/servers/Stable-x/server/node"
# fmt: off


class Cases(list):
    def ask(self, name, h, *calls, **more):
        self.append(Case(name, "login_procs", driver="ct-hosts", stdin="".join(json.dumps(call) + "\n" for call in calls), **h.case(**more)))


def crowd(h):
    """A person's processes of every sort; their numbers."""
    rows = [
        {"comm": "rsync", "io": 4 * G}, {"comm": "bash", "session": 101, "tty": 34816, "io": 1}, {"comm": "tmux: server", "io": 1}, {"comm": "sshd", "io": 1}, {"comm": "python", "cgroup": JOB, "io": 1},
        {"comm": "cp", "uid": 2002, "cgroup": login(2002), "io": 1}, {"comm": "sudo", "uid": 0, "cgroup": login(2001), "io": 1}, {"comm": "tar (x) y", "io": 2}, {"comm": "cat", "state": "Z", "io": 1}, {"comm": "job", "cgroup": SERVICE, "io": 1},
        {"comm": "setsid", "session": 110, "io": 5}, {"comm": "unread"}, {"comm": "tmux: client", "io": 1}, {"comm": "code-1a5d", "io": 1}, {"comm": "code", "io": 1}, {"comm": "node", "exe": SERVER, "io": 1}, {"comm": "renamed", "exe": SERVER + " (deleted)", "io": 1},
        {"comm": "node", "exe": "/home/user1/bin/node", "io": 1}, {"comm": "node", "exe": "/home/user2/.vscode-server/node", "io": 1}, {"comm": "rg", "exe": SERVER + "_modules/rg", "io": 1}, {"comm": "node", "exe": "/home/user1/.vscode-server-old/node", "io": 1},
        {"comm": "node", "exe": "/home/user1/.vscode-server-insiders/node", "io": 1}, {"comm": "x\x0bUid:\t0", "io": 1}, {"comm": b"\xed\x95", "io": 1}, {"comm": "waits", "cgroup": WAITING, "io": 1}, {"comm": "own", "cgroup": manager(2001, "app.slice/slurmstepd.scope"), "io": 1},
        {"comm": "managed", "cgroup": manager(2001), "io": 1}, {"comm": "(sd-pam)", "io": 1}, {"comm": "nowhere", "cgroup": "", "io": 1}, {"comm": "gone from the directory", "uid": 5000, "cgroup": login(5000), "exe": SERVER, "io": 1}, {"comm": "node", "uid": 2003, "cgroup": login(2003), "exe": "/run/real/u3/.vscode-server/node", "io": 1},
    ]
    for pid, row in enumerate(rows, 100):
        h.process(pid, **row)
    h.put("proc/140/stat", "")
    h.put("proc/141/cgroup", login(2001))
    h.process(142, comm="half", io=1)
    h.put("proc/142/io", "read_bytes: 5\n")
    h.process(143, comm="odd", io=1)
    h.put("proc/143/io", "read_bytes: x\nwrite_bytes: 1\n")
    h.process(144, comm="empty")
    h.put("proc/144/io", "")
    # Cgroup v1: each controller has a tree, and a login's process may sit in a job by one.
    for pid, line in ((145, "4:memory:/slurm/uid_2001/job_7/step_0"), (146, "no cgroup line")):
        h.process(pid, comm="twofold", io=1)
        h.put(f"proc/{pid}/cgroup", f"{login(2001)}\n{line}\n")
    h.link("run/homes/user3", "/run/real/u3")
    h.put("run/real/u3/x", "")
    return [100 + n for n in range(len(rows))] + [140, 141, 142, 143, 144, 145, 146, 999]


def cases():
    out = Cases()
    h = Host()
    pids = crowd(h)
    out.ask("each process", h, *(["describe", pid] for pid in pids))
    # Each editor's server, and what is installed beside it or only looks so.
    paths = [".vscode-server/bin/a/node", ".vscode-server-insiders/node", ".vscodium-server/bin/a/node", ".vscodium-server-insiders/bin/a/node", ".cursor-server/bin/a/node", ".windsurf-server/bin/a/node", ".devin-server/bin/a/node",
             ".cache/JetBrains/RemoteDev/dist/a_b/bin/idea", ".cache/JetBrains/RemoteDev/dist/a_b/jbr/bin/java", ".cache/JetBrains/RemoteDev/dist/a_b/plugins/x/bin/y", ".cache/JetBrains/RemoteDev/dist/a_b/jbr/bin/javac", ".zed_server/zed-remote-server-stable-1.0", ".zed_server/x/zed-remote-server-y", ".zed_server/y",
             ".cursor-server/bin/a/node_modules/rg", ".cursor-server/bin/a/xnode", ".cursor-server/bin/a/node2", ".cursor-servers/node", "x/.cursor-server/node"]
    more = Host()
    for n, path in enumerate(paths):
        more.process(200 + n, comm="x", io=1, exe=f"/home/user1/{path}")
        more.process(300 + n, comm="x", io=1, exe=f"/home/user2/{path} (deleted)")
        more.process(400 + n, comm="x", io=1, uid=5000, cgroup=login(5000), exe=f"/home/any/{path}")
    out.ask("each editor's server", more, *(["describe", n + pid] for n in (200, 300, 400) for pid in range(len(paths))))
    out.ask("each person's", h, *(["sample", uid, None] for uid in (2001, 2002, 2003, 0, 5000, 4242)))
    h = Host()
    h.put("run/disk/file", "")
    h.process(100, comm="works there", cwd="/run/disk", io=1)
    h.process(101, comm="holds a file", cwd="/proc/self", fds=("/dev/null", ("/run/disk/file", "file")), io=1)
    h.process(102, comm="holds one closed", cwd="/proc/self", fds=("/run/disk/none", "socket:[5]"), io=1)
    h.process(103, comm="holds nothing there", cwd="/dev", fds=("/dev/null",), io=1)
    h.process(104, comm="hides", cwd="/run/disk", io=1)
    h.spec["dirs"].remove("proc/104/fd")
    h.process(105, comm="holds one unmounted since", cwd="/dev", fds=("/run/disk/x",), io=1, mounts={20: ("8:1", "/"), 21: ("0:5", "/dev")})
    h.process(106, comm="sees another disk there", cwd="/run/disk", io=1, mounts={**MOUNTS, 24: ("8:32", "/run/disk")})
    h.process(107, comm="no mount table", cwd="/run/disk", fds=("/run/disk/x",), io=1, mounts={})
    h.process(108, comm="no directory of its own", fds=("/run/disk/x",), io=1)
    h.put("proc/self/mountinfo", mountinfo(MOUNTS))
    out.ask("who has a file on a disk", h, ["sample", 2001, "/run/disk"], ["sample", 2001, "/dev"], ["sample", 2001, "/run/disk/../disk/"], ["sample", 2001, "/run/diskette"], ["sample", 2001, None])
    h = Host()
    h.put("sys/fs/cgroup/user.slice/user-2001.slice/io.stat", "8:0 rbytes=10 wbytes=5 rios=1 wios=1\n8:16 rbytes=1 wbytes=2 rbytes=7\n\n9:1\n9:2 rbytes=x wbytes=-1 x=5 wbytes\n253:0 rbytes=1 wbytes=1\n")
    out.ask("the slice's bytes", h, *(["slice_bytes", uid, disk] for uid in (2001, 2002) for disk in (None, "8:16", "8:0", "9:0", "9:1", "9:2", "")))
    out.ask("a mount on no disk", h, ["devices", "/run", "/sys"], ["devices", "/none", "/sys"])
    out.ask("names", Host(), *named_calls())
    ends(out)
    # A home on a filesystem that does not answer is known by its name.
    h = Host()
    h.dead("/run/dead")
    h.put("etc/passwd", h.files["etc/passwd"] + "away:x:2009:2009::/run/dead/away:/bin/bash\n")
    for pid, exe in ((100, "/run/dead/away/.vscode-server/node"), (101, "/run/dead/other/.vscode-server/node"), (102, "/run/dead/away/node")):
        h.process(pid, uid=2009, comm="node", cgroup=login(2009), exe=exe, cwd="/run/dead", fds=("/run/dead/x",), io=1)
    out.ask("a home and its files on a dead filesystem", h, *(["describe", pid] for pid in (100, 101, 102)), ["sample", 2009, "/run/dead"], ["devices", "/run/dead", "/sys"])
    return out


def named_calls():
    def process(pid, bytes_, keep=False, **more):
        return {"pid": pid, "comm": f"p{pid}", "bytes": bytes_, "keep": keep, **more}
    now = {"10:7": process(10, 7 * G), "11:7": process(11, 2 * G, True), "12:7": process(12, 5 * G), "20:9": process(20, 9 * G)}
    before = {"bytes": {"10:7": G, "11:7": 0, "12:7": 5 * G}, "slice": 10 * G}
    yield ["named", now, 18 * G, before]
    yield ["named", now, 30 * G, before]
    yield ["named", now, None, before]
    yield ["named", now, 10 * G, before]
    yield ["named", now, 9 * G, before]
    yield ["named", now, 18 * G, {**before, "slice": None}]
    yield ["named", {}, 5, {"bytes": {}, "slice": 1}]
    yield ["remember", now, 18 * G]
    yield ["remember", {"1:1": process(1, None)}, None]
    for seed in range(300):
        r = random.Random(seed)
        now, bytes_ = {}, {}
        for pid in range(10, 10 + r.randint(0, 6)):
            key = f"{pid}:7"
            now[key] = process(pid, r.choice((None, 0, 5, 7, 100, 3 * G)), r.random() < 0.3, **({"on": r.random() < 0.7} if seed % 3 else {}))
            if r.random() < 0.9:
                bytes_[key] = r.choice((None, 0, 5, 99, G))
        yield ["named", now, r.choice((None, 0, 50, 100, G, 5 * G)), {"bytes": bytes_, "slice": r.choice((None, 0, 50, G))}]


def ends(out):
    def add(name, uid=2001, key=None, change=None, **what):
        h = Host()
        term, end = what.pop("term", "die"), what.pop("end", "gone")
        pid = h.real(term, end, **{"comm": "rsync", "io": 1, **what})
        if change:
            h.changes(f"proc/{pid}/{change[0]}", *change[1:])
        out.ask(f"end: {name}", h, ["end", key or h.key(pid), uid])
    add("one that goes")
    add("one that ignores SIGTERM", term="ignore")
    add("one no signal ends", end="stay")
    add("another start", key="2:1")
    add("a number nobody has", key="999:5")
    add("another's", uid=2002)
    add("a shell on a terminal", session=2, tty=5)
    add("an editor's server", exe=SERVER)
    add("root's in their slice", ids=[0, 0, 0, 0])
    add("theirs in another's slice", cgroup=login(2002))
    add("a job's", cgroup=JOB)
    add("one whose bytes cannot be read", io=None)
    mine = login(2001) + "\n"
    add("one in a job by the last look", change=("cgroup", JOB + "\n", mine))
    add("another process by the last look", change=("stat", "2 (x) S 1 2 2 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 5 0 0\n"))


BREAKS = [
    ("login_procs", "editors.is_server(exe, None) and editors.is_server(exe, home_of(uid))", "editors.is_server(exe, None)"),
    ("login_procs", "if kind != \"none\" or not owner:", "if not owner:"),
    ("login_procs", "(session == str(pid) and terminal != \"0\")", "(session == str(pid))"),
    ("login_procs", "row[\"uid\"] == uid == row[\"slice_uid\"]", "row[\"slice_uid\"] == uid"),
    ("login_procs", "and not row[\"ended\"]", ""),
    ("login_procs", ".removesuffix(\" (deleted)\")  # replaced", "  # replaced"),
    ("editors", 'f"/{name}/{folder}/" if name else', 'f"/{folder}/" if name else'),
    ("editors", 'f"/{name}/{folder}/" if name', 'f"/{name}/{folder}" if name'),
    ("editors", "re.fullmatch(SERVERS[folder], below)", "re.match(SERVERS[folder], below)"),
    ("editors", '_NODE = r"(.*/)?node"', '_NODE = r".*node"'),
    ("procfs", "len(point) >= len(best[1])", "len(point) > len(best[1])"),
    ("procfs", "path.startswith(point.rstrip(\"/\") + \"/\")", "path.startswith(point)"),
    ("login_procs", "        if moved <= 0:", "        if moved <= 100:"),
    ("login_procs", "min(d, moved)", "d"),
    ("login_procs", "if p.get(\"on\", True)}", "if True}"),
    ("login_procs", "whole = max(whole, moved)", "pass"),
    ("login_procs", "before[\"bytes\"].get(key, 0) is not None", "True"),
    ("login_procs", "(-r[\"part\"], r[\"pid\"])", "(r[\"part\"], r[\"pid\"])"),
    ("login_procs", "or row[\"keep\"]:", ":"),
    ("login_procs", "or row[\"slice_uid\"] != uid", ""),
    ("login_procs", "if values.get(k, \"\").isdigit()", "if k in values and values[k] != \"x\""),
    ("login_procs", "if procfs.mount_above(table, cwd) == device:", "if False:"),
    ("login_procs", "return any(table.get(one[1], (None,))[0] == device for one in found if one)", "return False"),
]
# fmt: on
