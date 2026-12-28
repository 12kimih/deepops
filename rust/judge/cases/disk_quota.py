"""disk-quota on file systems made of text: a mount table, the answers of the quota commands and
the accounts are the case's own, and every command it would run is written down."""

import json
import random

import world
from judge import HOLDS, Case, held_by_another, unreadable
from trees import own_words, RENAMED, DAY, NOW, aged, case, fault

KIB, GIB, TIB = 1, 1024**2, 1024**3  # in KiB, as repquota counts
HEAD = "User,BlockStatus,FileStatus,BlockUsed,BlockSoftLimit,BlockHardLimit,BlockGrace,FileUsed,FileSoftLimit,FileHardLimit,FileGrace\n"
MM_HEAD = (
    "mmrepquota::HEADER:version:reserved:reserved:filesystemName:quotaType:id:name:blockUsage:blockQuota:"
    "blockLimit:blockInDoubt:blockGrace:filesUsage:filesQuota:filesLimit:filesInDoubt:filesGrace:remarks:"
    "quota:defQuota:fid:filesetname:\n"
)
PEOPLE = {"alice": 5001, "bob": 5002, "carol": 5003, "kim-cs": 5004, "이수민": 5005, "svc": 900}
PASSWD = "root:x:0:0::/root:/bin/bash\n" + "".join(
    f"{n}:x:{u}:{u}::/home/{n}:/bin/bash\n" for n, u in PEOPLE.items()
)
ON = "rw,relatime,usrjquota=aquota.user,jqfmt=vfsv1,prjquota"
MOUNTS = (
    f"proc /proc proc rw 0 0\n/dev/sda4 / ext4 rw,noatime 0 0\n/dev/sdb1 {{dir}}/home ext4 {ON} 0 0\n"
    "/dev/mapper/vg0-scratch {dir}/fast xfs rw,usrquota,prjquota 0 0\nfs1 {dir}/data gpfs rw,relatime 0 0\n"
    "tmpfs {dir}/tmp tmpfs rw 0 0\n/dev/sdd1 {dir}/with\\040space ext4 rw,usrquota 0 0\n"
)
HOME, FAST, DATA = "{dir}/home", "{dir}/fast", "{dir}/data"
LEVELS = {"warn_fraction": 0.9, "inodes_per_tib": 3000000}
MASKS = (fault("disk-quota"), RENAMED, HOLDS)


def csv(*rows):
    """repquota's rows: (user or #uid, KiB used, soft, hard, files used, soft, hard)."""
    return HEAD + "".join(f"{r[0]},ok,ok,{r[1]},{r[2]},{r[3]},,{r[4]},{r[5]},{r[6]},\n" for r in rows)


def scale(*rows, kind="USR"):
    """mmrepquota's: (uid, KiB used, soft, hard, files used, soft, hard, where it comes from)."""
    return MM_HEAD + "".join(
        f"mmrepquota::0:1:::fs1:{kind}:{r[0]}:{r[0]}:{r[1]}:{r[2]}:{r[3]}:0:none:{r[4]}:{r[5]}:{r[6]}:0:none:{r[7]}:on:on:::\n"
        for r in rows
    )


def mmlsfs(enforced="user;group;fileset", perfileset="no", block=16777216, mount="{at}/data"):
    fields = {"quotasAccountingEnabled": "user", "quotasEnforced": enforced, "blockSize": block,
              "perfilesetQuotas": perfileset, "defaultMountPoint": mount}  # fmt: skip
    return "mmlsfs::HEADER:version:reserved:reserved:deviceName:fieldName:data:remarks:\n" + "".join(
        f"mmlsfs::0:1:::fs1:{k}:{str(v).replace('/', '%2F')}::\n" for k, v in fields.items() if v is not None
    )


def said(text):
    """A shell text that prints TEXT."""
    return "cat <<'THE END'\n" + text + ("" if text.endswith("\n") or not text else "\n") + "THE END\n"


USED = csv(("root", 1000, 0, 0, 10, 0, 0), ("#5001", 2 * GIB, 0, 40 * TIB, 1000, 0, 120000000),
           ("#5002", 5, 0, 2 * GIB, 1, 0, 0), ("#900", 7, GIB, 2 * GIB, 3, 0, 0), ("#4242", 8, 0, 9, 1, 0, 2),
           ("#5005", 123456789, 0, 0, 9, 0, 0), ("#70000", 1, 0, 0, 1, 0, 0))  # fmt: skip
SCALE = scale((0, 427191792, 0, 0, 727275, 0, 0, "default on"), (5001, 2 * GIB, 0, 40 * TIB, 7, 0, 0, "e"),
              (5002, -64, 0, 0, 3, 0, 0, "d_fsys"), (5003, 9, 3 * TIB, 3 * TIB, 3, 0, 5, "e"), (4242, 1, 0, 0, 1, 0, 0, "e"),
              (900, 9, 0, 3 * TIB, -1, 0, 0, "e"), (5004, 9, 0, TIB, 0, 0, 0, "d_fsys"))  # fmt: skip


def answers(user=USED, project="", fast=None, data=SCALE, on="on", pon="on", feature=False, tree=0, xfs="", attrs=None, more=None):  # fmt: skip
    """The commands' answers: each file system's quotas, whether they are on, whose project a tree is."""
    told = {
        "repquota": f'case "$1 ${{!#}}" in\n-P*) {said(project)};;\n*fast) {said(user if fast is None else fast)};;\n*) {said(user)};;\nesac\n',
        "quotaon": f'case "$1" in\n-pu) echo "user quota on ${{!#}} (/dev/sdb1) is {on}"; exit 1;;\n-pP) echo "project quota on x is {pon}";;\nesac\n',
        "tune2fs": said("tune2fs 1.47\nFilesystem volume name:   quota\nFilesystem features:      has_journal"
                        + (" quota" if feature else "") + " extent\nFilesystem flags: x quota"),
        "lsattr": f'echo "  {tree} --------------e------- ${{!#}}"\n',
        "xfs_quota": f'case "$3" in\n"quota "*) {said(xfs)};;\nesac\n',
        "mmlsfs": said(attrs or mmlsfs()),
        "mmrepquota": said(data),
        **(more or {}),
    }  # fmt: skip
    return {f"answers/{name}": text for name, text in told.items()}


def config(**settings):
    return {"release": [], "projects": {}, "filesystems": {}, "textfile": "{dir}/out/quota.prom", "scan": {},
            "scan_textfile": "{dir}/out/scan.prom", "scan_textfile_kept": "", "scan_folders": [], "unreported": [], "increase": {}, "scan_top": 5, "scan_max_entries": 1000, "stale_days": 60,
            **LEVELS, **settings}  # fmt: skip


def host(directory):
    return [
        "?path\t/proc/self/mounts\t{dir}/mounts",
        "?path\t/usr/lpp/mmfs/bin\t{fakes}",
        "?passwd\t{dir}/passwd",
        "?space\t4096\t26843545600\t5368709120\t5000000000",
    ]


def run(name, action, settings, *, mounts=MOUNTS, says=None, passwd=PASSWD, host=host, files=None, prepare=None, check=False, args=None, **more):  # fmt: skip
    text = settings if isinstance(settings, (str, bytes)) else json.dumps(settings, ensure_ascii=False)
    every = {"config.json": text, "mounts": mounts, "passwd": passwd, "out/keep": "", "home/keep": "",
             **(answers() if says is None else says), **(files or {})}  # fmt: skip

    def ready(directory):
        # What mmlsfs says of the mount point, percent-encoded as it does.
        path = directory / "answers/mmlsfs"
        if path.exists():
            path.write_text(path.read_text().replace("{at}", str(directory).replace("/", "%2F")))
        if prepare:
            prepare(directory)

    args = args or ("{dir}/config.json", *action.split(), *(["--check"] if check else []))
    return case(name, "disk_quota", args, every, host=host, prepare=ready, masks=MASKS, **more)


LIMITS = {"alice": {"block_hard": "40T"}, "bob": {"block_hard": "500G", "inode_hard": "2m"}}
PROJECT = {"filesystem": HOME, "id": 101, "block_hard": "16T", "owners": ["alice", "bob"]}
RULE = {
    "factor": 1.25,
    "places": 2,
    "guaranteed_days": 30,
    "max_days": 90,
    "notice_days": 3,
    "fill": 0.9,
}
TIB_BYTES = 1024**4
INCREASE = {"filesystem": HOME, "state": "{dir}/state/quota-increases.json", "rule": RULE}
ACTIONS = ("apply", "remove", "metrics")


