"""gres_topology: whether a node's gres.conf lines give each GPU the cores of its own socket.

    gres-topology check [--conf FILE] [--node NAME] [--slurm-dir DIR]
                                                      the node's lines in gres.conf (FILE
                                                      -: on stdin, as a deploy gives the
                                                      one it will write)
    gres-topology lines [--type TYPE]                 the lines this node's GPUs measure
                                                      to, as host_vars slurm_gres YAML

A site writes each node's gres.conf lines by hand (slurm_gres, roles/slurm): File, the
GPUs' device files, and Cores, the cores Slurm binds a job using them to. Under
AutoDetect a line may leave Cores out (Slurm then takes each device's from the detection,
and it is not judged here); one that gives them is judged as any. A line whose
Cores are not its GPUs' socket's binds jobs across the socket link, and nothing said so;
a GPU that comes back under another device minor after a reboot moves the same way. So
the deploy (roles/slurm gres-check) refuses such a line before it is written, and the
node's health check (roles/nhc check_gres_topology) drains the node when the hardware
no longer matches it, at boot and periodically.

Each GPU is measured from the kernel alone: its device minor from the driver
(/proc/driver/nvidia/gpus/BUS/information, "Device Minor"), its socket from the CPUs
local to its PCI device (/sys/bus/pci/devices/BUS/local_cpulist) and theirs
(topology/physical_package_id). Slurm numbers cores the way hwloc orders them: socket by
socket, within one by the first CPU of each core (its hyperthreads share the core). A
line's Cores must be exactly its GPUs' socket's cores, and its GPUs on one socket. A
device the line names that the driver does not show is not judged here (the GPU count
check is that); with no NVIDIA driver loaded there is nothing to judge.

The gres.conf judged is the one beside the slurm.conf Slurm's own commands read, found
as they find it (configless_slurm.html): the file SLURM_CONF names, else the built-in
directory (--slurm-dir, the build's sysconfdir), else the copy slurmd fetched on a
configless node (/run/slurm/conf).

check exits 0 when every line holds, 1 naming each line that does not, 2 when it cannot
read the lines. Python 3.9 or newer, standard library only.
"""

import argparse
import json
import os
import re
import socket
import sys

from .exits import AT_RISK, CANNOT_RUN, OK
from .slurm import hostnames

SYS = "/sys"
PROC = "/proc"
SLURM_DIR = "/etc/slurm"
SLURMD_COPY = "/run/slurm/conf"


def slurm_conf(slurm_dir, environ=os.environ):
    """The slurm.conf Slurm reads here: SLURM_CONF's, SLURM_DIR's, or slurmd's configless
    copy."""
    if environ.get("SLURM_CONF"):
        return environ["SLURM_CONF"]
    for d in (slurm_dir, SLURMD_COPY):
        if os.path.exists(os.path.join(d, "slurm.conf")):
            return os.path.join(d, "slurm.conf")
    return os.path.join(slurm_dir, "slurm.conf")


def gres_conf(slurm_dir, environ=os.environ):
    """The gres.conf beside the slurm.conf Slurm reads here (slurm_conf)."""
    return os.path.join(os.path.dirname(slurm_conf(slurm_dir, environ)), "gres.conf")


def nvml_name(name):
    """A GPU's name as Slurm's AutoDetect compares it: NVML's, lower case, each space an
    underscore (gpu_common_underscorify_tolower)."""
    return str(name).strip().lower().replace(" ", "_")


def autodetect_type(name, types):
    """The one of TYPES (gres.conf Types) Slurm's AutoDetect gives the GPU NVML names NAME:
    the longest that is, case aside, part of nvml_name(NAME) (gres_gpu.c
    _normalize_sys_gres_types), "" where none is: Slurm ignores such a GPU."""
    found = nvml_name(name)
    return max((t for t in types if t and t.lower() in found), key=len, default="")


def ranges(text):
    """The integers of a list such as "0-3,8,10-11" (cpulist(7), Slurm's Cores)."""
    out = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        first, _, last = part.partition("-")
        out += range(int(first), int(last or first) + 1)
    return out


