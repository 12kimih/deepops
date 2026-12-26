"""io_fairness: iocost's lines for disks of every kind, written, kept back and refused."""

from devices import broken_configs, config
from judge import Case

MODEL = {
    "rbps": 1600000000,
    "rseqiops": 5000,
    "rrandiops": 900.5,
    "wbps": 1200000000.125,
    "wseqiops": 4000,
    "wrandiops": 700,
}
QOS = {"rpct": 95, "rlat": 25000, "wpct": 95.0, "wlat": 50000, "min": 50.005, "max": 150}


def device(mount="/srv/a", enable=True, model=None, qos=None):
    return {
        "mount": mount,
        "enable": enable,
        "model": {**MODEL, **(model or {})},
        "qos": {**QOS, **(qos or {})},
    }


CONFIG = {"cgroup_root": "cg", "sys_root": "sys", "textfile": "prom/io.prom", "devices": [device()]}
# MAJ:MIN of the mounts of a case, and what their devices are in sysfs.
DISK, PART, STACKED, RAID, BARE = "8:16", "8:33", "253:0", "9:1", "7:0"


def sysfs(top):
    """A sysfs of a whole disk, a partition, a dm, an md and a loop device without a queue."""
    block = top / "sys/devices/pci0000:00/block"
    for path, number, name in (
        ("sdb", DISK, "sdb"),
        ("sdc", "8:32", "sdc"),
        ("sdc/sdc1", PART, "sdc1"),
        ("dm-0", STACKED, "dm-0"),
        ("md1", RAID, "md1"),
        ("loop0", BARE, "loop0"),
    ):
        node = block / path
        node.mkdir(parents=True)
        (node / "dev").write_text(f"{number}\n")
        (node / "uevent").write_text(
            f"MAJOR={number.split(':')[0]}\nMINOR={number.split(':')[1]}\nDEVNAME={name}\nDEVTYPE=disk\n"
        )
        if name not in ("sdc1", "loop0"):
            (node / "queue").mkdir()
        (top / "sys/dev/block").mkdir(parents=True, exist_ok=True)
        (top / "sys/dev/block" / number).symlink_to(f"../../devices/pci0000:00/block/{path}")
    (block / "sdc/sdc1/partition").write_text("1\n")
    (block / "dm-0/dm").mkdir()
    (block / "md1/md").mkdir()


