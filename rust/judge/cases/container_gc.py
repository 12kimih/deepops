"""container_gc on made-up stores: whose goes and why, whose stays, and what a removal does."""

import json
import os
import random
import re
import time

from judge import Case

NAME = "container_gc"
DAY = 86400
# A month on: when a file was made here counts as a use of it too, and nobody sets that time.
LATER = int(time.time()) + 30 * DAY
MASKS = ((r"\.gc-[A-Za-z0-9_]{6,8}(?![A-Za-z0-9_])", ".gc-X", "the trash's name is one nobody can guess"),)
STORAGE = '[storage]\nrootless_storage_path = "{dir}/raid/podman/$UID"\n'
ENROOT = "ENROOT_CACHE_PATH {dir}/raid/enroot/user-$(id -u)\nENROOT_DATA_PATH {dir}/raid/data-$(id -u)\n"
MOUNTINFO = "20 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n21 20 8:2 / {dir}/raid rw,%s - %s /dev/sdb1 rw\n"
# fmt: off


def config(**more):
    cfg = {"textfile": "{dir}/prom/gc.prom", "textfile_kept": "", "mode": "enforce", "unused_days": 14, "max_used_percent": 80, "left_uids": [2009],
           "stores": [{"name": "podman", "kind": "podman", "config": "{dir}/storage.conf", "busy": ["podman", "conmon"]},
                      {"name": "enroot", "kind": "enroot", "config": "{dir}/enroot.conf", "busy": ["enroot"]}], **more}
    return {k: v for k, v in cfg.items() if v is not None}


def process(pid, uid, name, *argv, state="S"):
    said = "\t".join([str(uid)] * 4)
    return {f"proc/{pid}/status": f"Name:\t{name}\nState:\t{state} (x)\nUid:\t{said}\n", f"proc/{pid}/cmdline": "".join(a + "\0" for a in argv)}


# Each store: (directory, whose by its name, whose in fact, days since it was used, what it holds).
STORES = [
    ("podman/2001", 2001, 20, {"storage.lock": 10, "overlay/l/link": 5}), ("podman/2002", 2002, 2, {"storage.lock": 10, "overlay/big": 90000}), ("podman/2003", 2003, 20, {}),
    ("podman/2004", 9999, 20, {"x": 1}), ("podman/2009", 2009, 1, {"x": 1}), ("podman/500", 500, 20, {"x": 1}), ("podman/2005x", 2005, 20, {"x": 1}), ("podman/x", 2005, 20, {"x": 1}),
    ("enroot/user-2001", 2001, 1, {"layer": 50000}), ("enroot/user-2002", 2002, 14, {"layer": 20000}), ("enroot/user-2006", 2006, 13.5, {"a/b/c/d": 3, "a/b/e": 3}), ("enroot/2001", 2001, 20, {"x": 1}),
]


def case(name, stores=STORES, cfg=None, more=None, space=(4096, 1000, 100, 100), options="relatime", fstype="xfs", args=("{dir}/gc.json",), host=(), prepare=None, reads=None, **kw):
    """RAID as the program sees it: its STORES, and SPACE (block size, blocks, free, available)."""
    files = {"storage.conf": STORAGE, "enroot.conf": ENROOT, "gc.json": json.dumps(cfg if cfg is not None else config()), "proc/self/mountinfo": MOUNTINFO % (options, fstype), "proc/uptime": "1 1\n", **(more or {})}

    def ready(top):
        for path in ("gc.json", "storage.conf", "enroot.conf", "proc/self/mountinfo"):
            text = (top / path).read_text()
            (top / path).write_text(text.replace("{dir}", str(top)))
        (top / "raid/podman").mkdir(parents=True, exist_ok=True)
        (top / "raid/enroot").mkdir(parents=True, exist_ok=True)
        for own, _, days, holds in stores:
            (top / "raid" / own).mkdir(parents=True, exist_ok=True)
            for path, size in holds.items():
                (top / "raid" / own / path).parent.mkdir(parents=True, exist_ok=True)
                (top / "raid" / own / path).write_bytes(b"x" * size)
        if prepare:
            prepare(top)
        # When a store is as old as its making (a use no one can set), the clock's tick decides
        # whether two were made at one moment. By number, both ways say the same order.
        for own, _, days, holds in sorted(stores, key=lambda one: int(re.sub(r"\D", "", one[0]) or 0)):
            for path in sorted((top / "raid" / own).rglob("*"), reverse=True) + [top / "raid" / own]:
                age = LATER - days * DAY
                read = LATER - reads * DAY if reads is not None and path.is_file() else age
                os.utime(path, (read, age), follow_symlinks=False)

    def settings(top):
        lines = [f"?path\t/proc\t{top}/proc", "?space\t" + "\t".join(map(str, space))]
        lines += [f"?owner\t{(top / 'raid' / own).lstat().st_ino}\t{uid}" for own, uid, _, _ in stores]
        return lines + [line.replace("{dir}", str(top)) for line in host]

    # Every file's change is of now; the clock is a month on.
    return Case(name, NAME, args, {"JUDGE_NOW": str(LATER), **kw.pop("env", {})}, files, fakes="hosts", prepare=ready, host=settings, masks=MASKS, **kw)


