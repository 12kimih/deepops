#!/usr/bin/env python3
"""Fuzz the readers of other programs' text (fuzz_targets), each for so long, all at once.

    run.py DIRECTORY SECONDS    what they came to is kept in DIRECTORY/corpus/TARGET, and the next
                                run goes on from it

It starts from the replies of Slurm the tests and the judge have, and from Slurm's own words. A
find is written as it is made to FINDS/TIME/TARGET (DEEPOPS_FUZZ_FINDS, by default
~/.cache/deepops-fuzz), which outlives a job and its directory; `cargo fuzz run TARGET FILE` shows
it again, and the logs beside them. The first of them are printed whole, with what each ended in, and the exit status is 1.
Run by rust/tools/check.sh far. Python 3.9 or newer, standard library only.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts/deepops"))
from repo_files import tracked  # noqa: E402

TARGETS = ("json", "text", "slurm_text", "slurm_json")
KINDS = 11  # of Slurm's replies: the first byte says which (fuzz_targets/slurm_json.rs)
LONGEST = 60_000  # bytes of a reply to start from: a longer one is read slowly and says no more
WORDS = (
    "gpu:h100:4(IDX:0-3)", "gpu:a30:2(IDX:0,2),shard:a30:8(1/4,7/8)", "gpu[1,3-5],rack[1-2]-n[01-02]", "n01,n002", "(null)",
    "cpu=4,mem=16G,node=1,billing=4,gres/gpu:h100=2", "0-15%4", "1,3,5-9:2", "0::/system.slice/slurmstepd.scope/job_7/step_0/user/task_0\n",
    "NodeName=n1 Name=gpu Type=h100 File=/dev/nvidia[0-3]\nAutoDetect=nvml\n", "PartitionName=cpu DefMemPerCPU=4000 JobDefaults=DefCpuPerGPU=8\n",
    "128GB", "1.5 GiB", "4000M", "MIXED+DRAIN", "2:gpu",
)  # fmt: skip


def seeds(corpus):
    """Put what they start from into CORPUS, a directory for each target."""
    for target in TARGETS:
        (corpus / target).mkdir(parents=True, exist_ok=True)
    replies = tracked("tests/cluster-tools/*.json", "rust/judge/replies/*.json")
    replies = [path.read_bytes() for path in replies if path.stat().st_size < LONGEST]
    for n, reply in enumerate(replies):
        (corpus / "json" / f"reply{n}").write_bytes(reply)
        for kind in range(KINDS):
            (corpus / "slurm_json" / f"reply{n}-{kind}").write_bytes(bytes([kind]) + reply)
    for n, words in enumerate(WORDS):
        (corpus / "slurm_text" / f"words{n}").write_text(words)


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    top, seconds = Path(argv[1]).resolve(), int(argv[2])
    corpus = top / "corpus"
    finds_in = Path(os.environ.get("DEEPOPS_FUZZ_FINDS") or Path.home() / ".cache/deepops-fuzz")
    artifacts = finds_in / f"{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
    seeds(corpus)
    # The sanitizer is an unstable option of rustc, which this variable lets the pinned toolchain
    # take; nothing built with it is shipped.
    env = {**os.environ, "RUSTC_BOOTSTRAP": "1", "CARGO_TARGET_DIR": str(top / "target")}
    subprocess.run(["cargo", "fuzz", "build"], cwd=HERE.parent, env=env, check=True)
    each = max(1, len(os.sched_getaffinity(0)) // len(TARGETS))
    running = []
    for target in TARGETS:
        (artifacts / target).mkdir(parents=True, exist_ok=True)
        # Text this long is no find where it is only slow.
        options = [f"-max_total_time={seconds}", f"-fork={each}", "-timeout=10", "-rss_limit_mb=4000", "-max_len=4096",
                   "-ignore_crashes=1", "-ignore_timeouts=1", "-ignore_ooms=1", f"-artifact_prefix={artifacts / target}/"]  # fmt: skip
        command = ["cargo", "fuzz", "run", target, str(corpus / target), "--", *options]
        with open(artifacts / f"{target}.log", "w") as log:
            running.append(
                (target, subprocess.Popen(command, cwd=HERE.parent, env=env, stdout=log, stderr=log))
            )
    failed = False
    for target, process in running:
        status = process.wait()
        kinds = ("crash-*", "timeout-*", "oom-*")
        finds, slow, large = (sorted((artifacts / target).glob(kind)) for kind in kinds)
        # It ends with 0 however many it found (-ignore_crashes): anything else is a run that did not.
        failed |= bool(finds) or status != 0
        kept = len(list((corpus / target).iterdir()))
        print(
            f"summary: {target}: exit {status}, {len(finds)} finds, {len(slow)} slow, {len(large)} out of memory, {kept} inputs kept"
        )
        for path in finds[:5]:
            print(f"  {path}\n    {path.read_bytes()!r}")
        said = (artifacts / f"{target}.log").read_text(errors="replace")
        for why in sorted(set(re.findall(r"panicked at [^\n]*\n[^\n]*", said)))[:5]:
            print("  " + why.replace("\n", " "))
        if status:
            print(f"  its log, {artifacts / target}.log, ends:\n" + "".join(said.splitlines(True)[-5:]))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