def record(user, asked=1, started=0, ends=0, why="", ended=0, **more):
    """An increase as it is kept: what it adds is known once it has started."""
    return {"user": user, "amount": 10 * TIB_BYTES if started else 0, "reason": "a dataset", "asked": NOW - asked * DAY,
            "started": started and NOW - started * DAY, "ends": ends, "why": why, "ended": ended, **more}  # fmt: skip


def document(*records, events=(), seq=0, reclaimed=0):
    return json.dumps({"increases": records, "events": list(events), "seq": seq, "reclaimed": reclaimed})


def cases():
    return [
        *commands(),
        *configs(),
        *gone(),
        *filesystems(),
        *limits(),
        *projects(),
        *scales(),
        *failures(),
        *increases(),
        *scans(),
        *made_up(),
    ]


def commands():
    good = config(filesystems={HOME: LIMITS})
    path = "{dir}/config.json"
    words = [(), (path,), (path, "nope"), (path, "apply", "check"), (path, "metrics", "--check"), (path, "scan", "--check"),
             (path, "serve", "--check"), (path, "apply", "--check", "--check"), ("--help",), ("-h", "apply"), (path, "Apply"),
             ("{dir}/none.json", "apply"), ("{dir}", "metrics"), ("apply", path), (path, "")]  # fmt: skip
    found = [run(f"arguments {n}: {w}", "", good, args=w) for n, w in enumerate(words)]
    for action in ACTIONS:
        found.append(run(f"config from standard input: {action}", action, good, args=("-", action),
                         stdin=json.dumps(good).replace("{dir}", "/nowhere")))  # fmt: skip
        found.append(run(f"nothing configured: {action}", action, config()))
        found.append(
            run(f"no text for the metrics: {action}", action, config(filesystems={HOME: LIMITS}, textfile=""))
        )
        found.append(
            run(
                f"a file system without limits: {action}",
                action,
                config(filesystems={HOME: {}, FAST: {}}, release=["bob"]),
            )
        )
    found.append(run("serve without increases", "serve", good, env={"SSH_ORIGINAL_COMMAND": "list"}))
    return found


def gone():
    """A file system whose server is gone: a run says so before it asks anything of it."""
    found, limited = [], {"/dead": {"alice": {"block_hard": "1T", "inode_hard": 5}}}
    named = {
        "a file system": {"filesystems": limited}, "two of them": {"filesystems": {"/other": {}, **limited}}, "a project's": {"projects": {"/dead/p": {"filesystem": "/dead", "id": 7}}},
        "one that is walked": {"scan": {"/dead": ["home"]}}, "a directory by a link": {"filesystems": {"/way/home": {}}},
    }  # fmt: skip
    spec = {
        "ids": "range",
        "root": True,
        "dead": ["/dead", "/other"],
        "tree": [["/way", "link", {"to": "/dead"}], ["/run/quota", "dir", {}]],
    }
    for name, settings in named.items():
        for action in ACTIONS if name == "a file system" else ("metrics",):
            whole = config(textfile="/run/quota/q.prom", scan_textfile="/run/quota/scan.prom", **settings)
            files = world.files(spec, **{"c.json": json.dumps(whole)})
            found.append(Case(f"{name} whose server is gone: {action}", "disk_quota", ("{dir}/c.json", action), files=files, fakes="", through=world.THROUGH, env={"PATH": "/usr/sbin:/usr/bin", "JUDGE_PACE": "10"}, masks=MASKS))  # fmt: skip
    # A share below what is scanned, and a link into one, are passed over.
    tree = [["/run/quota", "dir", {}], ["/home/alice/x", "file", {"uid": 1001, "text": "x" * 9000}], ["/home/link", "link", {"to": "/dead/home"}]]  # fmt: skip
    spec = {"ids": "range", "root": True, "dead": ["/dead", "/home/alice/m", "/home/own"], "tree": tree}
    whole = config(
        textfile="/run/quota/q.prom", scan_textfile="/run/quota/scan.prom", scan={"/": ["/home/*"]}
    )
    files = world.files(spec, **{"c.json": json.dumps(whole)})
    found.append(Case("shares that are gone below the scan", "disk_quota", ("{dir}/c.json", "scan"), files=files, fakes="", through=world.THROUGH, env={"PATH": "/usr/sbin:/usr/bin", "JUDGE_PACE": "10"}, masks=MASKS))  # fmt: skip
    return found


def configs():
    good, found = config(filesystems={HOME: LIMITS}), []
    broken = {
        "empty": "", "no JSON": "{", "a list": "[]", "null": "null", "octets": b'{"release": "\xff"}', "a BOM": "\ufeff{}",
        "twice": '{"release": [], "release": {}}',
        "a comment": {**good, "_comment": "ours"}, "unknown keys": {**good, "zz": 1, "aa": 2, "학습": 3},
        "a retired key that never was": {**good, "burst_files": 1},
    }  # fmt: skip
    for key in good:
        broken[f"without {key}"] = {k: v for k, v in good.items() if k != key}
        broken[f"{key} of the wrong kind"] = {**good, key: True}
        broken[f"{key} null"] = {**good, key: None}
    broken["a whole fraction"] = {**good, "warn_fraction": 1}
    for key in ("scan_textfile_kept", "unreported", "scan_folders", "increase"):
        broken[f"{key} of the wrong kind"] = {**good, key: 5}
    for name, settings in broken.items():
        found.append(run(f"config: {name}", "metrics", settings))
    for number, change in enumerate((
        {"filesystem": FAST}, {"filesystem": 5}, {"state": None}, {"rule": []}, {"extra": 1, "also": 2}, {"filesystem": None, "zz": 1},
    )):  # fmt: skip
        found.append(
            run(f"increase config {number}", "metrics", {**good, "increase": {**INCREASE, **change}})
        )
    for number, change in enumerate((
        {"fill": 0}, {"fill": 1.5}, {"fill": 1}, {"fill": True}, {"fill": "0.8"}, {"factor": 1}, {"factor": 1.0}, {"factor": 0.5}, {"factor": -2}, {"factor": 2}, {"factor": 1.0000001}, {"factor": True}, {"factor": "1.5"}, {"amount": 5}, {"places": 0}, {"places": -1},
        {"notice_days": 0}, {"notice_days": 30}, {"guaranteed_days": 90}, {"max_days": 30}, {"more": 1}, {"factor": None}, {"factor": 1, "fill": 0},
    )):  # fmt: skip
        found.append(
            run(
                f"increase rule {number}: {change}",
                "metrics",
                {**good, "increase": {**INCREASE, "rule": {**RULE, **change}}},
            )
        )
    for missing in ("filesystem", "state", "rule"):
        found.append(run(f"increase without {missing}", "metrics",
                         {**good, "increase": {k: v for k, v in INCREASE.items() if k != missing}}))  # fmt: skip
    return found


