"""package_mirror with a dnf and a createrepo_c that fill the repositories as each case says:
one sync, many days of them over an upstream that moves and fails, and the snapshots shown."""

import json
import random

import world
from judge import HOLDS, NOW, Case

DAY = 86400
MASKS = (
    (r"/package-mirror-[a-z0-9_]{8}\b", "/package-mirror-XXXXXXXX", "the made-up part of a temporary directory's name"),
    HOLDS,
    (r"(last_success_timestamp_seconds\{\}) \d+", r"\1 WHEN", "the age of a directory made in the run: the disk's clock, not the judge's"),
)  # fmt: skip


def repo(name="epel", **over):
    return {"name": name, "url": f"https://mirror.example/{name}/", "gpgkey": "https://mirror.example/KEY", **over}  # fmt: skip


def config(**over):
    return {"root": "{dir}/shared/repos", "repos": [repo(), repo("ohpc", newest_only=False)], "throttle": "10M", "arches": ["x86_64", "noarch"], "keep": 2, "pinned": [],
            "textfile": "{dir}/prom/mirror.prom", "kept": "{dir}/kept/mirror.prom", **over}  # fmt: skip


# What a repository holds upstream is in upstream/NAME: packages, some in directories, metadata.
DNF = """for a; do case $a in --repo=*) name=${a#*=} ;; --download-path=*) to=${a#*=} ;; esac; done
[ ! -e "upstream/$name.fails" ] || { echo "Error: $name" >&2; exit 1; }
/usr/bin/find "$to" -name '*.rpm' -delete
/usr/bin/cp -r "upstream/$name/." "$to/"
echo "synced $name"
"""
RPMKEYS = 'for key in "${@:4}"; do echo "$key" >>"$2/keyring"; done; [ ! -e "$2/keyring" ] || cat "$2/keyring" >>imported\n'
CREATEREPO = """to=${!#}; [ ! -e "createrepo.fails" ] || exit 3
/usr/bin/find "$to" -name '*.rpm' -printf '%P\\n' | LC_ALL=C /usr/bin/sort >"$to/repodata/repomd.xml"
"""
DAYS = 'for day in days/*; do . "$day"; echo "== ${day##*/}"; "$@"; echo "status $?"; done'
# Which files of the snapshots are one with the fetched ones, and what the metadata's age is.
LINKS = r"""export LC_ALL=C; "$@"; s=$?; cd shared/repos
/usr/bin/find snapshots latest/ -type f | /usr/bin/sort | while read -r f; do
  own=.sync/${f#*/}; [ "${f%%/*}" = latest ] || own=.sync/${f#*/*/}
  [ "$f" -nt "$own" ] || [ "$f" -ot "$own" ] && age=other || age=same
  echo "$(/usr/bin/stat -c "%h links, mode %a" "$f"), age $age: $f"
done; exit $s"""


GONE = "no answer within 20 s"  # what a program says of a file server that is gone


