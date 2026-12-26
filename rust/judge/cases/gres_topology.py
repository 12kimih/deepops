"""gres_topology: a node's gres.conf lines against the sockets its GPUs are measured on."""

import random

import world
from judge import Case


def node(sockets=2, cores=4, threads=2, gpus=((0, 0), (1, 0), (2, 1), (3, 1)), offline=1):
    """The files of /sys and /proc of a node: CPUs n and n + all cores share a core, numbered
    across sockets; GPUS are (device minor, socket)."""
    every, files = sockets * cores, {}
    for cpu in range(every * threads):
        core = cpu % every
        at = f"sys/devices/system/cpu/cpu{cpu}/topology"
        files[f"{at}/physical_package_id"] = f"{core // cores}\n"
        files[f"{at}/thread_siblings_list"] = ",".join(str(core + every * t) for t in range(threads)) + "\n"
    for n in range(offline):
        files[f"sys/devices/system/cpu/cpu{every * threads + n}/uevent"] = ""
    files["sys/devices/system/cpu/cpufreq/x"] = ""
    for place, (minor, sock) in enumerate(gpus):
        bus = f"0000:{0x1A + place:02X}:00.0"
        files |= gpu(
            bus,
            minor,
            ",".join(
                f"{sock * cores + t * every}-{sock * cores + t * every + cores - 1}" for t in range(threads)
            ),
        )
    return files


def gpu(bus, minor, local):
    said = (
        f"Model: \t\t X\nIRQ:   \t\t 12\nDevice Minor: \t {minor}\nGPU Excluded:\t No\n"
        if minor is not None
        else "Model: X\n"
    )
    return {
        f"proc/driver/nvidia/gpus/{bus}/information": said,
        f"sys/bus/pci/devices/{bus.lower()}/local_cpulist": local + "\n",
    }


GOOD = "AutoDetect=off\nNodeName=n1 Name=gpu Type=a40 File=/dev/nvidia[0-1] Cores=0-3\nNodeName=n[1-3] Name=gpu Type=a40 File=/dev/nvidia[2,3] Cores=4-7\nNodeName=n2 Name=gpu File=/dev/nvidia0 Cores=0-7\n"


