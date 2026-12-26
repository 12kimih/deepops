"""bmc_reachability: whether each host's BMC answers on the BMC network, for node_exporter.

A BMC whose cable is out, whose port is down or whose LAN stack hangs is otherwise found
only when someone needs it (a power cycle of a hung node). This sends each BMC address an
RMCP presence ping, as ipmitool does before a session (src/plugins/lanplus/lanplus.c,
ipmiv2_lan_ping and ipmi_handle_pong: UDP port 623, RMCP version 0x06, sequence 0xff, class
0x06 ASF; ASF IANA 0x000011be, type 0x80 ping with a tag; the pong is type 0x40 with the
same tag). It needs no credentials and no privilege, and only the BMC itself answers it.
As ipmitool, it does not read the pong's IANA number: some firmware sends it in the other
byte order (be110000), and two healthy BMCs counted as silent for it (2026-12-08).

  bmc_reachability_up{target,address}            1 when a pong came back, 0 when none did
  bmc_reachability_last_success_timestamp_seconds

`target` is the inventory host whose BMC it is. An address is IPv4 or IPv6, each pinged
from a socket of its own family (getaddrinfo). Python 3.9 or newer, standard library only.

`bmc-reachability CONFIG PATH` writes PATH atomically.
"""

import ipaddress
import select
import socket
import struct
import sys
import time

from . import config
from .cli import run_main
from .exits import CANNOT_RUN
from .files import write_atomic
from .prom import series

NUMBER = (int, float)
CONFIG_KEYS = {"targets": dict}
CONFIG_OPTIONAL = {"timeout_seconds": NUMBER, "attempts": int}
RMCP_PORT = 623
ASF_IANA = 0x000011BE
PING, PONG = 0x80, 0x40


def load_config(path):
    """The config the role writes: {host: BMC address} and, optionally, how long to wait for
    each round of pongs and how many rounds to send."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    for host, address in cfg["targets"].items():
        try:
            # Text alone: ip_address() takes a number too, and true as 0.0.0.1.
            ipaddress.ip_address(address if isinstance(address, str) else "")
        except ValueError:
            raise config.ConfigError(f"{path}: targets: {host}: {address!r} is not an address") from None
    if cfg.get("timeout_seconds", 1) <= 0 or cfg.get("attempts", 3) < 1:
        raise config.ConfigError(f"{path}: timeout_seconds must be above 0 and attempts at least 1")
    return cfg


def ping_packet(tag):
    """An RMCP presence ping: RMCP header (version, reserved, sequence, class), then the ASF
    header (IANA, type, tag, reserved, data length 0)."""
    return struct.pack(">BBBBIBBBB", 0x06, 0x00, 0xFF, 0x06, ASF_IANA, PING, tag, 0x00, 0x00)


def pong_tag(data):
    """The tag of an RMCP presence pong, or None for any other packet."""
    if len(data) < 12:
        return None
    ver, _res, _seq, cls, _iana, kind, tag = struct.unpack(">BBBBIBB", data[:10])
    if ver != 0x06 or cls != 0x06 or kind != PONG:
        return None
    return tag


def destination(address, port):
    """(family, sockaddr) of ADDRESS (a literal, v4 or v6) at PORT, as getaddrinfo gives it:
    an IPv6 BMC needs an AF_INET6 socket and its own sockaddr; None when it has none."""
    try:
        found = socket.getaddrinfo(address, port, type=socket.SOCK_DGRAM, flags=socket.AI_NUMERICHOST)
    except (socket.gaierror, UnicodeError):
        return None
    family, _type, _proto, _name, sockaddr = found[0]
    return family, sockaddr


def probe(targets, timeout=1.0, attempts=3, port=RMCP_PORT, clock=time.monotonic):
    """{host: answered} for {host: address}: a ping to each one not yet answered, each round,
    and the pongs gathered for TIMEOUT seconds after it, from one socket per address family."""
    hosts = sorted(targets)
    tags = {host: i % 256 for i, host in enumerate(hosts)}
    answered = dict.fromkeys(hosts, False)
    places = {h: d for h in hosts if (d := destination(targets[h], port)) is not None}
    socks = {}
    try:
        for family in sorted({family for family, _ in places.values()}):
            try:
                socks[family] = socket.socket(family, socket.SOCK_DGRAM)
            except OSError:
                pass  # no such stack here (IPv6 off): those BMCs stay unanswered
        # Who a pong is from: the source address recvfrom reports, as getaddrinfo wrote it.
        sources = {(family, sockaddr[0]): h for h, (family, sockaddr) in places.items()}
        for _ in range(attempts):
            waiting = [h for h in hosts if not answered[h] and h in places and places[h][0] in socks]
            if not waiting:
                break
            for host in waiting:
                family, sockaddr = places[host]
                try:
                    socks[family].sendto(ping_packet(tags[host]), sockaddr)
                except OSError:
                    pass  # no route now: unanswered
            end = clock() + timeout
            while not all(answered.values()):
                left = end - clock()
                ready = select.select(list(socks.values()), [], [], left)[0] if left > 0 else []
                if not ready:
                    break
                for sock in ready:
                    data, source = sock.recvfrom(512)
                    host = sources.get((sock.family, source[0]))
                    if host is not None and tags[host] == pong_tag(data):
                        answered[host] = True
    finally:
        for sock in socks.values():
            sock.close()
    return answered


def textfile(targets, answered, now=None):
    lines = [
        "# HELP bmc_reachability_up Whether the BMC answered an RMCP presence ping.",
        "# TYPE bmc_reachability_up gauge",
    ]
    for host in sorted(targets):
        lines.append(
            series("bmc_reachability_up", {"target": host, "address": targets[host]}, int(answered[host]))
        )
    lines += [
        "# HELP bmc_reachability_last_success_timestamp_seconds When the BMCs were pinged.",
        "# TYPE bmc_reachability_last_success_timestamp_seconds gauge",
        series(
            "bmc_reachability_last_success_timestamp_seconds", {}, int(time.time() if now is None else now)
        ),
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or any(a.startswith("-") for a in argv):
        print("usage: bmc-reachability CONFIG.json PATH  (a node_exporter textfile)", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        targets = {h: str(a) for h, a in cfg["targets"].items()}
        answered = probe(targets, cfg.get("timeout_seconds", 1), cfg.get("attempts", 3))
        write_atomic(argv[1], textfile(targets, answered))

    return run_main("bmc-reachability", body)


if __name__ == "__main__":
    sys.exit(main())