def files(text):
    """The device files of a gres.conf File: /dev/nvidia0, /dev/nvidia[0-3,5]."""
    out = []
    for path in re.split(r",(?![^\[]*\])", str(text)):
        match = re.fullmatch(r"(.*?)\[([0-9,\-]+)\](.*)", path.strip())
        if match:
            out += [f"{match[1]}{n}{match[3]}" for n in ranges(match[2])]
        elif path.strip():
            out.append(path.strip())
    return out


def compact(numbers):
    """The shortest list form of NUMBERS: 0-47 or 0-23,48-71."""
    numbers, parts = sorted(set(numbers)), []
    for n in numbers:
        if parts and n == parts[-1][1] + 1:
            parts[-1][1] = n
        else:
            parts.append([n, n])
    return ",".join(f"{a}" if a == b else f"{a}-{b}" for a, b in parts)


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def cores(sys_root=SYS):
    """{socket: [Slurm core indices]}, sockets ranked by package id, and {cpu: socket}."""
    base = os.path.join(sys_root, "devices/system/cpu")
    first = {}  # (package, first CPU of the core)
    package_of = {}
    for name in os.listdir(base):
        if not re.fullmatch(r"cpu\d+", name):
            continue
        topo = os.path.join(base, name, "topology")
        if not os.path.isdir(topo):
            continue  # offline
        cpu = int(name[3:])
        package = int(_read(os.path.join(topo, "physical_package_id")))
        package_of[cpu] = package
        first[(package, min(ranges(_read(os.path.join(topo, "thread_siblings_list")))))] = None
    rank = {p: i for i, p in enumerate(sorted(set(package_of.values())))}
    out, index = {}, 0
    for package, _ in sorted(first, key=lambda k: (rank[k[0]], k[1])):
        out.setdefault(rank[package], []).append(index)
        index += 1
    return out, {cpu: rank[p] for cpu, p in package_of.items()}


def gpus(sys_root=SYS, proc_root=PROC):
    """{"/dev/nvidiaN": socket} of every GPU the driver shows; {} with no driver."""
    top = os.path.join(proc_root, "driver/nvidia/gpus")
    if not os.path.isdir(top):
        return {}
    _, socket_of = cores(sys_root)
    out = {}
    for bus in sorted(os.listdir(top)):
        info = _read(os.path.join(top, bus, "information"))
        minor = re.search(r"(?m)^Device Minor:\s*(\d+)", info)
        local = ranges(_read(os.path.join(sys_root, "bus/pci/devices", bus.lower(), "local_cpulist")))
        sockets = {socket_of[c] for c in local if c in socket_of}
        if minor:
            out[f"/dev/nvidia{minor[1]}"] = sockets.pop() if len(sockets) == 1 else None
    return out


def _problem(line, measured, socket_cores):
    """What is wrong with LINE (judge), "" where nothing is; ValueError where a list of it
    is none."""
    seen = [f for f in files(line["File"]) if f in measured]
    if not seen:
        return ""
    sockets = {measured[f] for f in seen}
    if None in sockets or len(sockets) > 1:
        return f"File={line['File']}: its GPUs are not on one socket"
    want = compact(socket_cores.get(sockets.pop(), []))
    have = compact(ranges(line.get("Cores", ""))) if line.get("Cores") is not None else ""
    if have == want:
        return ""
    return f"File={line['File']} Cores={have or 'none'}: its socket's cores are {want}"


