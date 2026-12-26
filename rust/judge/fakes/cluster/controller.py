"""A slurmctld of a case, whose jobs change as they are acted on: what an update and a scancel do
is the tests' own stand-in's (tests/lib/slurm_reply.py Controller), one call after another.

slurm/jobs.json holds the jobs; slurm/nodes.json, reservations.json, accounting.json, config and
slurm_conf.json (the same as --json says it) what else is asked. slurm/events.json, [{"on": a word of the command, "at": its how manieth (0:
every one), "fail": why it fails, "set": {job id: fields}, "gone": [job ids], "after": true}], is
what happens on a call: before it answers, or once it did. slurm/held.json has what the
program's state held at each scancel: a run killed there leaves that to the next.
"""

import json
import sys
from pathlib import Path

HERE = Path("slurm")
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tests/lib"))
from slurm_reply import Controller, reply  # noqa: E402


def read(name, default):
    path = HERE / name
    return json.loads(path.read_text()) if path.exists() else default


def happens(event, jobs):
    for job in jobs:
        job.update(event.get("set", {}).get(str(job["job_id"]), {}))
    jobs[:] = [job for job in jobs if job["job_id"] not in event.get("gone", ())]


def main(tool, *args):
    words = (tool, *args)
    ctld = Controller(*read("jobs.json", []), config=read("config.json", "BOOT_TIME = 2026-01-01T00:00:00\n"))
    counts = read("counts.json", {})
    for word in {e["on"] for e in read("events.json", [])} & set(words):
        counts[word] = counts.get(word, 0) + 1
    now = [e for e in read("events.json", []) if e["on"] in words and e.get("at", 1) in (0, counts[e["on"]])]
    for event in now:
        if not event.get("after"):
            happens(event, ctld.jobs)
    refused = next((e["fail"] for e in now if e.get("fail")), "")
    out = ""
    if not refused or any(e.get("done") for e in now):
        kind = args[-1] if "show" in args else ""
        if tool == "squeue":
            out = "".join(
                f"{j['job_id']}\n" for j in ctld.jobs if {"RUNNING", "SUSPENDED"} & set(j["job_state"])
            )
        elif tool == "sacct":
            out = json.dumps({"jobs": read("accounting.json", []), "meta": {}})
        elif kind == "jobs":
            out = reply(ctld.jobs)
        elif tool == "sacctmgr":
            out = read("sacctmgr.json", "")
        elif kind in ("nodes", "reservations", "partitions"):
            out = json.dumps({kind: read(f"{kind}.json", []), "meta": {}})
        elif kind == "config" and "--json" in args:
            out = json.dumps({"slurm_conf": read("slurm_conf.json", {}), "meta": {}})
        else:
            out = ctld(*words)
    for event in now:
        if event.get("after"):
            happens(event, ctld.jobs)
    HERE.mkdir(exist_ok=True)
    if tool == "scancel":
        state = {kept.name: kept.read_text() for kept in sorted(Path("state").glob("*.json"))}
        (HERE / "held.json").write_text(json.dumps([*read("held.json", []), state]))
    (HERE / "jobs.json").write_text(json.dumps(ctld.jobs))
    (HERE / "counts.json").write_text(json.dumps(counts))
    if refused:
        sys.exit(f"{tool}: error: {refused}")
    sys.stdout.write(out)


main(*sys.argv[1:])
