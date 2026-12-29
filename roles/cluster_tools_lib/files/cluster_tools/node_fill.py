"""node_fill: have Slurm fill the fullest GPU node first, so whole nodes stay free.

    node-fill [--dry-run]    one look: set each node's Weight where it is not right

Slurm gives a job the nodes of the lowest Weight that hold it (slurm.conf(5)). Among nodes of
one Weight it has a best fit by free CPUs, but a GPU job's view of each node is first cut to
the CPUs that job needs (Slurm 26.11.1 src/plugins/topology/common/eval_nodes.c), so all look
alike and the first by name is taken, however full the others are: jobs of one GPU open one
node after another, and one of four or eight waits while as many GPUs are free in pieces.

scontrol(1) lets a Weight change while Slurm runs, for the next allocations. So each look
gives every node

    its Weight in slurm.conf * (the most GPUs of any node + 1) + its free GPUs

Only the nodes whose Weight changes are written, so a quiet cluster gets no update. The
site's Weight still orders the kinds of nodes; within one of them the node with the
fewest free GPUs that holds a job comes first, which is best fit. A normal restart of
slurmctld or `scontrol reconfigure` puts slurm.conf's back, which the next look sees. Without
this program Slurm goes by the last ones, then by slurm.conf's.

Measured by replaying three weeks of a cluster's jobs twenty times (2026-12-29): the time in
which four GPUs were free but no four of one node fell by a quarter to a third against a fixed
order of the nodes, the same as an exact best fit at every start.
"""

import re
import sys

from . import slurm
from .cli import run_main
from .exits import OK
from .gres_topology import SLURM_DIR, slurm_conf


def base_weights(text):
    """{node: its Weight} of the slurm.conf TEXT, 1 where it says none."""
    out, default = {}, 1
    for line in text.replace("\\\n", " ").splitlines():
        found = re.match(r"\s*NodeName=(\S+)", line, re.IGNORECASE)
        if not found:
            continue
        weight = re.search(r"\sWeight=(\d+)", line.split("#")[0], re.IGNORECASE)
        weight = int(weight[1]) if weight else default
        if found[1].upper() == "DEFAULT":
            default = weight
        else:
            out.update(dict.fromkeys(slurm.hostnames(found[1]), weight))
    return out


def read_nodes(text):
    """{node: (its Weight now, its GPUs, those held)} of `scontrol -o show nodes`."""
    out = {}
    for line in text.splitlines():
        fields = dict(f.split("=", 1) for f in line.split() if "=" in f)
        if fields.get("NodeName") and fields.get("Weight", "").isdigit():
            gpus = [int(slurm.tres_str(fields.get(k)).get("gres/gpu") or 0) for k in ("CfgTRES", "AllocTRES")]
            out[fields["NodeName"]] = (int(fields["Weight"]), *gpus)
    return out


def wanted(nodes, base):
    """{node: the Weight it should have} of NODES (read_nodes), by BASE (base_weights)."""
    step = max((gpus for _, gpus, _ in nodes.values()), default=0) + 1
    return {n: base.get(n, 1) * step + max(gpus - held, 0) for n, (_, gpus, held) in nodes.items()}


def changes(nodes, base):
    """{Weight: the nodes to give it} of those that have another."""
    out = {}
    for name, weight in wanted(nodes, base).items():
        if weight != nodes[name][0]:
            out.setdefault(weight, []).append(name)
    return out


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]

    def body():
        with open(slurm_conf(SLURM_DIR), encoding="utf-8") as f:
            base = base_weights(f.read())
        nodes = read_nodes(slurm.run("scontrol", "-o", "show", "nodes"))
        for weight, names in changes(nodes, base).items():
            if "--dry-run" in args:
                print(f"node-fill: would give {','.join(names)} Weight {weight}")
            else:
                slurm.run("scontrol", "update", f"NodeName={','.join(names)}", f"Weight={weight}")
        return OK

    return run_main("node-fill", body)


if __name__ == "__main__":
    sys.exit(main())
