"""A Slurm JSON reply for one job, as `scontrol --json show jobs ID` gives it: the first
job of the recorded 25.11 fixture with its id and state replaced, so the reply has
every field cluster_tools.slurm.FIELDS asks for."""

import json
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "cluster-tools/fixtures/slurm-25.11/jobs.json"


def job_reply(job_id, *state):
    """The reply naming JOB_ID in STATE (job_state flags, e.g. "CANCELLED", "COMPLETING");
    no state at all: a reply without its record."""
    data = json.loads(FIXTURE.read_text())
    job = dict(data["jobs"][0], job_id=int(job_id), job_state=list(state))
    return json.dumps(dict(data, jobs=[job] if state else []))
