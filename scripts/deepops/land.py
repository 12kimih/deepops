#!/usr/bin/env python3
"""From edits to origin's main in one command: committed through the hooks, checked where the
CPUs are, rebased and pushed.

    land.py -m MESSAGE [PATH...]    commit PATH... (or, with none, what is staged), check, push
    land.py -F FILE [PATH...]       the same, the message read from FILE (-: stdin)
    land.py                         the branch's commits as they are: check and push
    land.py --check                 all of it but the push
    land.py -m MESSAGE PATH... --then -m MESSAGE PATH...
                                    a series: a commit each, in this order, one landing

    --here       check on this host, not in a batch job
    --cpus N     the CPUs of the job (default 48)

The one way to main stays scripts/push.sh and its queue; this runs what goes before it once
and where it is quick:

  commit   git commit, with its hooks. The hook runs the whole check, not its quick part, so
           what it proves is the push's proof too. A branch with no commits of its own moves
           to origin's main first, where the edits let it, so that proof is of the tree that
           lands. Of a series the last commit's hook does; the ones before it run its quick
           part, as any commit. One that fails leaves those before it made: mend it and name
           what is left.
  check    scripts/push.sh --check: the rebase, and the check of the rebased tree. Of a tree
           the commit proved nothing runs; of another one only the steps whose inputs the
           rebase changed (scripts/deepops/check_cache.py).
  push     scripts/push.sh, here: the queue, the push guards, the push. When main moved
           meanwhile the check comes again, for what that changed.

On a host that submits to Slurm the first two run in a batch job, when the checkout is on
storage other hosts see; elsewhere here. The job is an ordinary one of this account: what
sbatch takes from the environment (SBATCH_QOS, SBATCH_PARTITION, ...) it takes here. Two
settings of the clone (git config) say what a site's jobs need besides:

    deepops.landJob     more options for sbatch, in one string
    deepops.landSetup   a shell file the job reads first (a toolchain its nodes lack)

While the job waits for its CPUs, it says so once, with Slurm's reason, and again when that
changes (one squeue a minute). Every stage says what it ran, what it took from the step cache
and how long it took. A failure prints the end of its output; all of it is in the file named.
Stopped (Ctrl-C), it cancels its job. Python 3.9 or newer, standard library only.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_cache  # noqa: E402
import cli  # noqa: E402
import commit_message  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MAIN = "origin/main"
NOT_PROVED = 75  # push.sh DEEPOPS_PUSH_GATE=passed: no full check has passed on this tree
TRIES = 5  # checks of one landing: main moves under it once in a while, not five times
CPUS, MINUTES = 48, 30
# A job that waits: the seconds after which Slurm is first asked why, and between two questions.
FIRST_ASKED, ASK_SECONDS = 5, 60
THEN = "--then"  # between the commits of a series
# Of a failed stage's output, the lines that say a step went well, or what it skipped.
WENT_WELL = re.compile(r"(ok|cached) +(\d+s|-) |.*: summary: |summary: ")
SHOWN = 80


class Stop(Exception):
    """What ends a landing, with the status to end with."""

    def __init__(self, said, status=1):
        super().__init__(said)
        self.status = status


# git without its upkeep, which a batch job's end would kill holding the clone's locks.
GIT = ("git", "-c", "maintenance.auto=false", "-c", "gc.auto=0")


def git(*args, check=True):
    done = subprocess.run(
        [*GIT, "-C", str(ROOT), *args], capture_output=True, text=True, errors="surrogateescape", check=False
    )
    if check and done.returncode:
        raise Stop(f"git {args[0]}: {done.stderr.strip()}")
    return done.stdout.strip()


def say(text):
    print(f"land: {text}", flush=True)


def counts(summary):
    """What the checks of a stage told of themselves (check.sh DEEPOPS_CHECK_SUMMARY)."""
    if not summary.exists():
        return ""
    lines = [line.split("\t") for line in summary.read_text(errors="replace").splitlines()]
    ran, cached = (sum(int(line[i]) for line in lines) for i in (1, 2))
    longest = max((line[4] for line in lines if line[4]), key=lambda s: int(s.split(" ")[0]), default="")
    if longest:
        seconds, _, name = longest.partition(" ")
        longest = f"; longest {seconds} s, {name}"
    why = "".join(f"\n      {line[5]}" for line in lines if len(line) > 5 and line[5])
    skipped = sum(int(line[6]) for line in lines if len(line) > 6)
    skipped = (
        f"; {skipped} tests skipped on that host (scripts/check.sh names the reasons)" if skipped else ""
    )
    return f"{ran} steps ran, {cached} from the cache{longest}{skipped}{why}"


def stage(name, argv, folder, env):
    """Run ARGV, its output in FOLDER/NAME.log; {what it said of itself}."""
    log, summary = folder / f"{name}.log", folder / f"{name}.summary"
    summary.unlink(missing_ok=True)
    began = time.monotonic()
    with open(log, "wb") as out:
        done = subprocess.run(
            argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
            env={**os.environ, "DEEPOPS_CHECK_SUMMARY": str(summary), **env}, check=False,
        )  # fmt: skip
    return {"name": name, "status": done.returncode, "seconds": time.monotonic() - began,
            "ran": counts(summary), "log": str(log)}  # fmt: skip


def prove(folder, commits):
    """The stages that need CPUs, up to the first that fails: COMMITS, each {message: its file,
    paths: what it holds, or none where that is staged}, and the check."""
    done = []
    for n, commit in enumerate(commits, 1):
        if commit["paths"]:
            git("add", "--", *commit["paths"])
        name = f"commit-{n}-of-{len(commits)}" if len(commits) > 1 else "commit"
        whole = {"DEEPOPS_CHECK_WHOLE": "1"} if n == len(commits) else {}
        done.append(stage(name, [*GIT, "commit", "-F", commit["message"]], folder, whole))
        if done[-1]["status"]:
            return done
    done.append(stage("check", ["scripts/push.sh", "--check"], folder, {}))
    return done


def job_options():
    return shlex.split(git("config", "--get", "deepops.landJob", check=False))


def takes_jobs():
    """Whether a batch job of this account can do it: sbatch, and a checkout its hosts see."""
    return bool(shutil.which("sbatch")) and os.stat(ROOT).st_dev in check_cache.digests().shared


def waits_for(ident):
    """Why Slurm says the job IDENT waits; "" where it does not, or does not say."""
    try:
        said = subprocess.run(
            ["squeue", "--noheader", f"--jobs={ident}", "--format=%T %r"],
            capture_output=True, text=True, errors="replace", timeout=ASK_SECONDS, check=False,
        ).stdout.split(None, 1)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return said[1].strip() if len(said) == 2 and said[0] == "PENDING" else ""


def in_job(folder, commits, cpus):
    """prove() in a batch job; its stages."""
    result, log = folder / "stages.json", folder / "job.log"
    for old in (result, log):
        old.unlink(missing_ok=True)
    setup = git("config", "--get", "deepops.landSetup", check=False)
    script = "#!/bin/bash\n"
    if setup:
        script += f". {shlex.quote(os.path.expanduser(setup))} || exit 1\n"
    script += f"cd {shlex.quote(str(ROOT))} && exec {shlex.quote(sys.executable)} scripts/deepops/land.py --stages {shlex.quote(str(folder))}\n"
    argv = ["sbatch", "--wait", "--parsable", "--job-name=land", "--nodes=1", "--ntasks=1", f"--cpus-per-task={cpus}",
            f"--time={MINUTES}", f"--output={log}", *job_options()]  # fmt: skip
    (folder / "commits.json").write_text(json.dumps(commits))
    began = time.monotonic()
    job, ident, started = (
        subprocess.Popen(
            argv, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, errors="replace"
        ),
        "",
        0,
    )
    try:
        job.stdin.write(script)
        job.stdin.close()
        ident = job.stdout.readline().strip().partition(";")[0]
        if ident:
            say(f"batch job {ident}, {cpus} CPUs")
        # The result is there before sbatch, which asks for the job's state now and then, returns.
        ask, reason = time.monotonic() + FIRST_ASKED, ""
        while job.poll() is None and not result.exists():
            time.sleep(0.5)
            if not started and log.exists():
                started = time.monotonic() - began
            elif not started and ident and time.monotonic() >= ask:
                ask = time.monotonic() + ASK_SECONDS
                if (now := waits_for(ident)) and now != reason:
                    say(f"the job waits for its turn: {now}")
                reason = now or reason
    finally:
        if job.poll() is None:
            job.terminate()
        # Stopped, the job is no use to anybody, whether sbatch still waits for it or a signal
        # to the whole group (timeout, Ctrl-C) ended sbatch first. One that ended has gone.
        if ident and not result.exists():
            subprocess.run(["scancel", ident], check=False)
        job.stdout.close()
        job.wait()
    if not result.exists():
        tail = log.read_text(errors="replace")[-3000:] if log.exists() else ""
        raise Stop(f"the batch job ended without a result (sbatch status {job.returncode})\n{tail}")
    stages = json.loads(result.read_text())
    waited = time.monotonic() - began - sum(s["seconds"] for s in stages)
    say(f"the job's own time, waiting for CPUs included: {waited:.0f} s")
    return stages


def report(stages):
    """Say how each stage went; end at one that failed, with its output's end."""
    for s in stages:
        ran = s["ran"] or ("nothing to run" if s["name"] == "check" else "")
        say(
            f"{s['name']} {'ok' if s['status'] == 0 else 'FAILED'} in {s['seconds']:.0f} s"
            + (f": {ran}" if ran else "")
        )
        if s["status"]:
            lines = Path(s["log"]).read_text(errors="replace").splitlines()
            print("\n".join([line for line in lines if not WENT_WELL.match(line)][-SHOWN:]))
            raise Stop(f"{s['name']} failed; all it said: {s['log']}")


