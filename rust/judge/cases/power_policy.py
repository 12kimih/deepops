"""power_policy: a sysfs of files that hold, refuse and keep; PCIe links; GPUs off their policy."""

import random

from devices import ENV, answers, broken_configs, config
from judge import Case

GOVERNOR = "devices/system/cpu/cpu*/cpufreq/scaling_governor"
ASPM = "module/pcie_aspm/parameters/policy"
SATA = "class/scsi_host/host*/link_power_management_policy"
SETTINGS = [
    {"path": GOVERNOR, "value": "performance"},
    {"path": ASPM, "value": "performance"},
    {"path": SATA, "value": "max_performance"},
]
CONFIG = {"sys_root": "sys", "textfile": "prom/power.prom", "settings": SETTINGS}
CPUS = {
    f"sys/devices/system/cpu/cpu{n}/cpufreq/scaling_governor": f"{g}\n"
    for n, g in enumerate(("performance", "powersave", "schedutil", "performance"))
}
FILES = {**CPUS, f"sys/{ASPM}": "[default] performance powersave powersupersave\n"}
FIELDS = "index,persistence_mode,power.limit,power.default_limit,clocks.applications.graphics,clocks.default_applications.graphics,clocks.applications.memory,clocks.default_applications.memory,clocks_event_reasons.applications_clocks_setting"
GPU = {"nvidia_smi": "nvidia-smi", "power_cap_file": "cap.env"}


def space(aspm=2, express=0x40, first=0x80, size=256, listed=True, after=0):
    """A device's configuration space: power management at 0x80, PCI Express behind it with these
    ASPM bits."""
    data = bytearray(256)
    data[0x06] = 0x10 if listed else 0
    data[0x34] = first
    data[0x80:0x82] = bytes([0x01, express])
    data[0x40:0x42] = bytes([0x10, after])
    data[0x40 + 0x10] = aspm
    data[0x40 + 0x11] = 0x71
    return bytes(data[:size])


def gpus(*rows):
    return "".join(", ".join((str(n), *row)) + "\n" for n, row in enumerate(rows))


HELD = ("Enabled", "700.00", "700.00", "1980", "1980", "2619", "2619", "Not Active")


def smi(listing, refuse="", status=0, err=""):
    """nvidia-smi: its listing, and its answers to a set: refused with 4 where the arguments have
    REFUSE, 3 (not supported) where they have -rmc."""
    return (f'case "$*" in --query-gpu={FIELDS}*) cat <<\'EOF\'\n{listing}EOF\nprintf %s \'{err}\' >&2; exit {status};; '
            f'*{refuse or "nothing"}*) echo "refused" >&2; exit 4;; *-rmc*) exit 3;; esac\n')  # fmt: skip


