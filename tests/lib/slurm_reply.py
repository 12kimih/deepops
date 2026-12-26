"""Slurm's answers, for tests. job_reply: the JSON `scontrol --json show jobs ID` gives
for one job, made from the first job of the recorded 25.11 fixture, so it has every field
cluster_tools.slurm.FIELDS asks for; partition and partitions_reply the same for
`scontrol --json show partitions`. A test states only what it is about, and a field
FIELDS comes to ask for is in every record the fixture gives. Controller: a slurmctld
that takes each form of a job id for what the real one does."""

import json
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "cluster-tools/fixtures/slurm-25.11/jobs.json"
PARTITIONS = FIXTURE.with_name("partitions.json")


def value(n):
    return {"set": n is not None, "infinite": False, "number": n or 0}


def record(job_id, *state, array=0, task=None, tasks="", het=0, offset=0, **more):
    """A job's record: ARRAY and TASK of an array's task (TASKS and no TASK: the record of
    those not started), HET and OFFSET of a heterogeneous job's component."""
    return dict(
        json.loads(FIXTURE.read_text())["jobs"][0], job_id=int(job_id), job_state=list(state),
        array_job_id=value(array), array_task_id=value(task), array_task_string=tasks,
        het_job_id=value(het), het_job_offset=value(offset), **more,
    )  # fmt: skip


def reply(jobs):
    return json.dumps(dict(json.loads(FIXTURE.read_text()), jobs=jobs))


def partition(name, nodes="n[1-2]", **more):
    """A partition's record: NAME over NODES (a hostlist), the rest the fixture's first
    partition's, and MORE over it (e.g. flags, groups)."""
    return dict(json.loads(PARTITIONS.read_text())["partitions"][0], name=name,
                nodes={"configured": nodes}, **more)  # fmt: skip


def partitions_reply(*partitions):
    return json.dumps(dict(json.loads(PARTITIONS.read_text()), partitions=list(partitions)))


def holding(gpus, start=0, resumed=0):
    """The fields of a job started at START and last RESUMED then (0: never), that holds
    GPUS ({host: [index, ...]})."""
    return {
        "nodes": ",".join(gpus),
        "gres_detail": [f"gpu:a10:{len(i)}(IDX:{','.join(map(str, i))})" for i in gpus.values()],
        "start_time": value(start),
        "suspend_time": value(resumed),
    }


def job_reply(job_id, *state, user=None, **more):
    """The reply naming JOB_ID in STATE (job_state flags, e.g. "CANCELLED", "COMPLETING"),
    USER's when given (the fixture's own user otherwise), with the fields MORE (holding);
    no state at all: a reply without its record."""
    return reply([record(job_id, *state, **({"user_name": user} if user else {}), **more)] if state else [])


# What an update may set, and the field of the job's record that says it.
SETTINGS = {"AdminComment": "admin_comment", "Licenses": "licenses", "Partition": "partition", "QOS": "qos"}


class Controller:
    """slurm.run against the records JOBS. A bare id is every task of the array with that
    id, or the whole heterogeneous job; ARRAY_TASK and JOB+OFFSET are one, but component 0
    cancels them all (Slurm 26.05.6 src/slurmctld/job_mgr.c job_str_signal, update_job_str,
    pack_one_job; `show job` drops what follows the number)."""

    def __init__(self, *jobs, config=""):
        self.jobs, self.config, self.calls = list(jobs), config, []

    def selected(self, text):
        for sep, whole, part in (
            ("_", "array_job_id", "array_task_id"),
            ("+", "het_job_id", "het_job_offset"),
        ):
            number, found, index = text.partition(sep)
            if found and index.startswith("["):  # the tasks not started yet, by their list
                return [j for j in self.jobs if j[whole]["number"] == int(number) and not j[part]["set"]
                        and j["array_task_string"].split("%")[0] == index[1:-1]]  # fmt: skip
            if found:
                return [j for j in self.jobs if j[whole]["number"] == int(number)
                        and j[part]["set"] and j[part]["number"] == int(index)]  # fmt: skip
        own = [j for j in self.jobs if j["job_id"] == int(text)]
        return own + [j for j in self.jobs if j not in own
                      and int(text) in (j["array_job_id"]["number"], j["het_job_id"]["number"])]  # fmt: skip

    def __call__(self, *cmd):
        self.calls.append(cmd)
        if cmd == ("scontrol", "show", "config"):
            return self.config
        if cmd[-3:-1] == ("show", "jobs"):
            return reply(self.selected(cmd[-1].split("_")[0].split("+")[0]))
        if cmd[:2] == ("scontrol", "update"):
            for j in self.selected(cmd[2].partition("=")[2]):
                for one in cmd[3:]:
                    field, _, given = one.partition("=")
                    j[SETTINGS[field]] = given
                if j["state_reason"] == "BadConstraints" and j["priority"]["number"] == 0:
                    # Any update has it judged anew (slurm.judge_again): its place is back.
                    j.update(state_reason="None", priority=value(10))
        if cmd[0] == "scancel":
            mark = [a.partition("=")[2] for a in cmd[1:] if a.startswith("--admin-comment=")]
            for text in cmd[1 + len(mark) :]:
                for j in self.selected(text.removesuffix("+0")):
                    if {"RUNNING", "SUSPENDED", "PENDING"} & set(j["job_state"]):
                        j.update(job_state=["CANCELLED"], **({"admin_comment": mark[0]} if mark else {}))
        return ""

    def cancelled(self):
        return [j["job_id"] for j in self.jobs if j["job_state"] == ["CANCELLED"]]

    def marked(self):
        return [j["job_id"] for j in self.jobs if j.get("admin_comment")]