def cases():
    out = []
    mounts = {"a": DISK, "b": PART, "dm": STACKED, "md": RAID, "loop": BARE, "gone": "8:99", "none": "0:44"}

    def plain(name, args, files, on=("a",), prepare=None, **kw):
        """ON: the mounts of the case, directories of the run that are on those disks; /srv in the
        config is the directory they are in."""

        def prepared(top):
            sysfs(top)
            (top / "cg").mkdir(exist_ok=True)
            for mount in on:
                (top / "srv" / mount).mkdir(parents=True, exist_ok=True)
            own = top / "config.json"
            if own.is_file():
                own.write_bytes(own.read_bytes().replace(b'"/srv', f'"{top}/srv'.encode()))
            if prepare:
                prepare(top)

        def host(top):
            return [f"?device\t{(top / 'srv' / mount).stat().st_ino}\t{mounts[mount]}" for mount in on]

        given = {"cg/io.cost.qos": "", "cg/io.cost.model": "", **files}
        out.append(Case(name, "io_fairness", args, {}, given, fakes="", prepare=prepared, host=host, **kw))

    def every(name, devices=None, keys=None, files=None, actions=("apply", "reset", "show"), **kw):
        for action in actions:
            given = {
                **config(**{**CONFIG, **({} if devices is None else {"devices": devices}), **(keys or {})}),
                **(files or {}),
            }
            own = {k: v for k, v in kw.items() if k != "uncaught" or action != "show"}
            plain(f"{action}: {name}", (action, "config.json"), given, **own)

    for args in ((), ("apply",), ("show", "config.json", "x"), ("check", "config.json"), ("-h",)):
        plain(f"arguments {args}", args, config(**CONFIG))
    wrong = {}
    for name, change in {
        "a number": 1,
        "a text": "x",
        "null": None,
        "a list": [],
        "nothing": {},
        "one more key": {**device(), "x": 1},
        "a mount of a number": device(mount=5),
        "a mount that is no path": device(mount="srv"),
        "enable of a text": device(enable="yes"),
        "enable of 1": device(enable=1),
        "enable of null": device(enable=None),
    }.items():
        wrong[f"a device of {name}"] = {"devices": [device(), change]}
    for part, base in (("model", MODEL), ("qos", QOS)):
        for name, values in {
            "a list": [],
            "null": None,
            "nothing": {},
            "one less": dict(list(base.items())[1:]),
            "one more": {**base, "x": 1},
        }.items():
            wrong[f"a {part} of {name}"] = {"devices": [{**device(), part: values}]}
        for value in (0, -1, "5", None, True, 1e400, 0.0, 1e-9):
            key = list(base)[1]
            wrong[f"a {part} with {value!r}"] = {
                "devices": [{**device(), part: {**base, key: value, list(base)[3]: value}}]
            }
    for name, qos in {
        "rpct past 100": {"rpct": 100.5},
        "wpct past 100": {"wpct": 101},
        "a min over the max": {"min": 151},
        "both at the end": {"rpct": 100, "min": 150},
    }.items():
        wrong[f"a qos of {name}"] = {"devices": [device(qos=qos)]}
    wrong["a cgroup_root that is gone, with a slash too many"] = {"cgroup_root": "none//"}
    others = {k: v for k, v in CONFIG.items() if k != "devices"}
    broken_configs(plain, ("show", "config.json"), others, wrong, beside={"devices": CONFIG["devices"]})
    plain(
        "apply: a model with an endless number",
        ("apply", "config.json"),
        {
            "config.json": config(**CONFIG)["config.json"]
            .replace("5000", "Infinity")
            .replace("900.5", "1e300")
        },
    )
    every("a disk")
    every("a disk not enabled", [device(enable=False)])
    every("a partition", [device("/srv/b")], on=("b",))
    every(
        "figures of every form",
        [
            device(
                model={"rbps": 0.005, "rseqiops": 1e16, "wbps": 123456789012345678},
                qos={"rlat": 0.125, "wlat": 2.675},
            )
        ],
    )
    every("two disks", [device(), device("/srv/b", enable=False)], on=("a", "b"))
    every("a disk twice", [device(), device(enable=False)])
    every("no device", [])
    for mount in ("dm", "md", "loop", "gone", "none"):
        every(f"a mount on {mount}", [device(f"/srv/{mount}"), device()], on=(mount, "a"))
    every("a mount that is not there", [device("/srv/missing"), device()])
    every(
        "a mount in Korean and quotes",
        [device('/srv/가 "b\\')],
        on=("a",),
        prepare=lambda top: (top / "srv" / '가 "b\\').symlink_to("a"),
    )
    lines = f"{BARE} enable=0\n{DISK} enable=1 ctrl=user rpct=95.00\n{DISK} enable=0\n"
    every(
        "lines there already", files={"cg/io.cost.qos": lines, "cg/io.cost.model": lines}, actions=("show",)
    )
    every(
        "lines of others",
        files={"cg/io.cost.qos": f"{PART} enable=1\n\n{DISK}0 enable=1\n", "cg/io.cost.model": f"x {DISK}\n"},
        actions=("show",),
    )
    every("no newline at the end", files={"cg/io.cost.qos": f"  {DISK}\tenable=1  "}, actions=("show",))
    every(
        "no iocost in the kernel",
        prepare=lambda top: (
            [(top / "cg" / f"io.cost.{n}").unlink() for n in ("qos", "model")] and (top / "cg").chmod(0o555)
        ),
    )
    every("the kernel refuses", prepare=lambda top: (top / "cg/io.cost.qos").chmod(0o444))
    every("the kernel refuses the model", prepare=lambda top: (top / "cg/io.cost.model").chmod(0o444))

    def keeps(top):
        (top / "cg/io.cost.qos").unlink()
        (top / "cg/io.cost.qos").symlink_to("/dev/null")

    every("the kernel keeps nothing", prepare=keeps)
    every("no sysfs", keys={"sys_root": "none"})

    every("a textfile that cannot be", keys={"textfile": "/proc/io.prom"}, uncaught="io-fairness")
    return out


BREAKS = [
    ("io_fairness", 'f"{value:.2f}" if isinstance(value, float)', 'f"{value:.1f}" if isinstance(value, float)'),
    ("io_fairness", 'ctrl=user model=linear', "ctrl=auto model=linear"),
    ("io_fairness", 'write(cfg["cgroup_root"], "qos", f"{device} enable=0 ctrl=auto")', 'write(cfg["cgroup_root"], "qos", f"{device} enable=0")'),
    ("io_fairness", "status = status if reset else 1", "status = 1"),
    ("io_fairness", "if f\"enable={int(enable)}\" not in now.split():", "if False:"),
    ("io_fairness", 'enable = dev["enable"] and not reset', 'enable = dev["enable"]'),
    ("io_fairness", 'if qos["rpct"] > 100 or', "if"),
    ("io_fairness", "or values[k] <= 0", "or values[k] < 0"),
    ("io_fairness", "line.split()[:1] == [device]", "line.startswith(device)"),
    ("io_fairness", "or '(none)'", "or '-'"),
    ("io_fairness", "device_name(cfg[\"sys_root\"], device), enable", "device, enable"),
]  # fmt: skip