def cases():
    out = []

    def plain(name, args, files, smi_=None, **kw):
        given = {**FILES, **answers(nvidia_smi=smi_ or smi(gpus(HELD))), **files}
        out.append(Case(name, "power_policy", args, ENV, given, fakes=kw.pop("fakes", "devices"), **kw))

    def both(name, files=None, keys=None, listing=None, base=FILES, **kw):
        for action in ("check", "apply"):
            given = {
                **config(**{**CONFIG, **(keys or {})}),
                **answers(nvidia_smi=listing or smi(gpus(HELD))),
                **base,
                **(files or {}),
            }
            out.append(
                Case(
                    f"{action}: {name}",
                    "power_policy",
                    (action, "config.json"),
                    ENV,
                    given,
                    **{"fakes": "devices", **kw},
                )
            )

    for args in (
        (),
        ("apply",),
        ("check", "config.json", "x"),
        ("show", "config.json"),
        ("-h",),
        ("--check", "config.json"),
    ):
        plain(f"arguments {args}", args, config(**CONFIG))
    bad = [{"path": "/sys/x", "value": "a"}, {"path": "../etc/x", "value": "a"}, {"path": "a/../b", "value": "a"}, {"path": "x..y", "value": "a"}, {"path": "x", "value": ""}, {"path": "", "value": "x"}, {"path": "x"}, {"path": "x", "value": "a", "extra": 1}, {"path": 1, "value": "a"},
           {"path": "x", "value": True}, *({"path": "x", "value": "a", "named": n} for n in ([], None, "C6", [""], [1], ["C6", None], {})), {"path": "x", "named": ["C6"]}, "x", None, [], {}]  # fmt: skip
    broken_configs(plain, ("check", "config.json"), CONFIG, {
        **{f"a setting of {b!r}": {"settings": [SETTINGS[0], b]} for b in bad}, **{f"gpu of {g!r}": {"gpu": g} for g in ({}, [], None, "x", {"nvidia_smi": "x"}, {**GPU, "more": "x"}, {**GPU, "power_cap_file": 1})},
    })  # fmt: skip
    both("some off")
    both("all held", {**{path: "performance\n" for path in CPUS}, f"sys/{ASPM}": "default [performance]\n"})
    both("nothing there", base={})
    idle = "devices/system/cpu/cpu*/cpuidle/state*/disable"
    states = {f"sys/devices/system/cpu/cpu{c}/cpuidle/state{n}/{file}": text + "\n" for c in (0, 1)
              for n, name, off in ((0, "POLL", "0"), (3, "C3", "1"), (4, "C6", "1"), (5, "C6P", "0"))
              for file, text in (("name", name), ("disable", off))}  # fmt: skip
    states["sys/devices/system/cpu/cpu0/cpuidle/state9/disable"] = "1\n"  # no name beside it
    for names in (["C6", "C6P"], ["C3"], ["c6"], ["C6P"]):
        both(
            f"states named {names}",
            states,
            {"settings": [{"path": idle, "value": "0", "named": names}]},
            base={},
        )
    both("no settings", keys={"settings": []})
    both("a root that ends in a slash", keys={"sys_root": "sys/"})
    both("a root that is not there", keys={"sys_root": "none"})
    for name, text in {"no newline": "performance", "white space": "  performance \n\n", "nothing": "", "brackets of nothing": "[] performance", "two choices": "[a] [performance]", "brackets of spaces": "x [ performance ]", "an open bracket": "[performance", "other letters": "성능\n", "lines": "performance\nmore\n", "odd ends": "performance\r\n"}.items():  # fmt: skip
        both(f"a file with {name}", {"sys/devices/system/cpu/cpu1/cpufreq/scaling_governor": text})

    def refusing(top):
        (top / "sys/devices/system/cpu/cpu1/cpufreq/scaling_governor").chmod(0o444)
        (top / "sys/devices/system/cpu/cpu3/cpufreq/scaling_governor").chmod(0)
        keeps = top / "sys/devices/system/cpu/cpu2/cpufreq/scaling_governor"
        keeps.unlink()
        keeps.symlink_to("/dev/null")

    both("files that refuse", prepare=refusing)
    both("a directory for a file", {"sys/class/scsi_host/host0/link_power_management_policy/x": ""})
    both(
        "a link to nowhere",
        prepare=lambda top: (
            (top / "sys/devices/system/cpu/cpu9/cpufreq").mkdir(parents=True)
            or (top / "sys/devices/system/cpu/cpu9/cpufreq/scaling_governor").symlink_to("gone")
        ),
    )
    names = (
        "devices/system/cpu/cpu[0-1]/cpufreq/*",
        "devices/*/cpu/cpu?/cpufreq/scaling_governor",
        "devices/system/cpu/cpu1/cpufreq/scaling_governor",
        "devices/system/cpu/cpu[!0]/cpufreq/scaling_[a-g]*",
        "**/scaling_governor",
        "devices/system/cpu",
        "devices/system/cpu/",
        "module/*/parameters/policy",
        "*/pcie_aspm/*/policy",
        "none/*",
    )
    for path in names:
        both(f"a path of {path}", keys={"settings": [{"path": path, "value": "performance"}]})
    for textfile in ("/proc/x.prom", "config.json/x.prom"):
        both(f"a textfile of {textfile}", keys={"textfile": textfile})
    link_cases(both)
    gpu_cases(both)
    for seed in range(40):
        r = random.Random(seed)
        files = {
            f"sys/devices/system/cpu/cpu{n}/cpufreq/scaling_governor": r.choice(
                ("performance\n", "powersave\n", "")
            )
            for n in range(r.randint(0, 12))
        }
        files |= {
            f"sys/bus/pci/devices/0000:{n:02x}:00.0/config": space(
                r.randint(0, 3),
                r.choice((0x40, 0, 0x80)),
                r.choice((0x80, 0x40, 0)),
                r.choice((256, 256, 64)),
                r.random() < 0.9,
            )
            for n in range(r.randint(0, 6))
        }
        rows = [
            (
                r.choice(("Enabled", "Disabled")),
                f"{r.choice((300, 650, 700))}.{r.choice(('00', '40', '60'))}",
                r.choice(("700.00", "[N/A]")),
                r.choice(("1980", "1200")),
                "1980",
                r.choice(("2619", "[N/A]")),
                "2619",
                r.choice(("Active", "Not Active")),
            )
            for _ in range(r.randint(0, 9))
        ]
        both(
            f"made up {seed}",
            {
                **files,
                **(
                    {"cap.env": f"NVIDIA_POWER_LIMIT_WATTS={r.choice((300, 650.5))}\n"}
                    if r.random() < 0.5
                    else {}
                ),
            },
            {"gpu": GPU},
            smi(gpus(*rows), r.choice(("", "-pl", "-rac", "-i 1"))),
            base={},
        )
    return out