def filesystems():
    """Whether a file system's quotas are there, on, or to be turned on."""
    found, home = [], config(filesystems={HOME: LIMITS}, release=["alice", "carol", "svc"])
    plain = "rw,relatime,usrquota"
    tables = {
        "with journaled files": (MOUNTS, {}),
        "with its quotas off": (MOUNTS, {"on": "off"}),
        "with the feature": (MOUNTS.replace(ON, plain), {"feature": True}),
        "with the feature, off": (MOUNTS.replace(ON, plain), {"feature": True, "on": "off"}),
        "with the feature and other options": (MOUNTS, {"feature": True}),
        "without its options": (MOUNTS.replace(ON, "rw"), {}),
        "with half of them": (MOUNTS.replace(ON, "rw,usrjquota=aquota.user"), {}),
        "with usrquota for journaled files": (MOUNTS.replace(ON, plain), {}),
        "not mounted": (MOUNTS.replace("/home", "/homes"), {}),
        "of btrfs": (MOUNTS.replace(f"home ext4 {ON}", "home btrfs rw,usrquota"), {}),
        "of xfs": (MOUNTS.replace(f"home ext4 {ON}", "home xfs rw,quota"), {}),
        "of xfs without quotas": (MOUNTS.replace(f"home ext4 {ON}", "home xfs rw,noquota"), {}),
        "of xfs that only counts": (MOUNTS.replace(f"home ext4 {ON}", "home xfs rw,uqnoenforce"), {}),
        "mounted twice": (MOUNTS + "/dev/sdz1 {dir}/home xfs rw,uquota 0 0\n", {}),
        "of a table cut short": (MOUNTS + "/dev/sdz1 {dir}/home\n\n  \n", {}),
    }  # fmt: skip
    for name, (mounts, says) in tables.items():
        for action in ACTIONS:
            found.append(
                run(f"a file system {name}: {action}", action, home, mounts=mounts, says=answers(**says))
            )
        found.append(
            run(
                f"a file system {name}: apply, only said",
                "apply",
                home,
                mounts=mounts,
                says=answers(**says),
                check=True,
            )
        )
    found.append(run("an empty mount table", "metrics", home, mounts=""))
    space = config(filesystems={"{dir}/with space": LIMITS})
    for action in ACTIONS:
        found.append(run(f"a mount point with a space: {action}", action, space, says=answers(feature=True)))
        with_file = {"home/aquota.user": "x"}
        found.append(run(f"the quota file: {action}", action, home, files=with_file))
        found.append(
            run(
                f"the quota file, quotas off: {action}", action, home, files=with_file, says=answers(on="off")
            )
        )
        found.append(
            run(
                f"the quota file, only said: {action}",
                action,
                home,
                files=with_file,
                check=action != "metrics",
            )
        )
    for number, answer in enumerate(
        ("", "user quota on x is one", "is on", "x is on.", "this on", "is  on", "misis on\nis on", "is only")
    ):
        found.append(
            run(
                f"what quotaon says {number}: {answer!r}",
                "apply",
                home,
                says=answers(more={"quotaon": said(answer)}),
                check=True,
            )
        )
    for number, answer in enumerate(
        (
            "",
            "Filesystem features:",
            "Filesystem features: quotas",
            " Filesystem features: quota",
            "Filesystem features:  quota\nFilesystem features: x",
        )
    ):
        found.append(
            run(
                f"what tune2fs says {number}: {answer!r}",
                "apply",
                home,
                says=answers(more={"tune2fs": said(answer)}),
                check=True,
            )
        )
    return found


def limits():
    """Each person's limit in each form, by the day it holds."""
    found = []
    sizes = ("20G", "512M", 1024, "1024", "0", 0, "", "none", None, "20GB", "-1", "1.5G", " 7T ", "3 T", "7t", 1.5, True, "unlimited", "50%",
             "١T", "8191T", "1", [], {})  # fmt: skip
    for size in sizes:
        found.append(
            run(
                f"a space of {size!r}",
                "apply",
                config(filesystems={HOME: {"alice": {"block_hard": size}}}),
                check=True,
            )
        )
    for count in ("500k", 7, "7", "2M", " 3g ", "1t", "1.5k", "-1", "", None, "k", True, "5 k", "0", "٣k"):
        found.append(
            run(
                f"a count of {count!r}",
                "apply",
                config(filesystems={HOME: {"alice": {"inode_hard": count}}}),
                check=True,
            )
        )
    for number, size in enumerate(
        ("48G", "50G", "100G", "1M", "33", "7G", "349525", "350T", "1003G", "1005G", "1015G", "8000T")
    ):
        for ratio in (5000000, 3000000, 0, 1, 1048576):
            found.append(
                run(
                    f"files of {size} at {ratio}",
                    "metrics",
                    config(filesystems={HOME: {"alice": {"block_hard": size}}}, inodes_per_tib=ratio),
                )
            )
    for number, fraction in enumerate((0.9, 0.8, 0.333333, 0.0, 1.0, 1.7)):
        found.append(
            run(
                f"warned at {fraction}",
                "metrics",
                config(filesystems={HOME: LIMITS}, projects={HOME + "/p": PROJECT}, warn_fraction=fraction),
            )
        )
    changes = {
        "announced": {"from": NOW + 5}, "from now": {"from": NOW}, "past its day": {"from": NOW - 5}, "from 0": {"from": 0}, "from null": {"from": None},
        "raised": {"exception": {"factor": 1.5, "from": NOW - 5, "until": NOW + 5}}, "raised from now": {"exception": {"factor": 1.5, "from": NOW, "until": NOW + 5}},
        "raised until now": {"exception": {"factor": 1.5, "from": NOW - 5, "until": NOW}}, "to be raised": {"exception": {"factor": 2, "from": NOW + 5, "until": NOW + 9}},
        "raised by a third": {"exception": {"factor": 1.3333333, "from": NOW - 5, "until": NOW + 5}}, "lowered": {"exception": {"factor": 0.5, "from": 0, "until": NOW + 5}},
        "raised and announced": {"from": NOW + 5, "exception": {"factor": 1.5, "from": NOW - 5, "until": NOW + 5}},
        "with a warn level": {"block_warn": "1G"}, "with what nobody knows": {"zz": 1, "soft": 2}, "raised by nothing": {"exception": {}},
        "with an increase of its own": {"increase": {"bytes": 1024**4 + 1, "ends": 0}}, "with one that ends": {"increase": {"bytes": 1024**4, "ends": NOW + DAY}},
        "with one, raised": {"increase": {"bytes": 1024**4, "ends": 0}, "exception": {"factor": 1.5, "from": NOW - 5, "until": NOW + 5}},
    }  # fmt: skip
    for name, change in changes.items():
        for action in ACTIONS:
            limited = {"alice": {"block_hard": "40T", **change}, "bob": {"block_hard": "1T", **change}}
            found.append(run(f"a limit {name}: {action}", action, config(filesystems={HOME: limited})))
            found.append(
                run(f"a limit {name} on Storage Scale: {action}", action, config(filesystems={DATA: limited}))
            )
    everyone = {name: {"block_hard": "2G"} for name in (*PEOPLE, "nobody-here", "zoë")}
    for action in ACTIONS:
        found.append(
            run(
                f"everyone: {action}",
                action,
                config(
                    filesystems={HOME: everyone, FAST: {"bob": {"block_hard": "2G"}}},
                    release=[*PEOPLE, "4242", "ghost"],
                    unreported=[FAST, "/x"],
                ),
            )
        )
        found.append(
            run(
                f"only the released: {action}",
                action,
                config(filesystems={HOME: {}, FAST: {}}, release=["bob", "alice", "svc", "4242"]),
            )
        )
        nobody = {"passwd": "root:x:0:0::/root:/bin/bash\n"}
        found.append(
            run(
                f"the directory does not answer: {action}",
                action,
                config(filesystems={HOME: everyone}),
                **nobody,
            )
        )
        found.append(
            run(f"no accounts, and nobody known: {action}", action, config(filesystems={HOME: {}}), **nobody)
        )
        found.append(
            run(
                f"one owner known: {action}",
                action,
                config(filesystems={HOME: {}}, projects={HOME + "/p": PROJECT}),
                **nobody,
            )
        )
    reports = {
        "nothing": "", "a head alone": HEAD, "blank lines": "\n" + USED, "a blank line within": USED.replace("#5002", "\n#5002"),
        "a column less": USED.replace("BlockHardLimit,", "", 1), "two columns less": USED.replace("BlockHardLimit,", "", 1).replace("FileUsed", "Files"),
        "quoted fields": USED.replace("ok,ok,", '"o""k, x",ok,'), "a row cut short": USED + "#5003,ok,ok,5\n", "a row cut at its end": USED + "#5003,ok,ok,5,0,0,,1,0,7", "a row too long": USED.replace("2,\n", "2,,x,y\n"),
        "no figure": USED.replace(",8,0,9,", ",,,,"), "a word for a figure": USED.replace(",8,0,9,", ",8,x,9,"), "a name twice": USED + "#5001,ok,ok,1,0,2,,3,0,4,\nalice,ok,ok,2,0,3,,4,0,5,\n",
        "no name": USED + ",ok,ok,1,0,2,,3,0,4,\n#,ok,ok,1,0,2,,3,0,4,\n", "names": USED.replace("#5001", "alice").replace("#4242", "##svc2"), "carriage returns": USED.replace("\n", "\r\n"),
        "projects": USED.replace("User", "Project", 1), "a head of another name": USED.replace("User", "Login", 1), "an uid past any": USED + "#4294967295,ok,ok,1,0,2,,3,0,4,\n",
    }  # fmt: skip
    for name, text in reports.items():
        for action in ("apply", "metrics"):
            found.append(
                run(
                    f"repquota says {name}: {action}",
                    action,
                    config(filesystems={HOME: LIMITS}, release=["carol"]),
                    says=answers(user=text),
                )
            )
    return found


