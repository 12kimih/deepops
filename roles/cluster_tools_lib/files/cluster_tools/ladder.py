"""ladder: the one rule every rule that cancels a job keeps (jobs leaving their GPUs
idle, people holding the shared disk while others wait).

    track(ids, state, now, forget, stale, back=0, held=None)  each record: since, seen
    cancel_due(record, now, after)                            it is cancelled this run
    cancel(job_id, rule_id, failures, run, label=None, user=None, same=None, waiting=False)
                                                              find it, check whose it is and that
                                                              it is as judged, cancel it marked,
                                                              read it back

A record (a job, or a person on a disk) enters a rule when its condition first holds
(since) and is cancelled in the run that finds AFTER passed since then. Nothing else
gates it: no notice is waited for, tried or delivered, on any channel. The person is
told after the cancel, by DM where the cluster tells people, else in the
administrators' record of notices. The clock is one of two. A condition that must hold
without a break (idle GPUs) counts from when it began: a record whose condition stops
holding leaves FORGET seconds after the last run that saw it, so one missed run or
scrape gap does not reset its clock; one not seen for STALE seconds starts afresh. A
condition that comes and goes (a disk's clients slow) counts the time it held, added
up by its measure (HELD: seconds per id): since is then that long ago, whatever the
breaks. The scancel itself marks the job's AdminComment (vocab.RULE_CANCEL_MARK, only an
administrator may write it), so the MailProg sends no end notice of its own:
the rule's DM is the one. A cancel counts once Slurm's record of the job says
CANCELLED: scancel exits 0 for a job that had ended already or that Slurm does not know
(Slurm 26.05.6 src/scancel/scancel.c _cancel_job_id: ESLURM_ALREADY_DONE and
ESLURM_INVALID_JOB_ID "Ignore error if job done"), and slurmctld sets a running job
CANCELLED|COMPLETING before it answers the request (src/slurmctld/job_mgr.c
_job_signal). Python 3.9 or newer, standard library only.
"""

from . import slurm
from .accounts import unnamed
from .vocab import job_holds, rule_cancel_comment


def track(ids, state, now, forget, stale, back=0, held=None):
    """STATE's record for each of IDS, the ones whose condition holds this run: {since,
    seen}. A record no run has seen for STALE seconds starts afresh (since BACK seconds
    ago, one figure or {id: seconds}: how long the condition held already); one not in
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
            already = back[key] if isinstance(back, dict) else back
            record = state[key] = {"since": now - already}
        if held is not None:
            record["since"] = now - held[key]
        record["seen"] = now
        out[key] = record
    return out


def cancel_due(record, now, after):
    """The job of RECORD is cancelled this run: AFTER (seconds, 0: never) has passed
    since its condition began."""
    return after > 0 and now - record["since"] >= after


def mark(record, key):
    """RECORD's notice KEY as cluster_tools.notices.attempt marks it."""
    return record, key, record.setdefault("missed", {})


def at(record, after):
    """The cancel's time (Unix) of the job of RECORD."""
    return record["since"] + after


def _look(job_id, run, label, user, same, waiting):
    """(record, go) of the job JOB_ID as Slurm has it now: GO false for one a cancel leaves
    alone, since it no longer runs (WAITING: waits) or SAME says it is not what was judged.
    slurm.Error when it is not the job meant, or a cancel of it would end others."""
    job = slurm.named(job_id, slurm.job_records(job_id, run, "jobs_detail" if same else "jobs"))
    if job is None:
        raise slurm.NotOneJob("Slurm has no record of it")
    if label is not None and slurm.job_label(job) != label:
        raise slurm.NotOneJob(f"it is {slurm.job_label(job)} now, not {label}")
    if user is not None and unnamed(user):
        raise slurm.NotOneJob(
            f"whose it is has no name ({user or 'none given'}): the directory did not answer"
        )
    if user is not None and job.get("user_name") != user:
        raise slurm.NotOneJob(f"it is {job.get('user_name') or 'nobody'}'s, not {user}'s")
    slurm.address(job, waiting)  # refuses the record of tasks not started
    judged = {"PENDING"} if waiting else {"RUNNING", "SUSPENDED"}
    if not judged & set(job["job_state"]) or (same and not same(job)):
        return job, False
    more = slurm.cancel_takes(job, run)
    if more:
        raise slurm.NotOneJob(f"Slurm would end {', '.join(more)} of the same heterogeneous job with it")
    return job, True


def cancel(job_id, rule_id, failures, run, label=None, user=None, same=None, waiting=False):
    """Cancel the job JOB_ID names (slurm.named) under RULE_ID, through RUN
    (cluster_tools.slurm.run, the caller's), marked in its AdminComment by the scancel
    itself: one request, so no job is marked and left, and none changes between the look and
    the mark. It is named to Slurm by its record (slurm.address), read here just before:
    nothing is done, and FAILURES says so, when Slurm does not answer, has no record of it,
    names it other than LABEL (slurm.job_label, when the caller knows it), says it is not
    USER's (the person the rule judged: a job id taken from a measure may be another job's
    after Slurm's ids start again), has no name for whose it is (accounts.unnamed: nobody
    could be told) or would end other jobs with it. One that no longer runs is left alone, and so is one that SAME, called with its record (its GPUs in it), says is not
    as it was judged: a job requeued has the same id, label and person. WAITING: the rule is
    on jobs that wait, so one that does is cancelled, an array's tasks not started together,
    and one that runs is not.

    True once Slurm's record of it says CANCELLED, whatever scancel said: one that timed out
    may have reached slurmctld. False when it was not cancelled: one that had ended by
    itself, and one that goes on, which is said in FAILURES. None when nobody can tell, which
    is said too: scancel was asked and the record cannot be read."""
    try:
        job, go = _look(job_id, run, label, user, same, waiting)
    except slurm.Error as e:
        failures.append(f"{job_id} is not cancelled: {e}")
        return False
    if not go:
        return False
    refused = ""
    try:
        slurm.cancel_marked(job, rule_cancel_comment(rule_id), run, waiting)
    except slurm.Error as e:
        refused = f"scancel {job_id}: {e}"
    try:
        # Slurm forgets no job this soon after its end (MinJobAge): no record is no answer.
        after = slurm.with_id(job["job_id"], slurm.job_records(job_id, run))
        if after is None:
            raise slurm.NotOneJob("Slurm has no record of it")
    except slurm.Error as e:
        failures += [refused] if refused else []
        failures.append(f"reading {job_id} after its scancel, so it is not counted as cancelled: {e}")
        return None
    state = after["job_state"]
    if "CANCELLED" in state:
        return True
    if job_holds(state) or "PENDING" in state:
        failures.append(refused or f"scancel {job_id} exited 0 and the job is {'+'.join(state)}")
    return False