def link_cases(both):
    """The PCIe links: found through the capability list, set by the kernel's knobs or in the
    register, the far end first."""
    at = "sys/bus/pci/devices/"
    for aspm in range(4):
        both(f"a link with {aspm}", {f"{at}0000:01:00.0/config": space(aspm)})
    knobs = {
        f"{at}0000:01:00.0/config": space(2),
        **{
            f"{at}0000:01:00.0/link/{knob}": "1\n"
            for knob in ("l1_aspm", "l0s_aspm", "l1_1_pcipm", "clkpm", ".hidden_aspm")
        },
    }
    both("a link the kernel controls", knobs)
    for name, data in {
        "of 64 bytes": space(size=64), "of 63 bytes": space(size=63), "of nothing": b"", "cut before the register": space(first=0x40, size=0x50), "cut in the register": space(first=0x40, size=0x51), "that ends with it": space(first=0x40, size=0x52), "without a list": space(listed=False), "with a circle": space(express=0x80),
        "whose list ends": space(express=0), "whose list begins at 0": space(first=0), "with a pointer past the end": space(express=0xFC), "with odd low bits": space(first=0x83, express=0x42), "express first": space(first=0x40),
    }.items():  # fmt: skip
        both(
            f"a configuration space {name}",
            {f"{at}0000:01:00.0/config": data, f"{at}0000:02:00.0/config": space(1)},
        )
    both(
        "a device without a configuration space",
        {f"{at}0000:01:00.0/vendor": "0x10de\n", f"{at}0000:02:00.0/config/x": ""},
    )
    both(
        "a link that refuses",
        {f"{at}0000:01:00.0/config": space(3)},
        prepare=lambda top: (top / at / "0000:01:00.0/config").chmod(0o444),
    )
    both("a link that is off though its knobs are there", {**knobs, f"{at}0000:01:00.0/config": space(0)})
    both(
        "a knob that refuses",
        knobs,
        prepare=lambda top: (top / at / "0000:01:00.0/link/l1_aspm").chmod(0o444),
    )

    both(
        "devices nobody may list",
        prepare=lambda top: ((top / at).mkdir(parents=True, exist_ok=True), (top / at).chmod(0)),
    )
    both("knobs nobody may list", knobs, prepare=lambda top: (top / at / "0000:01:00.0/link").chmod(0))
    both("CPUs nobody may list", prepare=lambda top: (top / "sys/devices/system/cpu").chmod(0))

    def bridged(top):
        """Ports and what is behind them, as sysfs has them: links to a tree."""
        (top / at).mkdir(parents=True)
        for path in (
            "pci0000:00/0000:00:1d.0",
            "pci0000:00/0000:00:1d.0/0000:04:00.0",
            "pci0000:00/0000:00:1d.0/0000:04:00.0/0000:03:00.0",
            "pci0000:80/0000:80:01.0",
        ):
            device = top / "sys/devices" / path
            device.mkdir(parents=True, exist_ok=True)
            (device / "config").write_bytes(space(2))
            (top / at / device.name).symlink_to(f"../../../devices/{path}")

    both("links behind links", prepare=bridged)