def projects():
    found = []
    tree, other = HOME + "/shared/datasets", HOME + "/shared/models"
    rows = csv(
        ("#101", 5 * GIB, 0, 16 * TIB, 1, 0, 0), ("#7", 1, 0, 2, 1, 0, 0), ("p8", 1, 1, 2, 1, 0, 0)
    ).replace("User", "Project")
    xfs = f"/dev/mapper/vg0-scratch\n                       2048          0 {16 * TIB}   00 [--------] x\n"
    sets = {
        "one": {tree: PROJECT}, "of one id": {tree: PROJECT, other: {**PROJECT, "owners": ["carol", "alice"]}}, "of one id with two limits": {tree: PROJECT, other: {**PROJECT, "block_hard": "1T"}},
        "without a limit": {tree: {"filesystem": HOME, "id": 101}}, "of another id": {tree: {**PROJECT, "id": 9}, other: {**PROJECT, "id": "7"}},
        "on xfs with spaces": {FAST + "/a p:q": {**PROJECT, "filesystem": FAST}}, "on xfs": {FAST + "/p": {**PROJECT, "filesystem": FAST}, tree: PROJECT}, "on Storage Scale": {DATA + "/p": {**PROJECT, "filesystem": DATA}},
        "with a count": {tree: {**PROJECT, "inode_hard": 5}}, "with a level": {tree: {**PROJECT, "block_warn": 5}}, "nowhere": {tree: {**PROJECT, "filesystem": "/none"}},
        "without quotas": {"{dir}/with space/p": {**PROJECT, "filesystem": "{dir}/with space"}}, "announced": {tree: {**PROJECT, "from": NOW + 5}},
        "of several": {other: {**PROJECT, "id": 8, "owners": None}, tree: PROJECT, FAST + "/q": {"filesystem": FAST, "id": 3, "block_hard": 5}},
    }  # fmt: skip
    for name, trees in sets.items():
        for action in ACTIONS:
            for state, says in (
                ("as set", {"project": rows, "xfs": xfs, "tree": 101}),
                ("new", {"pon": "off", "tree": 0}),
            ):
                found.append(
                    run(
                        f"projects {name}, {state}: {action}",
                        action,
                        config(projects=trees),
                        says=answers(**says),
                    )
                )
    trees = {FAST + "/p": {**PROJECT, "filesystem": FAST}}
    for number, text in enumerate((
        "", f"/dev/x 2048 0 {16 * TIB} 00 [------]", "/dev/x 5 6", "2048 0 5 00", "/dev/x\n/dev/y\n 5 6 7 0", "/dev/x\n\n 5 6 7 0", "/dev/x 1 a 3\n/dev/x 4 5 6 x",
        "123\n5 6 7", "/dev/x\n5", "\n\n/dev/x 7 8 9\n/dev/x 1 1 1",
    )):  # fmt: skip
        for action in ("metrics", "remove"):
            found.append(
                run(
                    f"xfs_quota says {number}: {action}",
                    action,
                    config(projects=trees),
                    says=answers(xfs=text),
                )
            )
    for number, text in enumerate(("", "101", "101 x", "  101\tx", "x 101 y", "101x y", "-5 x", "٣ x")):
        found.append(
            run(
                f"lsattr says {number}: {text!r}",
                "apply",
                config(projects={tree: PROJECT}),
                says=answers(project=rows, more={"lsattr": said(text)}),
            )
        )
    return found


def scales():
    """IBM Storage Scale: its own quotas, read and set with its commands."""
    found = []
    people = {
        "alice": {"block_hard": "40T"},
        "bob": {"block_hard": "40T"},
        "carol": {"block_hard": "1000M", "inode_hard": 5},
    }
    data = config(filesystems={DATA: people}, release=["alice", "carol", "kim-cs", "svc"])
    states = {
        "as it is": {}, "not enforced": {"attrs": mmlsfs(enforced="none")}, "enforced for groups": {"attrs": mmlsfs(enforced="group;fileset")}, "enforced for users alone": {"attrs": mmlsfs(enforced="user")},
        "says nothing of it": {"attrs": mmlsfs(enforced=None)}, "per fileset": {"attrs": mmlsfs(perfileset="yes")}, "of another mount point": {"attrs": mmlsfs(mount="{at}/elsewhere")},
        "of no mount point": {"attrs": mmlsfs(mount="")}, "of small blocks": {"attrs": mmlsfs(block=512)}, "of no block size": {"attrs": mmlsfs(block=None)}, "of 1M blocks": {"attrs": mmlsfs(block=1048576)},
        "of a block size in words": {"attrs": mmlsfs(block="big")}, "with no quota yet": {"data": MM_HEAD}, "silent": {"data": ""}, "silent of itself": {"attrs": "\n"},
        "without a figure": {"data": SCALE.replace("blockLimit:", "", 1)}, "without its head": {"data": SCALE.split("\n", 1)[1]}, "with a line of words": {"data": SCALE + "mmrepquota: hello\n"},
        "with other words": {"data": SCALE + "no colons here\n"}, "of groups": {"data": SCALE + scale((5001, 1, 2, 3, 4, 5, 6, "e"), kind="GRP")}, "with a figure in words": {"data": SCALE.replace(":-64:", ":x:")},
        "with names encoded": {"data": SCALE.replace(":5003:5003:", ":5003:car%6fl:").replace(":4242:4242:", ":4242:%EC%9D%B4%20%ff%3A:")}, "without names": {"data": SCALE.replace(":5003:5003:", ":5003::").replace(":4242:4242:", ":::")},
        "with empty figures": {"data": SCALE.replace(":-64:0:0:", "::::")}, "with attributes of words": {"attrs": "mmlsfs: no\n"},
    }  # fmt: skip
    for name, says in states.items():
        for action in ACTIONS:
            found.append(run(f"Storage Scale {name}: {action}", action, data, says=answers(**says)))
    crowd = {f"user{n:03}": {"block_hard": "1T" if n % 3 else "2T"} for n in range(170)}
    names = PASSWD + "".join(f"{name}:x:{6000 + n}:6000::/:/x\n" for n, name in enumerate(crowd) if n % 50)
    rows = scale(*((6000 + n, 5, 0, TIB, 5, 0, 0, "e") for n in range(0, 170, 7)))
    for action in ACTIONS:
        found.append(
            run(
                f"a crowd on Storage Scale: {action}",
                action,
                config(filesystems={DATA: crowd}),
                says=answers(data=rows),
                passwd=names,
            )
        )
        found.append(
            run(
                f"a crowd that left Storage Scale: {action}",
                action,
                config(filesystems={DATA: {}}, release=list(crowd)),
                says=answers(data=rows),
                passwd=names,
            )
        )
        found.append(
            run(
                f"both kinds: {action}",
                action,
                config(
                    filesystems={DATA: people, HOME: LIMITS, FAST: LIMITS},
                    release=["carol"],
                    unreported=[HOME],
                ),
            )
        )
    return found