def cases():
    out = []

    def add(name, action="sync", cfg=None, files=None, args=None, **kw):
        cfg = config() if cfg is None else cfg
        made = {"config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "shared/x": "", "replies/dnf": DNF, "replies/createrepo_c": CREATEREPO, "replies/rpmkeys": RPMKEYS, "tmp/x": "",
                "upstream/epel/tool-1.0.rpm": "1.0", "upstream/epel/repodata/repomd.xml": "all", "upstream/epel/repodata/updateinfo.xml": "u", "upstream/epel/t/deep/한글-1.rpm": "k", "upstream/epel/README": "r",
                "upstream/ohpc/repodata/repomd.xml": "all", "upstream/ohpc/a.rpm": "a", **(files or {})}  # fmt: skip
        args = (action, "--config", "config.json") if args is None else args
        out.append(Case(name, "package_mirror", args, files={k: v for k, v in made.items() if v is not None}, **{"fakes": "operations", "masks": MASKS, **kw, "env": {"TMPDIR": "{dir}/tmp", **kw.get("env", {})}}))  # fmt: skip

    def snapshots(*days, latest=None, root="shared/repos"):
        files = {f"{root}/snapshots/{d}/epel/old.rpm": d for d in days}
        if latest:
            files[f"{root}/latest"] = lambda path: path.symlink_to(latest)
        return files

    add("the first sync")
    add("the links and the copies of a sync", through=("bash", "-c", LINKS, "x"))
    for clock in (NOW - 8 * 3600 + 800, NOW - 8 * 3600 + 799, 1798729200):
        add(f"a sync at {clock}", env={"JUDGE_NOW": str(clock)})
    add("no repositories", cfg=config(repos=[]))
    add("every architecture, no throttle", cfg=config(throttle="", arches=[], repos=[repo(newest_only=True)]))
    add("no arches said", cfg={k: v for k, v in config().items() if k != "arches"})
    add("a sync over the snapshot of the day", files=snapshots("2026-12-26", latest="snapshots/2026-12-26"))
    add("a sync over what one before left", files={**snapshots(".new-2026-12-26", ".old-2026-12-26", ".new-2026-12-25"), "shared/repos/.latest": "x", "shared/repos/.sync/epel/repodata/stale.gz": "s", "shared/repos/.sync/epel/gone.rpm": "g"})  # fmt: skip
    aside = snapshots(".old-2026-12-25", ".old-2026-12-24", "2026-12-24", ".new-2026-12-25", latest="snapshots/2026-12-25")  # fmt: skip
    add("one before was stopped as it published", files=aside)
    add("one before was stopped as it published, and a repository fails", files={**aside, "upstream/ohpc.fails": ""})  # fmt: skip
    add("one before was stopped as it published the first", files=snapshots(".new-2026-12-26"))
    add("a file where a snapshot was moved aside", files={"shared/repos/snapshots/.old-2026-12-24": "x", "shared/repos/snapshots/.old-": "x", "upstream/ohpc.fails": ""})  # fmt: skip
    add("snapshots nobody may read", files={"shared/repos/snapshots": lambda p: (p.mkdir(parents=True), p.chmod(0))})  # fmt: skip
    add(
        "a stale link beside latest",
        files={
            **snapshots(latest="snapshots/2026-01-01"),
            "shared/repos/.latest": lambda p: p.symlink_to("nowhere"),
        },
    )
    old = ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04")
    add(
        "snapshots past those kept",
        files={
            **snapshots(*old, "notes", "2026-12-05x", latest="snapshots/2026-12-04"),
            "shared/repos/snapshots/2026-11-30": "a file",
        },
    )
    add(
        "snapshots past those kept, pinned",
        cfg=config(pinned=["2026-12-02", "2020-01-01"]),
        files=snapshots(*old),
    )
    add(
        "a snapshot of the days to come",
        files=snapshots("2027-01-01", "2027-01-02", latest="snapshots/2027-01-01"),
    )
    add(
        "one repository fails",
        files={"upstream/ohpc.fails": "", **snapshots(*old, latest="snapshots/2026-12-01")},
    )
    add("the first repository fails", files={"upstream/epel.fails": ""})
    add("both repositories fail", files={"upstream/epel.fails": "", "upstream/ohpc.fails": ""})
    add("createrepo_c fails", files={"createrepo.fails": ""})
    add("createrepo_c fails for one", files={"replies/createrepo_c.2": "exit 1\n"})
    add("createrepo_c is killed", files={"replies/createrepo_c.1": "kill -KILL $$\n"})
    add(
        "Ctrl-C at the first repository",
        files={"replies/dnf.1": "kill -INT $PPID; exec sleep 5\n"},
        abrupt="Ctrl-C ends it",
    )
    add("no metadata came", files={"replies/createrepo_c": ":\n", "upstream/epel/repodata/repomd.xml": None})
    add(
        "the metadata's file a directory",
        files={
            "replies/createrepo_c": ":\n",
            "upstream/epel/repodata/repomd.xml": None,
            "upstream/epel/repodata/repomd.xml/x": "",
        },
    )
    add("a key that cannot be read", files={"replies/rpmkeys.2": "echo 'key 1 import failed.' >&2; exit 1\n"})
    add("several keys", cfg=config(repos=[repo(gpgkey=" https://a/K1  file:///b/K2\n"), repo("ohpc")]))
    add("a key of blanks", cfg=config(repos=[repo(gpgkey=" ")]))
    add("a directory of the fetched it may not read", files={"shared/repos/.sync/epel/shut": lambda p: (p.mkdir(parents=True), p.chmod(0))})  # fmt: skip
    add("no place for a keyring", files={"tmp/x": None})
    add("no dnf", fakes="")
    add("a repository of nothing but metadata", files={"upstream/ohpc/a.rpm": None})
    add("links and directories in a repository", files={"upstream/epel/link.rpm": lambda p: p.symlink_to("tool-1.0.rpm"), "upstream/epel/dir.rpm/x.rpm": "", "upstream/epel/repodata/sub/y": "", "upstream/epel/dirlink": lambda p: p.symlink_to("t")})  # fmt: skip
    add(
        "modes and times",
        files={"upstream/epel/repodata/shut": lambda p: (p.write_text("x"), p.chmod(0o640))},
    )
    gone = {"root": True, "cwd": "{dir}", "dead": ["/share"], "tree": [["/way", "link", {"to": "/share"}]]}
    asks = {"replies/stat": 'exec /usr/bin/stat "$@"\n'}
    for root in ("/share/repos", "/way/repos", "/share"):
        for action in ("sync", "show"):
            add(f"the storage's server is gone: {action}, {root}", action, config(root=root), world.files(gone, **asks), through=world.THROUGH, env={"JUDGE_PACE": "10"}, says=GONE)  # fmt: skip
    # The directory above the root is on a share of its own.
    table = "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n2 1 0:9 / {dir}/shared rw - nfs srv:/a rw\n3 2 0:10 / {dir}/shared/repos rw - nfs srv:/b rw\n"
    for name, answers in {"both answer": ":", "the one above is silent": '[[ "$*" == */repos ]]', "its own is silent": '[[ "$*" != */repos ]]'}.items():  # fmt: skip
        for action in ("sync", "show"):
            says = GONE if "own" in name or "above" in name and action == "sync" else ""
            add(f"two shares, {name}: {action}", action, files={"mountinfo": table, "replies/stat": f'[ "$1" = -f ] || exec /usr/bin/stat "$@"\n{answers}\n', "shared/repos/x": ""}, host=["?path\t/proc/self/mountinfo\t{dir}/mountinfo"], says=says)  # fmt: skip
    add("the storage is not there", cfg=config(root="{dir}/none/repos"))
    add("the storage is a file", files={"shared/x": None, "shared": "x"})
    add("a root with a slash at its end", cfg=config(root="{dir}/shared/repos/"))
    add("storage nobody may write", files={"shared/x": None, "shared": lambda p: (p.mkdir(), p.chmod(0o500))})
    add("metrics nobody may write", files={"prom": "x"})
    hold = '/usr/bin/mkdir -p shared/repos; printf \'%s\' "$HELD" >shared/repos/.sync.lock; (exec 9<>shared/repos/.sync.lock; /usr/bin/flock 9; : >held; while [ ! -e over ]; do sleep 0.02; done) & while [ ! -e held ]; do sleep 0.02; done; "$@"; s=$?; : >over; wait; exit $s'  # fmt: skip
    for who in ("`package-mirror sync`, PID 5, since 2026-12-26 07:00", "", " \n"):
        add(f"another sync runs {who[:8]!r}", through=("bash", "-c", hold, "x"), env={"HELD": who})

    brief = '/usr/bin/mkdir -p shared/repos; (exec 9<>shared/repos/.sync.lock; /usr/bin/flock 9; : >held; sleep 0.7) & while [ ! -e held ]; do sleep 0.02; done; "$@"; s=$?; wait; exit $s'
    add("another sync ends soon", through=("bash", "-c", brief, "x"))

    def show(name, files=None, cfg=None):
        add(f"show: {name}", "show", cfg, files)

    show("nothing yet")
    show("no root", cfg=config(root="{dir}/none"))
    show("several", {**snapshots(*old, "notes", latest="snapshots/2026-12-04"), "shared/repos/snapshots/2026-12-05": "a file"}, config(pinned=["2026-12-02", "2026-12-04", "2020-01-01"]))  # fmt: skip
    show("latest that names nothing there", snapshots(*old, latest="snapshots/2025-01-01"))
    show("latest that names a path", snapshots(*old, latest="/elsewhere/2026-12-01/"))
    show("latest that is no link", {**snapshots(*old), "shared/repos/latest": "x"})

    there = snapshots("2026-12-01")  # so that one that is taken says so
    for args in ((), ("--help",), ("sync", "show"), ("update",), ("show", "--config"), ("show", "--conf", "config.json"), ("--config=config.json", "show"), ("show", "--config", "none.json")):  # fmt: skip
        add(f"words: {' '.join(args) or 'none'}", args=args, files=there)
    for key in config():
        add(f"config: no {key}", "show", {k: v for k, v in config().items() if k != key}, there)
    wrong = {
        "a root of its own": {"root": "/"}, "a root of slashes": {"root": "///"}, "a relative root": {"root": "x"}, "an empty root": {"root": ""}, "keep 0": {"keep": 0}, "a pin of words": {"pinned": ["2026-12-01", "yesterday"]},
        "a pin of a number": {"pinned": [5]}, "a pin with more": {"pinned": ["2026-12-01\n"]}, "a pin with more yet": {"pinned": ["2026-12-01x"]}, "an arch with a blank": {"arches": ["x86_64", "a b"]}, "an arch of no text": {"arches": [None]}, "an arch of digits": {"arches": [64]},
        "repos of texts": {"repos": ["x"]}, "a key too many": {"repos": [{**repo(), "it's": 1, "a": [1.5, None, True]}]}, "no name": {"repos": [{"url": "x"}]}, "a name with a slash": {"repos": [repo("a/b")]}, "a name of a dot": {"repos": [repo(".a")]},
        "a name twice": {"repos": [repo(), repo()]}, "a number for a name": {"repos": [repo(5), repo(6)]}, "a name ending a line": {"repos": [repo("a\n")]}, "a url of another kind": {"repos": [repo(url="ftp://x/")]}, "no url": {"repos": [{"name": "x"}]}, "a file's url": {"repos": [repo(url="file:///x")]},
        "no key": {"repos": [repo(gpgkey="")]}, "a key of nothing": {"repos": [{"name": "x", "url": "http://x"}]}, "newest a word": {"repos": [repo(newest_only="yes")]}, "a key nobody reads": {"x": 1},
    }  # fmt: skip
    for name, over in wrong.items():
        add(f"config: {name}", "show", config(**over), there)
    for seed in range(20):
        many_days(add, seed)
    return out


