"""proc: the one way the package starts a process, and it is always bounded.

    proc.run(argv, timeout=SECONDS, **subprocess.run options)
    rc, out, err = proc.outcome(argv, timeout=SECONDS, input=None, env=None)
    proc.become(argv, env)                  the process becomes ARGV and never returns
    with proc.unwound(): ...                SIGTERM ends the block by its finally clauses
    with proc.stream(argv, silence=SECONDS) as (child, lines): ...   a long-running ARGV's output

A process that never answers (a Slurm RPC the client retries for ever, a read from a
hung NFS mount) hangs whatever waits for it, so a call without a positive timeout is
refused. check defaults to True. Failures raise proc.CalledProcessError or
proc.TimeoutExpired (subprocess's own). Text output is decoded with errors="replace"
unless the caller says otherwise: one byte that is not UTF-8 in a job name, a comment
or a file must not stop a tool for everyone.

Every program started here answers in LOCALE, whatever the host's or the person's is: a
tool reads its words, and a program that writes a date or a message in the host's language
(ipmitool's dates) would be read wrong, or go into an alert as it is.

The process runs in a session of its own, and on a timeout (or an interrupt) the whole
session is killed: subprocess.run kills only the process it started, so the commands a
shell pipeline or runuser starts (a database dump and its gzip) would outlive it.

outcome() is run() for a check that reports instead of stopping (the validators): it
never raises, and gives the exit status with the stripped text output, 124 for a
timeout, 127 for a missing command and 126 for one that cannot be started, as a shell
would.

stream() is for a program that runs until stopped and prints as it goes (a probe): its
bound is silence, not an end. Its stdout lines come as they are printed; when it prints
nothing for SILENCE seconds the reader gets TimeoutExpired. When the block ends, for any
reason, its whole session gets SIGTERM, and SIGKILL once the program exited or
REAP_TIMEOUT later, whichever comes first. A program can close its output and go on, or be
stuck in the kernel past any signal: nothing here waits for its end without a bound, and
ending(child) says in words how one whose lines ended did.

unwound() is for a run that takes something back at its end (a directory of its own, a
setting it made): SIGTERM, which systemd sends at a stop and at the end of a unit's time,
ends Python where it stands, and no finally clause ran.

become() is for a front command that only picks what runs (cluster-bot-serve): it
starts nothing and waits for nothing, so it has no timeout of its own; whatever called
the front command bounds the whole run, as it would the command itself.
Python 3.9 or newer, standard library only.
"""

import contextlib
import os
import select
import signal
import subprocess
import sys
import time

CalledProcessError = subprocess.CalledProcessError
TimeoutExpired = subprocess.TimeoutExpired
DEVNULL = subprocess.DEVNULL
# How long the pipes of a killed session are drained before giving up on them.
REAP_TIMEOUT = 5
# The locale of every program started: English, plain dates, and UTF-8 names whole.
LOCALE = "C.UTF-8"


def in_locale(env=None):
    """ENV (this process's own by default) with LOCALE over whatever language it names."""
    kept = {k: v for k, v in (os.environ if env is None else env).items() if k != "LANGUAGE"}
    return {**kept, "LC_ALL": LOCALE}


