"""nfsd-usage: what this NFS server does for each client and person, by export, measured
in nfsd itself.

    nfsd-usage CONFIG.json            run the probe, write the textfile every print, until stopped
    nfsd-usage CONFIG.json --once N   run it N seconds and print the parsed totals as JSON

It runs bpftrace on the role's program (roles/nfsd_usage files/nfsd-usage.bt), which
counts, in the kernel, per client address, uid and the device of the file served, each
NFS request and its time in an nfsd thread, the bytes and calls of reads and writes and
the COMMITs, and prints the totals every 30 seconds. Node_exporter textfile series,
{client_host, user, mountpoint}:

  nfsd_usage_requests_total, nfsd_usage_service_seconds_total
      Every NFS request (metadata ones included) and its time in an nfsd thread, from
      the request's arrival in the thread to its reply.
  nfsd_usage_read_bytes_total, nfsd_usage_reads_total,
  nfsd_usage_written_bytes_total, nfsd_usage_writes_total, nfsd_usage_commits_total
      What nfsd read and wrote for READ and WRITE operations, and the COMMITs: the same
      quantities a client's mountstats counts for its whole node, here per person.

client_host is the inventory's name of the client address (CONFIG clients: {address:
host}), the address itself where it is not there (counted by nfsd_usage_unknown_clients);
user the uid's login (the uid while none is found, looked up again at every print);
mountpoint the measured mount (CONFIG mounts) whose filesystem the file is on, "" for any other and for a request that touched no
file. A uid is the one the client sent (AUTH_SYS), before any squashing. The totals start
from 0 whenever the program starts (a counter reset to Prometheus).

And nfsd_usage_up (1 while the program prints), nfsd_usage_last_success_timestamp_seconds.
When the program stops printing (stall_seconds) or exits, this exits non-zero (its unit
restarts it) and the textfile is removed: no series is better than a frozen one, which
would read as nobody doing anything. Python 3.9 or newer, standard library only.
"""

import json
import os
import pwd
import re
import signal
import socket
import struct
import sys
import time
from collections import defaultdict

from . import config, proc
from .cleanup import unescape_mount
from .cli import run_main
from .files import write_textfile
from .prom import label_value as label

CONFIG_KEYS = {"bpftrace": str, "program": str, "textfile": str, "clients": dict, "mounts": list}
CONFIG_OPTIONAL = {"stall_seconds": int, "mountinfo": str}
# The program's maps, in the order it prints them, and the series each becomes.
MAPS = {
    "requests": ("nfsd_usage_requests_total", "NFS requests nfsd answered.", 1),
    "service_ns": ("nfsd_usage_service_seconds_total", "Time nfsd threads spent on the requests.", 1e-9),
    "read_bytes": ("nfsd_usage_read_bytes_total", "Bytes nfsd read for READ operations.", 1),
    "reads": ("nfsd_usage_reads_total", "READ operations nfsd served.", 1),
    "written_bytes": ("nfsd_usage_written_bytes_total", "Bytes nfsd wrote for WRITE operations.", 1),
    "writes": ("nfsd_usage_writes_total", "WRITE operations nfsd served.", 1),
    "commits": ("nfsd_usage_commits_total", "COMMIT operations nfsd served.", 1),
}
END = re.compile(r"^nfsd-usage end \d+$")
ROW = re.compile(r"^@(\w+)\[(\d+), (\d+), (\d+)\]: (\d+)$")
# The program prints every 30 seconds; three missed prints and it is stuck.
STALL = 90


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if not all(isinstance(m, str) and m.startswith("/") for m in cfg["mounts"]):
        raise config.ConfigError(f"{path}: mounts are the measured mounts' paths")
    if not all(isinstance(h, str) and h for h in cfg["clients"].values()):
        raise config.ConfigError(f"{path}: clients maps each address to a host name")
    if cfg.get("stall_seconds", STALL) < 1:
        raise config.ConfigError(f"{path}: stall_seconds must be 1 or more")
    return cfg


def address(value):
    """The dotted IPv4 address of the program's key (the address's bytes in memory order,
    read as a little-endian u32), "" for 0 (not IPv4)."""
    return socket.inet_ntoa(struct.pack("<I", value)) if value else ""


def kernel_device(value):
    """ "MAJ:MIN" of a kernel dev_t (super_block s_dev: MAJOR in the bits above 20)."""
    return f"{value >> 20}:{value & 0xFFFFF}"


def devices(mounts, mountinfo="/proc/self/mountinfo"):
    """{"MAJ:MIN": mount} of each of MOUNTS that is a mount point here."""
    out = {}
    try:
        with open(mountinfo) as f:
            for line in f:
                fields = line.split()
                if len(fields) > 4 and (point := unescape_mount(fields[4])) in mounts:
                    out[fields[2]] = point
    except OSError:
        pass
    return out


