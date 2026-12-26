"""The scratch space's cleanup on throwaway trees: what it lists, dates, keeps and removes, whoever
changes a directory under it. Every run is one day of the timer, its plan of the day before made
by the case."""

import json
import os
import random
import resource
import sys
from pathlib import Path

import stub
import world
from judge import Case
from trees import own_words, RENAMED, DAY, NOW, aged, case, fault

# A tree of a thousand levels is walked by the judge too, and pathlib and json recurse.
sys.setrecursionlimit(20000)
_, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE, (min(_hard, 1 << 16), _hard))

ALICE, BOB, STRANGER, SERVICE, SYSTEM = 5001, 5002, 4242, 22078, 999
GRACE, STALE = 14, 60
ROOT = "{dir}/scratch"
MASKS = (
    fault("scratch-space-purge"),
    RENAMED,
    (r'"ident": \[\d+, \d+, (\d+)\]', r'"ident": [device, inode, \1]', "a tree is made anew for each run"),
    (r"\.(LIST|\.purge-list)\.[0-9a-f]{12}", r"\1.random", "a temporary name is random"),
    (
        r'"used": 1[789]\d{8}(\.\d+)?',
        '"used": now',
        "the change time of a file made meanwhile is the real clock's",
    ),
)
LOGIN_DEFS = "# as shipped\nUID_MIN  1000\nUID_MAX 60000\n"
# The group every file of the judge has.
GROUPS = f"vision:x:{os.getgid()}:alice,carol\nother:x:601:dave\n"
TOLD, MISSED = "slurm_usage_report_purge_told_timestamp_seconds", "slurm_usage_report_purge_undelivered"
AT = float(NOW)


def config(**settings):
    return {"root": ROOT, "projects": f"{ROOT}/projects", "people": {"alice": ALICE, "bob": BOB}, "list_name": ".purge-list",
            "stale_days": STALE, "grace_days": GRACE, "max_entries": 100000, "cleanup_top": 5, "state": "{dir}/state.json",
            "textfile": "{dir}/out/s.prom", "textfile_kept": "{dir}/kept/s.prom", "removed": "{dir}/removed.json",
            "notice_required": False, "prometheus_url": "", "notice_host": "", **settings}  # fmt: skip


def told(name, tried=(), lost=(), **answer):
    """A Prometheus with who was told when: (user, host, when) each, and whom no notice reached."""

    def row(value, user, host):
        labels = {k: v for k, v in (("user", user), ("scratch_host", host)) if v is not None}
        return stub.sample(value, **labels)

    return stub.url(name, **({"series": {TOLD: [row(str(at), user, host) for user, host, at in tried],
                                         MISSED: [row("1", user, host) for user, host in lost]}} | answer))  # fmt: skip