def failures():
    """A command that fails, is not there or is killed; a full disk; a reader that has gone."""
    found = []
    both = config(
        filesystems={
            HOME: {"alice": {"block_hard": "1T"}, "bob": {"block_hard": "2T"}},
            DATA: {"alice": {"block_hard": "1T"}},
        },
        projects={HOME + "/p": PROJECT},
        release=["svc"],
    )
    ways = {
        "fails": 'echo "no such user" >&2; exit 1\n',
        "is killed": "kill -9 $$\n",
        "ends with 126": "exit 126\n",
    }
    for command in (
        "setquota",
        "repquota",
        "quotaon",
        "tune2fs",
        "mmsetquota",
        "mmrepquota",
        "mmlsfs",
        "lsattr",
        "chattr",
        "mmedquota",
    ):
        for way, text in ways.items():
            for action in ACTIONS:
                if way == "fails" or action == "metrics":
                    found.append(
                        run(f"{command} {way}: {action}", action, both, says=answers(more={command: text}))
                    )
    once = 'case "$3" in\nalice) exit 1;;\nesac\n'
    # What later steps stand on, and a turning on that fails where the question before it is answered.
    asks = 'case "$1" in -p*) echo "is ANSWER"; exit 1;; *) exit 5;; esac\n'
    for command, answer in (("quotacheck", "off"), ("quotaon", "off"), ("quotaoff", "on")):
        text = asks.replace("ANSWER", answer) if command == "quotaon" else "exit 5\n"
        for action in ACTIONS:
            found.append(
                run(
                    f"{command} fails, the quotas {answer}: {action}",
                    action,
                    both,
                    says=answers(on=answer, more={command: text}),
                    files={"home/aquota.user": "x"},
                )
            )
    text = 'case "$1" in -pu) echo "is on";; -p*) echo "is off";; *) exit 5;; esac\n'
    found.append(
        run("quotas of projects cannot be turned on", "apply", both, says=answers(more={"quotaon": text}))
    )
    for action in ACTIONS:
        found.append(
            run(f"setquota fails for one: {action}", action, both, says=answers(more={"setquota": once}))
        )
        found.append(run(f"quotas off, limits due: {action}", action, both, says=answers(on="off")))
        found.append(
            run(
                f"no commands at all: {action}",
                action,
                config(filesystems={FAST: {"alice": {"block_hard": 1}}}),
                env={"PATH": "/nowhere"},
            )
        )
        found.append(run(f"no commands of Storage Scale: {action}", action, config(filesystems={DATA: {"alice": {"block_hard": 1}}}),
                         host=lambda directory: [line for line in host(directory) if "mmfs" not in line]))  # fmt: skip
        found.append(
            run(
                f"a command that writes no UTF-8: {action}",
                action,
                both,
                says=answers(more={"repquota": "printf '\\xff,\\xfe\\n'\n"}),
            )
        )
        found.append(run(f"the mount table cannot be read: {action}", action, both,
                         host=lambda directory: ["at\topen\tmounts\t1\terrno\t13", *host(directory)]))  # fmt: skip
    due = config(
        filesystems={
            HOME: {"alice": {"block_hard": "1T", "from": NOW}},
            FAST: {"bob": {"block_hard": "1T", "from": NOW + 5}},
            "/none": {"bob": {"block_hard": 5}},
        }
    )
    found.append(
        run(
            "quotas off, nothing due yet",
            "metrics",
            config(filesystems={HOME: {"alice": {"block_hard": "1T", "from": NOW + 5}}}),
            says=answers(on="off"),
        )
    )
    found.append(run("limits due where no quota can be", "metrics", due, mounts=MOUNTS.replace(ON, "rw")))
    for act, name, number in (
        ("write", ".quota.prom-*", 28),
        ("fsync", ".quota.prom-*", 28),
        ("rename", "quota.prom", 13),
        ("open", ".quota.prom-*", 30),
    ):
        found.append(
            run(
                f"the metrics' {act} fails",
                "metrics",
                both,
                host=lambda directory, line=f"at\t{act}\t{name}\t1\terrno\t{number}": [
                    line,
                    *host(directory),
                ],
            )
        )
    found.append(run("no directory for the metrics", "metrics", {**both, "textfile": "{dir}/gone/x.prom"}))
    found.append(run("a directory for the metrics' file", "metrics", {**both, "textfile": "{dir}/out"}))
    found.append(run("the quota file goes first", "remove", config(filesystems={HOME: LIMITS}), files={"home/aquota.user": "x"},
                     host=lambda directory: ["at\tunlink\taquota.user\t1\trun\t/usr/bin/rm home/aquota.user", *host(directory)]))  # fmt: skip
    found.append(run("the quota file cannot be removed", "remove", config(filesystems={HOME: LIMITS}), files={"home/aquota.user": "x"},
                     host=lambda directory: ["at\tunlink\taquota.user\t1\terrno\t1", *host(directory)]))  # fmt: skip
    for action in (*ACTIONS, "scan"):
        found.append(run(f"nobody reads its steps: {action}", action, both, unread=True))
    found.append(run("nobody reads the preview", "apply", both, check=True, unread=True))
    asked = config(filesystems={HOME: {"bob": {"block_hard": "2T"}}}, increase=INCREASE)
    found.append(
        run("nobody reads the answer", "serve", asked, unread=True, env={"SSH_ORIGINAL_COMMAND": "ask bob x"})
    )
    return found


def shares():
    """What the rule's factor adds to each limit, rounded where a figure of it is: bytes in the
    document, KiB and files in the kernel, and the file system's own block on Storage Scale."""
    found, asks = [], {"SSH_ORIGINAL_COMMAND": "ask bob x"}
    limits = ("7", "1K", "3K", "999999K", "1025M", "3G", "10T", "7T", "2.5T")
    for number, (size, factor) in enumerate(
        (s, f) for s in limits for f in (1.0001, 1.1, 1.5, 4 / 3, 2, 3.7)
    ):
        limit = {"block_hard": size, **({"inode_hard": 500001} if number % 3 == 0 else {})}
        for mount in (HOME, FAST, DATA):
            rule = {**INCREASE, "filesystem": mount, "rule": {**RULE, "factor": factor}}
            settings = config(
                filesystems={mount: {"alice": {"block_hard": "40T"}, "bob": limit}}, increase=rule
            )
            says = answers(attrs=mmlsfs(block=(262144, 16777216)[number % 2]))
            found.append(run(f"{factor} times {size} on {mount[6:]}", "serve", settings, says=says, env=asks))
    raised = {"block_hard": "10T", "exception": {"factor": 1.3, "from": NOW - 5, "until": NOW + 5}}
    settings = config(filesystems={HOME: {"bob": raised}}, increase=INCREASE)
    found.append(run("a share of a limit an administrator raised", "serve", settings, env=asks))
    return found


def without_limit():
    """People with no limit of their own there: none to raise."""
    found = []
    limited = {"alice": {"block_hard": "40T"}, "bob": {"block_hard": 0}, "carol": {"inode_hard": 7}}
    settings = config(filesystems={HOME: limited}, increase=INCREASE)
    documents = {
        "nobody": document(), "one who had one": document(record("bob", 5, 4), seq=1), "one who waited": document(record("bob", 5), record("alice", 4)),
        "one whose end was told": document(record("carol", 50, 40, NOW + DAY, "max"), record("alice", 40, 35)), "one long back": document(record("bob", 50, 40, NOW - 9 * DAY, "max", NOW - 9 * DAY)),
    }  # fmt: skip
    for name, text in documents.items():
        kept = {"state/quota-increases.json": text}
        found.append(run(f"no limit, {name}: a round", "metrics", settings, files=kept))
        found.append(run(f"no limit, {name}: applied", "apply", settings, files=kept))
        for request in ("ask bob x", "ask bob ''", "ask carol x", "ask dave x", "back bob", "list"):
            env = {"SSH_ORIGINAL_COMMAND": request}
            found.append(run(f"no limit, {name}: {request}", "serve", settings, files=kept, env=env))
    fails = lambda directory: [line for line in host(directory) if "space" not in line] + ["space\t5"]  # noqa: E731
    for request in ("ask bob x", "back dave", "told x"):
        env = {"SSH_ORIGINAL_COMMAND": request}
        found.append(run(f"the space cannot be read: {request}", "serve", settings, host=fails, env=env))
    return found


def restarted():
    """An increase that runs, read back by the next run: what it was given stays as it was, by
    whatever rule and limit there are since."""
    found = []
    given = record("bob", 5, 4, amount=3 * TIB_BYTES + 1023)
    documents = {
        "running": document(given, seq=1), "its end told": document({**given, "ends": NOW + 60, "why": "handover"}, seq=2), "its end come": document({**given, "ends": NOW, "why": "handover"}, seq=2),
        "running, one waits": document(given, record("alice", 3, told=NOW - DAY), seq=2), "both run": document(given, record("alice", 3, 2, amount=0), record("carol", 1), seq=2),
        "one waits with an amount": document(record("bob", 5, amount=TIB_BYTES), seq=1),
    }  # fmt: skip
    for name, text in documents.items():
        for factor, size in ((1.25, "10T"), (3, "10T"), (1.25, "4T"), (1.01, "500G")):
            limited = {"alice": {"block_hard": "40T"}, "bob": {"block_hard": size}, "carol": {"block_hard": "8T"}}  # fmt: skip
            rule = {**INCREASE, "rule": {**RULE, "factor": factor}}
            settings = config(filesystems={HOME: limited}, increase=rule)
            kept = {"state/quota-increases.json": text}
            for action, request in (("metrics", None), ("apply", None), ("serve", "list"), ("serve", "ask bob x"), ("serve", "back bob")):  # fmt: skip
                more = {"env": {"SSH_ORIGINAL_COMMAND": request}} if request else {}
                found.append(run(f"{name}, now {factor} times {size}: {request or action}", action, settings, files=kept, **more))  # fmt: skip
    # What the one that runs may still write is what it was given, not what it would be given now.
    limited = {"bob": {"block_hard": "2T"}, "carol": {"block_hard": "10T"}}
    settings = config(filesystems={HOME: limited}, increase=INCREASE)
    kept = {"state/quota-increases.json": document(record("bob", 5, 4), record("carol", 3), seq=1)}
    for free in range(18, 44, 2):

        def room(directory, free=free):
            return [line for line in host(directory) if "space" not in line] + [
                f"?space\t4096\t26843545600\t{free * TIB_BYTES // 4096}\t0"
            ]

        found.append(
            run(
                f"one waits for room beside one that runs, {free}T free",
                "metrics",
                settings,
                files=kept,
                host=room,
            )
        )
    return found