def run(argv, *, timeout, check=True, input=None, capture_output=False, **kwargs):
    if not timeout or timeout <= 0:
        raise ValueError(f"{argv[0]}: a process needs a positive timeout")
    argv = list(argv)
    kwargs["env"] = in_locale(kwargs.get("env"))
    if kwargs.get("text") or kwargs.get("universal_newlines"):
        kwargs.setdefault("errors", "replace")
    if input is not None:
        kwargs.setdefault("stdin", subprocess.PIPE)
    if capture_output:
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
    # Not Popen's own context manager: its end waits for the process with no bound, so one
    # stuck in the kernel (nvidia-smi on a dead card), which no signal ends, held the caller.
    child = subprocess.Popen(argv, start_new_session=True, **kwargs)
    try:
        out, err = child.communicate(input, timeout=timeout)
    except BaseException:  # the timeout, or an interrupt: nothing it started survives
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:  # bounded too: a process that left the session may still hold the pipes
            child.communicate(timeout=REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            for pipe in (child.stdin, child.stdout, child.stderr):
                if pipe is not None:
                    pipe.close()
            child.returncode = -signal.SIGKILL  # nobody waits for it: it is init's once we end
        raise
    if check and child.returncode:
        raise CalledProcessError(child.returncode, argv, out, err)
    return subprocess.CompletedProcess(argv, child.returncode, out, err)


def outcome(argv, *, timeout, input=None, env=None):
    """(returncode, stdout, stderr) of ARGV, text and stripped; never raises."""
    try:
        done = run(argv, timeout=timeout, check=False, input=input, env=env, capture_output=True, text=True)
    except TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except FileNotFoundError:
        return 127, "", f"command not found: {argv[0]}"
    except OSError as e:
        return 126, "", f"{argv[0]}: {e.strerror or e}"
    return done.returncode, done.stdout.strip(), done.stderr.strip()


@contextlib.contextmanager
def stream(argv, *, silence):
    """(the child, an iterator of its stdout lines, decoded with errors="replace") of
    ARGV running in a session of its own; the iterator raises TimeoutExpired after
    SILENCE seconds with no output and ends when the program closes its output."""
    if not silence or silence <= 0:
        raise ValueError(f"{argv[0]}: a stream needs a positive silence bound")
    argv = list(argv)
    child = subprocess.Popen(argv, start_new_session=True, stdout=subprocess.PIPE, env=in_locale())

    def lines():
        fd, pending = child.stdout.fileno(), b""
        while True:
            if not select.select([fd], [], [], silence)[0]:
                raise TimeoutExpired(argv, silence)
            data = os.read(fd, 65536)
            if not data:
                return
            pending += data
            *done, pending = pending.split(b"\n")
            for line in done:
                yield line.decode(errors="replace")

    try:
        yield child, lines()
    finally:
        # SIGTERM lets the program end cleanly (bpftrace detaches its probes); SIGKILL then
        # takes whatever of its session is left, sent while the leader is not yet reaped
        # (an exited leader stays a zombie, so its pid still names the group and no other
        # process can have it). A child forked as the SIGTERM went out escaped it (seen
        # 2026-12-07 on a loaded host); the SIGKILL does not depend on that race.
        # A leader the caller reaped already (child.wait()) may have lent its pid to
        # another process since: no signal goes by it then.
        if child.returncode is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            _exit_awaited(child.pid)
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            child.wait(timeout=REAP_TIMEOUT)
        except TimeoutExpired:  # stuck in the kernel, where no signal ends it
            child.returncode = -signal.SIGKILL  # nobody waits for it: it is init's once we end
        child.stdout.close()


def _exit_awaited(pid):
    """How child PID exited (waitid's result), waited for REAP_TIMEOUT at most, None when it
    has not; it is left unreaped, a zombie that still holds its pid."""
    deadline = time.monotonic() + REAP_TIMEOUT
    while True:
        end = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if end is not None or time.monotonic() >= deadline:
            return end
        time.sleep(0.05)


def ending(child):
    """How the program of a stream() whose lines ended did, in words: "exited 3" (-9: by
    that signal), or that it closed its output and runs on. The block's end still ends its
    session."""
    end = _exit_awaited(child.pid)
    if end is None:
        return f"closed its output and did not exit in {REAP_TIMEOUT} s: stopped"
    return f"exited {end.si_status if end.si_code == os.CLD_EXITED else -end.si_status}"


class _Stopped(BaseException):
    """SIGTERM came (unwound): no failure, so nothing that catches those takes it for one."""


@contextlib.contextmanager
def unwound():
    """The block, its with and finally clauses carried out at a SIGTERM too, with what they
    started; the process then ends by the signal as it would have. Another SIGTERM meanwhile
    changes nothing (SIGKILL is what follows). For the main thread, around the whole of a
    run."""

    def stop(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise _Stopped

    before = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    except _Stopped:
        for output in (sys.stdout, sys.stderr):
            with contextlib.suppress(OSError, ValueError):
                output.flush()  # the signal's own end writes nothing out
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, before)


def become(argv, env):
    """Replace this process with ARGV (an absolute path first) in exactly ENV."""
    os.execve(argv[0], list(argv), env)