class Tree:
    """What a run finds: files and folders with their age in days, their owner and their size."""

    def __init__(self, *entries, then=None):
        self.entries, self.then = entries, then

    def __call__(self, directory):
        root = directory / "scratch"
        made = {root}
        for name in ("alice", "bob", "projects"):
            (root / name).mkdir(parents=True, exist_ok=True)
        for rel, days, *more in self.entries:
            what = more[0] if more else {}
            path = root / os.fsdecode(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            kind = what.get("kind", "file")
            if kind == "file":
                path.write_bytes(b"x" * what.get("size", 1))
                if "sparse" in what:  # as large as it says, and nothing on the disk
                    os.truncate(path, what["sparse"])
            elif kind == "dir":
                path.mkdir(exist_ok=True)
            elif kind == "link":
                path.symlink_to(what.get("to", "/etc/passwd"))
            elif kind == "fifo":
                os.mkfifo(path)
            made.add(path)
        # A directory is as old as what the case says of it, else long unused: its time is what
        # was done in it last, and making it was that.
        said = {root / os.fsdecode(e[0]) for e in self.entries}
        for path in root.rglob("*"):
            if path not in said and path.is_dir() and not path.is_symlink():
                aged(path, 200)
        for rel, days, *more in self.entries:
            aged(root / os.fsdecode(rel), days, read=(more[0] if more else {}).get("read"))
        if self.then:
            self.then(directory)

    def owners(self, directory):
        """Whose each entry is: alice's below her directory and the projects, bob's below his."""
        root, lines = directory / "scratch", []
        said = {str(root / os.fsdecode(e[0])): e[2] for e in self.entries if len(e) > 2}
        for path in [root, *root.rglob("*")]:
            what, inode = said.get(str(path), {}), path.lstat().st_ino
            uid = what.get("uid", BOB if str(path).startswith(f"{root}/bob") else ALICE)
            lines.append(f"?owner\t{inode}\t{uid}")
            if what.get("elsewhere"):
                lines.append(f"?device\t{inode}")
        return lines


def host(directory):
    return [
        "?path\t/etc/login.defs\t{dir}/login.defs",
        "?path\t/proc/self/mountinfo\t{dir}/mountinfo",
        "?passwd\t{dir}/passwd",
        "?group\t{dir}/group",
    ]


def mountinfo(options="rw,relatime", kind="xfs", more=""):
    return f"21 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n30 21 9:0 / {{dir}}/scratch {options} shared:1 - {kind} /dev/md0 rw{more}\n"


def purge(name, tree, settings=None, *, state=None, check=False, lines=(), jobs=(), files=None, owned=True, act="purge", mounts=None, **more):  # fmt: skip
    text = settings if isinstance(settings, (str, bytes)) else json.dumps(settings or config())
    jobs = jobs if isinstance(jobs, str) else reply(jobs)
    every = {"config.json": text, "login.defs": LOGIN_DEFS, "mountinfo": mounts or mountinfo(), "passwd": "root:x:0:0::/:/x\n", "group": GROUPS,
             "answers/scontrol": f"cat <<'THE END'\n{jobs}\nTHE END\n", "out/keep": "", **(files or {})}  # fmt: skip
    if state is not None:
        every["state.json"] = state if isinstance(state, (str, bytes)) else json.dumps(state)

    def made_up(directory):
        own = tree.owners(directory) if owned and isinstance(tree, Tree) else []
        return [*(lines(directory) if callable(lines) else lines), *host(directory), *own]

    args = ("{dir}/config.json", *act.split(), *(["--check"] if check else []))
    return case(name, "scratch_space", args, every, host=made_up, prepare=tree, masks=MASKS, **more)


def reply(jobs):
    """scontrol's answer: (user, state) each."""
    record = json.loads((Path(__file__).parents[1] / "replies/slurm-26.05/jobs.json").read_text())["jobs"][0]
    return json.dumps(
        {
            "jobs": [
                {**record, "job_id": n, "user_name": user, "job_state": state}
                for n, (user, state) in enumerate(jobs)
            ]
        }
    )


def plan(*units, mode="enforce", version=3, **more):
    """The plan of the run before: (path below the root, files, bytes, what else) each, its date come."""
    due = {}
    for rel, files, size, *rest in units:
        what = rest[0] if rest else {}
        entry = {"user": what.pop("user", "alice"), "bytes": size, "files": files, "used": AT - 70 * DAY, "ident": [1, 2, ALICE], "dir": what.pop("dir", False),
                 "due": AT, "dated": AT - GRACE * DAY, "since": AT - 20 * DAY}  # fmt: skip
        due[f"{ROOT}/{rel}"] = {**entry, **what}
    return {"version": version, "mode": mode, "due": due, **more}


FOLDER = {"dir": True}


def cases():
    return [
        *commands(),
        *configs(),
        *walks(),
        *plans(),
        *notices(),
        *running(),
        *fills(),
        *races(),
        *gone(),
        *names(),
        *failures(),
        *serves(),
        *made_up(),
    ]


SIMPLE = Tree(("alice/old/a", 70, {"size": 5}), ("alice/old/sub/b", 90, {"size": 7}), ("alice/live/c", 1), ("alice/live/d", 70, {"size": 100}),
              ("alice/loose", 61), ("alice/new", 59), ("bob/data/x", 200, {"size": 3000}), ("projects/vision/set/y", 80, {"size": 11}),
              ("projects/vision/z", 75))  # fmt: skip
COME = plan(("alice/old", 2, 12, dict(FOLDER)), ("alice/live/d", 1, 100), ("alice/loose", 1, 1), ("bob/data", 1, 3000, {"dir": True, "user": "bob"}),
            ("projects/vision/set", 1, 11, dict(FOLDER)), ("projects/vision/z", 1, 1))  # fmt: skip


def come(*skip, **changes):
    """COME with other settings of its entries."""
    made = json.loads(json.dumps(COME))
    for path, entry in list(made["due"].items()):
        if path.split("scratch/")[1] in skip:
            del made["due"][path]
        else:
            entry.update(changes)
    return made


def commands():
    path, found = "{dir}/config.json", []
    for number, words in enumerate(((), (path,), (path, "nope"), (path, "purge", "check"), (path, "purge", "--check", "x"), (path, "serve", "--check"), ("purge", path),
                                    ("--help",), ("{dir}/none", "purge"), (path, "--check", "purge"), (path, "purge", "--Check"))):  # fmt: skip
        one = purge(f"arguments {number}: {words}", SIMPLE)
        one.args = words
        found.append(one)
    return found


def configs():
    good, found = config(), []
    broken = {"empty": "", "no JSON": "{]", "a list": "[]", "octets": b'{"root": "\xff"}', "a comment": {**good, "_comment": 1}, "unknown keys": {**good, "zz": 1, "a": 2},
              "retired keys": {**good, "burst_files": 1, "burst_share": "x", "burst_window": None}}  # fmt: skip
    for key in good:
        broken[f"without {key}"] = {k: v for k, v in good.items() if k != key}
        broken[f"{key} of the wrong kind"] = {**good, key: 1.5}
        broken[f"{key} null"] = {**good, key: None}
    changes = [
        {"stale_days": 0}, {"grace_days": 0}, {"stale_days": -1}, {"root": "scratch"}, {"projects": "projects"}, {"projects": ""}, {"removed": "removed.json"}, {"removed": ""},
        {"mode": "off"}, {"mode": "dry"}, {"mode": "report"}, {"mode": True}, {"mode": ""}, {"clock": "ctime"}, {"clock": "modification"}, {"mixed": "x"}, {"mixed": "keep"}, {"markers": None}, {"markers": []},
        {"markers": ["a/b"]}, {"markers": [""]}, {"markers": [5]}, {"markers": "x"}, {"keep_marker": "../x"}, {"keep_marker": "c"}, {"above_fill": 0}, {"above_fill": 1}, {"above_fill": True}, {"above_fill": "0.8"},
        {"above_fill": -0.1}, {"above_fill": 1.5}, {"down_to_fill": 0.7}, {"above_fill": 0.8, "down_to_fill": 0.9}, {"above_fill": 0.8, "down_to_fill": 0}, {"above_fill": 0.8, "down_to_fill": False},
        {"projects_kept": "yes"}, {"projects_kept": True}, {"notice_required": 1}, {"list_name": "LIST"}, {"people": {}}, {"cleanup_top": 0}, {"cleanup_top": 1}, {"people": {"ghost": 1, "alice": ALICE}},
        {"people": {"alice": str(ALICE)}}, {"people": {"alice": ALICE, "twin": ALICE}}, {"root": "{dir}/none"}, {"projects": "{dir}/none"}, {"projects": "{dir}/elsewhere"}, {"stale_days": 1}, {"stale_days": 85}, {"grace_days": 1}, {"root": "{dir}/scratch/"},
        {"clock": "x", "mode": "y", "stale_days": 0}, {"textfile_kept": "{dir}/a/b/c.prom"},
    ]  # fmt: skip
    broken.update((f"{n}: {change}", {**good, **change}) for n, change in enumerate(changes))
    for name, settings in broken.items():
        found.append(purge(f"config {name}", SIMPLE, settings, state=COME))
    return found


def walks():
    """What is a unit: by its age, its owners, what marks it whole and where the walk ends."""
    found = []
    old = [("alice/p/a", 70), ("alice/p/q/b", 80), ("alice/p/q/c", 90)]
    trees = {
        "a folder all unused": Tree(*old), "a file in use below": Tree(*old, ("alice/p/q/r/s", 1)), "a file just in use": Tree(("alice/p/a", STALE), ("alice/p/b", 70)), "a file just unused": Tree(("alice/a", STALE + 0.00002), ("alice/b", 0)),
        "read lately": Tree(("alice/p/a", 90, {"read": 2}), ("alice/p/b", 90)), "a directory changed lately": Tree(*old, ("alice/p/q", 3, {"kind": "dir"})), "an empty folder": Tree(("alice/p/e", 90, {"kind": "dir"}), ("alice/n", 1)),
        "an empty folder made lately": Tree(("alice/p/e", 9, {"kind": "dir"})), "another's file": Tree(*old, ("alice/p/q/bobs", 70, {"uid": BOB})), "a stranger's file": Tree(*old, ("alice/p/q/s", 70, {"uid": STRANGER})),
        "root's file": Tree(*old, ("alice/p/q/r", 70, {"uid": 0}), ("alice/roots", 70, {"uid": 0})), "a system account's file": Tree(*old, ("alice/p/s", 70, {"uid": SYSTEM})), "a service's file": Tree(*old, ("alice/p/s", 70, {"uid": SERVICE})),
        "a stranger's in a collaboration folder": Tree(("projects/audio/a", 70, {"uid": STRANGER}), ("projects/audio/d/b", 70), ("projects/audio/d/c", 70, {"uid": BOB})), "another's directory": Tree(*old, ("alice/p/q", 100, {"kind": "dir", "uid": BOB})),
        "a repository in use": Tree(("alice/r/.git/HEAD", 1), ("alice/r/a", 90), ("alice/r/s/b", 90)), "a repository unused": Tree(("alice/r/.git/HEAD", 90), ("alice/r/a", 90)), "an environment": Tree(("alice/r/pyvenv.cfg", 100), ("alice/r/lib/x", 90), ("alice/r/lib/y", 2)),
        "a marker that is a folder": Tree(("alice/r/snapshots/x", 90), ("alice/r/y", 1), ("alice/r/z", 90)), "a marker in the person's own": Tree(("alice/setup.py", 90), ("alice/x", 90), ("alice/y", 1)), "a marker above": Tree(("alice/r/Cargo.toml", 90), ("alice/r/a/b/c/d", 90), ("alice/r/a/b/e", 1)),
        "a link unused": Tree(("alice/l", 90, {"kind": "link"}), ("alice/m", 90, {"kind": "link", "to": "{dir}/scratch/bob"}), ("alice/p/n", 90, {"kind": "link", "to": "gone"})), "a pipe": Tree(*old, ("alice/p/fifo", 90, {"kind": "fifo"})),
        "another file system": Tree(*old, ("alice/p/q", 100, {"kind": "dir", "elsewhere": True})), "a file of another file system": Tree(*old, ("alice/p/a", 100, {"elsewhere": True})), "a person's directory elsewhere": Tree(*old, ("alice", 100, {"kind": "dir", "elsewhere": True})),
        "nothing at all": Tree(), "a person with a file for a directory": Tree(("alice/x", 90), then=lambda at: ((at / "scratch/bob").rmdir(), (at / "scratch/bob").write_text("x"))), "a person whose directory is a link": Tree(("alice/x", 90), then=lambda at: ((at / "scratch/bob").rmdir(), (at / "scratch/bob").symlink_to("alice"))),
        "a list left": Tree(("alice/.purge-list", 90), ("alice/x", 1), ("bob/.purge-list", 1), ("bob/d/.purge-list", 90)), "files beside the folders": Tree(("projects/x", 90), ("projects/.hidden/y", 90)), "a project in a person's name": Tree(("projects/alice/a", 90), ("projects/alice/b/c", 90)),
        "from after now": Tree(("alice/a", -5), ("alice/b", 90)), "before 1970": Tree(("alice/a", 40000), ("alice/b/c", 30000)), "hard links": Tree(*old, then=lambda at: (os.link(at / "scratch/alice/p/a", at / "scratch/alice/p/same"), aged(at / "scratch/alice/p", 90))),
        # Between them more than 64 bits hold; both in use, so that no figure of theirs is told.
        "two sparse files past every disk": Tree(("alice/live/a", 1, {"sparse": 7 << 60}), ("alice/live/b", 1, {"sparse": 7 << 60}), ("alice/old/x", 90)),
        "root's folder beside": Tree(("alice/logs/a", 90, {"uid": 0, "size": 9}), ("alice/logs/b", 90)), "root's folder beside one of theirs": Tree(("alice/logs/a", 90, {"uid": 0, "size": 9}), ("alice/mine/x", 90)), "root's alone": Tree(("alice/logs/a", 90, {"uid": 0, "size": 9})),
    }  # fmt: skip
    for name, tree in trees.items():
        found.append(purge(f"walk: {name}", tree))
        found.append(
            purge(
                f"walk: {name}, mixed keep, by changes",
                tree,
                config(mixed="keep", clock="modification", keep_marker="a", projects_kept=True),
            )
        )
    for number in (*range(0, 16), 20, 40):
        found.append(
            purge(
                f"cut short after {number}",
                SIMPLE,
                config(max_entries=number),
                state=come(told=AT - 15 * DAY, deferred=AT - 3 * DAY),
            )
        )
    crowd = Tree(
        *((f"alice/runs/r{n % 9}/f{n}", 60 + n % 7, {"size": n}) for n in range(400)),
        *((f"bob/k{n}/x", 61 + n % 5, {"size": n * 7}) for n in range(70)),
    )
    found.append(purge("a crowd", crowd))
    found.append(purge("a crowd, cut short", crowd, config(max_entries=300)))
    facts = json.dumps({"service_uids": [SERVICE, "4242"]})
    for name, files in (
        ("with the service accounts named", {"site.json": facts}),
        ("with facts that are broken", {"site.json": "{"}),
        ("with no list of service accounts", {"site.json": '{"service_uids": ["x"]}'}),
        ("with facts from before the services were in them", {"site.json": "{}"}),
        ("without facts", {}),
    ):
        found.append(
            purge(name, trees["a service's file"], files=files, env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"})
        )
        found.append(
            purge(
                f"{name}, a stranger's",
                trees["a stranger's file"],
                files=files,
                env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
            )
        )
    for number, text in enumerate(
        ("", "UID_MIN 5002\n", "#UID_MIN 9\nUID_MIN x\nUID_MIN 4243 # x\n", "UID_MIN\n", "UID_MIN -5\n")
    ):
        found.append(purge(f"login.defs {number}", trees["a stranger's file"], files={"login.defs": text}))
    nofollow = [("modification", mountinfo("rw,noatime")), *(("access", m) for m in (
        mountinfo("rw,noatime"), mountinfo("rw"), mountinfo(kind="nfs4"), mountinfo(kind="fuse.sshfs"), mountinfo(kind="gpfs"), "", "nonsense\n - \n", mountinfo() + "31 30 9:1 / {dir}/scratch rw,noatime - ext4 /dev/x rw\n",
        mountinfo().replace("{dir}/scratch", "{dir}/scrat"), mountinfo() + "31 30 9:1 / {dir}/scratch/alice rw,noatime - ext4 /dev/x rw\n", "21 1 8:1 / / rw - overlay o rw\n"))]  # fmt: skip
    for number, (clock, table) in enumerate(nofollow):
        found.append(
            purge(
                f"mounts {number}, by {clock}", SIMPLE, config(clock=clock), state=COME, mounts=table or "\n"
            )
        )
    for one in found:  # PORTING.md, Known differences: the Python counts on, a figure of the Rust has 64 bits
        if "sparse" in one.name:
            one.masks = (
                *MASKS,
                (f"{14 << 60}|{(1 << 63) - 1}", "past every disk", "a figure of the Rust's has 64 bits"),
            )
    return found


def plans():
    """Which dates are kept, given, taken back; what a plan of another kind is worth."""
    found = []
    states = {
        "none": None, "with nothing": plan(), "come": COME, "to come": come(due=AT + 1), "come long ago": come(due=AT - 90 * DAY), "without dates": come(due=None, dated=None), "deferred": come(deferred=AT - 40 * DAY),
        "told and deferred": come(told=AT - 15 * DAY, deferred=AT - 40 * DAY), "of report": {**COME, "mode": "report"}, "of no mode": {**COME, "mode": None}, "of an older cleanup": {**COME, "version": 2}, "of no version": {"due": COME["due"]},
        "of report, with nothing": plan(mode="report"), "empty text": "", "no JSON": "{", "a list": "[]", "without due": {"version": 3}, "due a list": {"version": 3, "due": []}, "octets": b"\xff", "of other sizes": come(bytes=5), "of other counts": come(files=9),
        "of the other kind": come(dir=None), "since long ago": come(since=AT - 300 * DAY), "of another person": come(user="bob"), "with entries of no kind": {**COME, "due": {**COME["due"], f"{ROOT}/alice/old": 5, f"{ROOT}/alice/loose": None}},
        "of what is gone": plan(("alice/gone", 3, 4), ("alice/old/a", 1, 5), ("ghost/x", 1, 1, {"user": "ghost"})),
    }  # fmt: skip
    for name, state in states.items():
        found.append(purge(f"a plan {name}", SIMPLE, state=state))
        found.append(purge(f"a plan {name}, only said", SIMPLE, state=state, check=True))
        found.append(purge(f"a plan {name}, on report", SIMPLE, config(mode="report"), state=state))
        found.append(
            purge(
                f"a plan {name}, kept projects",
                SIMPLE,
                config(projects_kept=True, above_fill=None, removed=""),
                state=state,
            )
        )
    own_words([case for case in found if "a plan a list" in case.name], "scratch-space-purge")
    nested = Tree(
        ("alice/a/b/c/x", 70),
        ("alice/a/b/c/y", 90),
        ("alice/a/n", 1),
        ("alice/k/l/m/z", 90),
        ("alice/k/l/w", 90),
        ("alice/k/v", 1),
        ("projects/audio/d/e", 90),
        ("projects/audio/n/o", 90),
        ("projects/audio/n/p", 1),
    )
    state = plan(
        ("alice/a/b", 2, 2, dict(FOLDER)),
        ("alice/k/l", 2, 2, dict(FOLDER)),
        ("projects/audio/d", 1, 1, dict(FOLDER)),
        ("projects/audio/n/o", 1, 1),
    )
    found.append(purge("directories emptied by the removal", nested, state=state))
    chain = Tree(("alice/a/b/c/x", 90, {"uid": BOB}), ("alice/a/b/c", 90, {"kind": "dir"}), ("alice/w", 1))
    found.append(
        purge(
            "directories emptied one above the other",
            chain,
            state=plan(("alice/a/b/c/x", 1, 1, {"user": "bob"})),
        )
    )
    clones = Tree(*((f"alice/top/{n}/x", 70 + n, {"size": n + 1}) for n in range(5)), ("alice/top/live", 1))
    found.append(
        purge(
            "many units of one top",
            clones,
            state=plan(*((f"alice/top/{n}", 1, n + 1, dict(FOLDER)) for n in range(5))),
        )
    )
    return found


def notices():
    """A unit goes only after a notice that reached its owner while it was dated."""
    found = []
    records = {
        "nobody": {}, "alice long ago": {"tried": [("alice", "s1", AT - 100 * DAY)]}, "alice in time": {"tried": [("alice", "s1", AT - GRACE * DAY)]}, "alice a day late": {"tried": [("alice", "s1", AT - 13 * DAY)]},
        "both": {"tried": [("alice", "s1", AT - 14 * DAY), ("bob", "s1", AT - 14 * DAY)]}, "another host's": {"tried": [("alice", "s2", AT - 14 * DAY)]}, "two for one": {"tried": [("alice", "s1", AT - 14 * DAY), ("alice", "s2", AT - DAY), ("alice", "s1", AT - 20 * DAY)]},
        "one not reached": {"tried": [("alice", "s1", AT - 14 * DAY)], "lost": [("alice", "s1"), ("bob", "s1")]}, "without a host": {"tried": [("alice", None, AT - 14 * DAY)]}, "without a user": {"tried": [(None, "s1", 5.0), ("", "s1", 5.0), ("alice", "s1", AT - 14 * DAY)]},
        "a refusal": {"status": 422, "body": '{"status": "error", "error": "bad"}'}, "no JSON": {"body": "nope"}, "a cut answer": {"short": 50}, "an error": {"body": '{"status": "error", "error": "x"}'}, "a value of NaN": {"tried": [("alice", "s1", float("nan"))]},
    }  # fmt: skip
    for number, (name, record) in enumerate(records.items()):
        url = told(f"scratch-{number}", **record)
        for host_name in ("s1", ""):
            for state, planned in (
                ("come", COME),
                ("told", come(told=AT - 14 * DAY)),
                ("told before its date", come(told=AT - 50 * DAY)),
                ("deferred", come(deferred=AT - 60 * DAY)),
            ):
                found.append(
                    purge(
                        f"told: {name}, of {host_name or 'any host'}, {state}",
                        SIMPLE,
                        config(notice_required=True, prometheus_url=url, notice_host=host_name),
                        state=planned,
                    )
                )
        found.append(
            purge(
                f"told: {name}, on report",
                SIMPLE,
                config(notice_required=True, prometheus_url=url, mode="report"),
                state=COME | {"mode": "report"},
            )
        )
    found.append(purge("told: no Prometheus", SIMPLE, config(notice_required=True), state=COME))
    found.append(purge("told: no Prometheus, nothing due", SIMPLE, config(notice_required=True)))
    found.append(
        purge(
            "told: a Prometheus that is not there",
            SIMPLE,
            config(notice_required=True, prometheus_url="http://127.0.0.1:9/x"),
            state=COME,
        )
    )
    return found


def running():
    """A running job's files wait once."""
    found = []
    for name, jobs in {
        "none": (), "alice's": [("alice", ["RUNNING"])], "alice's to start": [("alice", ["PENDING"])], "alice's configuring": [("alice", ["RUNNING", "CONFIGURING"])], "alice's completing": [("alice", ["COMPLETED", "COMPLETING"])], "suspended": [("alice", ["SUSPENDED"])],
        "ended": [("alice", ["COMPLETED"])], "carol's, of vision": [("carol", ["RUNNING"])], "a stranger's": [("dave", ["RUNNING"])], "several": [("carol", ["RUNNING"]), ("alice", ["RUNNING"]), ("bob", ["RUNNING"])], "of no state": [("alice", [])],
        "one of a number, not a name": [("1001", ["RUNNING"])], "one of nobody's name, ended": [("", ["COMPLETED"])],
        "no JSON": "{", "of another shape": "[]", "nothing": "", "without fields": '{"jobs": [{"user_name": "alice"}]}',
    }.items():  # fmt: skip
        for state, planned in (("come", COME), ("deferred", come(deferred=AT - 60 * DAY))):
            found.append(purge(f"jobs: {name}, {state}", SIMPLE, state=planned, jobs=jobs))
        found.append(
            purge(
                f"jobs: {name}, on report",
                SIMPLE,
                config(mode="report"),
                state=COME | {"mode": "report"},
                jobs=jobs,
            )
        )
    team = [("dave", ["RUNNING"])]
    audio = Tree(("projects/audio/a", 90), ("projects/vision/b", 90))
    both = plan(("projects/audio/a", 1, 1), ("projects/vision/b", 1, 1))
    for name, text in (
        ("dave's", f"audio:x:{os.getgid()}:dave,erin\n"),
        ("nobody's", f"audio:x:{os.getgid()}:\n"),
        ("no group", "other:x:1:dave\n"),
    ):
        found.append(
            purge(
                f"a member's job: {name}",
                audio,
                state=both,
                jobs=team,
                files={"group": text},
            )
        )
    found.append(
        purge("Slurm fails", SIMPLE, state=COME, files={"answers/scontrol": "echo down >&2; exit 1\n"})
    )
    found.append(
        purge("Slurm fails, nothing due", SIMPLE, files={"answers/scontrol": "echo down >&2; exit 1\n"})
    )
    found.append(purge("no Slurm client", SIMPLE, state=COME, env={"PATH": "/nowhere"}))
    return found


def fills():
    """Dates by how full the file system is."""
    found = []
    three = Tree(
        *(
            (f"alice/{n}/out", days, {"size": 100})
            for n, days in (("oldest", 300), ("older", 200), ("old", 100))
        ),
        ("bob/same", 200, {"size": 100}),
    )
    dated = plan(("alice/oldest", 1, 100, dict(FOLDER)), ("alice/older", 1, 100, dict(FOLDER)))
    undated = plan(
        ("alice/oldest", 1, 100, {**FOLDER, "due": None, "dated": None}),
        ("alice/older", 1, 100, {**FOLDER, "due": None, "dated": None, "deferred": AT - 5 * DAY}),
    )
    half = plan(
        ("alice/oldest", 1, 100, {**FOLDER, "due": AT + 40 * DAY}), ("alice/older", 1, 100, dict(FOLDER))
    )
    for high, low in ((0.8, 0.7), (0.8, None), (0.85, 0.8), (0.123456789, 0.1), (0.8, 0.8)):
        for used in (100, 700, 701, 799, 800, 801, 850, 880, 1000):
            for name, state in (("no plan", None), ("dated", dated), ("undated", undated), ("half", half)):
                if (high, low) != (0.8, 0.7) and (name != "dated" or used not in (100, 801, 880)):
                    continue
                found.append(
                    purge(
                        f"{used} of 1000, over {high} to {low}: {name}",
                        three,
                        config(above_fill=high, down_to_fill=low),
                        state=state,
                        lines=[f"space\t1\t1000\t{1000 - used}\t{1000 - used}"],
                    )
                )
    for mode in ("enforce", "report"):
        full = "space\t1\t1000\t500\t120"
        found.append(
            purge(
                f"what root alone may still fill, on {mode}",
                three,
                config(above_fill=0.8, down_to_fill=0.7, mode=mode),
                state=dated | {"mode": mode},
                lines=[full],
            )
        )
        found.append(
            purge(
                f"the fill cannot be read, on {mode}",
                three,
                config(above_fill=0.8, mode=mode),
                state=dated | {"mode": mode},
                lines=["space\t5"],
            )
        )
        found.append(
            purge(
                f"a file system of no size, on {mode}",
                three,
                config(above_fill=0.8, mode=mode),
                state=dated | {"mode": mode},
                lines=["space\t1\t0\t0\t0"],
            )
        )
        found.append(
            purge(
                f"the fill, only said, on {mode}",
                three,
                config(above_fill=0.8, down_to_fill=0.7, mode=mode),
                state=dated | {"mode": mode},
                lines=[full],
                check=True,
            )
        )
    return found


def races():
    """Somebody as fast as the cleanup: every way from the look to the act."""
    found, tree = (
        [],
        Tree(
            ("alice/old/a", 70),
            ("alice/old/sub/b", 70),
            ("alice/old/sub/c", 70),
            ("alice/f", 70),
            ("alice/n", 1),
            ("bob/data/a", 70),
            ("bob/data/sub/b", 70),
            ("bob/n", 1),
        ),
    )
    state = plan(("alice/old", 3, 3, dict(FOLDER)), ("alice/f", 1, 1))
    here, young = "cd scratch/alice", f"/usr/bin/touch -h -d @{NOW - DAY}"
    aside = f"{here}; /usr/bin/mv old real; /usr/bin/ln -s ../bob/data old"
    copied = f"{here}; /usr/bin/cp -r old other; /usr/bin/mv old real; /usr/bin/mv other old"
    before = {
        "a folder swapped for a link": aside, "a folder swapped for a copy": copied, "a folder swapped for a file": f"{here}; /usr/bin/mv old real; echo >old", "a file swapped for a link": f"{here}; /usr/bin/ln -sf ../bob/data/a f",
        "a file swapped for a folder": f"{here}; /usr/bin/rm f; /usr/bin/mkdir f", "a file replaced": f"{here}; echo new >g; /usr/bin/touch -d @{NOW - 90 * DAY} g; /usr/bin/mv g f", "a file read": f"/usr/bin/touch -a -d @{NOW - DAY} scratch/alice/f",
        "a file written deep": f"{young} scratch/alice/old/sub/c", "a file made deep": f"echo >scratch/alice/old/sub/new; {young} scratch/alice/old/sub/new scratch/alice/old/sub", "all of it gone": f"{here}; /usr/bin/rm -r old f",
        "the person's directory swapped": "cd scratch; /usr/bin/mv alice real; /usr/bin/ln -s bob alice", "a pipe made deep": "/usr/bin/mkfifo scratch/alice/old/sub/pipe", "a link made deep": "/usr/bin/ln -s ../../../bob/data scratch/alice/old/sub/link",
        "the root swapped": "/usr/bin/mv scratch real; /usr/bin/ln -s real scratch", "a folder that no longer opens": "/usr/bin/chmod 0 scratch/alice/old/sub",
    }  # fmt: skip
    for name, command in before.items():
        found.append(
            purge(
                f"before the removal: {name}",
                tree,
                state=state,
                files={"answers/scontrol": f"({command})\necho '{reply(())}'\n"},
            )
        )
    # The acts on "old": 1 its listing by the walk (3 with the way to sub, seen from old), then the removal's.
    for act, name in (
        ("list", "old"),
        ("list", "sub"),
        ("unlink", "a"),
        ("unlink", "b"),
        ("unlink", "c"),
        ("unlink", "sub"),
        ("unlink", "old"),
        ("unlink", "f"),
        ("list", "alice"),
        ("list", "scratch"),
        ("open", "..purge-list.*"),
        ("rename", ".purge-list"),
    ):
        for nth in range(1, 7 if act == "list" else 2):
            for what, command in (("swapped", aside), ("copied", copied), ("used", f"{young} scratch/alice/old/sub/* scratch/alice/old/a scratch/alice/f 2>/dev/null; :"), ("filled", f"for d in scratch/alice/old scratch/alice/old/sub; do echo >$d/new; {young} $d/new; done 2>/dev/null; :"),
                                  ("gone", "/usr/bin/rm -rf scratch/alice/old/sub scratch/alice/f"), ("a sub swapped", "cd scratch/alice/old && /usr/bin/mv sub ../real && /usr/bin/ln -s ../../bob/data sub; :")):  # fmt: skip
                line = f"?at\t{act}\t{name}\t{nth}\trun\t{command.replace('/usr/bin/mv old real;', '/usr/bin/mv old real 2>/dev/null &&').replace('/usr/bin/cp -r old other;', '/usr/bin/cp -r old other 2>/dev/null &&')}; :"
                # The Python looks at an entry by its path, through the link by then; the Rust in the
                # directory it holds open, which is still the one it listed (a test of the crate).
                if (act, name, nth, what) == ("list", "sub", 1, "swapped"):
                    continue
                found.append(purge(f"at {act} {name} {nth}: {what}", tree, state=state, lines=[line]))

    def beside(at):
        """A file of another file system waits outside the root, to be moved into a unit."""
        (at / "aside").mkdir()
        (at / "aside/mounted").write_text("x")
        aged(at / "aside/mounted", 90)

    def mounted(at):
        return [
            f"device\t{(at / 'aside/mounted').lstat().st_ino}",
            f"?owner\t{(at / 'aside/mounted').lstat().st_ino}\t{ALICE}",
        ]

    moved = f"/usr/bin/mv aside/mounted scratch/alice/old/sub/; /usr/bin/touch -d @{NOW - 90 * DAY} scratch/alice/old/sub"
    found.append(purge("before the removal: another file system within", Tree(*tree.entries, then=beside), state=state, lines=mounted,
                       files={"answers/scontrol": f"({moved})\necho '{reply(())}'\n"}))  # fmt: skip

    def elsewhere(at):
        (at / "elsewhere/vision/set").mkdir(parents=True)
        (at / "elsewhere/vision/set/y").write_text("x")
        for each in ("set/y", "set", ""):
            aged(at / "elsewhere/vision" / each, 90)

    outside = plan()
    outside["due"]["{dir}/elsewhere/vision/set"] = {
        **next(iter(plan(("x", 1, 1, dict(FOLDER)))["due"].values())),
        "user": "me",
    }
    found.append(purge("collaboration folders outside the root", Tree(*tree.entries, then=elsewhere),
                       config(projects="{dir}/elsewhere", people={"alice": ALICE, "me": os.getuid()}), state=outside))  # fmt: skip
    listed = Tree(
        ("alice/f", 70),
        ("bob/f", 70),
        ("alice/n", 1),
        then=lambda at: (
            [
                (at / "scratch" / who / ".purge-list").symlink_to("{dir}/victim".replace("{dir}", str(at)))
                for who in ("alice", "bob")
            ]
            and None
        ),
    )
    found.append(purge("a link for the list", listed, files={"victim": "keep"}))
    found.append(
        purge(
            "a link for the list, nothing listed",
            Tree(("alice/n", 1), then=listed.then),
            files={"victim": "keep"},
        )
    )
    found.append(
        purge(
            "a folder for the list",
            Tree(("alice/f", 70), ("alice/.purge-list/x", 70), ("bob/.purge-list/x", 70)),
        )
    )
    return found


def gone():
    """The scratch space's file server is gone: a run says so and ends."""
    found, run = [], "/run/scratch"
    paths = {"root": "/dead/scratch", "projects": "/dead/scratch/projects", "state": f"{run}/state.json", "textfile": f"{run}/s.prom", "textfile_kept": f"{run}/kept.prom", "removed": f"{run}/removed.json"}  # fmt: skip
    spec = {"ids": "range", "root": True, "dead": ["/dead"], "tree": [[run, "dir", {}]]}
    for args in (("purge",), ("purge", "--check")):
        files = world.files(spec, **{"c.json": json.dumps(config(**paths))})
        found.append(Case(f"its file server is gone: {' '.join(args)}", "scratch_space", ("{dir}/c.json", *args), files=files, fakes="", through=world.THROUGH, env={"PATH": "/usr/sbin:/usr/bin", "JUDGE_PACE": "10"}, masks=MASKS))  # fmt: skip
    return found


def names():
    """Names of any bytes, as long and as deep as a file system has them."""
    odd = [b"new\nline", b"tab\tbed", b"back\\slash", b"\xff\xfe", b"half\xed\xb3\xbf", b"-rf", "학습 결과".encode(), "zoë\u2028x".encode(), b" lead", b"trail ", b"cr\rx", b"esc\x1b[31m", b"*?[", b"\"q'", b"#c", b"x" * 255, b"%s{x}", "\U0001f600".encode(),
           b".hidden", b"...", b"\xe2\x82", b"a\xffb", b"a\xc3\xa9b", b"azb", b"\x7f\x01", b"\\udcff"]  # fmt: skip
    files = Tree(
        *((b"alice/n/" + name, 70, {"size": n + 1}) for n, name in enumerate(odd)), ("alice/n/live", 1)
    )
    folders = Tree(
        *((b"alice/" + name + b"/deep/" + name, 70 + n, {"size": n + 1}) for n, name in enumerate(odd)),
        *((b"projects/" + name + b"/x", 90) for name in odd),
    )
    used = Tree(*((b"alice/" + name + b"/" + name, 70) for name in odd), then=None)
    found = []

    def state_of(directory_first):
        due = {}
        for n, name in enumerate(odd):
            text = os.fsdecode(name)
            path, files_, size = (
                (f"{ROOT}/alice/{text}", 1, n + 1)
                if directory_first
                else (f"{ROOT}/alice/n/{text}", 1, n + 1)
            )
            due[path] = {
                "user": "alice",
                "bytes": size,
                "files": files_,
                "used": AT - 70 * DAY,
                "ident": None,
                "dir": directory_first,
                "due": AT,
                "dated": AT - 20 * DAY,
                "since": AT - 20 * DAY,
            }
        return {"version": 3, "mode": "enforce", "due": due}

    for name, tree, directory_first in (("files", files, False), ("folders", folders, True)):
        found.append(purge(f"odd names, {name}: listed", tree))
        found.append(purge(f"odd names, {name}: removed", tree, state=state_of(directory_first)))
        found.append(
            purge(f"odd names, {name}: only said", tree, state=state_of(directory_first), check=True)
        )
        found.append(
            purge(
                f"odd names, {name}: on report",
                tree,
                config(mode="report", above_fill=0.5, projects_kept=True),
                state=state_of(directory_first),
                lines=["space\t1\t1000\t10\t10"],
            )
        )
        found.append(
            purge(
                f"odd names, {name}: cut short", tree, config(max_entries=20), state=state_of(directory_first)
            )
        )
    found.append(
        purge(
            "odd names, files: removed in another locale",
            files,
            state=state_of(False),
            env={"LANG": "en_US.UTF-8"},
        )
    )
    # A character Unicode gives no text: its place among bytes that are none is not Python's.
    own = Tree((b"alice/\xef\xb7\x90a/x", 70), (b"alice/\xef\xb7\x91", 70), ("alice/n", 1))
    due = plan((os.fsdecode(b"\xef\xb7\x90a"), 1, 1, dict(FOLDER)), (os.fsdecode(b"\xef\xb7\x91"), 1, 1))[
        "due"
    ]
    due = {path.replace("scratch/", "scratch/alice/"): entry for path, entry in due.items()}
    found.append(purge("a name of noncharacters", own, state=plan() | {"due": due}))
    touch = f"/usr/bin/touch -d @{NOW} "
    found.append(purge("odd names, used meanwhile", used, state={"version": 3, "mode": "enforce", "due": {p: {**e, "bytes": 1} for p, e in state_of(True)["due"].items()}},
                       files={"answers/scontrol": f"{touch} scratch/alice/*/* scratch/alice/.[!.]*/*\necho '{reply(())}'\n"}))  # fmt: skip

    nested = Tree(
        *((b"alice/top/" + name + b"/f", 70) for name in (b"new\nline", b"cr\rx")), ("alice/live", 1)
    )
    for last in ("new\nline", "cr\rx"):
        # Only one of them is used, so that whichever is read first the reason names this one.
        command = f"/usr/bin/touch -d @{NOW} $'scratch/alice/top/{last.encode('unicode_escape').decode()}/f'"
        found.append(purge(f"odd names, {last!r} used deep in a unit", nested, state=plan(("alice/top", 2, 2, dict(FOLDER))),
                           files={"answers/scontrol": f"{command}\necho '{reply(())}'\n"}))  # fmt: skip

    def deep(levels):
        def then(at):
            fd = os.open(at / "scratch/alice", os.O_RDONLY)
            for _ in range(levels):
                os.mkdir("d", dir_fd=fd)
                below = os.open("d", os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = below
            os.close(fd)
            path = at / "scratch/alice"
            for n in range(levels, 0, -1):
                aged(str(path) + "/d" * n, 90)

        return Tree(then=then)

    for levels in (50, 900, 1200):
        found.append(
            purge(
                f"{levels} folders deep",
                deep(levels),
                state=plan(("alice/d", 0, 0, dict(FOLDER))),
                owned=False,
                files={"login.defs": f"UID_MIN {min(os.getuid(), 1000)}\n"},
            )
        )
    return found


def failures():
    """What the disk refuses."""
    found, tree = [], SIMPLE
    for act, name, number in (
        ("unlink", "a", 13), ("unlink", "b", 5), ("unlink", "sub", 39), ("unlink", "old", 16), ("unlink", "d", 30), ("unlink", "data", 13), ("unlink", "z", 2), ("rename", ".purge-list", 28), ("open", "..purge-list.*", 28), ("open", "..purge-list.*", 17),
        ("write", "..purge-list.*", 28), ("fsync", "..purge-list.*", 5), ("chown", "..purge-list.*", 1), ("write", ".state.json-*", 28), ("fsync", ".state.json-*", 28), ("rename", "state.json", 13), ("write", ".removed.json-*", 28), ("write", ".s.prom-*", 28), ("rename", "s.prom", 30), ("open", ".s.prom-*", 24),
        ("open", "mountinfo", 13), ("open", "login.defs", 13), ("open", "state.json", 13), ("open", "state.json", 5), ("open", "config.json", 13),
    ):  # fmt: skip
        found.append(
            purge(
                f"{act} of {name} fails: {number}",
                tree,
                state=come("alice/loose"),
                lines=[f"at\t{act}\t{name}\t1\terrno\t{number}"],
            )
        )
    for name, nth, number in (
        ("scratch", 1, 13),
        ("scratch", 9, 13),
        ("alice", 1, 13),
        ("alice", 3, 5),
        ("projects", 1, 13),
        ("projects", 2, 13),
        ("old", 1, 1),
        ("old", 1, 13),
        ("old", 3, 1),
        ("sub", 1, 1),
        ("sub", 2, 24),
        ("vision", 1, 13),
        ("bob", 1, 1),
        ("live", 1, 13),
    ):
        found.append(
            purge(
                f"list of {name} fails the {nth}th time: {number}",
                tree,
                state=COME,
                lines=[f"at\tlist\t{name}\t{nth}\terrno\t{number}"],
            )
        )
    for name in ("out", "kept"):
        found.append(
            purge(
                f"no directory {name}",
                tree,
                state=COME,
                files={name if name == "kept" else "out/s.prom/x": "a file"},
            )
        )
    found.append(
        purge(
            "the list's name is another folder's",
            Tree(("alice/f", 70), then=lambda at: (at / "scratch/alice").chmod(0o500)),
            state=COME,
        )
    )

    def closed(at):
        (at / "scratch/alice/old/sub").chmod(0)
        (at / "scratch/bob/data").chmod(0o500)

    found.append(purge("directories nobody may read or change", Tree(*tree.entries, then=closed), state=COME))
    found.append(purge("no directory for the state", tree, config(state="{dir}/gone/state.json"), state=None))
    found.append(
        purge("the root cannot be looked at", tree, config(root="{dir}/none", projects="{dir}/none/projects"))
    )
    for name, state, settings in (
        ("removes", COME, None),
        ("lists", None, None),
        ("reports", COME | {"mode": "report"}, config(mode="report")),
    ):
        found.append(purge(f"nobody reads what a run {name}", tree, settings, state=state, unread=True))
    return found


def serves():
    """The record of the last run's removals, for the bot."""
    found = []
    record = json.dumps(
        {"at": NOW, "people": {"bob": [["/s/bob/x/", 5, 1]], "alice": [["/s/a학습\\xff/", 9, 2]]}}
    )
    texts = {
        "a record": record,
        "sorted otherwise": '{"b": {"z": 1, "a": [{"d": 1.0, "c": null}]}, "a": 1e3, "a": true}',
        "a list": "[1, 2]",
        "no JSON": "{",
        "nothing": "",
        "octets": b"\xff",
        "spaces": " {} \n",
        "no record": None,
    }
    for name, text in texts.items():
        files = {} if text is None else {"removed.json": text}
        found.append(
            purge(
                f"served: {name}", Tree(), act="serve", files=files, env={"SSH_ORIGINAL_COMMAND": "removed"}
            )
        )
    for number, request in enumerate(
        (
            None,
            "",
            "removed x",
            "show",
            "removed;id",
            "'removed'",
            " removed\n",
            "removed 'x",
            "Removed",
            "\\",
        )
    ):
        found.append(
            purge(
                f"served request {number}: {request!r}",
                Tree(),
                act="serve",
                files={"removed.json": record},
                env={"SSH_ORIGINAL_COMMAND": request},
            )
        )
    found.append(
        purge(
            "served without a record kept",
            Tree(),
            config(removed=""),
            act="serve",
            env={"SSH_ORIGINAL_COMMAND": "removed"},
        )
    )
    found.append(
        purge(
            "served with a broken config", Tree(), "{", act="serve", env={"SSH_ORIGINAL_COMMAND": "removed"}
        )
    )
    found.append(
        purge(
            "served a file nobody may read",
            Tree(then=lambda at: (at / "removed.json").chmod(0)),
            act="serve",
            files={"removed.json": record},
            env={"SSH_ORIGINAL_COMMAND": "removed"},
        )
    )
    return found


def made_up():
    """Trees, plans and settings nobody wrote down."""
    found = []
    for seed in range(200):
        r = random.Random(seed)
        entries, folders = {}, ["alice", "bob", "projects/vision", "projects/audio"]
        for n in range(r.randint(1, 40)):
            parent = r.choice(folders)
            path = f"{parent}/{r.choice(('a', 'b', 'data', '.git', 'x y', '학습', 'run'))}{r.choice(('', n))}"
            if path in entries or path in folders:
                continue
            what = {}
            if r.random() < 0.15:
                what["uid"] = r.choice((ALICE, BOB, STRANGER, 0, SYSTEM))
            if r.random() < 0.05:
                what["elsewhere"] = True
            if r.random() < 0.45:
                folders.append(path)
                if r.random() < 0.3:
                    entries[path] = (path, r.choice((1, 70, 100)), {**what, "kind": "dir"})
                continue
            what.update(size=r.choice((0, 1, 50, 100, 4096)), kind=r.choice(("file",) * 9 + ("link", "fifo")))
            if r.random() < 0.1:
                what["read"] = 1
            entries[path] = (path, r.choice((1, 59, 61, 70, 90, 300) if r.random() < 0.6 else (70, 90)), what)
        due = {}
        for path in [*entries, *folders[4:]]:
            if r.random() < 0.5:
                inside = [e for e in entries.values() if e[0] == path or e[0].startswith(path + "/")]
                sized = [e[2] for e in inside if e[2].get("kind") != "dir"]
                dated = r.choice((None, AT - 14 * DAY, AT - 20 * DAY, AT - 2 * DAY))
                due[path] = (path, len(sized), sum(w.get("size", 0) if w.get("kind") == "file" else len("/etc/passwd") for w in sized),
                             {"dir": path in folders, "user": r.choice(("alice", "alice", "bob")), "dated": dated, "due": dated and dated + 14 * DAY,
                              **({"deferred": AT - r.choice((3, 60)) * DAY} if r.random() < 0.2 else {}), **({"told": AT - r.choice((14, 3, 30)) * DAY} if r.random() < 0.3 else {})})  # fmt: skip
        fill = r.choice((None, None, 0.8, 0.5))
        settings = config(mode=r.choice(("enforce",) * 4 + ("report",)), mixed=r.choice(("split",) * 4 + ("keep",)), clock=r.choice(("access",) * 3 + ("modification",)), projects_kept=r.random() < 0.2, above_fill=fill,
                          down_to_fill=fill and fill - r.choice((0, 0.1)), max_entries=r.choice((100000, 100000, 100000, 12)), cleanup_top=r.choice((1, 5)), keep_marker=r.choice(("", "", "a")))  # fmt: skip
        if r.random() < 0.3:
            settings.update(
                notice_required=True,
                prometheus_url=told(
                    f"made-up-{seed}",
                    tried=[
                        (who, "s1", AT - r.choice((14, 15, 3, 40)) * DAY)
                        for who in ("alice", "bob")
                        if r.random() < 0.8
                    ],
                ),
            )
        jobs = [
            (who, r.choice((["RUNNING"], ["PENDING"])))
            for who in ("alice", "bob", "carol")
            if r.random() < 0.15
        ]
        used = r.choice((100, 600, 801, 950))
        found.append(
            purge(
                f"made up {seed}",
                Tree(*entries.values()),
                settings,
                state=plan(*due.values(), mode=settings["mode"]),
                jobs=jobs,
                check=r.random() < 0.1,
                lines=[f"?space\t1\t1000\t{1000 - used}\t{1000 - used}"],
            )
        )
    return found


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ('scratch_space', 'None if any(map(unnamed, users)) else users', 'users'),
    ("config", '"null" if k is type(None) else k.__name__', "k.__name__"),
    ("scratch_space", '(cfg[key].rstrip("/") for key in', "(cfg[key] for key in"),
    ("scratch_space", 'return f"{escape(name)}/{why}"', 'return f"{name}/{why}"'),
    ("scratch_space", "x7f-\\x9f\\u2028", "x7f-\\x9f"),
    ("scratch_space", '"\\r": "r"}', "}"),
    ("scratch_space", 'if (st.st_dev, st.st_ino, st.st_uid) != tuple(entry["ident"]):', "if False:"),
    ("scratch_space", "why = _tree(dfd, st.st_dev, judge, remove=False)", "why = None"),
    ("scratch_space", "dfd = cleanup.open_dir(name, os.O_NOFOLLOW, dir_fd=fd)", "dfd = cleanup.open_dir(name, 0, dir_fd=fd)"),
    ("scratch_space", "cfd = cleanup.open_dir(name, os.O_NOFOLLOW, dir_fd=dfd)", "cfd = cleanup.open_dir(name, 0, dir_fd=dfd)"),
    ("scratch_space", "flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW\n        fd = os.open(root, flags)", "flags = os.O_RDONLY | os.O_DIRECTORY\n        fd = os.open(root, flags)"),
    ("scratch_space", "used < cutoff and who is not None", "used <= cutoff and who is not None"),
    ("scratch_space", "stale and len(d.owners) == 1 and people", "stale and people"),
    ("scratch_space", "login if own and uid >= first and uid not in services else None", "login if own else None"),
    ("scratch_space", "if not entry.get(\"ident\"):", "if False:"),
    ("scratch_space", 'if at is None or at < entry["dated"] or at + grace > now:', "if at is None or at + grace > now:"),
    ("scratch_space", 'if at is None or at < entry["dated"] or at + grace > now:', 'if at is None or at < entry["dated"]:'),
    ("scratch_space", 'if who and not entry.get("deferred"):', "if who:"),
    ("scratch_space", "if used <= high * total:", "if used < high * total:"),
    ("scratch_space", "(st.f_blocks - st.f_bavail)", "(st.f_blocks - st.f_bfree)"),
    ("scratch_space", 'due[path] = {**old, "ident": None}', "due[path] = {**old}"),
    ("scratch_space", "all(old.get(k) == u[k] for k in", "all(True for k in"),
    ("scratch_space", 'if enforcement.acts(mode) and state.get("due")', "if False"),
    ("scratch_space", 'if own or not cfg.get("projects_kept"):', "if True:"),
    ("scratch_space", "if keep and entry.name == keep:", "if False:"),
    ("scratch_space", "elif d.whole or", "elif"),
    ("scratch_space", "os.fchown(f.fileno(), uid, -1)", "pass"),
    ("scratch_space", "os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)", "os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd) if not os.path.islink(directory + '/' + name) else None"),
    ("scratch_space", "ready.sort(key=lambda p: due[p].get(\"used\", 0.0))", "pass"),
    ("scratch_space", "if st.st_dev != dev:\n            return f", "if False:\n            return f"),
    ("scratch_space", "if parts[0] in", "if False and parts[0] in"),
    ("scratch_space", "d not in keep and os.path.dirname(d) != cfg[\"projects\"] and", "d not in keep and"),
    ("scratch_space", "sorted(members[folder] & busy)", "[]"),
    ("scratch_space", 'mode=0o600\n    )\n    if cfg.get("removed")', 'mode=0o644\n    )\n    if cfg.get("removed")'),
    ("scratch_space", "    if check:\n        return\n", ""),
    ("cleanup", "return max(st.st_atime, st.st_mtime, st.st_ctime)", "return max(st.st_mtime, st.st_ctime)"),
    ("cleanup", 'if "noatime" in opts:', "if False:"),
    ("accounts", 'words[0] == name and words[1].isdigit()', "words[0] == name"),
]  # fmt: skip