def cases():
    out = []

    def add(name, args=("check", "--node", "n1"), conf=GOOD, tree=None, env=None, more=None, **kw):
        files = {
            **(node() if tree is None else tree),
            **({"etc/slurm/slurm.conf": "", "etc/slurm/gres.conf": conf} if conf is not None else {}),
            **(more or {}),
        }
        spec = {
            "mounts": {"/sys": "sys", "/proc": "proc", "/etc": "etc", "/run": "run"},
            "dirs": ["sys", "proc", "etc/slurm", "run"],
        }
        out.append(
            Case(
                name,
                "gres_topology",
                args,
                env or {},
                world.files(spec, **files),
                through=world.THROUGH,
                fakes="",
                **kw,
            )
        )

    for args in ((), ("-h",), ("check", "-h"), ("lines", "-h"), ("lines", "x"), ("check", "--conf"), ("measure",), ("check", "--no", "n1"), ("lines", "--type"), ("--conf", "x", "check"), ("lines", "--node", "n1"), ("check", "--slurm-dir", "/none", "--node", "n1"),
                 ("lines", "--type", "a 'b\""), ("lines", "--type", ""), ("check", "--conf=/none", "--node=n1"), ("check",)):  # fmt: skip
        add(
            f"arguments {args}",
            args,
            conf=GOOD if args != ("check",) else "Name=gpu File=/dev/nvidia0 Cores=0-3\n",
        )
    add("lines", ("lines",))
    add("lines with a type", ("lines", "--type", "a40"))
    add("holds")
    add("on another node", ("check", "--node", "n2"))
    add("on a node it does not name", ("check", "--node", "n9"))
    lines = {
        "the other socket's cores": "File=/dev/nvidia[0-1] Cores=4-7", "across sockets": "File=/dev/nvidia[1-2] Cores=0-7", "no cores": "File=/dev/nvidia0", "a part of the cores": "File=/dev/nvidia0 Cores=0-2", "cores in pieces": "File=/dev/nvidia0 Cores=0,1,2-3",
        "cores twice": "File=/dev/nvidia0 Cores=0-3,2-3", "cores empty": "File=/dev/nvidia0 Cores=", "a device nobody shows": "File=/dev/nvidia9 Cores=1", "some nobody shows": "File=/dev/nvidia[0,9] Cores=0-3", "a list of files": "File=/dev/nvidia0,/dev/nvidia1 Cores=0-3",
        "a list and ranges": "File=/dev/nvidia[0-1],/dev/nvidia2 Cores=0-3", "no file": "Cores=0-3", "another GRES": "Name=shard File=/dev/nvidia0 Cores=9", "names in capitals": "FILE=/dev/nvidia0 CORES=9", "cores that are no list": "File=/dev/nvidia0 Cores=x",
        "files that are no list": "File=/dev/nvidia[0-] Cores=0-3", "files of an odd bracket": "File=/dev/nvidia[a] Cores=0-3", "backwards": "File=/dev/nvidia[1-0] Cores=3-0", "a comment after": "File=/dev/nvidia0 Cores=0-3 # Cores=9", "equal signs": "File=/dev/nvidia0 Cores=0-3=4",
        "spaces in a list": "File=/dev/nvidia0 Cores=0-3, 4", "Korean": "File=/dev/nvidia0 Cores=0-3 Flags=가",
    }  # fmt: skip
    for name, line in lines.items():
        name_, line = ("", line) if "Name=" in line else ("Name=gpu ", line)
        for auto in ("", "AutoDetect=nvml\n"):
            # A list that is none is refused by the program's reader of numbers alone.
            uncaught = "gres-topology" if name in ("cores that are no list", "equal signs") else ""
            add(
                f"a line with {name}{', AutoDetect' if auto else ''}",
                conf=f"{auto}NodeName=n1 {name_}{line}\n",
                uncaught=uncaught,
            )
    wrong = "Name=gpu File=/dev/nvidia[0-3]"
    for name, text in {
        "the node's own off": f"AutoDetect=nvml\nNodeName=n1 AutoDetect=off {wrong}\n", "the node's own on": f"NodeName=n1 AutoDetect=NVML {wrong}\n", "of everyone with more": f"AutoDetect=nvml {wrong}\n", "of a node alone": f"NodeName=n1 AutoDetect=nvml\nNodeName=n1 {wrong}\n",
        "of another node": f"NodeName=n2 AutoDetect=nvml\nNodeName=n1 {wrong}\n", "twice": f"AutoDetect=nvml\nAutoDetect=off\n{wrong}\n", "for every node": wrong, "in capitals": "autodetect=nvml\nNODENAME=n1 NAME=gpu file=/dev/nvidia0\n", "nothing": "", "comments": "# x\n\n  # y=z\n",
        "words alone": "a b c\n", "no newline": GOOD.strip(), "odd ends": GOOD.replace("\n", "\r\n"), "no UTF-8": b"\xff\n",
    }.items():  # fmt: skip
        add(f"AutoDetect: {name}", conf=text)
    stdin = Case(
        "from standard input",
        "gres_topology",
        ("check", "--conf", "-", "--node", "n1"),
        {},
        world.files({"mounts": {"/sys": "sys", "/proc": "proc"}}, **node()),
        stdin=GOOD.replace("0-3", "0-2"),
        through=world.THROUGH,
        fakes="",
    )
    out.append(stdin)
    add(
        "the file SLURM_CONF names",
        conf=None,
        env={"SLURM_CONF": "own/s.conf"},
        more={"own/gres.conf": GOOD.replace("0-3", "1-3")},
    )
    add("SLURM_CONF empty", env={"SLURM_CONF": ""})
    add("SLURM_CONF without a gres.conf", env={"SLURM_CONF": "/none/slurm.conf"})
    add(
        "slurmd's copy",
        conf=None,
        more={"run/slurm/conf/slurm.conf": "", "run/slurm/conf/gres.conf": GOOD.replace("0-3", "1-3")},
    )
    add("no configuration", conf=None)
    add(
        "a directory of its own",
        ("check", "--node", "n1", "--slurm-dir", "own"),
        more={"own/slurm.conf": "", "own/gres.conf": GOOD.replace("0-3", "1-3")},
    )
    add(
        "a GPU of no one socket",
        conf="Name=gpu File=/dev/nvidia4 Cores=0-3\n",
        tree=node() | gpu("0000:99:00.0", 4, "0-15"),
    )
    turns = {
        k: f"{int(k.split('/cpu')[2].split('/')[0]) % 2}\n" if k.endswith("package_id") else v
        for k, v in node(gpus=()).items()
    }
    near = {**turns, **gpu("0000:1a:00.0", 0, "0,2,4,6"), **gpu("0000:1b:00.0", 1, "1,3,5,7")}
    add("sockets whose CPUs take turns", ("lines",), tree=near)
    trees = {
        "no driver": {k: v for k, v in node().items() if not k.startswith("proc")}, "no GPUs": {**{k: v for k, v in node().items() if "gpus" not in k}, "proc/driver/nvidia/gpus/.x": ""}, "one socket": node(1, 8), "no threads": node(threads=1), "four threads": node(threads=4),
        "minors in another order": node(gpus=((2, 0), (0, 1), (3, 0), (1, 1))), "a GPU without a minor": {**node(), **gpu("0000:99:00.0", None, "0-3")}, "a GPU near every CPU": node() | gpu("0000:99:00.0", 4, "0-15"), "a GPU near none": node() | gpu("0000:99:00.0", 4, ""),
        "a GPU near CPUs not there": node() | gpu("0000:99:00.0", 4, "90-99"), "a GPU whose list is no list": node() | gpu("0000:99:00.0", 4, "a"), "many GPUs": node(4, 8, 2, tuple((n, n % 4) for n in range(16))), "one socket without GPUs": node(gpus=((0, 1), (1, 1))),
        "no CPUs": {k: v for k, v in node().items() if "cpu/" not in k}, "a GPU without a device": {k: v for k, v in node().items() if "1a:00" not in k}, "a minor of two": node() | {"proc/driver/nvidia/gpus/0000:1A:00.0/information": "Device Minor: 5\nDevice Minor: 6\n"},
        "a package that is no number": node() | {"sys/devices/system/cpu/cpu3/topology/physical_package_id": "x\n"}, "packages 1 and 5": {k: v.replace("1", "5").replace("0", "1") if "package" in k else v for k, v in node().items()}, "a core without siblings": node() | {"sys/devices/system/cpu/cpu3/topology/thread_siblings_list": "\n"},
        "a topology without a package": {k: v for k, v in node().items() if "cpu5/topology/physical" not in k}, "a larger minor": node(gpus=((10, 0), (9, 0), (11, 1))),
    }  # fmt: skip
    for name, tree in trees.items():
        add(f"check, {name}", tree=tree)
        add(f"lines, {name}", ("lines",), tree=tree)
    for seed in range(50):
        r = random.Random(seed)
        sockets, cores = r.choice((1, 2, 4)), r.choice((2, 4, 12))
        count = r.randint(0, 10)
        minors = r.sample(range(count), count)
        gpus = tuple((m, r.randrange(sockets)) for m in minors)
        conf = "".join(f"NodeName=n[1-{r.randint(1, 3)}] Name=gpu File=/dev/nvidia[{','.join(str(m) for m, s in gpus if s == sock) or 0}]"
                       + (f" Cores={sock * cores}-{(sock + 1) * cores - 1 - (r.random() < 0.2)}" if r.random() < 0.9 else "") + "\n" for sock in range(sockets))  # fmt: skip
        tree = node(sockets, cores, r.choice((1, 2)), gpus)
        add(f"made up {seed}", conf=r.choice(("", "AutoDetect=nvml\n")) + conf, tree=tree)
        add(f"made up {seed}, lines", ("lines",), tree=tree)
    return out