def running(*rows):
    out = {}
    for row in rows:
        out.update(process(*row[:3], *row[3:]))
    return out


def cases():
    out = []

    def add(name, **more):
        out.append(case(name, **more))

    for args in ((), ("a", "b"), ("a", "--dry-run", "x"), ("{dir}/none.json",), ("{dir}/gc.json", "--dry-run")):
        add(f"called with {' '.join(args) or 'nothing'}", args=args)
    # The files are a month old by their change time alone: 20 days unused is not enough at 40.
    for days in (14, 29, 30, 31, 40, 0):
        add(f"unused for {days} days", cfg=config(unused_days=days))
    for mode in ("report", "enforce", "off", "x", True):
        add(f"mode {mode}", cfg=config(mode=mode))
        add(f"mode {mode}, a full disk", cfg=config(mode=mode, max_used_percent=50))
    for percent in (89, 90, 91, 0, 100):
        add(f"a disk at 90 of {percent}", cfg=config(max_used_percent=percent, unused_days=60))
        add(f"a disk at 90 of {percent}, on report", cfg=config(max_used_percent=percent, unused_days=60, mode="report"))
    for space in ((4096, 0, 0, 0), (4096, 100, 100, 90), (512, 1000, 100, 50), (4096, 10**9, 1, 0), (1048576, 1000, 333, 111)):
        add(f"space {space}", space=space, cfg=config(max_used_percent=85, mode="report", unused_days=60))
    add("a disk that cannot be asked", space=(5,))
    for options, fstype in (("noatime", "xfs"), ("relatime", "nfs4"), ("rw", "fuse.x"), ("strictatime", "ext4")):
        add(f"{fstype} mounted {options}", options=options, fstype=fstype)
    # Enroot's stores are on a share: one that answers, and one that does not, while podman's are cleaned.
    apart = {"proc/self/mountinfo": MOUNTINFO % ("relatime", "xfs") + "22 21 0:50 / {dir}/raid/enroot rw,relatime - nfs4 server:/x rw\n"}
    last = "container_storage_gc_last_success_timestamp_seconds 5\n"
    for name, more in {"answers": {}, "does not answer": {"silent": "/raid/enroot"}}.items():
        for mode in ("enforce", "report"):
            add(f"a share that {name}, {mode}", more={**apart, **more, "prom/gc.prom": last}, cfg=config(mode=mode, unused_days=0))
        add(f"a share that {name}, looked at", more={**apart, **more}, args=("{dir}/gc.json", "--dry-run"))
    add("every store on a share that does not answer", fstype="nfs4", more={"silent": "/raid"})
    add("no mount table", more={"proc/self/mountinfo": ""})
    for days in (1, 31):
        add(f"stores read {days} days ago", reads=days, cfg=config(unused_days=29))
    # Who runs what.
    for name, rows in {
        "podman's monitor": [(10, 2001, "conmon")], "another's": [(10, 2002, "conmon")], "a script by its interpreter": [(10, 2001, "bash", "bash", "/usr/bin/enroot", "import")], "an option first": [(10, 2001, "bash", "bash", "-x", "/usr/bin/enroot")],
        "started as": [(10, 2001, "exe", "/opt/podman-4", "run")], "no such script": [(10, 2001, "bash", "-bash"), (11, 2001, "vim", "vim", "notes")], "a longer name": [(10, 2001, "podmanx")], "a shorter name": [(10, 2001, "podma")],
        "nothing but a name": [(10, 2001, "enroot")], "one who left, any program": [(10, 2009, "python", "python")],
    }.items():
        for days in (14, 60):
            add(f"runs {name}, {days} days", more=running(*rows), cfg=config(unused_days=days if days == 60 else 0, max_used_percent=50))
    zombie = process(10, 2001, "conmon", state="Z")
    add("runs no more", more=zombie, cfg=config(unused_days=0))
    add("a name with a line's end in it", more={"proc/10/status": "Name:\tx\x0bUid:\t5\nState:\tS\nUid:\t2001\t2001\n", "proc/10/cmdline": "podman\0"}, cfg=config(unused_days=0))
    add("a status without a uid", more={"proc/10/status": "Name:\tconmon\n"}, cfg=config(unused_days=0))
    # The settings of the tools.
    for name, more in {"no storage.conf": {"storage.conf": ""}, "a path without a user": {"storage.conf": '[storage]\nrootless_storage_path = "/raid/podman"\n'}, "a user above": {"enroot.conf": "ENROOT_CACHE_PATH /x/$UID/y\n"},
                       "another variable": {"enroot.conf": "ENROOT_CACHE_PATH $HOME/$UID\n"}, "another variable beside the user": {"enroot.conf": "ENROOT_CACHE_PATH {dir}/raid/enroot/user-$UID-$X\n"}, "braces": {"storage.conf": '[storage]\nrootless_storage_path = "{dir}/raid/podman/${UID}/"\n'}, "no such directory": {"enroot.conf": "ENROOT_CACHE_PATH {dir}/none/$UID\n"},
                       "a pattern's own signs": {"enroot.conf": "ENROOT_CACHE_PATH {dir}/raid/enroot/user.$UID+(x)\n"}}.items():
        add(f"settings: {name}", more=more)
    stores = config()["stores"]
    for name, change in {
        "no textfile": {"textfile": None}, "an empty textfile": {"textfile": ""}, "a kept copy": {"textfile_kept": "{dir}/keep/gc.prom"}, "a uid of a text": {"left_uids": ["bob"]}, "a uid of true": {"left_uids": [True]}, "nobody left": {"left_uids": []}, "no left": {"left_uids": None}, "no kept copy named": {"textfile_kept": None}, "no mode": {"mode": None}, "a mode of true": {"mode": True}, "a mode that is off": {"mode": "off"},
        "retired keys": {"active_uids": [1], "docker": {}}, "an unknown key": {"x": 1}, "uid_min": {"uid_min": 2002}, "no stores": {"stores": []}, "days of a text": {"unused_days": "1"},
        "another key of enroot": {"stores": [{**stores[1], "key": "ENROOT_DATA_PATH"}]},
    }.items():
        add(f"config: {name}", cfg=config(**change))
    # What is not a store, and what a removal meets.
    def link(top):
        (top / "raid/podman/2007").symlink_to(top / "raid/podman/2001")
        (top / "raid/podman/2008").write_text("x")
        (top / "raid/podman/2002/out").symlink_to("/etc")
    add("links and files for stores", prepare=link, cfg=config(unused_days=0))

    def trash(top):
        for name, mode in ((".gc-mine", 0o755), (".gc-ours", 0o700), (".gc-sticky", 0o1700), (".gcx", 0o700)):
            (top / "raid/podman" / name).mkdir()
            (top / "raid/podman" / name / "keep").write_text("")
            (top / "raid/podman" / name).chmod(mode)
        (top / "raid/podman/.gc-file").write_text("")
        (top / "raid/podman/.gc-link").symlink_to(".gc-ours")
    for mode in ("enforce", "report"):
        add(f"trash of a run cut short, {mode}", prepare=trash, cfg=config(mode=mode))

    def shut(top):
        (top / "raid/podman/2002/overlay").chmod(0)
    for mode in ("enforce", "report"):
        add(f"a store partly closed is in use, {mode}", prepare=shut, cfg=config(mode=mode, unused_days=1))

    def hard(top):
        store = top / "raid/podman/2002"
        (store / "a").write_bytes(b"x" * 200000)
        os.link(store / "a", store / "b")
        os.link(store / "a", store / "overlay/c")
    add("one file by three names", stores=[*STORES, ("podman/2010", 2010, 1, {"x": 5000})], prepare=hard, cfg=config(mode="report", max_used_percent=20, unused_days=60), space=(4096, 200, 50, 50))
    for name, host, more in (
        ("the trash cannot be made", ["at\tmkdir\t.gc-*\t1\terrno\t28"], {}), ("a move fails", ["at\trename\tstorage.lock\t1\terrno\t13"], {}), ("the store of one who left cannot be moved", ["at\trename\tstore\t1\terrno\t16"], {}),
        ("the store cannot be opened", ["at\tlist\t2001\t3\terrno\t13"], {}), ("a failure keeps the last success", ["at\trename\tstorage.lock\t1\terrno\t13"], {"prom/gc.prom": last + "x 1\n"}),
        ("a failure keeps the last success of the kept copy", ["at\trename\tstorage.lock\t1\terrno\t13"], {"keep/gc.prom": last}),
    ):
        add(name, host=host, more=more, cfg=config(unused_days=0, textfile_kept="{dir}/keep/gc.prom"))
    swap = "/usr/bin/rm -rf {dir}/raid/podman/2001; /usr/bin/ln -s {dir}/raid/podman/2002 {dir}/raid/podman/2001"
    add("a link put in a store's place", host=[f"at\tlist\t2001\t3\trun\t{swap}"], cfg=config(unused_days=0))
    add("another's directory put in a store's place", host=["at\tlist\t2001\t3\trun\t/usr/bin/rm -rf {dir}/raid/podman/2001; /usr/bin/mv {dir}/raid/podman/2002 {dir}/raid/podman/2001"], cfg=config(unused_days=0))
    add("another's directory put in the place of the store of one who left", host=["at\trename\tstore\t1\trun\t/usr/bin/rm -rf {dir}/raid/podman/2009; /usr/bin/mv {dir}/raid/podman/2001 {dir}/raid/podman/2009"], cfg=config(unused_days=0))
    add("a store that goes by itself", host=["at\tlist\t2001\t3\trun\t/usr/bin/rm -rf {dir}/raid/podman/2001"], cfg=config(unused_days=0))
    # Somebody starts a container between the first look at the processes and the turn of their store.
    comes = ["at\trename\tstorage.lock\t1\trun\t/usr/bin/cp -r {dir}/later {dir}/proc/20"]
    later = {path.replace("proc/20", "later"): text for path, text in process(20, 2002, "conmon").items()}
    for name, cfg in {"an unused store": config(unused_days=0), "a store on a full disk": config(unused_days=60, max_used_percent=50)}.items():
        add(f"{name} whose owner comes meanwhile", host=comes, more=later, cfg=cfg)
    for seed in range(40):
        r = random.Random(seed)
        some = [(f"{tool}{uid}", uid if r.random() < 0.9 else 1, r.choice((0, 13, 15, 29, 45)), {f"f{n}": r.choice((0, 5000, 70000)) for n in range(r.randint(0, 3))})
                for tool in ("podman/", "enroot/user-") for uid in r.sample(range(1995, 2010), r.randint(0, 8))]
        rows = [(n, r.randint(1998, 2009), r.choice(("conmon", "bash", "podman", "enroot")), "bash", r.choice(("-l", "/usr/bin/enroot", "x"))) for n in range(10, 10 + r.randint(0, 5))]
        cfg = config(mode=r.choice(("enforce", "report")), unused_days=r.choice((0, 14, 29, 31)), max_used_percent=r.choice((50, 80, 95)), left_uids=r.sample(range(1995, 2010), 3))
        add(f"made up {seed}", stores=some, cfg=cfg, more=running(*rows), space=(4096, r.choice((100, 300)), r.randint(0, 100), r.randint(0, 100)))
    return out