def uncommitted():
    """What git status shows besides what is staged, a new file too."""
    shown = git("status", "--porcelain", "-z").split("\0")
    return "\n".join(line for line in shown if line[1:2].strip() and line[2:3] == " ")


def ready(commits):
    """The edits looked over (one commit's staged) and the branch on origin's main where that is
    a move forward."""
    if len(commits) == 1 and commits[0]["paths"]:
        git("add", "--", *commits[0]["paths"])
        commits[0]["paths"] = []
    staged = bool(git("diff", "--cached", "--name-only"))
    if len(commits) > 1:
        if staged:
            raise Stop("something is staged already: a series names the paths of each commit", 2)
        held = {}
        for n, commit in enumerate(commits, 1):
            names = changed(commit["paths"])
            if not names:
                raise Stop(f"commit {n} holds nothing: no change in {' '.join(commit['paths'])}", 2)
            for name in names:
                if name in held:
                    raise Stop(
                        f"{name} is in commit {held[name]} and in commit {n}: it goes whole into one", 2
                    )
                held[name] = n
        if left := "\n".join(name for name in changed([]) if name not in held):
            raise Stop(f"changes that are part of no commit; name, commit or undo them first:\n{left}", 2)
    elif not commits:
        if staged:
            raise Stop("a commit needs its message: -m or -F", 2)
        if left := uncommitted():
            raise Stop(f"changes no commit holds; name them with -m, or leave the checkout clean:\n{left}", 2)
    else:
        if not staged:
            raise Stop("nothing is staged: name the paths to commit, or git add them", 2)
        if left := uncommitted():  # push.sh moves the checkout, which git refuses over them
            raise Stop(
                f"changes that are not part of the commit; name, commit or undo them first:\n{left}", 2
            )
    git("fetch", "--quiet", "origin", "main")
    if git("merge-base", "HEAD", MAIN) == git("rev-parse", "HEAD") != git("rev-parse", MAIN):
        # Without commits of its own the branch moves with the edits in it, unless one of
        # them touches what main changed: then the rebase after the commit has it.
        git("merge", "--quiet", "--ff-only", MAIN, check=False)