def judge(lines, measured, socket_cores, autodetect="off"):
    """The problems of LINES (gres.conf mappings) against MEASURED ({file: socket}) and
    SOCKET_CORES ({socket: [cores]}), one string each. Under AUTODETECT (the node's, other
    than off) a line without Cores is Slurm's to complete: it takes each device's cores
    from the detection (gres.conf(5) AutoDetect: "File (and Type, if set) is used to
    match a gres.conf record to the corresponding AutoDetect-found device. Once matched,
    if Cores ... is also specified, the specified value is used to sanity check"), so
    only a line that gives Cores is judged."""
    problems = []
    for line in lines:
        if str(line.get("Name", "gpu")) != "gpu" or "File" not in line:
            continue
        if autodetect != "off" and line.get("Cores") is None:
            continue
        try:
            problem = _problem(line, measured, socket_cores)
        except ValueError:
            problem = f"File={line['File']} Cores={line.get('Cores', 'none')}: not lists of numbers"
        problems += [problem] if problem else []
    return problems


def node_records(text, node):
    """NODE's records of gres.conf TEXT and the AutoDetect that applies to it: (lines,
    autodetect). Each line is a mapping of its keys as written, NodeName's host list
    expanded to find the node's; a line without NodeName is every node's. AutoDetect
    alone on a line is every node's, and a node's own replaces it (gres.conf(5)); "off"
    where none is set, lower case."""
    lines, common, own = [], "off", None
    for raw in str(text).splitlines():
        raw = raw.split("#", 1)[0].strip()
        if not raw:
            continue
        fields = dict(item.split("=", 1) for item in raw.split() if "=" in item)
        keys = {k.lower(): v for k, v in fields.items()}
        nodes = keys.get("nodename")
        if nodes is not None and node not in hostnames(nodes):
            continue
        if "autodetect" in keys:
            if nodes is None and len(keys) == 1:
                common = keys["autodetect"].lower()
                continue
            if nodes is not None:
                own = keys["autodetect"].lower()
        if "name" in keys:
            lines.append(fields)
    return lines, own if own is not None else common


def conf_records(path, node):
    """node_records of the gres.conf at PATH (- for standard input)."""
    with sys.stdin if path == "-" else open(path, encoding="utf-8") as f:
        return node_records(f.read(), node)


def measured_lines(measured, socket_cores, gres_type=None):
    """The slurm_gres lines MEASURED gives, one per socket with GPUs, by device minor."""
    by_socket = {}
    for path, sock in measured.items():
        by_socket.setdefault(sock, []).append(int(path.rsplit("nvidia", 1)[1]))
    out = []
    for sock in sorted(s for s in by_socket if s is not None):
        minors = compact(by_socket[sock])
        line = {"Name": "gpu"}
        if gres_type:
            line["Type"] = gres_type
        line["File"] = f"/dev/nvidia[{minors}]" if not minors.isdigit() else f"/dev/nvidia{minors}"
        line["Cores"] = compact(socket_cores[sock])
        out.append(line)
    return out


def main(argv=None, sys_root=SYS, proc_root=PROC):
    parser = argparse.ArgumentParser(prog="gres-topology", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    check = sub.add_parser("check")
    check.add_argument("--conf", help="default: beside the slurm.conf Slurm reads")
    check.add_argument("--slurm-dir", default=SLURM_DIR)
    check.add_argument("--node", default=socket.gethostname().split(".")[0])
    lines = sub.add_parser("lines")
    lines.add_argument("--type", dest="gres_type")
    args = parser.parse_args(argv)
    try:
        socket_cores, _ = cores(sys_root)
        measured = gpus(sys_root, proc_root)
        if args.action == "lines":
            for line in measured_lines(measured, socket_cores, args.gres_type):
                print(
                    "  - {"
                    + ", ".join(f"{k}: {json.dumps(v) if k == 'File' else v}" for k, v in line.items())
                    + "}"
                )
            return OK
        given, autodetect = conf_records(args.conf or gres_conf(args.slurm_dir), args.node)
    except (OSError, ValueError, KeyError) as e:
        print(f"gres-topology: {e}", file=sys.stderr)
        return CANNOT_RUN
    problems = judge(given, measured, socket_cores, autodetect)
    if problems:
        print("gres.conf Cores differ from the GPUs' sockets: " + "; ".join(problems))
        return AT_RISK
    return OK


if __name__ == "__main__":
    sys.exit(main())
