"""ladder: the steps of every rule that cancels a job, one way for all of them (jobs
leaving their GPUs idle, jobs holding the shared disk while others wait).

    track(ids, state, now, forget, stale, back=0)  each job's record: since, seen, warned
    warn_due(record, now, after, warn)             its warning goes this run
    cancel_due(record, now, after, warn)           it is cancelled this run
    cancel(job_id, rule_id, failures, run)         mark it, then cancel it

A job enters a rule's ladder when its condition first holds (since), is warned WARN
seconds before AFTER, and is cancelled once AFTER has passed, only when the warning went
out in an earlier run: a failed message or a lost state never turns into a cancel
without warning. A job whose condition stops holding leaves the ladder FORGET seconds
after the last run that saw it, so one missed run or scrape gap does not reset its
clock; one not seen for STALE seconds starts afresh. The cancel is marked first in the
job's AdminComment (vocab.RULE_CANCEL_MARK, only an administrator may write it), so the
MailProg sends no end notice of its own: the rule's DM is the one. Python 3.9 or newer,
standard library only.
"""

from .slurm import Failed
from .vocab import rule_cancel_comment


def track(ids, state, now, forget, stale, back=0):
    """STATE's record for each of IDS, the jobs whose condition holds this run: {since,
    seen, warned}. A record no run has seen for STALE seconds starts afresh (since BACK
    seconds ago: a condition judged over a window held that long already); a job not in
    IDS keeps its record FORGET seconds after it was last seen, then loses it. The
    records of IDS, by id."""
    ids = set(ids)
    for jid in [k for k, r in state.items() if k not in ids and now - r.get("seen", float("-inf")) > forget]:
        del state[jid]
    out = {}
    for jid in sorted(ids):
        record = state.get(jid)
        if record is None or now - record.get("seen", float("-inf")) > stale:
            record = state[jid] = {"since": now - back, "warned": None}
        record["seen"] = now
        out[jid] = record
    return out


def warn_due(record, now, after, warn):
    """The job of RECORD is due its warning this run: AFTER and WARN (seconds) set, WARN
    or less left before its cancel, and not warned yet."""
    return bool(after > 0 and warn and now - record["since"] >= after - warn and not record.get("warned"))


def cancel_due(record, now, after, warn):
    """The job of RECORD is cancelled this run: AFTER has passed since its condition
    began, and its warning (when WARN is set) went out in an earlier run."""
    if after <= 0 or now - record["since"] < after:
        return False
    warned = record.get("warned")
    return not warn or (warned is not None and warned < now)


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