def gpu_cases(both):
    """The GPUs: each setting off by itself, a cap, what cannot be set and what cannot be asked."""

    def on(name, *rows, cap=None, refuse="", files=None, **kw):
        given = {**(files or {}), **({} if cap is None else {"cap.env": cap})}
        both(f"GPUs {name}", given, {"gpu": GPU, "settings": []}, smi(gpus(*rows), refuse), base={}, **kw)

    def row(**changes):
        names = (
            "persistence",
            "limit",
            "default",
            "graphics",
            "graphics_default",
            "memory",
            "memory_default",
            "lock",
        )
        return tuple(changes.get(name, value) for name, value in zip(names, HELD))

    on("held", HELD, HELD)
    changes = {
        "persistence": {"persistence": "Disabled"},
        "limit": {"limit": "500.00"},
        "a little over": {"limit": "700.50"},
        "more than a little": {"limit": "700.51"},
        "limit unknown": {"limit": "[N/A]"},
        "default unknown": {"default": "[Not Supported]"},
        "graphics": {"graphics": "1200"},
        "memory": {"memory": "1593"},
        "both clocks": {"graphics": "1200", "memory": "1593"},
        "clocks unknown": {"graphics": "[N/A]"},
        "same clock in other words": {"graphics": "1980.0"},
        "a lock": {"lock": "Active"},
        "all": {"persistence": "Disabled", "limit": "1", "graphics": "1", "memory": "2", "lock": "Active"},
    }
    for name, change in changes.items():
        on(f"off on {name}", HELD, row(**change))
        on(f"off on {name}, refusing", row(**change), HELD, refuse="-i 0")
    for cap in (
        "NVIDIA_POWER_LIMIT_WATTS=500\n",
        "# x\nNVIDIA_POWER_LIMIT_WATTS= 500.5 \n",
        "NVIDIA_POWER_LIMIT_WATTS=\n",
        "NVIDIA_POWER_LIMIT_WATTS=0\n",
        "NVIDIA_POWER_LIMIT_WATTS=many\nNVIDIA_POWER_LIMIT_WATTS=3\n",
        "OTHER=5\n",
        "",
        "NVIDIA_POWER_LIMIT_WATTS=500=2",
        "NVIDIA_POWER_LIMIT_WATTS=1234567.89\n",
    ):
        on(f"with a cap of {cap!r}", HELD, row(limit="500.00"), cap=cap)
    on("whose cap cannot be read", HELD, files={"cap.env/x": ""})
    many = [row(limit=str(n)) for n in range(12)]
    on("twelve of them", *many)
    for name, script in {
        "none found": smi("", status=6), "a failure": smi("", status=9, err="NVIDIA-SMI has failed 드라이버 없음"), "a failure in the output": smi("Unable to determine the device handle\n", status=15), "a failure without a word": smi("", status=1), "odd lines": smi("x\n1, 2\n\n" + gpus(row(limit="1"))),
        "words for an index": smi("a, " + ", ".join(row(limit="1")) + "\n" + gpus(row(limit="2"))), "one GPU twice": smi(gpus(row(limit="1")) + gpus(HELD)), "more cells": smi("0, " + ", ".join(HELD) + ", x\n"),
    }.items():  # fmt: skip
        both(f"nvidia-smi gives {name}", {}, {"gpu": GPU}, script)
        bus = "sys/bus/pci/devices/"
        both(
            f"nvidia-smi gives {name}, a GPU on the bus",
            {f"{bus}0000:17:00.0/vendor": "0x10de\n", f"{bus}0000:17:00.0/class": "0x030200\n"},
            {"gpu": GPU},
            script,
        )
    for name, files in {
        "a bridge": ("0x10de", "0x068000"),
        "another vendor": ("0x1002", "0x030000"),
        "a display": ("0x10de", "0x030000"),
        "no class": ("0x10de", None),
        "an odd class": ("0x10de", "0x0301"),
    }.items():
        given = {
            f"sys/bus/pci/devices/0/{part}": text + "\n"
            for part, text in zip(("vendor", "class"), files)
            if text
        }
        both(
            f"a driver that fails beside {name}",
            given,
            {"gpu": GPU, "settings": []},
            smi("", status=9, err="failed"),
            base={},
        )
    both("no nvidia-smi", {}, {"gpu": {**GPU, "nvidia_smi": "none"}})
    both("an nvidia-smi nobody may run", {"smi": "x"}, {"gpu": {**GPU, "nvidia_smi": "./smi"}})
    both("no nvidia-smi on PATH", {}, {"gpu": GPU}, fakes="")
    both("an nvidia-smi of no name", {}, {"gpu": {**GPU, "nvidia_smi": ""}})


BREAKS = [
    ("power_policy", "return chosen.group(1) if chosen else text", "return text"),
    ("power_policy", 'now_held = f"{have} ({e.strerror})"', "now_held = have"),
    ("power_policy", "WATTS_SLACK = 0.5", "WATTS_SLACK = 0.6"),
    ("power_policy", "return cap or _number", "return _number"),
    ("power_policy", "NO_DEVICES = 6", "NO_DEVICES = 5"),
    ("power_policy", "not in (0, 3)", "not in (0,)"),
    ("power_policy", 'startswith(("0x0300", "0x0302"))', 'startswith("0x03")'),
    ("power_policy", "pointer and pointer not in seen and", "pointer and len(seen) < 1 and"),
    ("power_policy", "config_bytes[0x34] & 0xFC", "config_bytes[0x34]"),
    ("power_policy", "control & ~ASPM_BITS", "0"),
    ("power_policy", '(-os.path.realpath(d).count("/"), d)', "d"),
    ("power_policy", "if knobs:\n        return", "if False:\n        return"),
    ("power_policy", "return int(any(row[2] or row[3] for row in rows_of(cfg, False, out)))", "return int(any(row[2] for row in rows_of(cfg, False, out)))"),
    ("power_policy", 'if row["persistence_mode"] != "Enabled":', 'if row["persistence_mode"] == "Off":'),
    ("power_policy", '[["-i", index, "-rgc"], ["-i", index, "-rmc"]]', '[["-i", index, "-rmc"], ["-i", index, "-rgc"]]'),
    ("power_policy", 'not in setting["named"]', 'in setting["named"]'),
    ("power_policy", '".." in setting["path"].split("/")', '".." in setting["path"]'),
]  # fmt: skip