BREAKS = [
    ("gres_topology", 'if autodetect != "off" and line.get("Cores") is None:', 'if autodetect != "off":'),
    ("gres_topology", "if None in sockets or len(sockets) > 1:", "if len(sockets) > 1:"),
    ("gres_topology", "sorted(first, key=lambda k: (rank[k[0]], k[1]))", "sorted(first, key=lambda k: k[1])"),
    ("gres_topology", "sockets.pop() if len(sockets) == 1 else None", "sockets.pop() if sockets else None"),
    ("gres_topology", "if nodes is not None and node not in hostnames(nodes):", "if nodes is not None and node != nodes:"),
    ("gres_topology", "if nodes is None and len(keys) == 1:", "if nodes is None:"),
    ("gres_topology", "return lines, own if own is not None else common", "return lines, common"),
    ("gres_topology", "seen = [f for f in named if f in measured]", "seen = named[:1] if named[0] in measured else []"),
    ("gres_topology", 'if environ.get("SLURM_CONF"):', 'if "SLURM_CONF" in environ:'),
    ("gres_topology", "for d in (slurm_dir, SLURMD_COPY):", "for d in (slurm_dir,):"),
    ("gres_topology", "if parts and n == parts[-1][1] + 1:", "if parts and n <= parts[-1][1] + 2:"),
    ("gres_topology", "if not minors.isdigit() else", "if True else"),
    ("gres_topology", "return AT_RISK\n    return OK", "return OK\n    return OK"),
    ("gres_topology", 'bus.lower(), "local_cpulist"', 'bus, "local_cpulist"'),
    ("gres_topology", "numbers, parts = sorted(set(numbers)), []", "numbers, parts = sorted(numbers), []"),
]  # fmt: skip
