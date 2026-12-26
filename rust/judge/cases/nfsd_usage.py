"""nfsd_usage: what the nfsd probe prints, by client, person and export, until it stops."""

import random
import socket
import struct

from devices import ENV, STOPPED, answers, broken_configs, config, probe
from judge import NOW, Case

HOME, DATA, OTHER, MANY = (8 << 20) | 17, 52, (259 << 20) | 1048575, (8 << 20) | 300
CLIENTS = {"192.0.2.1": "n1", "192.0.2.2": "n2", "192.0.2.3": "김"}
CONFIG = {
    "bpftrace": "bpftrace",
    "program": "nfsd-usage.bt",
    "textfile": "prom/nfsd.prom",
    "clients": CLIENTS,
    "mounts": ["/home", "/srv/data", "/srv/many"],
    "mountinfo": "mountinfo",
}
MOUNTINFO = "29 1 8:4 / / rw,relatime shared:1 - xfs /dev/sda4 rw\n60 29 8:17 / /home rw shared:30 - xfs /dev/sdb1 rw\n61 29 0:52 / /srv/data rw - gpfs data rw\n62 29 8:99 / /srv/other rw - xfs x rw\n63 29 8:300 / /srv/many rw - xfs y rw\n"
PASSWD = "root:x:0:0:root:/root:/bin/sh\nuser1:x:1001:1001::/:/bin/sh\n김철수:x:1003:1003::/:/bin/sh\n"
MAPS = ("requests", "service_ns", "read_bytes", "reads", "written_bytes", "writes", "commits")


def client(address):
    return struct.unpack("<I", socket.inet_aton(address))[0]


def rows(times=1, seed=None):
    r = random.Random(seed)
    keys = [
        (client("192.0.2.1"), 1001, HOME),
        (client("192.0.2.1"), 1001, 0),
        (client("192.0.2.1"), 1001, OTHER),
        (client("192.0.2.2"), 0, HOME),
        (client("192.0.2.3"), 1003, DATA),
        (client("192.0.2.3"), 1003, MANY),
        (client("198.51.100.9"), 4242, HOME),
        (0, 1001, HOME),
    ]
    lines = []
    for number, name in enumerate(MAPS):
        some = keys if seed is None else r.sample(keys, r.randint(0, len(keys)))
        lines += [
            f"@{name}[{a}, {uid}, {dev}]: {times * (r.randint(0, 10**14) if seed is not None else (number + 1) * (at + 3) * 1234567)}"
            for at, (a, uid, dev) in enumerate(some)
        ]
        lines.append("")
    return "\n".join(lines)


