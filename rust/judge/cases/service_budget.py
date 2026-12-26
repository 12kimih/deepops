"""service_budget: what slurmd keeps itself to, read from its cgroup under every layout."""

import world
from judge import Case

ONLINE = "devices/system/cpu/online"


def cases():
    out = []

    def add(
        name,
        args=("services.slice", "--slurmd"),
        pid="4242\n",
        cgroup="0::/system.slice/slurmd.service\n",
        cpus="0-1,64-65\n",
        memory="34359738368\n",
        online="0-127\n",
        show="",
        then="",
        **kw,
    ):
        script = f"case \"$*\" in show*) printf %s '{pid}'; {show or 'exit 0'};; esac\n{then}"
        spec = {
            "mounts": {"/sys": "sys", "/proc": "proc"},
            "dirs": ["sys", "proc"],
            "programs": {"systemctl": script},
        }
        own = "sys/fs/cgroup/system.slice/slurmd.service"
        files = {
            "proc/4242/cgroup": cgroup,
            f"{own}/cpuset.cpus": cpus,
            f"{own}/memory.max": memory,
            f"sys/{ONLINE}": online,
        }
        out.append(
            Case(
                name,
                "service_budget",
                args,
                files=world.files(spec, **{k: v for k, v in files.items() if v is not None}),
                through=world.THROUGH,
                fakes="",
                **kw,
            )
        )

    for args in (("services.slice",), ("--slurmd",), ("services", "--slurmd"), ("a.slice", "b.slice", "--release"), ("a.slice", "--slurmd", "--release"), ("a.slice", "--release", "--what"),
                 ("a.slice", "-h"), ("--release", "a.slice"), ("a.slice", "--release", "--dry-run"), ("a.slice", "--release", "--off-spec"), (".slice", "--release"), ("myslice", "--release"), ("a.slice", "--slurmd", "--off-spec", "--dry-run"),
                 ("a.slice", "--slurmd", "--slurmd"), ("a b.slice", "--release"), ("한.slice", "--slurmd")):  # fmt: skip
        add(f"arguments {args}", args)
    for pid in ("0\n", "", "\n", "main\n", " 4242 \n", "4242\n1\n"):
        add(f"a main process of {pid!r}", pid=pid)
    add("one that has gone", pid="77\n")
    for name, text in {
        "a session's": "0::/user.slice/x\n",
        "none of v2": "4:cpu:/x\n1:name=systemd:/y\n",
        "both": "4:cpu:/x\n0::/system.slice/slurmd.service\n",
        "no slash": "0::system.slice/slurmd.service",
        "nothing": "",
    }.items():
        add(f"a cgroup file with {name}", cgroup=text)
    for off in ((), ("--off-spec",)):
        args = ("services.slice", "--slurmd", *off)
        for cpus in (
            "",
            "\n",
            "0-63\n",
            "0-127\n",
            "2-63,66-127\n",
            "5\n",
            "0,2,4-6,8\n",
            "x\n",
            "1-x\n",
            " 3 - 5 \n",
            "7-3\n",
            "1,,2,\n",
            None,
        ):
            broken = cpus in ("x\n", "1-x\n") and off
            add(f"CPUs {cpus!r} {off}", args, cpus=cpus, uncaught="service-budget" if broken else "")
        for memory in ("max\n", "0\n", "", "123\n", "12 34\n", "-5\n", None, "٣\n"):
            add(f"memory {memory!r} {off}", args, memory=memory)
    for online in ("0-3\n", "0-1,3\n", "", None, "0-1,4-7,64-65,68-71\n"):
        add(
            f"CPUs online {online!r}",
            ("services.slice", "--slurmd", "--off-spec"),
            cpus="0-1\n",
            online=online,
        )
    add("systemctl show fails", show="echo out; echo why >&2; exit 3", uncaught="service-budget")
    add(
        "systemctl set-property fails",
        then="echo 'Failed to set unit properties' >&2; exit 1",
        uncaught="service-budget",
    )
    add("the release fails", ("a.slice", "--release"), then="exit 5", uncaught="service-budget")
    add("the release killed", ("a.slice", "--release"), then="kill -9 $$", uncaught="service-budget")
    out.append(Case("no systemctl", "service_budget", ("a.slice", "--release"), fakes=""))
    out.append(Case("no systemctl to ask", "service_budget", ("a.slice", "--slurmd"), fakes=""))
    return out


BREAKS = [
    ("service_budget", "MemoryMax={memory or 'infinity'}", "MemoryMax={memory}"),
    ("service_budget", 'if not pid.isdigit() or pid == "0":', "if not pid.isdigit():"),
    ("service_budget", 'if line.startswith("0::"):', 'if "::" in line or line:'),
    ("service_budget", "if off_spec and cpus:", "if off_spec:"),
    ("service_budget", "cpus = cpu_list(every - parse_list(cpus))", "cpus = cpu_list(parse_list(cpus) - every)"),
    ("service_budget", 'f"{r[0]}-{r[-1]}"', 'f"{r[0]}-{r[-1] + 1}"'),
    ("service_budget", "if run and cpu != run[-1] + 1:", "if run and cpu > run[-1] + 2:"),
    ("service_budget", "(int(memory) if memory.isdigit() else 0)", "(int(memory) if memory.isdigit() else 1)"),
    ("service_budget", "if not dry:", "if True:"),
    ("service_budget", "or flags - known:", "or False:"),
    ("service_budget", 'not words[0].endswith(".slice")', 'not words[0].endswith("slice")'),
    ("service_budget", '"set-property", "--runtime", slice_name', '"set-property", slice_name'),
]  # fmt: skip