def user_of(uid, cache):
    """UID's login, kept in CACHE once found; the uid as text while none is found, asked
    again at the next print: a failed lookup is no answer to keep (sssd not up yet at
    boot left every directory user a bare number until the program restarted)."""
    if uid not in cache:
        try:
            cache[uid] = pwd.getpwuid(uid).pw_name
        except KeyError:
            return str(uid)
    return cache[uid]


def parse(lines):
    """{map: {(address, uid, device): value}} of one print of the program (its lines up to
    the end marker)."""
    out = defaultdict(dict)
    for line in lines:
        m = ROW.match(line.strip())
        if m and m[1] in MAPS:
            out[m[1]][(int(m[2]), int(m[3]), int(m[4]))] = int(m[5])
    return out


def series(maps, clients, devs, users=None):
    """{map: {(client_host, user, mountpoint): value}}: MAPS by the labels the series
    carry, summed where several keys fall on one (the other devices, ""), and the
    addresses that are no inventory host."""
    users = {} if users is None else users
    out, unknown = defaultdict(lambda: defaultdict(int)), set()
    for name, rows in maps.items():
        for (addr, uid, dev), value in rows.items():
            ip = address(addr)
            host = clients.get(ip)
            if host is None:
                unknown.add(ip)
                host = ip or "unknown"
            out[name][(host, user_of(uid, users), devs.get(kernel_device(dev), ""))] += value
    return out, unknown


def textfile(rows, unknown, now):
    out = []
    for name, (metric, text, scale) in MAPS.items():
        out += [f"# HELP {metric} {text}", f"# TYPE {metric} counter"]
        for (host, user, mount), value in sorted(rows.get(name, {}).items()):
            out.append(f'{metric}{{client_host="{label(host)}",user="{label(user)}",mountpoint="{label(mount)}"}} '
                       f"{value * scale:.9g}")  # fmt: skip
    out += ["# HELP nfsd_usage_unknown_clients Client addresses no inventory host has.",
            "# TYPE nfsd_usage_unknown_clients gauge", f"nfsd_usage_unknown_clients {len(unknown)}",
            "# HELP nfsd_usage_up Whether the nfsd probe prints.", "# TYPE nfsd_usage_up gauge", "nfsd_usage_up 1",
            "# HELP nfsd_usage_last_success_timestamp_seconds When nfsd-usage last wrote its counts.",
            "# TYPE nfsd_usage_last_success_timestamp_seconds gauge",
            f"nfsd_usage_last_success_timestamp_seconds {int(now)}"]  # fmt: skip
    return "\n".join(out) + "\n"


def prints(lines):
    """Each print of the program (its LINES up to an end marker) as it comes."""
    block = []
    for line in lines:
        if END.match(line.strip()):
            yield block
            block = []
        else:
            block.append(line)


def remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def run(cfg, once=None):
    """Run the program and write its counts at every print; ONCE: for that many seconds,
    and print the last counts as JSON instead (the first run's probe)."""
    devs = devices(cfg["mounts"], cfg.get("mountinfo", "/proc/self/mountinfo"))
    users, rows, unknown = {}, {}, set()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    started = time.time()
    argv = [cfg["bpftrace"], "-q", "-B", "line", cfg["program"]]
    try:
        with proc.stream(argv, silence=cfg.get("stall_seconds", STALL)) as (child, lines):
            for block in prints(lines):
                rows, unknown = series(parse(block), cfg["clients"], devs, users)
                if once is None:
                    write_textfile(cfg["textfile"], textfile(rows, unknown, time.time()))
                elif time.time() - started >= once:
                    break
            else:
                print(f"nfsd-usage: bpftrace {proc.ending(child)}", file=sys.stderr)
                return 1
    except proc.TimeoutExpired as e:
        print(f"nfsd-usage: bpftrace printed nothing for {e.timeout} s: stopped", file=sys.stderr)
        return 1
    finally:
        if once is None:
            remove(cfg["textfile"])
    report = {name: [{"client_host": h, "user": u, "mountpoint": m, "value": v} for (h, u, m), v in sorted(got.items())]
              for name, got in rows.items()}  # fmt: skip
    print(json.dumps({"devices": devs, "unknown_clients": sorted(unknown), "totals": report}, indent=1))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (1, 3) or (len(argv) == 3 and (argv[1] != "--once" or not argv[2].isdigit())):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[0])
    except config.ConfigError as e:
        print(f"nfsd-usage: {e}", file=sys.stderr)
        return 2
    return run_main("nfsd-usage", lambda: run(cfg, once=int(argv[2]) if len(argv) == 3 else None))


if __name__ == "__main__":
    sys.exit(main())
