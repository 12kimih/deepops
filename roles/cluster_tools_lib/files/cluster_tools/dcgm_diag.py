"""dcgm_diag: NVIDIA's DCGM diagnostics on every GPU of a host, one run per GPU model.

    dcgm-diag [--host HOST] -r LEVEL [-j]

`dcgmi diag` runs on one homogeneous group of GPUs only ("Diagnostic can only be
performed on a homogeneous group of GPUs"): on a host with two models, a run over all
of them stops before any test. This reads the host engine's GPUs (dcgmi discovery -l),
groups them by model and runs `dcgmi diag -r LEVEL -i <their IDs>` for each group, one
after another, with the same arguments. Each run's output is printed under a line
naming its model and GPUs; with -j, one JSON object holds each run's (groups: [{name,
gpus, exit, result}]), result the run's own JSON (or its text when it wrote none). The
exit status is the first failed run's, 0 when every run passed. Without a group (no GPU
found, the host engine unreachable) it fails with discovery's own output.

From level 3 on, the power test's target is given: one watt under the lowest enforced
limit among the model's GPUs. DCGM's guide names that as the default (TDP - 1), but for
some models its own table holds the limit itself, which the test then refuses as out of
reach ("too low to attempt to achieve target power"). Where nvidia-smi gives no limit,
DCGM's default stands.
Python 3.9 or newer, standard library only.
"""

import argparse
import json
import math
import re
import sys

from . import proc
from .cli import run_main
from .exits import CannotRun

# Bounds on the processes, only so none hangs forever: discovery answers in seconds, and
# the longest run level (4) takes hours (dcgm_diag_timeout in roles/slurm_paths); each
# caller bounds the whole run by its level itself.
DISCOVERY_TIMEOUT = 120
RUN_TIMEOUT = 12 * 3600

# The first run level with the targeted power test.
POWER_LEVEL = 3

# A GPU's first line in `dcgmi discovery -l`'s table: "| 0      | Name: Tesla V100-... |".
GPU_LINE = re.compile(r"^\|\s*(\d+)\s*\|\s*Name:\s*(.*?)\s*\|\s*$")


def groups(discovery):
    """[(model, [GPU ID, ...])] in the order DISCOVERY (dcgmi discovery -l's text) lists
    them, each model once. The GPU table comes first; the NVSwitch table after it names
    no model."""
    found = {}
    for line in discovery.splitlines():
        if "NvSwitch" in line or "Switch ID" in line:
            break
        m = GPU_LINE.match(line)
        if m:
            found.setdefault(m.group(2), []).append(int(m.group(1)))
    return list(found.items())


def power_limits(listing):
    """{model: the lowest enforced power limit (W) among its GPUs} from LISTING
    (nvidia-smi --query-gpu=name,enforced.power.limit, csv without header or units). A
    model with a GPU that gives no limit is left out."""
    found = {}
    for line in listing.splitlines():
        name, _, watts = line.rpartition(",")
        try:
            limit = float(watts)
        except ValueError:
            limit = math.nan
        found.setdefault(name.strip(), []).append(limit)
    return {name: min(w) for name, w in found.items() if name and all(map(math.isfinite, w))}


def power_args(name, limits):
    """The power test's target for the model NAME (see the module)."""
    if name not in limits:
        return []
    return ["-p", f"targeted_power.target_power={math.ceil(limits[name]) - 1}"]


def host_args(host):
    return ["--host", host] if host else []


def run(argv):
    """(exit status, output, errors) of ARGV; a timeout or a missing dcgmi is a status."""
    return proc.outcome(argv, timeout=RUN_TIMEOUT if argv[1] == "diag" else DISCOVERY_TIMEOUT)


def diag(host, level, as_json, runner=run):
    """(exit status, output) of the runs over every group (see the module)."""
    rc, out, err = runner(["dcgmi", "discovery", *host_args(host), "-l"])
    found = groups(out)
    if not found:
        raise CannotRun(f"no GPU found by dcgmi discovery (exit {rc}): {(out + err).strip()}")
    limits = {}
    if level >= POWER_LEVEL:
        rc, out, _ = runner(
            ["nvidia-smi", "--query-gpu=name,enforced.power.limit", "--format=csv,noheader,nounits"]
        )
        limits = power_limits(out) if rc == 0 else {}
    status, texts, runs = 0, [], []
    for name, ids in found:
        gpus = ",".join(map(str, ids))
        argv = ["dcgmi", "diag", *host_args(host), "-r", str(level), "-i", gpus]
        argv += [*power_args(name, limits), *(["-j"] if as_json else [])]
        rc, out, err = runner(argv)
        status = status or rc
        if as_json:
            start = out.find("{")
            try:
                result = json.loads(out[start:]) if start >= 0 else (out + err).strip()
            except ValueError:
                result = (out + err).strip()
            runs.append({"name": name, "gpus": gpus, "exit": rc, "result": result})
        else:
            texts.append(f"== {name}: GPUs {gpus} (exit {rc})\n" + "".join(f"{t}\n" for t in (out, err) if t))
    return status, json.dumps({"groups": runs}) if as_json else "".join(texts)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dcgm-diag", description="dcgmi diag, one run per GPU model.")
    ap.add_argument("--host", default="", help="the host engine (dcgmi --host); dcgmi's default when empty")
    ap.add_argument("-r", dest="level", type=int, required=True, help="the run level (dcgmi diag -r)")
    ap.add_argument("-j", dest="as_json", action="store_true", help="JSON output (dcgmi diag -j)")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)

    def body():
        status, out = diag(args.host, args.level, args.as_json)
        print(out)
        return status

    return run_main("dcgm-diag", body)


if __name__ == "__main__":
    sys.exit(main())
