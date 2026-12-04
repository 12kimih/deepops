"""ladder: the steps of every rule that cancels a job, one way for all of them (jobs
leaving their GPUs idle, people holding the shared disk while others wait).

    track(ids, state, now, forget, stale, back=0, held=None)  each record: since, seen, warned
    warn_due(record, now, after, warn)                        its warning goes this run
    cancel_due(record, now, after, warn, lead=0)              it is cancelled this run
    cancel(job_id, rule_id, failures, run)                    mark it, then cancel it

A record (a job, or a person on a disk) enters a rule's ladder when its condition first
holds (since), is warned WARN seconds before AFTER, and is cancelled once AFTER has
passed, only when the warning went out in an earlier run: a failed message or a lost
state never turns into a cancel without warning. The clock is one of two. A condition
that must hold without a break (idle GPUs) counts from when it began: a record whose
condition stops holding leaves the ladder FORGET seconds after the last run that saw
it, so one missed run or scrape gap does not reset its clock; one not seen for STALE
seconds starts afresh. A condition that comes and goes (a disk's clients slow) counts
the time it held, added up by its measure (HELD: seconds per id): since is then that
long ago, whatever the breaks, and the cancel also waits LEAD seconds after the warning,
which a clock without breaks gives by itself. The cancel is marked first in the job's
AdminComment (vocab.RULE_CANCEL_MARK, only an administrator may write it), so the
MailProg sends no end notice of its own: the rule's DM is the one. Python 3.9 or newer,
standard library only.
"""

from .slurm import Failed
from .vocab import rule_cancel_comment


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
    or less left before its cancel, and not warned yet."""
    return bool(after > 0 and warn and now - record["since"] >= after - warn and not record.get("warned"))


def cancel_due(record, now, after, warn, lead=0):
    """The job of RECORD is cancelled this run: AFTER has passed since its condition
    began, and its warning (when WARN is set) went out in an earlier run, LEAD seconds
    ago or more."""
    if after <= 0 or now - record["since"] < after:
        return False
    warned = record.get("warned")
    return not warn or (warned is not None and warned < now and now - warned >= lead)


def at(record, after):
    """The cancel's time (Unix) of the job of RECORD."""
    return record["since"] + after


def cancel(job_id, rule_id, failures, run):
    """Mark JOB_ID as cancelled under RULE_ID, then cancel it, through RUN (cluster_tools.
    slurm.run, the caller's). A mark that fails is said in FAILURES and the cancel goes
    on: the rule acts either way. Whether it was cancelled."""
    try:
        run("scontrol", "update", f"JobId={job_id}", f"AdminComment={rule_cancel_comment(rule_id)}")
    except Failed as e:
        failures.append(f"marking {job_id} before its cancel: {e}")
    try:
        run("scancel", job_id)
        return True
    except Failed as e:
        failures.append(f"scancel {job_id}: {e}")
        return False