def changed(paths):
    """The files under PATHS that git status shows changed, new or gone."""
    shown = git("status", "--porcelain", "--untracked-files=all", "--no-renames", "-z", "--", *paths)
    return [line[2:].lstrip() for line in shown.split("\0") if line]


def asked(commits, folder):
    """COMMITS, as the command names them ([(message, paths)]), their messages judged and each in
    a file of FOLDER."""
    out = []
    for n, (text, paths) in enumerate(commits, 1):
        if text is None:
            if paths or len(commits) > 1:
                raise Stop("a commit needs its message: -m or -F", 2)
            return []
        # git asks its commit-msg hook last, after minutes of checks.
        if wrong := commit_message.problems(text):
            raise Stop("the message: " + "; ".join(wrong), 2)
        if len(commits) > 1 and not paths:
            raise Stop(f"commit {n} of the series names no path", 2)
        kept = folder / f"commit-message-{n}"
        kept.write_text(text)
        out.append({"message": str(kept), "paths": paths})
    return out


def wide():
    """What these commits put behind on every host of a cluster by a file many components share,
    said so that its author sees it: nobody did, and one function put 102 of them behind in a
    morning (2026-12-28). It asks for nothing; where it cannot be told it says nothing."""
    argv = [sys.executable, "scripts/deepops/component_source.py", "wide"]
    done = subprocess.run(argv, capture_output=True, text=True, errors="replace", check=False)
    for line in done.stdout.splitlines() if done.returncode == 0 else ():
        say(line)


