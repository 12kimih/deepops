"""ladder: the steps of every rule that cancels a job, one way for all of them (jobs
leaving their GPUs idle, people holding the shared disk while others wait).

    track(ids, state, now, forget, stale, back=0, held=None)  each record: since, seen, warned
    warn_due(record, now, after, warn)                        its warning goes this run
    cancel_due(record, now, after, warn, lead=0)              it is cancelled this run
    cancel(job_id, rule_id, failures, run, label=None)        find it, mark it, cancel it, read it back

A record (a job, or a person on a disk) enters a rule's ladder when its condition first
holds (since), is warned WARN seconds before AFTER, and is cancelled once AFTER has
passed, only when the warning was tried in an earlier run (cluster_tools.notices.attempt:
delivered or not): a run that tried none, or a lost state, never turns into a cancel.
One nobody got (missed) is tried again until the cancel. The clock is one of two. A condition
that must hold without a break (idle GPUs) counts from when it began: a record whose
condition stops holding leaves the ladder FORGET seconds after the last run that saw
it, so one missed run or scrape gap does not reset its clock; one not seen for STALE
seconds starts afresh. A condition that comes and goes (a disk's clients slow) counts
the time it held, added up by its measure (HELD: seconds per id): since is then that
long ago, whatever the breaks, and the cancel also waits LEAD seconds after the warning,
which a clock without breaks gives by itself. The cancel is marked first in the job's
AdminComment (vocab.RULE_CANCEL_MARK, only an administrator may write it), so the
MailProg sends no end notice of its own: the rule's DM is the one. A cancel counts once
Slurm's record of the job says CANCELLED: scancel exits 0 for a job that had ended
already or that Slurm does not know (Slurm 26.05.6 src/scancel/scancel.c
_cancel_job_id: ESLURM_ALREADY_DONE and ESLURM_INVALID_JOB_ID "Ignore error if job
done"), and slurmctld sets a running job CANCELLED|COMPLETING before it answers the
request (src/slurmctld/job_mgr.c _job_signal). Python 3.9 or newer, standard library
only.
"""

from . import slurm
from .slurm import Failed
from .vocab import job_holds, rule_cancel_comment


def track(ids, state, now, forget, stale, back=0, held=None):
    """STATE's record for each of IDS, the ones whose condition holds this run: {since,
    seen, warned}. A record no run has seen for STALE seconds starts afresh (since BACK
    seconds ago: a condition judged over a window held that long already); one not in
    IDS keeps its record FORGET seconds after it was last seen, then loses it. With HELD
    ({id: seconds the condition held, added up}) since is that long ago in every run.
    The records of IDS, by id."""
    ids = set(ids)
    for key in [k for k, r in state.items() if k not in ids and now - r.get("seen", float("-inf")) > forget]:
        del state[key]
    out = {}
    for key in sorted(ids):
        record = state.get(key)
        if record is None or now - record.get("seen", float("-inf")) > stale:
            record = state[key] = {"since": now - back, "warned": None}
        if held is not None:
            record["since"] = now - held[key]
        record["seen"] = now
        out[key] = record
    return out


def warn_due(record, now, after, warn):
    """The job of RECORD is due its warning this run: AFTER and WARN (seconds) set, WARN
    or less left before its cancel, and not warned yet, or nobody got it."""
    waits = not record.get("warned") or "warned" in (record.get("missed") or {})
    return bool(after > 0 and warn and now - record["since"] >= after - warn and waits)


def cancel_due(record, now, after, warn, lead=0):
    """The job of RECORD is cancelled this run: AFTER has passed since its condition
    began, and its warning (when WARN is set) was first tried in an earlier run, LEAD
    seconds ago or more."""
    if after <= 0 or now - record["since"] < after:
        return False
    warned = record.get("warned")
    return not warn or (warned is not None and warned < now and now - warned >= lead)


def mark(record, key):
    """RECORD's notice KEY as cluster_tools.notices.attempt marks it."""
    return record, key, record.setdefault("missed", {})


def at(record, after):
    """The cancel's time (Unix) of the job of RECORD."""
    return record["since"] + after


def cancel(job_id, rule_id, failures, run, label=None):
    """Mark the job whose own id is JOB_ID as cancelled under RULE_ID, then cancel it,
    through RUN (cluster_tools.slurm.run, the caller's). It is named to Slurm by its record
    (slurm.address), read here just before: nothing is done, and FAILURES says so, when
    Slurm does not answer, has no record of it, names it other than LABEL (slurm.job_label,
    when the caller knows it) or would end other jobs with it. One that no longer runs is
    left alone. A mark that fails is said and the cancel goes on: the rule acts either way.
    Whether this cancel ended it: Slurm's record of it says CANCELLED afterwards. One that
    had ended by itself is not; one still holding its allocation, or whose record cannot
    be read, is said in FAILURES."""
    try:
        job = slurm.with_id(job_id, slurm.job_records(job_id, run))
        if job is None:
            raise slurm.NotOneJob("Slurm has no record of it")
        if label is not None and slurm.job_label(job) != label:
            raise slurm.NotOneJob(f"it is {slurm.job_label(job)} now, not {label}")
        slurm.address(job)  # refuses the record of tasks not started
        if not {"RUNNING", "SUSPENDED"} & set(job["job_state"]):
            return False
        more = slurm.cancel_takes(job, run)
        if more:
            raise slurm.NotOneJob(f"Slurm would end {', '.join(more)} of the same heterogeneous job with it")
    except slurm.Error as e:
        failures.append(f"{job_id} is not cancelled: {e}")
        return False
    try:
        slurm.comment(job, rule_cancel_comment(rule_id), run)
    except Failed as e:
        failures.append(f"marking {job_id} before its cancel: {e}")
    try:
        slurm.cancel([job], run)
    except Failed as e:
        failures.append(f"scancel {job_id}: {e}")
        return False
    try:
        state = (slurm.with_id(job_id, slurm.job_records(job_id, run)) or {}).get("job_state") or []
    except slurm.Error as e:
        failures.append(f"reading {job_id} after its scancel, so it is not counted as cancelled: {e}")
        return False
    if "CANCELLED" in state:
        return True
    if job_holds(state):
        failures.append(f"scancel {job_id} exited 0 and the job is {'+'.join(state)}")
    return False
