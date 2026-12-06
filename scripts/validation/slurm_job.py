"""slurm_job: the validators' one way to run a Slurm job and wait for it.

    job_name("deepops-validate")           a name of this run's own (its process id)
    rc, out, err = run_job(run, argv, name, timeout)

ARGV is a command that waits for its job by itself (`srun ...`, or `sbatch --wait ...`),
so nothing polls the queue. It carries --job-name=NAME. RUN is the caller's bounded
runner (cluster_tools.proc.outcome or a test's fake): (rc, stdout, stderr), 124 for a
timeout. Killing srun or sbatch at the bound or on an interrupt leaves the job queued, to
take its resources later with nobody waiting for it, so the job is then cancelled by its
name (scancel --name, the caller's own jobs only). Standard library only.
"""

import getpass
import os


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
