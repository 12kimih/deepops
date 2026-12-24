"""slurm_job: the validators' one way to run a Slurm job and wait for it.

    job_name("deepops-validate")           a name of this run's own (its process id)
    rc, out, err = run_job(run, argv, name, timeout)
    rc, start, preempts, text = will_run(run, argv)
    rc, out, err, pending = run_started(run, argv, name, timeout, within, state)
    [(state, reason)] = states(run, name)  of this user's jobs of that name
    name = reservation(given)              --reservation, else SLURM_RESERVATION
    schedulable(node, name)                a job in reservation NAME can start on NODE
    n, text = accepted_gpu_count(run, argv, gpu_type, most)

ARGV is a command that waits for its job by itself (`srun ...`, or `sbatch --wait ...`),
so nothing polls the queue. It carries --job-name=NAME. RUN is the caller's bounded
runner (cluster_tools.proc.outcome or a test's fake): (rc, stdout, stderr), 124 for a
timeout. Killing srun or sbatch at the bound or on an interrupt leaves the job queued, to
take its resources later with nobody waiting for it, so the job is then cancelled by its
name (scancel --name, the caller's own jobs only).

will_run() asks Slurm the same request with --test-only (no job is submitted): when it
would start and which running jobs it would preempt, as sbatch prints them ("Job N to
start at TIME ... using N processors on nodes ...", then "  Preempts: ID,ID";
src/api/allocate.c). run_started() runs a job that must START within a bound: it reads
the job's state once after WITHIN seconds and cancels it when it is still pending, with
Slurm's reason, so a job never waits in the queue for resources it could take by
preemption later.

A validator's jobs run where the operator says: in a reservation (--reservation, or
SLURM_RESERVATION as sbatch reads it), on whose nodes, maintenance ones too, they start
(schedulable), with a GPU count the site's submit policy takes (accepted_gpu_count asks
Slurm, which runs the policy for --test-only, the smallest count from 1 on), so a policy
taking only whole nodes or halves is no failure. Standard library and the cluster tools'
node vocabulary (cluster_tools.vocab) only.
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


# Slurm's reasons of a job that only waits its turn (squeue(1), JOB REASON CODES): its
# request is fine, and what it asks for is in use.
TURN = frozenset({"Resources", "Priority"})


def states(run, name):
    """[(state, reason)] of this user's queued and running jobs named NAME, [] unread."""
    rc, out, _ = run(["squeue", "--me", "--name=" + name, "-h", "-o", "%T|%r"], timeout=60)
    return [tuple(ln.split("|", 1)) for ln in out.splitlines() if "|" in ln] if rc == 0 else []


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


def reservation(given=""):
    """The reservation the jobs run in: GIVEN (--reservation), else SLURM_RESERVATION,
    which sbatch and srun read as --reservation (sbatch(1) INPUT ENVIRONMENT VARIABLES);
    "" for none."""
    return given or os.environ.get("SLURM_RESERVATION", "")


def schedulable(node, name=""):
    """Can a job start on NODE (a node of scontrol --json show nodes)? Its state is open
    (cluster_tools.vocab.node_schedulable, which takes a node in maintenance for closed),
    or the job runs in reservation NAME, one of the node's: a MAINT reservation marks its
    nodes MAINTENANCE while it lasts, and its own jobs start there."""
    from cluster_tools import vocab

    state = node["state"]
    if vocab.node_schedulable(state):
        return True
    if not name or name not in str(node.get("reservation") or "").split(","):
        return False
    flags = state if isinstance(state, list) else str(state).split("+")
    return vocab.node_schedulable([f for f in flags if f.upper() != "MAINTENANCE"])


def accepted_gpu_count(run, argv, gpu_type, most):
    """(N, Slurm's text) of the smallest count of GPU_TYPE GPUs on one node, 1 to MOST,
    that Slurm takes for ARGV (an sbatch command) with --gres=gpu:TYPE:N added, asked with
    --test-only (no job is submitted; the submit policy runs as for a real one); (None,
    the last refusal) when it takes none."""
    text = ""
    for n in range(1, max(most, 1) + 1):
        gres = "--gres=gpu:%s%d" % (gpu_type + ":" if gpu_type else "", n)
        rc, _, _, text = will_run(run, [argv[0], gres, *argv[1:]])
        if rc == 0:
            return n, text
    return None, text
