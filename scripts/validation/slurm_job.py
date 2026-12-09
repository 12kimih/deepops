"""slurm_job: the validators' one way to run a Slurm job and wait for it.

    job_name("deepops-validate")           a name of this run's own (its process id)
    rc, out, err = run_job(run, argv, name, timeout)
    rc, start, preempts, text = will_run(run, argv)
    rc, out, err, pending = run_started(run, argv, name, timeout, within, state)

ARGV is a command that waits for its job by itself (`srun ...`, or `sbatch --wait ...`),
so nothing polls the queue. It carries --job-name=NAME. RUN is the caller's bounded
runner (cluster_tools.proc.outcome or a test's fake): (rc, stdout, stderr), 124 for a
timeout. Killing srun or sbatch at the bound or on an interrupt leaves the job queued, to
take its resources later with nobody waiting for it, so the job is then cancelled by its
name (scancel --name, the caller's own jobs only: deprecated from 26.11 for -J/--job-name,
which older releases lack, and still accepted by 26.11's scancel).

will_run() asks Slurm the same request with --test-only (no job is submitted): when it
would start and which running jobs it would preempt, as sbatch prints them ("Job N to
start at TIME ... using N processors on nodes ...", then "  Preempts: ID,ID";
src/api/allocate.c). run_started() runs a job that must START within a bound: it reads
the job's state once after WITHIN seconds and cancels it when it is still pending, with
Slurm's reason, so a job never waits in the queue for resources it could take by
preemption later. Standard library only.
"""

import getpass
import os
import re
import threading
from datetime import datetime


def job_name(prefix):
    """PREFIX-<pid>: unique among this user's running validators."""
    return "%s-%d" % (prefix, os.getpid())


def cancel(run, name, user=None):
    """Cancel this user's jobs named NAME (none is no error)."""
    return run(["scancel", "--name", name, "--user", user or getpass.getuser()], timeout=60)


def run_job(run, argv, name, timeout, user=None):
    """(rc, out, err) of ARGV; the job named NAME is cancelled when ARGV ran out of time
    or the wait was interrupted."""
    try:
        rc, out, err = run(argv, timeout=timeout)
    except BaseException:
        cancel(run, name, user)
        raise
    if rc == 124:
        cancel(run, name, user)
    return rc, out, err


STARTS_AT = re.compile(r"to start at (\S+)")
PREEMPTS = re.compile(r"Preempts:\s*([\d,]+)")


def will_run(run, argv):
    """(rc, start time in epoch seconds or None, [job ids it would preempt], Slurm's text)
    for ARGV (an sbatch command) asked with --test-only. The start time is read in the
    ISO form; RUN should set SLURM_TIME_FORMAT=standard."""
    test = [argv[0], "--test-only", *(a for a in argv[1:] if a not in ("--wait", "--parsable"))]
    rc, out, err = run(test, timeout=60)
    text = "\n".join(x for x in (out, err) if x)
    found = STARTS_AT.search(text)
    try:
        start = datetime.strptime(found.group(1), "%Y-%m-%dT%H:%M:%S").timestamp() if found else None
    except ValueError:
        start = None
    preempts = PREEMPTS.search(text)
    return rc, start, [int(i) for i in preempts.group(1).split(",")] if preempts else [], text


def run_started(run, argv, name, timeout, within, state):
    """run_job(), but the job must start within WITHIN seconds: STATE(NAME) is read once
    then ([(state, reason)] of the jobs named NAME), and a job all of whose parts are
    still pending is cancelled. (rc, out, err, pending): PENDING is Slurm's reason when
    it was cancelled before it started, else ""."""
    box = {}

    def target():
        box["result"] = run_job(run, argv, name, timeout)

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    try:
        worker.join(within)
        if worker.is_alive():
            states = state(name)
            if states and all(s == "PENDING" for s, _ in states):
                cancel(run, name)
                worker.join(120)
                return 1, "", "", "; ".join(sorted({r for _, r in states if r})) or "pending"
        while worker.is_alive():  # bounded by run_job's own timeout
            worker.join(timeout)
    except BaseException:
        cancel(run, name)
        worker.join(120)
        raise
    return (*box.get("result", (1, "", "the job runner ended without a result")), "")