def land(commits, args):
    began = time.monotonic()
    folder = Path(git("rev-parse", "--path-format=absolute", "--git-dir")) / "deepops-land"
    folder.mkdir(mode=0o700, exist_ok=True)
    commits = asked(commits, folder)
    ready(commits)
    job, first = not args.here and takes_jobs(), True
    for _ in range(TRIES):
        report(in_job(folder, commits, args.cpus) if job else prove(folder, commits))
        if first:
            wide()
        commits, first = [], False
        if args.check:
            say(f"proved in {time.monotonic() - began:.0f} s; land.py pushes it")
            return
        pushed = stage("push", ["scripts/push.sh"], folder, {"DEEPOPS_PUSH_GATE": "passed"})
        if pushed["status"] != NOT_PROVED:
            break
        say("main moved meanwhile: the check again, for what that changed")
    report([pushed])
    say(f"{git('log', '--oneline', '-1')} is on main, {time.monotonic() - began:.0f} s in all")


SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def stopped(*_):
    """Stop, once: a second signal neither interrupts the clean-up nor ends the scancel in it,
    which a program started from here ignores them with."""
    for one in SIGNALS:
        signal.signal(one, signal.SIG_IGN)
    raise KeyboardInterrupt


def options(argv):
    """(the command's options, the commits it names: [(message or None, paths)])."""
    parser = cli.parser(__doc__)
    parser.add_argument("paths", nargs="*", metavar="PATH", help="what to commit (default: what is staged)")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("-m", dest="message", help="the commit's message")
    how.add_argument("-F", dest="file", help="a file that holds it (-: stdin)")
    parser.add_argument(
        THEN, action="store_true", help="the next commit of a series follows, its message and paths"
    )
    parser.add_argument("--check", action="store_true", help="do not push")
    parser.add_argument("--here", action="store_true", help="check on this host, not in a batch job")
    parser.add_argument("--cpus", type=int, default=CPUS, help=f"the job's CPUs (default {CPUS})")
    parser.add_argument("--stages", type=Path, metavar="FOLDER", help="what the batch job runs")
    parts = [[]]
    for word in argv:
        if word == THEN:
            parts.append([])
        else:
            parts[-1].append(word)
    held, commits = {}, []
    for part in parts:  # what is no commit's own holds for all
        args = parser.parse_intermixed_args(part, argparse.Namespace(**held))
        held = {name: value for name, value in vars(args).items() if name not in ("message", "file", "paths")}
        if args.file:
            args.message = sys.stdin.read() if args.file == "-" else Path(args.file).read_text()
        commits.append((args.message, args.paths))
    return args, commits


def main(argv):
    args, commits = options(argv)
    if args.stages:
        todo = json.loads((args.stages / "commits.json").read_text())
        (args.stages / "stages.part").write_text(json.dumps(prove(args.stages, todo)))
        os.replace(args.stages / "stages.part", args.stages / "stages.json")
        return 0
    # A stop however it comes, and where a shell started this with Ctrl-C ignored: the job goes
    # with it.
    for one in SIGNALS:
        signal.signal(one, stopped)
    try:
        land(commits, args)
    except Stop as e:
        print(f"land: {e}", file=sys.stderr)
        return e.status
    except KeyboardInterrupt:
        print("land: stopped", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