BREAKS = [
    ("container_gc", "if seen.st_uid != uid or not rename_seen(path, os.path.join(trash, \"store\"), seen):", "if os.rename(path, os.path.join(trash, \"store\")):"),
    ("container_gc", "return time.time()\n            else:", "continue\n            else:"),
    ("container_gc", "if uid < uid_min or not", "if not"),
    ("container_gc", "or st.st_uid != uid:", "or False:"),
    ("container_gc", "> unused:", ">= 0:"),
    ("container_gc", "elif known and now", "elif now"),
    ("container_gc", "if busy(uid, programs, procs_now) or (left and uid in procs_now):", "if busy(uid, programs, procs_now):"),
    ("container_gc", "if busy(uid, programs, processes(proc_root)):", "if False:"),
    ("container_gc", "and said.get(\"State\", \"\").split()[:1] != [\"Z\"]", ""),
    ("container_gc", "names.add(os.path.basename(script))", "pass"),
    ("container_gc", "if used_ratio(parent, freed) <= limit:", "if used_ratio(parent, freed) < limit:"),
    ("container_gc", "removed[\"full\"] += 1\n                freed += held(path) if look else 0", "removed[\"full\"] += 1"),
    ("container_gc", "for _, uid, path in sorted(idle):", "for _, uid, path in idle:"),
    ("container_gc", "if st.st_ino in seen:", "if False:"),
    ("container_gc", "if os.fstat(fd).st_uid != uid:", "if False:"),
    ("container_gc", "os.O_DIRECTORY | os.O_NOFOLLOW", "os.O_DIRECTORY"),
    ("container_gc", "and stat.S_IMODE(st.st_mode) == 0o700", ""),
    ("container_gc", "for _ in range(3):", "for _ in range(1):"),
    ("container_gc", "if \"$\" in before + after:", "if False:"),
    ("container_gc", "return remove_trash(trash) and moved", "return moved"),
    ("container_gc", "line.startswith(\"container_storage_gc_last_success\")", "line"),
    ("container_gc", "if not shares.answers(parent):", "if False:"),
    ("container_gc", "does not answer; skipped\")\n            ok = False", "does not answer; skipped\")"),
    ("container_gc", "look = dry_run or not enforcement.acts(mode)", "look = dry_run"),
]
# fmt: on