def increases():
    """The temporary increases: the bot's requests, and the rounds of the metrics run."""
    found = []
    limited = {
        "alice": {"block_hard": "40T"},
        "bob": {"block_hard": "2T"},
        "carol": {"block_hard": "10T"},
        "kim-cs": {"block_hard": "10T"},
    }
    settings = config(filesystems={HOME: limited, FAST: LIMITS}, increase=INCREASE)
    end = NOW + 3 * DAY
    documents = {
        "no document": None, "nobody": document(), "no JSON": "{", "a list": "[]", "octets": b"\xff", "nobody reads": unreadable, "one running": document(record("alice", 5, 4)),
        "one waiting": document(record("bob", 5)), "one that ends": document(record("alice", 50, 40, end, "handover")), "one at its end": document(record("alice", 50, 40, NOW, "max")),
        "one past its end": document(record("alice", 95, 92, NOW - 5, "max"), record("bob", 3)), "one at its last days": document(record("alice", 90, 87)), "one before them": document(record("alice", 90, 86)),
        "every place taken": document(record("alice", 40, 35), record("bob", 38, 30), record("carol", 3)), "every place taken for days": document(record("alice", 40, 10), record("bob", 38, 11), record("carol", 3)),
        "a place that gets free": document(record("alice", 40, 35, end, "handover"), record("bob", 38, 31), record("carol", 3)),
        "two that wait": document(record("carol", 5), record("kim-cs", 6), record("carol", 200, 190, NOW - 150 * DAY, "max", NOW - 150 * DAY)),
        "two that wait since the same day": document(record("kim-cs", 5), record("carol", 5, told=NOW - DAY)), "somebody who left": document(record("ghost", 40, 35), record("gone", 5), record("bob", 1)),
        "one long ended": document(record("alice", 500, 490, NOW - 400 * DAY, "max", NOW - 400 * DAY), record("bob", 300, 290, NOW - 364 * DAY, "max", NOW - 364 * DAY)),
        "a giver at their guaranteed day": document(record("alice", 31, 30), record("bob", 30, 29), record("carol", 3)),
        "givers of different days": document(record("alice", 40, 35), record("alice", 200, 190, NOW - 90 * DAY, "max", NOW - 90 * DAY), record("bob", 50, 45), record("carol", 3)),
        "events": document(record("alice", 5, 4), events=[{"id": 3, "kind": "started", "at": NOW, "user": "alice", "amount": 5, "reason": "학습 \U0001f600", "asked": 1, "started": 2, "ends": 0, "why": ""},
                                                       {"id": 4, "kind": "ended", "at": NOW, "user": "ghost", "amount": 5, "reason": "", "asked": 1, "started": 2, "ends": 0, "why": "max"}], seq=4),
        "reclaimed today": document(record("alice", 40, 35), record("bob", 40, 35), reclaimed=NOW - DAY + 1), "reclaimed yesterday": document(record("alice", 40, 35), record("bob", 40, 35), reclaimed=NOW - DAY),
    }  # fmt: skip
    spaces = {
        "room": (26843545600, 5368709120),
        "full": (26843545600, 26843545),
        "at the edge": (26843545600, 2684354560),
        "nearly": (26843545600, 5636096000),
        "empty": (26843545600, 26843545600),
    }
    requests = (
        "list",
        "ask alice 'a dataset'",
        "ask carol x",
        "back alice",
        "back bob",
        "told 3 4",
        "ask ghost why",
    )
    for name, text in documents.items():
        kept = {} if text is None else {"state/quota-increases.json": text}
        for full, (size, free) in spaces.items():

            def room(directory, size=size, free=free):
                return [line for line in host(directory) if "space" not in line] + [
                    f"?space\t4096\t{size}\t{free}\t0"
                ]

            found.append(run(f"a round of {name}, {full}", "metrics", settings, files=kept, host=room))
            found.append(
                run(
                    f"asked of {name}, {full}",
                    "serve",
                    settings,
                    files=kept,
                    host=room,
                    env={"SSH_ORIGINAL_COMMAND": requests[len(found) % len(requests)]},
                )
            )
        found.append(run(f"applied with {name}", "apply", settings, files=kept, check=len(found) % 2 == 0))
        for request in requests:
            found.append(
                run(
                    f"{request!r} of {name}",
                    "serve",
                    settings,
                    files=kept,
                    env={"SSH_ORIGINAL_COMMAND": request},
                )
            )
    own_words([case for case in found if " a list" in case.name], "disk-quota")
    kept = {"state/quota-increases.json": documents["events"]}
    for number, request in enumerate((None, "", "nope", "list x", "ask alice", "ask alice a b", "ask alice ''", "ask alice ' \t '", "ask bob ' a  b\n학습 '", "ask 이수민 x", "ask '' x", "back", "told", "told x",
                                      "told 3 3", "told 99", "told -1 ' 4 ' 1_0", "told " + " ".join(map(str, range(100))), "told " + " ".join(map(str, range(101))), "ask bob 'open", "LIST", "list;id", "told ٣")):  # fmt: skip
        found.append(
            run(
                f"request {number}: {str(request)[:20]!r}",
                "serve",
                settings,
                files=kept,
                env={"SSH_ORIGINAL_COMMAND": request},
            )
        )
    found += [*shares(), *without_limit(), *restarted()]
    late = held_by_another("state/quota-increases.json.lock", 1000)
    late["env"]["SSH_ORIGINAL_COMMAND"] = "ask bob x"
    found.append(run("another has the increases for good: serve", "serve", settings, files=kept, **late))
    late = held_by_another("state/quota-increases.json.lock", 100)
    found.append(run("another has the increases for good: metrics", "metrics", settings, files=kept, **late))
    space_fails = lambda directory: [line for line in host(directory) if "space" not in line] + ["space\t5"]  # noqa: E731
    found.append(run("the space cannot be read: metrics", "metrics", settings, files=kept, host=space_fails))
    found.append(
        run(
            "the space cannot be read: serve",
            "serve",
            settings,
            files=kept,
            host=space_fails,
            env={"SSH_ORIGINAL_COMMAND": "ask bob x"},
        )
    )
    found.append(
        run(
            "a limit cannot be set: serve",
            "serve",
            settings,
            files=kept,
            says=answers(more={"setquota": "exit 1\n"}),
            env={"SSH_ORIGINAL_COMMAND": "ask bob x"},
        )
    )
    found.append(
        run(
            "quotas are off: serve",
            "serve",
            settings,
            files=kept,
            says=answers(on="off"),
            env={"SSH_ORIGINAL_COMMAND": "list"},
        )
    )
    found.append(
        run(
            "the state cannot be written",
            "metrics",
            settings,
            host=lambda directory: [
                "?at\twrite\t.*.tmp\t1\terrno\t28",
                "?at\twrite\t.quota-increases.json-*\t1\terrno\t28",
                *host(directory),
            ],
        )
    )
    found.append(
        run(
            "on Storage Scale",
            "metrics",
            config(filesystems={DATA: limited}, increase={**INCREASE, "filesystem": DATA}),
            files=kept,
        )
    )
    found.append(
        run(
            "the rule's figures with fractions",
            "serve",
            {**settings, "increase": {**INCREASE, "rule": {**RULE, "fill": 1}}},
            env={"SSH_ORIGINAL_COMMAND": "ask bob x"},
        )
    )
    return found


