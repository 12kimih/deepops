"""Slurm's records for the cases, whole.

A reader refuses a record that lacks one of its fields (cluster_tools.slurm FIELDS), in the same
words in both languages: a case made of half a record agrees and judges nothing."""

import json
from pathlib import Path

# A job as Slurm gave it; what a case is about goes over it.
JOB = json.loads((Path(__file__).resolve().parent / "replies/slurm-26.05/jobs.json").read_text())["jobs"][0]


def job(**fields):
    """A recorded job with FIELDS its own."""
    unknown = set(fields) - set(JOB) - {"suspend_time", "pre_sus_time", "admin_comment", "end_time"}
    assert not unknown, f"no field of a job: {sorted(unknown)}"
    return {**JOB, **fields}
