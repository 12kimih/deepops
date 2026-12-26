"""login_reserve: hosts of every shape, and what it keeps of each."""

import random

from devices import ENV, answers
from judge import Case

GIB = 2**30


def topology(sockets=2, cores=4, threads=2, offline=(), online=True, siblings="core_cpus_list"):
    """The files of sysfs' CPUs: numbered core by core across the sockets, then again for the
    second thread, as servers do."""
    every, files = sockets * cores, {}
    for cpu in range(every * threads):
        core = cpu % every
        if cpu in offline:
            files[f"cpu/cpu{cpu}/uevent"] = ""
            continue
        at = f"cpu/cpu{cpu}/topology"
        files[f"{at}/physical_package_id"] = f"{core // cores}\n"
        files[f"{at}/{siblings}"] = ",".join(str(core + every * t) for t in range(threads)) + "\n"
    if online:
        files["cpu/online"] = ",".join(str(c) for c in range(every * threads) if c not in offline) + "\n"
    return files


def meminfo(gib):
    return f"MemFree: 12 kB\nMemTotal:       {gib * 2**20} kB\nMemAvailable: 1 kB\n"


def cases():
    out = []

    def add(
        name,
        args=("4", "32G"),
        cpus=None,
        memory=meminfo(256),
        systemctl="exit 0",
        files=None,
        env=None,
        uncaught="",
        **kw,
    ):
        given = {
            **answers(systemctl=systemctl),
            **(topology() if cpus is None else cpus),
            **({} if memory is None else {"meminfo": memory}),
            **(files or {}),
        }
        own = {
            **ENV,
            "SYSFS_CPU": "cpu",
            "MEMINFO": "meminfo",
            "SERVICES": "run/service.d/50-system-reserve.conf",
            **(env or {}),
        }
        out.append(
            Case(
                name,
                "login_reserve",
                args,
                own,
                given,
                fakes=kw.pop("fakes", "devices"),
                uncaught=uncaught,
                **kw,
            )
        )

    for args in ((), ("4",), ("4", "32G", "8"), ("x", "32G"), ("-4", "32G"), ("4", "lots"), ("4", "32Q"), ("4", ""), ("4", "32GB"), ("4", "1.5G"), ("4", "50%"), ("4", " 8G "), ("4", "infinity"), ("4", "1G512M"), ("4", "0.3K"),
                 ("0", "0"), ("0", "32G"), ("4", "0"), ("٣", "1G"), ("²", "1G"), ("4", "32G", "--budget"), ("4", "32G", "--budget", "x"), ("4", "32G", "--budget", ""), ("--budget", "4", "32G"), ("4", "32G", "--what"),
                 ("--budget", "deepops.slice", "4", "32G"), ("4", "--no-swap", "32G"), ("4", "32G", "-h"), ("007", "1024")):  # fmt: skip
        for more in ((), ("--dry-run",)):
            add(f"arguments {(*args, *more)}", (*args, *more))
    for want in ("1", "2", "3", "8", "9", "16", "17", "999"):
        for swap in ((), ("--no-swap", "--budget", "deepops.slice")):
            add(f"{want} CPUs kept {swap}", (want, "8G", *swap))
    for name, cpus in {
        "one socket": topology(1, 8, 2), "no threads": topology(2, 8, 1), "four sockets": topology(4, 3, 2), "some offline": topology(offline=(3, 11, 7)), "half a core offline": topology(offline=(11, 15)),
        "no list of those online": topology(online=False), "an older name": topology(siblings="thread_siblings_list"), "no topology": {"cpu/cpu0/x": "", "cpu/online": "0\n"}, "no CPUs": {"cpu/online": "\n"},
        "nothing": {}, "other names": {**topology(1, 4, 1), "cpu/cpufreq/x": "", "cpu/cpu9/topology/physical_package_id": "x", "cpu/cpu9/topology/core_cpus_list": "9\n", "cpu/cpuidle/y": ""},
        "a package without a list": {**topology(1, 4, 1, online=False), "cpu/cpu9/topology/physical_package_id": "0\n"}, "a list that is none": {**topology(1, 4, 1, online=False), "cpu/cpu9/topology/physical_package_id": "0\n", "cpu/cpu9/topology/core_cpus_list": "a-b\n"},
        "sockets out of order": {k: v.replace("0\n", "7\n") if k.endswith("package_id") else v for k, v in topology().items()}, "a large one": topology(2, 104, 2), "an offline CPU with its topology": {**topology(1, 4, 1), "cpu/online": "0-2\n"}, "a single core": topology(1, 1, 2),
    }.items():  # fmt: skip
        for args in (("4", "32G"), ("4", "32G", "--budget", "deepops.slice", "--no-swap"), ("0", "8G")):
            add(f"{name}, {' '.join(args)}", args, cpus)
    add(
        "a CPU of a name that is no number",
        cpus={**topology(1, 4, 1), "cpu/cpu5x/y": ""},
    )
    for args in (("4", "32G"), ("4", "32G", "--budget", "deepops.slice"), ("4", "32G", "--dry-run"), ("0", "32G"), ("4", "0"), ("4", "250G")):  # fmt: skip
        add(f"CPUs nobody may list, {args}", args, prepare=lambda top: (top / "cpu").chmod(0))
    add("a list of those online nobody may read", prepare=lambda top: (top / "cpu/online").chmod(0))
    for gib in (1, 32, 63, 64, 65):
        add(f"a host of {gib} GiB", memory=meminfo(gib))
        add(f"a host of {gib} GiB, dry", ("4", "32G", "--dry-run", "--no-swap"), memory=meminfo(gib))
        add(f"a host of {gib} GiB, with a budget", ("4", "32G", "--budget", "d.slice"), memory=meminfo(gib))
    add("no meminfo", memory=None)
    for name, text in {
        "nothing": "",
        "no total": "MemFree: 1 kB\n",
        "no figure": "MemTotal:\n",
        "a word": "MemTotal: many kB\n",
    }.items():
        add(f"meminfo with {name}", memory=text, uncaught="login-reserve")
    claimed = "# login-reserve: this service's claim to the memory kept\n[Service]\nMemoryMin={}\n"
    drop_in = "run/service.d/50-system-reserve.conf"
    add("the claim is there", files={drop_in: claimed.format(32 * GIB)})
    add("another claim is there", files={drop_in: claimed.format(8 * GIB)})
    add("a claim given back", ("4", "0"), files={drop_in: claimed.format(8 * GIB)})
    add("a claim given back where it is refused", ("999", "8G"), files={drop_in: claimed.format(8 * GIB)})
    add("the claim's place is a file", files={"run/service.d": "x"})
    for call in ("MemoryMin", "AllowedCPUs", "MemorySwapMax", "daemon-reload"):
        script = f'case "$*" in *{call}*) echo "refused" >&2; exit 1;; esac'
        add(
            f"systemctl refuses {call}",
            ("4", "32G", "--budget", "d.slice"),
            systemctl=script,
            uncaught="login-reserve",
        )
    add("no systemctl", fakes="")
    add("no systemctl, dry", ("4", "32G", "--dry-run"), fakes="")
    for seed in range(40):
        r = random.Random(seed)
        shape = (r.randint(1, 4), r.randint(1, 12), r.choice((1, 2, 4)))
        lost = r.sample(range(shape[0] * shape[1] * shape[2]), r.choice((0, 0, 1)))
        args = (
            str(r.randint(0, 20)),
            f"{r.randint(0, 64)}G",
            *r.choice(((), ("--no-swap",))),
            *r.choice(((), ("--budget", "deepops.slice"))),
        )
        add(f"made up {seed}", args, topology(*shape, offline=lost), meminfo(r.choice((16, 64, 512))))
    return out