def many_days(add, seed):
    """A fortnight of an upstream that moves, loses packages and is away now and then."""
    r = random.Random(seed)
    names, days, now = ["epel", "ohpc", "x"][: r.randint(1, 3)], {}, NOW
    pinned = [f"2026-12-{r.randint(26, 31)}" for _ in range(r.randint(0, 2))]
    for i in range(14):
        now += r.choice((DAY, DAY, DAY, DAY, 3600, 5 * DAY))
        lines = [f"echo {now} >now", "/usr/bin/rm -f upstream/*.fails createrepo.fails"]
        for n in names:
            if r.random() < 0.6:
                lines.append(
                    f"/usr/bin/rm -f upstream/{n}/p{r.randint(0, 4)}-*.rpm; echo {i} >upstream/{n}/p{r.randint(0, 4)}-{i}.rpm"
                )
            if r.random() < 0.12:
                lines.append(f": >upstream/{n}.fails")
        if r.random() < 0.08:
            lines.append(": >createrepo.fails")
        days[f"days/{i:02}"] = "\n".join(lines) + "\n"
    files = {f"upstream/{n}/repodata/repomd.xml": "all" for n in names}
    add(f"many days, {seed}", cfg=config(repos=[repo(n) for n in names], keep=r.randint(1, 4), pinned=pinned), files={"now": str(now), **files, **days}, env={"JUDGE_NOW": "{dir}/now"},
        through=("bash", "-c", DAYS, "x"))  # fmt: skip


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ("package_mirror", "if not shares.is_dir(", "if not os.path.isdir("),
    ("package_mirror", "        shares.require(cfg[\"root\"])\n", ""),
    ("package_mirror", "if code != 0:\n                        break", "if code != 0:\n                        continue"),
    ("package_mirror", '"--import", *repo["gpgkey"].split()', '"--import", repo["gpgkey"]'),
    ("package_mirror", 'f"--installroot={keyring}", "--releasever=/", ', 'f"--installroot={keyring}", '),
    ("package_mirror", 'argv += [f"--arch={a}" for a in arches]', "pass"),
    ("package_mirror", 'if repo.get("newest_only", True):\n        argv', "if True:\n        argv"),
    ("package_mirror", '"--gpgcheck", "--download-metadata"', '"--download-metadata"'),
    ("package_mirror", "                os.link(a, b)", "                shutil.copy2(a, b)"),
    ("package_mirror", "shutil.copy2(a, b)\n", "shutil.copy(a, b)\n                os.chmod(b, 0o644)\n"),
    ("package_mirror", "    raise error\n", "    pass\n"),
    ("package_mirror", "            if os.path.islink(os.path.join(here, d)):", "            if False:"),
    ("package_mirror", "NAME.fullmatch(str(repo", "NAME.match(str(repo"),
    ("package_mirror", "NAME.fullmatch(str(arch))", "NAME.match(str(arch))"),
    ("package_mirror", "DATE.fullmatch(day)", "DATE.match(day)"),
    ("package_mirror", "if in_metadata:", "if False:"),
    ("package_mirror", 'if not failed and cfg["repos"]:', 'if cfg["repos"]:'),
    ("package_mirror", "spare = set(days[-keep:]) | set(pinned) | {latest(root)}", "spare = set(days[-keep:]) | set(pinned)"),
    ("package_mirror", "spare = set(days[-keep:]) | set(pinned) | {latest(root)}", "spare = set(days[-keep:]) | {latest(root)}"),
    ("package_mirror", "set(days[-keep:])", "set(days[: keep])"),
    ("package_mirror", "if p.is_dir() and DATE.fullmatch(p.name)", "if DATE.fullmatch(p.name)"),
    ("package_mirror", "        final.rename(old)", "        shutil.rmtree(final)\n        old.mkdir()\n        (old / 'x').mkdir()\n        raise SystemExit(9)"),
    ("package_mirror", "            shutil.rmtree(os.path.join(dest, METADATA), ignore_errors=True)", "            pass"),
    ("package_mirror", "        recover(root)\n        for repo", "        for repo"),
    ("package_mirror", 'and final.exists()):', "):"),
    ("package_mirror", 'name.startswith(".new-") or ', ""),
    ("package_mirror", "            (base / name).rename(final)", "            pass"),
    ("package_mirror", 'f.endswith(".rpm")', "f"),
    ("package_mirror", 'and os.path.isfile(os.path.join(dest, METADATA, "repomd.xml"))', ""),
    ("package_mirror", "return 1 if failed else 0", "return 0"),
    ("package_mirror", 'Path(root) / "latest"\n    try:\n        return Path(os.readlink(link)).name', 'Path(root) / "latest"\n    try:\n        return os.readlink(link)'),
    ("package_mirror", "wait=0) as holder", "wait=1) as holder"),
]  # fmt: skip
