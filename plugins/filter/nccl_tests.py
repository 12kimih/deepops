"""nccl_tests_report: what the NCCL test job of playbooks/slurm-cluster/slurm-validation.yml
printed, read for its checks.

    {{ result.stdout_lines | nccl_tests_report }}

nodes      one entry per "# deepops: node" line of the job's probe step, by node: its
           RDMA ports (rdma_ports present, rdma_active of them active, rdma_gbps the
           active ports' summed rate in Gb/s as sysfs gives it) and nvlink_gbs, the
           smallest summed NVLink bandwidth of its GPUs in GB/s (nvidia-smi nvlink -s),
           0 without NVLink.
tests      one entry per test, in the order the job ran them, each closed by the
           "# Out of bounds values" line nccl-tests prints at its end: algbw and busbw,
           the out-of-place algorithm and bus bandwidths (GB/s) of its largest message
           size, None when it printed no result row.
net_found  the most network devices one NCCL process found ("NET/IB : Using [0]mlx5_0:1/IB
           [1]..."), 0 without a line.
net_used   the device numbers the connections between nodes went through ("via
           NET/IB/2/GDRDMA", "via NET/SPCX/2(5)/GDRDMA": device 2), sorted.

A result row of nccl-tests (src/common.cu) is: size, count, type, redop, root, then
time, algbw, busbw and #wrong out of place, then the same in place.
"""

import json
import re

NODE = re.compile(r"^# deepops: node (\S+) (\{.*\})\s*$")
ROW = re.compile(r"^\s*(\d+)\s+\d+\s+\S+\s+\S+\s+-?\d+\s+\S+\s+([\d.]+)\s+([\d.]+)\s")
FOUND = re.compile(r"NET/\S+ : Using ((?:\[\d+\]\S+\s*)+)")
USED = re.compile(r" via NET/[^/\s]+/(\d+)")


def nccl_tests_report(lines):
    nodes, tests, rows, found, used = {}, [], [], 0, set()
    for line in lines or []:
        node = NODE.match(line)
        if node:
            nodes[node.group(1)] = dict(json.loads(node.group(2)), host=node.group(1))
            continue
        if "Out of bounds values" in line:
            largest = max(rows) if rows else (None, None, None)
            tests.append({"algbw": largest[1], "busbw": largest[2]})
            rows = []
            continue
        row = ROW.match(line)
        if row:
            rows.append((int(row.group(1)), float(row.group(2)), float(row.group(3))))
            continue
        devices = FOUND.search(line)
        if devices:
            found = max(found, len(re.findall(r"\[\d+\]", devices.group(1))))
        used.update(int(n) for n in USED.findall(line))
    return {
        "nodes": [nodes[host] for host in sorted(nodes)],
        "tests": tests,
        "net_found": found,
        "net_used": sorted(used),
    }


class FilterModule:
    def filters(self):
        return {"nccl_tests_report": nccl_tests_report}
