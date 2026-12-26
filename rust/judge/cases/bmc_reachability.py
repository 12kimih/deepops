"""bmc_reachability: BMCs that answer, are silent, or send something else, on a network of the
run's own."""

import struct

import world
from devices import broken_configs, config
from judge import NOW, Case

CONFIG = {"targets": {"node-a": "127.0.0.1"}, "timeout_seconds": 0.4, "attempts": 2}


def pong(tag, iana=0x000011BE, kind=0x40, version=0x06, message=0x06, more=16):
    """A presence pong as a BMC sends it (ipmitool lanplus.c, ipmi_handle_pong), in hexadecimal."""
    return (
        struct.pack(">BBBBIBBBB", version, 0, 0xFF, message, iana, kind, tag, 0, 0x10) + bytes(more)
    ).hex()


def cases():
    out = []

    def plain(name, args, files, udp=None, **kw):
        spec = {"udp": udp or {}, "addresses": ["192.0.2.7/24"]}
        out.append(
            Case(
                name,
                "bmc_reachability",
                args,
                kw.pop("env", {}),
                world.files(spec, **files),
                through=world.THROUGH,
                fakes="",
                **kw,
            )
        )

    def add(name, targets, udp, **keys):
        plain(name, ("config.json", "bmc.prom"), config(**{**CONFIG, "targets": targets, **keys}), udp)

    here = {"127.0.0.1:623": [pong(0)]}
    for args in (
        (),
        ("config.json",),
        ("config.json", "bmc.prom", "x"),
        ("-h",),
        ("config.json", "-x"),
        ("--config", "bmc.prom"),
    ):
        plain(f"arguments {args}", args, config(**CONFIG), here)
    broken_configs(lambda name, args, files: plain(name, args, files, here), ("config.json", "bmc.prom"), CONFIG, {
        "no attempts": {"attempts": 0}, "a timeout of 0": {"timeout_seconds": 0}, "a timeout below 0": {"timeout_seconds": -0.5}, "attempts of a fraction": {"attempts": 1.5},
        **{f"an address of {a!r}": {"targets": {"node-a": "127.0.0.1", "n가": a}} for a in ("", "bmc-1", "127.0.0.256", "127.0.0", "127.0.0.01", " 127.0.0.1", "::g", "127.0.0.1/8", "1:2:3", "::1::", None, [], {}, 1.5, -1, "0x7f.0.0.1", "it's",
                                                                                               "1::2:3:4:5:6:7:8", "::ffff:1.2.3.4.5", "12345::", "fe80::1%", 2**128)},
    }, written=())  # fmt: skip
    plain("defaults", ("config.json", "bmc.prom"), config(targets={"node-a": "127.0.0.1"}), here)
    plain("an unwritable textfile", ("config.json", "none/bmc.prom"), config(**CONFIG), here)
    plain(
        "another clock", ("config.json", "bmc.prom"), config(**CONFIG), here, env={"JUDGE_NOW": str(NOW * 2)}
    )
    add("no targets", {}, {})
    several = {"node-b": "127.0.0.2", "node-a": "127.0.0.1", "node-c": "127.0.0.3", "김": "127.0.0.4"}
    add(
        "several, one silent",
        several,
        {
            "127.0.0.1:623": [pong(0)],
            "127.0.0.2:623": [pong(1)],
            "127.0.0.3:623": [""],
            "127.0.0.4:623": [pong(3)],
        },
    )
    add("several, none listening", several, {})
    add("one that answers the second ping", {"node-a": "127.0.0.1"}, {"127.0.0.1:623": ["", pong(0)]})
    add(
        "one that answers the third ping of two",
        {"node-a": "127.0.0.1"},
        {"127.0.0.1:623": ["", "", pong(0)]},
    )
    for name, said in {
        "the ping itself": "echo", "another tag": pong(9), "the other byte order": pong(0, iana=0xBE110000), "another type": pong(0, kind=0x80), "another version": pong(0, version=5), "another class": pong(0, message=7), "no more than it must": pong(0, more=0),
        "one byte short": pong(0)[:22], "one byte": "06", "much more": pong(0, more=900), "an older one": "0600ff06be11000040000010be110000000000008100000000000000",
    }.items():  # fmt: skip
        add(f"answered with {name}", {"node-a": "127.0.0.1"}, {"127.0.0.1:623": [said]})
        add(
            f"answered with {name}, then rightly", {"node-a": "127.0.0.1"}, {"127.0.0.1:623": [said, pong(0)]}
        )
    add(
        "over IPv6",
        {"node-a": "::1", "node-b": "127.0.0.1"},
        {"::1:623": [pong(0)], "127.0.0.1:623": [pong(1)]},
    )
    add("IPv6 written long", {"node-a": "0:0:0:0:0:0:0:1"}, {"::1:623": [pong(0)]})
    add("IPv4 in IPv6", {"node-a": "::ffff:127.0.0.1"}, {"127.0.0.1:623": [pong(0)]})
    add(
        "no route",
        {"node-a": "198.51.100.1", "node-b": "2001:db8::1", "node-c": "127.0.0.1"},
        {"127.0.0.1:623": [pong(2)]},
    )
    add("on the network beside", {"node-a": "192.0.2.7"}, {"192.0.2.7:623": [pong(0)]})
    add(
        "one address of two hosts",
        {"node-a": "127.0.0.1", "node-b": "127.0.0.1"},
        {"127.0.0.1:623": [pong(0), pong(1)]},
    )
    add(
        "an address as a number",
        {"node-a": 2130706433, "node-b": True, "node-c": 0},
        {"127.0.0.1:623": [pong(0)]},
    )
    many = {f"n{i:03}": f"127.0.{i // 250}.{i % 250 + 1}" for i in range(300)}
    add(
        "three hundred, their tags twice",
        many,
        {f"{a}:623": [pong(i % 256)] for i, a in enumerate(many.values()) if i % 7},
    )
    quoted = {'a"b\\c\nd': "127.0.0.1"}
    add("a name of quotes", quoted, {"127.0.0.1:623": [pong(0)]})
    return out


BREAKS = [
    ('bmc_reachability', 'address if isinstance(address, str) else ""', 'address'),
    ("bmc_reachability", "PING, PONG = 0x80, 0x40", "PING, PONG = 0x80, 0x80"),
    ("bmc_reachability", "if len(data) < 12:", "if len(data) < 13:"),
    ("bmc_reachability", "if ver != 0x06 or cls != 0x06 or kind != PONG:", "if cls != 0x06 or kind != PONG:"),
    ("bmc_reachability", "i % 256", "i % 100"),
    ("bmc_reachability", "if host is not None and tags[host] == pong_tag(data):", "if host is not None:"),
    ("bmc_reachability", "for _ in range(attempts):", "for _ in range(1):"),
    ("bmc_reachability", 'cfg.get("timeout_seconds", 1) <= 0', 'cfg.get("timeout_seconds", 1) < 0'),
    ("bmc_reachability", "for host in sorted(targets):", "for host in targets:"),
    ("bmc_reachability", "ASF_IANA = 0x000011BE", "ASF_IANA = 0xBE110000"),
    ("bmc_reachability", "sources = {(family, sockaddr[0]): h", "sources = {(family, targets[h]): h"),
    ("bmc_reachability", "waiting = [h for h in hosts if not answered[h] and", "waiting = [h for h in hosts if"),
]  # fmt: skip