BREAKS = [
    ("login_reserve", "SHARE = 2", "SHARE = 3"),
    ("login_reserve", "kept |= queue.pop()", "kept |= queue.pop(0)"),
    ("login_reserve", "if queue and len(kept) < want:", "if queue:"),
    ("login_reserve", "if online is not None and cpu not in online:", "if False:"),
    ("login_reserve", "core = frozenset(core & online)", "core = frozenset(core)"),
    ("login_reserve", "int(line.split()[1]) * 1024", "int(line.split()[1]) * 1000"),
    ("login_reserve", "{0 if no_swap else 'infinity'}", "{0 if no_swap else 'max'}"),
    ("login_reserve", 'if (path.read_text() if path.is_file() else "") == text:', "if False:"),
    ("login_reserve", "path.unlink()", "pass"),
    ("login_reserve", 'set_slices("", "", "", no_swap, budget)', "pass"),
    ("login_reserve", "sorted(c, key=min)", "sorted(c, key=max, reverse=True)"),
    ("login_reserve", "if not by_socket:", "if False:"),
    ("login_reserve", "None if unread else cpu_list(left)", "cpu_list(left)"),
    ("login_reserve", "budget_cpus = None if unread else cpu_list(kept)", "budget_cpus = cpu_list(kept)"),
    ("login_reserve", 'or (budget is not None and not budget.endswith(".slice"))', ""),
    ("login_reserve", 'f"MemoryMin={memory}"], timeout=TIMEOUT)\n    for', 'f"MemoryMin=0"], timeout=TIMEOUT)\n    for'),
]  # fmt: skip