def grown(*people):
    """A tree of PEOPLE's homes; its times, links and odd names."""

    def prepare(directory):
        home = directory / "home"
        for n, person in enumerate(people):
            for folder, days, size in (
                ("old", 200, 3000),
                ("live", 2, 500),
                (".cache", 90, 70000),
                ("학습 run", 100, 10),
            ):
                path = home / person / folder / "deep"
                path.mkdir(parents=True)
                (path / "a.bin").write_bytes(b"x" * (size + n))
                (path / "b").symlink_to("/etc")
                (path / "c").hardlink_to(path / "a.bin") if hasattr(path, "hardlink_to") else (
                    path / "a.bin"
                ).link_to(path / "c")
                for each in ("a.bin", "b", "c", "", ".."):
                    aged(path / each, days + n)
            (home / person / "loose").write_bytes(b"y" * 100)
            aged(home / person / "loose", 70)
            (home / person / "odd\udcff").mkdir()
            (home / person / "odd\udcff" / "x\ny").write_bytes(b"z" * 9)
            aged(home / person / "odd\udcff" / "x\ny", 300)
            aged(home / person / "odd\udcff", 300)
            aged(home / person, 2)
        (home / "shared/projects/vision/sub").mkdir(parents=True)
        (home / "shared/projects/vision/sub/x").write_bytes(b"1" * 5000)
        aged(home / "shared/projects/vision/sub/x", 80)
        for each in ("vision/sub", "vision", "", ".."):
            aged(home / "shared/projects" / each, 81)
        (home / ".hidden").mkdir()
        (home / "link").symlink_to(people[0] if people else "nowhere")
        (home / "file").write_text("x")

    return prepare


def owners(directory):
    """Every other file is another's, one folder on another file system."""
    lines, uids = [], (5001, 5001, 5002, 4242, 0)
    for n, path in enumerate(sorted((directory / "home").rglob("*"))):
        inode = path.lstat().st_ino
        lines.append(f"?owner\t{inode}\t{uids[n % len(uids)]}")
        if path.name == ".cache":
            lines.append(f"?device\t{inode}")
    return host(directory) + lines


def scans():
    """The weekly walk: the folders worth cleaning, and the walk's count beside the kernel's."""
    found, tree = [], grown("alice", "bob")
    patterns = [HOME + "/*", HOME + "/shared/projects/*"]
    walk = config(scan={HOME: patterns}, filesystems={HOME: LIMITS})
    settings = {
        "as set up": walk, "nothing to scan": config(filesystems={HOME: LIMITS}), "without limits": config(scan={HOME: patterns}), "with a copy kept": {**walk, "scan_textfile_kept": "{dir}/kept/new/scan.prom"},
        "of the collaboration folders": {**walk, "scan_folders": [HOME + "/shared/projects", "/nowhere", HOME, "/proc"]}, "cut short": {**walk, "scan_max_entries": 20, "scan_folders": [HOME + "/shared/projects"]},
        "of one entry": {**walk, "scan_max_entries": 1}, "of none": {**walk, "scan_max_entries": 0}, "of all but one": {**walk, "scan_max_entries": 60}, "of the two largest": {**walk, "scan_top": 2}, "of no folder": {**walk, "scan_top": 0},
        "by another age": {**walk, "stale_days": 95}, "of hidden ones": {**walk, "scan": {HOME: [HOME + "/.*", HOME + "/al?ce", HOME + "/[!a]*", HOME + "/bob", HOME + "/bob/", HOME + "/none/*", HOME + "/*/old"]}},
        "of a base twice": {**walk, "scan": {HOME: [HOME + "/alice", HOME + "/alice"]}}, "of a file system that is not there": {**walk, "scan": {"{dir}/gone": patterns}}, "of nothing on it": {**walk, "scan": {HOME: []}},
        "of two": {**walk, "scan": {HOME: patterns, "{dir}/out": ["{dir}/out"]}, "filesystems": {HOME: LIMITS, FAST: LIMITS}},
    }  # fmt: skip
    counts = (
        ("no quota", ""),
        ("less", csv(("#5001", 1, 0, 0, 1, 0, 0), ("#5002", 1, 0, 0, 1, 0, 0))),
        ("more", csv(("#5001", 10**6, 0, 0, 900, 0, 0), ("#5002", 10**6, 0, 0, 1, 0, 0))),
    )
    # What a file takes on the disk is the disk's to say, the same for both.
    for name, chosen in settings.items():
        for who, lines in (("ours", host), ("several people's", owners)):
            found.append(run(f"scan {name}, {who}", "scan", chosen, prepare=tree, host=lines))
    for name, text in counts:
        found.append(
            run(f"the kernel says {name}", "scan", walk, prepare=tree, host=owners, says=answers(user=text))
        )
    grows = f"if [ -e counted ]; then {said(counts[2][1])}else : >counted\n{said(counts[1][1])}fi\n"
    fails_then = f"if [ -e counted ]; then exit 1; else : >counted\n{said(counts[1][1])}fi\n"
    broken = f"if [ -e counted ]; then echo x,y; else : >counted\n{said(counts[1][1])}fi\n"
    for name, text in (
        ("grows during the walk", grows),
        ("fails before", "exit 1\n"),
        ("fails after", fails_then),
        ("is broken after", broken),
        ("is broken before", "echo x,y\n"),
    ):
        found.append(
            run(
                f"the kernel's count {name}",
                "scan",
                walk,
                prepare=tree,
                host=owners,
                says=answers(more={"repquota": text}),
            )
        )
    nobody = {"passwd": "root:x:0:0::/:/x\n"}
    found.append(run("nobody has a name", "scan", walk, prepare=tree, host=owners, **nobody))
    found.append(
        run("an empty home", "scan", walk, prepare=lambda directory: (directory / "home/alice").mkdir())
    )

    def closed(directory):
        tree(directory)
        (directory / "home/alice/live").chmod(0)
        (directory / "home/bob/old/deep").chmod(0o444)

    found.append(run("directories nobody may read", "scan", walk, prepare=closed))

    def barred(directory):
        tree(directory)
        (directory / "home").chmod(0)

    found.append(run("homes nobody may list", "scan", walk, prepare=barred))
    found.append(
        run(
            "a directory that goes meanwhile",
            "scan",
            walk,
            prepare=tree,
            host=lambda directory: ["at\tlist\told\t1\trun\t/usr/bin/rm -r home/alice/old", *host(directory)],
        )
    )
    found.append(
        run(
            "no reading without a trace",
            "scan",
            walk,
            prepare=tree,
            host=lambda directory: [
                "at\tlist\tlive\t1\terrno\t1",
                "at\tlist\told\t1\terrno\t13",
                *host(directory),
            ],
        )
    )
    found.append(
        run(
            "the scan cannot be written",
            "scan",
            walk,
            prepare=tree,
            host=lambda directory: ["at\tfsync\t.scan.prom-*\t1\terrno\t28", *host(directory)],
        )
    )
    return found


