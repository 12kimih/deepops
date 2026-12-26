#!/usr/bin/python3 -I
"""Restart dcgm-exporter where a GPU's profiling counters have stopped (roles/nvidia-dcgm-exporter).

    dcgm-exporter-counters URL UNIT STATE

After a program's memory fault (Xid 31) the exporter's DCGM reads every profiling field of
that GPU as exactly 0 until the exporter starts again: seen 21 times on one model in three
weeks, for up to five days, while each job there looked as if it computed nothing. NVML's
utilisation goes on, and no kernel runs without the engine. So a GPU that NVML calls busy,
with a program's memory on it, and whose engine reads 0 has stopped counters. NVML's figure
alone can stay up for minutes after a job ends, with no memory held then.

One look decides nothing: LOOKS in a row do (the timer's), an idle GPU's between them say
nothing either way. A restart that did not help is not repeated within AGAIN seconds: the
alert GpuCountersStopped stands then.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

LOOKS = 3
AGAIN = 6 * 3600
HELD = 0.03  # of the card's memory: a GPU no program is on holds less (GpuStuck's figure)
UTIL = "DCGM_FI_DEV_GPU_UTIL_RATIO"
USED = "DCGM_FI_DEV_FB_USED_BYTES"
SIZE = "DCGM_FI_DEV_FB_CAPACITY_BYTES"
ENGINE = "DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO"
LINE = re.compile(r'(%s)\{(?:[^}]*,)?gpu="([^"]*)"[^}]*\} (\S+)' % "|".join((UTIL, USED, SIZE, ENGINE)))


def read(text):
    """{gpu: {field: value}} of the exporter's page. A GPU split in instances (MIG) has a
    field once for each: the largest."""
    gpus = {}
    for line in text.splitlines():
        found = LINE.match(line)
        if found:
            field, gpu, value = found.groups()
            of = gpus.setdefault(gpu, {})
            of[field] = max(of.get(field, 0.0), float(value))
    return gpus


def looks(gpus, before):
    """The looks in a row in which each GPU's counters stood still, after BEFORE ({gpu: n})."""
    after = {}
    for gpu, of in gpus.items():
        if len(of) < 4:
            continue  # a card without profiling
        if of[ENGINE] > 0:
            continue
        busy = of[UTIL] > 0 and of[SIZE] > 0 and of[USED] / of[SIZE] > HELD
        n = before.get(gpu, 0) + busy
        if n:
            after[gpu] = n
    return after


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        return {str(g): int(n) for g, n in state["looks"].items()}, float(state["restarted"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, 0.0


def save(path, counts, restarted):
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump({"looks": counts, "restarted": restarted}, f)
    os.replace(path + ".new", path)


def main(argv):
    if len(argv) != 4:
        print("usage: dcgm-exporter-counters URL UNIT STATE", file=sys.stderr)
        return 2
    url, unit, path = argv[1:]
    try:
        with urllib.request.urlopen(url, timeout=20) as answer:
            text = answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        with e:
            print(f"{url}: {e}")
        return 0
    except OSError as e:
        print(f"{url}: {e}")  # ExporterDown tells of it
        return 0
    before, restarted = load(path)
    counts, now = looks(read(text), before), time.time()
    stopped = sorted(g for g, n in counts.items() if n >= LOOKS)
    if stopped and not 0 <= now - restarted < AGAIN:
        print(f"the counters of GPU {', '.join(stopped)} stand still: restarting {unit}", flush=True)
        # Only where it runs: one set to stopped stays so.
        subprocess.run(["systemctl", "try-restart", unit], check=True, timeout=180)
        counts, restarted = {}, now
    save(path, counts, restarted)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