def cases():
    out = []

    def plain(name, args, files, script=None, once=False, **kw):
        script = script or probe(
            "nfsd-usage", [[(30, rows()), (30, rows(2))]], textfile="" if once else "prom/nfsd.prom"
        )
        files = {
            **answers(bpftrace=script),
            "mountinfo": MOUNTINFO,
            "passwd": PASSWD,
            "now": f"{NOW}\n",
            **files,
        }
        env = {**ENV, "JUDGE_NOW": "{dir}/now", **kw.pop("env", {})}
        out.append(
            Case(
                name,
                "nfsd_usage",
                args,
                env,
                files,
                fakes=kw.pop("fakes", "devices"),
                host=["?passwd\t{dir}/passwd"],
                **kw,
            )
        )

    def add(name, prints, end="exit 3", keys=None, files=None, **kw):
        given = {**config(**{**CONFIG, **(keys or {})}), **(files or {})}
        plain(name, ("config.json",), given, probe("nfsd-usage", [prints], end, "prom/nfsd.prom"), **kw)
        plain(
            f"{name}, once",
            ("config.json", "--once", "20"),
            given,
            probe("nfsd-usage", [prints], end),
            once=True,
            **kw,
        )

    add("its output closed, and running on", [(30, rows())], end="exec >&-; pause 1500")
    add("ended by a signal", [(30, rows())], end="kill -9 $$")
    for args in (
        (),
        ("config.json", "--once"),
        ("config.json", "--once", "x"),
        ("config.json", "--twice", "3"),
        ("config.json", "--once", "-1"),
        ("config.json", "x"),
        ("-h",),
        ("config.json", "--once", "3", "4"),
        ("config.json", "--once", ""),
    ):
        plain(f"arguments {args}", args, config(**CONFIG))
    needed = {k: v for k, v in CONFIG.items() if k != "mountinfo"}
    broken_configs(lambda name, args, files: plain(name, args, files, once=True), ("config.json", "--once", "0"), {k: v for k, v in needed.items() if k != "bpftrace"} | {"bpftrace": "bpftrace"}, {
        "a mount that is no path": {"mounts": ["home"]}, "a mount of a number": {"mounts": [1]}, "a client of nobody": {"clients": {"192.0.2.1": ""}}, "a client of a number": {"clients": {"192.0.2.1": 5}}, "a stall of a fraction": {"stall_seconds": 1.5},
    }, written=("bpftrace",))  # fmt: skip
    add("two prints", [(30, rows()), (30, rows(2))])
    add("stopped by the service manager", [(30, rows()), (30, rows(2))], STOPPED)
    add("silent for too long", [(30, rows())], "pause 1500", {"stall_seconds": 1})
    add("silent from the start", [], "pause 1500", {"stall_seconds": 1})
    add("a silence of nothing", [(30, rows())], keys={"stall_seconds": 0})
    spaced = {"mountinfo": MOUNTINFO + "64 29 8:17 / /srv/my\\040data rw - xfs z rw\n"}
    add("a mount with a space", [(30, rows())], keys={"mounts": ["/srv/my data"]}, files=spaced)
    add("no print at all", [])
    add("an end by itself with 0", [(30, rows())], "exit 0")
    add("killed", [(30, rows())], "kill -9 $$")
    add("words on standard error", [(30, rows())], "echo 'ERROR: 커널에 없음' >&2; exit 1")
    odd = "\n".join(
        [
            "Attaching 12 probes...",
            "@requests[1, 2]: 3",
            "@other[1, 2, 3]: 4",
            "@requests[1, 2, 3]: x",
            "@requests[1,2,3]: 4",
            f"  @requests[{client('192.0.2.1')}, 1001, {HOME}]: 5  ",
            "@requests[1, 2, 3]: 4 ",
            "nfsd-usage end",
            "nfsd-usage end x",
            "@reads[٣, 1001, 0]: 7",
            "",
            "@writes[5, 1001, 0]: 0",
        ]
    )
    add("odd lines", [(30, odd)])
    add("a print of nothing", [(30, ""), (30, rows())])
    add(
        "a print cut short", [(30, rows())], "echo '@requests[1, 0, 0]: 9'; printf 'nfsd-usage end 5'; exit 0"
    )
    add(
        "a row twice",
        [(30, f"@reads[{client('192.0.2.1')}, 0, {HOME}]: 1\n@reads[{client('192.0.2.1')}, 0, {HOME}]: 2")],
    )
    add(
        "large figures",
        [
            (
                30,
                "\n".join(
                    f"@{name}[0, 0, 0]: {n}"
                    for name, n in zip(MAPS, (2**63 - 1, 2**62, 10**15, 999999999, 9999999999, 1, 0))
                ),
            )
        ],
    )
    add("numbers past 32 bits", [(30, f"@requests[{2**32 - 1}, {2**32 - 2}, {2**32 - 1}]: 1")])
    add("no mount table", [(30, rows())], keys={"mountinfo": "none"})
    add(
        "odd mounts",
        [(30, rows())],
        files={"mountinfo": "\nx\n1 2 8:17 / /home\n1 2 0:52 / /home rw\n1 2 3 4 /srv/data x\n"},
    )
    add("no clients", [(30, rows())], keys={"clients": {}})
    add("a name of quotes", [(30, rows())], keys={"clients": {"192.0.2.1": 'a"b\\c\nd'}})
    add("no bpftrace", [(30, rows())], keys={"bpftrace": "/none/bpftrace"})
    add("a clock past the time asked", [(5, rows()), (15, rows(2)), (30, rows(3))])
    plain(
        "a textfile that cannot be",
        ("config.json",),
        config(**{**CONFIG, "textfile": "/proc/x.prom"}),
        probe("nfsd-usage", [[(30, rows())]], "pause 1500"),
        once=True,
    )
    plain(
        "a person known later",
        ("config.json",),
        config(**CONFIG),
        probe(
            "nfsd-usage",
            [
                [
                    (30, rows()),
                    (30, rows(2), "echo 'user42:x:4242:1::/:/bin/sh' >>passwd"),
                    (30, rows(3), "echo 'root:x:0:0::/:/x' >passwd"),
                ]
            ],
            STOPPED,
            "prom/nfsd.prom",
        ),
    )
    for seed in range(25):
        add(
            f"made up {seed}",
            [(30, rows(n + 1, seed + 1000 * n)) for n in range(random.Random(seed).randint(1, 3))],
            random.Random(seed).choice((STOPPED, "exit 1")),
        )
    return out


BREAKS = [
    ('nfsd_usage', 'unescape_mount(fields[4])', 'fields[4]'),
    ('nfsd_usage', 'cfg.get("stall_seconds", STALL) < 1', 'cfg.get("stall_seconds", STALL) < 0'),
    ("nfsd_usage", '"Time nfsd threads spent on the requests.", 1e-9', '"Time nfsd threads spent on the requests.", 1e-6'),
    ("nfsd_usage", 'struct.pack("<I", value)', 'struct.pack(">I", value)'),
    ("nfsd_usage", 'f"{value >> 20}:{value & 0xFFFFF}"', 'f"{value >> 20}:{value & 0xFF}"'),
    ("nfsd_usage", "unescape_mount(fields[4])) in mounts", "unescape_mount(fields[4])) in mounts and '0:' not in fields[2]"),
    ("nfsd_usage", "            return str(uid)", "            cache[uid] = str(uid)"),
    ("nfsd_usage", ":.9g}", ":.6g}"),
    ("nfsd_usage", "host = ip or \"unknown\"", "host = ip"),
    ("nfsd_usage", "] += value", "] = value"),
    ("nfsd_usage", "            remove(cfg[\"textfile\"])", "            pass"),
    ("nfsd_usage", "lambda *_: sys.exit(0)", "lambda *_: sys.exit(1)"),
    ("nfsd_usage", "elif time.time() - started >= once:", "elif time.time() - started > 2 * once:"),
    ("nfsd_usage", 'silence=cfg.get("stall_seconds", STALL)', "silence=STALL if once else 2"),
    ("proc", 'signal.SIGTERM)\n            except', 'signal.SIGKILL)\n            except'),
]  # fmt: skip