def made_up():
    """Hosts and settings nobody wrote down."""
    found = []
    for seed in range(150):
        r = random.Random(seed)

        def limit():
            made = {"block_hard": r.choice(("1T", "500G", "40T", 7, 1048576, "3M", "0"))}
            if r.random() < 0.3:
                made["inode_hard"] = r.choice(("500k", 0, 7, "2m"))
            if r.random() < 0.3:
                made["from"] = NOW + r.choice((-DAY, 0, DAY))
            if r.random() < 0.3:
                made["exception"] = {
                    "factor": r.choice((1.5, 2, 1.1, 0.7)),
                    "from": NOW + r.choice((-DAY, 0, DAY)),
                    "until": NOW + r.choice((-5, 5, 2 * DAY)),
                }
            return made

        def row(uid):
            space = r.choice((0, 7, TIB, 40 * TIB, 500 * GIB, 1048576))
            return (
                uid,
                r.randrange(10 ** r.randint(1, 11)),
                r.choice((0, 0, space)),
                space,
                r.randrange(10**7),
                0,
                r.choice((0, 500000, 2000000, 7)),
            )

        uids = r.sample([0, 900, 4242, 77777, *range(5001, 5006)], r.randint(0, 8))
        people = {name: limit() for name in r.sample([*PEOPLE, "ghost"], r.randint(0, 6))}
        mounted = r.sample([HOME, FAST, DATA], r.randint(1, 3))
        trees = {
            f"{mount}/t{n}": {
                "filesystem": mount,
                "id": r.choice((101, 102)),
                "block_hard": "16T",
                "owners": r.sample([*PEOPLE], r.randint(0, 2)),
            }
            for n in range(r.randint(0, 3))
            for mount in [r.choice((HOME, FAST))]
        }
        settings = config(
            filesystems={mount: dict(r.sample([*people.items()], r.randint(0, len(people)))) for mount in mounted}, release=r.sample([*PEOPLE, "ghost", "4242"], r.randint(0, 5)),
            projects=trees, unreported=r.sample(mounted, r.randint(0, 1)), warn_fraction=r.choice((0.9, 0.85, 0.5)), inodes_per_tib=r.choice((0, 3000000, 5000000)),
        )  # fmt: skip
        if HOME in mounted and r.random() < 0.5:
            rule = {**RULE, "factor": r.choice((1.25, 1.5, 2, 1.1))}
            settings["increase"] = {**INCREASE, "rule": rule}
        records = [
            record(
                name,
                r.randint(0, 100),
                r.choice((0, r.randint(1, 100))),
                *r.choice(((0,), (NOW + DAY, "max"), (NOW - 9, "full", NOW - 9))),
            )
            for name in r.sample([*PEOPLE], r.randint(0, 5))
        ]
        says = answers(user=csv(*((f"#{row(uid)[0]}", *row(uid)[1:]) for uid in uids)), data=scale(*((*row(uid), r.choice(("e", "e", "d_fsys", "i"))) for uid in uids)), on=r.choice(("on", "on", "on", "off")),
                       pon=r.choice(("on", "off")), project=csv(("#101", 5, 0, r.choice((0, 16 * TIB)), 1, 0, 0)).replace("User", "Project"), tree=r.choice((0, 101)), xfs=f"/dev/x 5 0 {r.choice((0, 16 * TIB))} 0\n",
                       attrs=mmlsfs(block=r.choice((262144, 16777216))))  # fmt: skip
        action = r.choice(("apply", "metrics", "metrics", "remove"))
        found.append(
            run(
                f"made up {seed}: {action}",
                action,
                settings,
                says=says,
                files={"state/quota-increases.json": document(*records, seq=r.randint(0, 9))},
                check=action != "metrics" and r.random() < 0.3,
            )
        )
    return found


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ("disk_quota", '(cfg.get("filesystems") or {}), *others, *(', '(cfg.get("filesystems") or {}), *('),
    ("disk_quota", "host.xfs_project(mount, path, pid)", "host.xfs_quota(mount, f\"project -s -p {path} {pid}\")"),
    ("disk_quota", "if text.startswith(NEEDED):", "if False:"),
    ("disk_quota", "return OK if whole else 1", "return OK"),
    ("disk_quota", "            whole = False\n    return whole", "            return False\n    return whole"),
    ("disk_quota", "        if check:\n            continue\n", ""),
    ("disk_quota", "if None in row.values() or not all(row[col] for col in REPORT_COLUMNS):", "if None in row.values():"),
    ("disk_quota", "if None in row.values() or not all(row[col] for col in REPORT_COLUMNS):", "if not all(row[col] for col in REPORT_COLUMNS):"),
    ("disk_quota", "return round(n, digits - len(str(n))) if n else 0", "return round(n, digits - len(str(n)) + 1) if n else 0"),
    ("disk_quota", '<= now < int(exc["until"])', '<= now <= int(exc["until"])'),
    ("disk_quota", "block = -(-block // block_kib) * block_kib", "block = block // block_kib * block_kib"),
    ("disk_quota", "return 0, values[1], 0, values[3]", "return values[0], values[1], 0, values[3]"),
    ("disk_quota", "if starts(lim) <= now}", "if starts(lim) < now}"),
    ("disk_quota", "if text.strip() and missing:", "if False:"),
    ("disk_quota", "names = [login for login, (_, own) in have.items() if own and login not in mine]", "names = [login for login, (_, own) in have.items() if own]"),
    ("disk_quota", 'return {login: (row, remarks == "e")', 'return {login: (row, remarks != "i")'),
    ("disk_quota", "GPFS_USERS_PER_COMMAND = 50", "GPFS_USERS_PER_COMMAND = 60"),
    ("disk_quota", "if not feature and off:", "if off:"),
    ("disk_quota", "        if user not in have or _limits_of(have[user]) != kernel(values):\n            argv = [\"setquota\"", "        if True:\n            argv = [\"setquota\""),
    ("disk_quota", 'for user in sorted(set(cfg.get("release") or []) - set(want)):', 'for user in sorted(cfg.get("release") or []):'),
    ("disk_quota", 'if u in have and have[u][1] and any(_limits_of(have[u][0]))\n    ]', 'if u in have and any(_limits_of(have[u][0]))\n    ]'),
    ("disk_quota", "if device and fields and fields[0].isdigit():", "if False:"),
    ("disk_quota", "hard = -(-int(hard_bytes) // 1024)", "hard = int(hard_bytes)"),
    ("disk_quota", 'off = ["quotaoff", "-u", mount]', 'off = ["quotaoff", "-ug", mount]'),
    ("disk_quota", "return 1 if refused else OK", "return OK"),
    ("disk_quota", "return found - low if found < low", "return low - found if found < low"),
    ("disk_quota", "            if (st.st_dev, st.st_ino) in self.linked:\n                return\n", ""),
    ("disk_quota", "elif due(limits, now):", "elif limits:"),
    ("disk_quota", "if unnamed and known and not any", "if False and not any"),
    ("disk_quota", 'if attrs.get("perfilesetQuotas", "no") != "no":', "if False:"),
    ("disk_quota", "if own and own != mount:", "if False:"),
    ("disk_quota", 'if "user" not in enforced.split(";"):', 'if "user" not in enforced and enforced != "none":'),
    ("disk_quota", "(st.f_blocks - st.f_bfree)", "(st.f_blocks - st.f_bavail)"),
    ("quota_increase", "rule[\"factor\"] > 1 and", "rule[\"factor\"] >= 1 and"),
    ("quota_increase", "    if not disk[\"limits\"].get(user):", "    if user not in disk[\"limits\"]:"),
    ("quota_increase", "not disk[\"limits\"].get(r[\"user\"]):", "r[\"user\"] not in disk[\"limits\"]:"),
    ("quota_increase", "        raise Refused(NO_LIMIT)\n    if any(", "        raise Refused(\"none\")\n    if any("),
    ("quota_increase", "int(own * (rule[\"factor\"] - 1))", "int(own * rule[\"factor\"])"),
    ("quota_increase", "int(own * (rule[\"factor\"] - 1))", "round(own * (rule[\"factor\"] - 1))"),
    ("quota_increase", "int(own * (rule[\"factor\"] - 1))", "int(own * rule[\"factor\"]) - own"),
    ("quota_increase", "return record[\"amount\"] if record[\"started\"] else", "return"),
    ("quota_increase", "return record[\"amount\"] if record[\"started\"] else", "return record[\"amount\"] or"),
    ("quota_increase", "r.update(amount=_adds(r, disk, rule), started=int(now))", "r.update(started=int(now))"),
    ("quota_increase", "+ _adds(record, disk, rule) -", "+ record[\"amount\"] -"),
    ("disk_quota", "count * more // block", "int(count * (more / block))"),
    ("quota_increase", "if len(now_running) < rule[\"places\"] and", "if"),
    ("quota_increase", "now - r[\"started\"] >= rule[\"guaranteed_days\"] * DAY", "now - r[\"started\"] > rule[\"guaranteed_days\"] * DAY"),
    ("quota_increase", "(-days_held(doc, r[\"user\"], now), r[\"started\"], r[\"user\"])", "(r[\"started\"], r[\"user\"])"),
    ("quota_increase", "if not r[\"ends\"] or now < r[\"ends\"]}", "}"),
    ("quota_increase", "(rule[\"max_days\"] - rule[\"notice_days\"]) * DAY", "rule[\"max_days\"] * DAY"),
    ("quota_increase", "now - doc[\"reclaimed\"] >= DAY", "now - doc[\"reclaimed\"] > DAY"),
    ("quota_increase", "if any(r[\"user\"] == user and not r[\"ended\"] for r in doc[\"increases\"]):", "if False:"),
    ("quota_increase", "r[\"ended\"] > now - YEAR]", "r[\"ended\"] > now]"),
    ("quota_increase", "if givers and fits([x for x in staying if x is not givers[0]]):", "if givers:"),
    ("storage_scale", 'if rec.get("quotaType") != "USR":\n            continue', "pass"),
    ("cleanup", "budget[0] -= 1", "budget[0] -= 2"),
]  # fmt: skip
