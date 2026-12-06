"""bmc_reachability: whether each host's BMC answers on the BMC network, for node_exporter.

A BMC whose cable is out, whose port is down or whose LAN stack hangs is otherwise found
only when someone needs it (a power cycle of a hung node). This sends each BMC address an
RMCP presence ping, as ipmitool does before a session (src/plugins/lanplus/lanplus.c,
ipmiv2_lan_ping and ipmi_handle_pong: UDP port 623, RMCP version 0x06, sequence 0xff, class
0x06 ASF; ASF IANA 0x000011be, type 0x80 ping with a tag; the pong is type 0x40 with the
same tag). It needs no credentials and no privilege, and only the BMC itself answers it.

  bmc_reachability_up{target,address}            1 when a pong came back, 0 when none did
  bmc_reachability_last_success_timestamp_seconds

`target` is the inventory host whose BMC it is. Python 3.9 or newer, standard library only.

`bmc-reachability CONFIG PATH` writes PATH atomically; PATH "-" writes to standard output
(the unit runs it unprivileged and lets systemd hold the file).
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
            ipaddress.ip_address(address)
        except (TypeError, ValueError):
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
    ver, _res, _seq, cls, iana, kind, tag = struct.unpack(">BBBBIBB", data[:10])
    if ver != 0x06 or cls != 0x06 or iana != ASF_IANA or kind != PONG:
        return None
    return tag


def probe(targets, timeout=1.0, attempts=3, port=RMCP_PORT, sock=None, clock=time.monotonic):
    """{host: answered} for {host: address}: a ping to each one not yet answered, each round,
    and the pongs gathered for TIMEOUT seconds after it."""
    own = sock is None
    if own:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    hosts = sorted(targets)
    tags = {host: i % 256 for i, host in enumerate(hosts)}
    answered = dict.fromkeys(hosts, False)
    try:
        for _ in range(attempts):
            waiting = [h for h in hosts if not answered[h]]
            if not waiting:
                break
            for host in waiting:
                try:
                    sock.sendto(ping_packet(tags[host]), (targets[host], port))
                except OSError:
                    pass  # no route now: unanswered
            end = clock() + timeout
            while not all(answered.values()):
                left = end - clock()
                if left <= 0 or not select.select([sock], [], [], left)[0]:
                    break
                data, (source, _port) = sock.recvfrom(512)
                tag = pong_tag(data)
                for host in hosts:
                    if targets[host] == source and tags[host] == tag:
                        answered[host] = True
    finally:
        if own:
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
    if len(argv) != 2 or argv[0].startswith("-"):
        print("usage: bmc-reachability CONFIG.json PATH|-  (a node_exporter textfile)", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        targets = {h: str(a) for h, a in cfg["targets"].items()}
        answered = probe(targets, cfg.get("timeout_seconds", 1), cfg.get("attempts", 3))
        text = textfile(targets, answered)
        if argv[1] == "-":
            sys.stdout.write(text)
        else:
            write_atomic(argv[1], text)

    return run_main("bmc-reachability", body)


if __name__ == "__main__":
    sys.exit(main())
