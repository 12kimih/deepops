"""Carry one change of the people roster all the way (scripts/deepops/people.py --apply, and
its apply command): committed and pushed, brought into this checkout, deployed, checked on
the hosts, and a new person's first password made.

These were eight commands typed in turn, and one left out made half an account: folders and
a directory entry, no Slurm (2026-12-24). Each step is the tool that does it already
(sync.py, deploy.py, playbooks/utilities/people-check.yml, directory-password), and each may
run again: a chain that stopped is finished by `people.py apply LOGIN`.

The edit is made on the newest roster of the config's origin, in a worktree of its own: the
checkout deploys read is never edited, needs no clone beside it, and an edit someone else
pushed meanwhile is built on, not refused. Only the config moves (sync.py --config-only):
an account brings no newer deepops onto the hosts with it.
"""

import contextlib
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import component_expected
import deploy
import sync

ROOT = Path(__file__).resolve().parents[2]
ROSTER = "people.yml"
ROSTER_PLAYBOOK = "roster"
CHECK = "playbooks/utilities/people-check.yml"
KEY = "playbooks/utilities/people-key.yml"
PUSHES = 3  # times an edit is made again on what someone else pushed meanwhile
BUSY_WAIT = 30  # seconds between two tries to move the config under a running deploy


class Stopped(Exception):
    """A step failed: why, for the operator."""


def git(repo, *args, check=True):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace")
    if check and done.returncode != 0:
        said = next((a for a in args if a in ("commit", "push", "fetch")), args[0])
        raise Stopped(f"git {said}: {(done.stderr or done.stdout).strip()}")
    return done


def identity(repo):
    """git's options naming who commits: none where git knows (their own setting), else the
    operator's account, by its full name and login. An administrator who never set git up in
    the deploy clone was refused at the commit, with nothing to say what to type."""
    if git(repo, "var", "GIT_AUTHOR_IDENT", check=False).returncode == 0:
        return ()
    account = pwd.getpwuid(os.getuid())
    name = account.pw_gecos.split(",")[0].strip() or account.pw_name
    return ("-c", f"user.name={name}", "-c", f"user.email={account.pw_name}@{socket.gethostname()}")


def upstream(config):
    """The branch of CONFIG's checkout: (its name, origin's ref of it)."""
    branch = git(config, "symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip()
    if not branch:
        raise Stopped(f"{config} is on no branch (a detached HEAD)")
    return branch, f"origin/{branch}"


@contextlib.contextmanager
def worktree(config, ref):
    """A throwaway worktree of CONFIG at REF, on no branch."""
    base = Path(tempfile.mkdtemp(prefix="roster-apply-"))
    tree = base / "config"
    try:
        git(config, "worktree", "add", "--quiet", "--detach", str(tree), ref)
        yield tree
    finally:
        git(config, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(base, ignore_errors=True)


def publish(config, change, message, say=print, record=False):
    """Make CHANGE(roster path), an exit status, on origin's newest roster, commit it as
    MESSAGE and push it: (its status, the commit, None when it changed nothing). RECORD
    commits one that changed nothing too, so the history names what MESSAGE does."""
    branch, ref = upstream(config)
    for attempt in range(1, PUSHES + 1):
        if why := sync.fetch(config):
            raise Stopped(f"the config could not be fetched: {why}")
        with worktree(config, ref) as tree:
            status = change(tree / ROSTER)
            if status:
                return status, None
            changed = git(tree, "status", "--porcelain", "--untracked-files=no").stdout.strip()
            if not (changed or record):
                return 0, None
            say(git(tree, "diff", "--unified=0", "--", ROSTER).stdout.rstrip())
            say(f"\ncommitting ({message}): the config's checks run first, a few minutes")
            empty = [] if changed else ["--allow-empty"]
            git(tree, *identity(tree), "commit", "--quiet", *empty, "-m", message, "--", ROSTER)
            commit = git(tree, "rev-parse", "HEAD").stdout.strip()
            pushed = git(tree, "push", "--quiet", "origin", f"HEAD:{branch}", check=False)
        if pushed.returncode == 0:
            say(f"pushed {commit[:8]}")
            return 0, commit
        before = git(config, "rev-parse", ref).stdout
        if sync.fetch(config) or git(config, "rev-parse", ref).stdout == before or attempt == PUSHES:
            raise Stopped(f"the push was refused, nothing was applied: {pushed.stderr.strip()}")
        say("someone pushed meanwhile: made again on the newest roster")
    raise AssertionError("unreachable")


def move_config(config, commit, say=print, call=subprocess.run, sleep=time.sleep):
    """Bring the config of this checkout to its origin (sync.py), between two playbooks of a
    deploy that reads it, and see that COMMIT is in it."""
    told = False
    while True:
        done = call(
            [sys.executable, str(ROOT / "scripts/deepops/sync.py"), "--config-only", "--wait"], cwd=ROOT
        )
        if done.returncode != sync.BUSY:
            break
        if not told:
            say("waiting for that run to end; Ctrl-C leaves the change pushed and not applied")
            told = True
        sleep(BUSY_WAIT)
    if done.returncode != 0:
        raise Stopped("sync.py did not move the config")
    if commit and git(config, "merge-base", "--is-ancestor", commit, "HEAD", check=False).returncode != 0:
        raise Stopped(f"{config} did not take {commit[:8]}: see what sync.py said above")


def playbooks_of(config, commit):
    """The names of the playbooks an edit puts behind: the roster's, and for COMMIT those of
    each reader of a role it granted or took back (component_expected)."""
    names = {ROSTER_PLAYBOOK}
    if commit:
        before = component_expected.state(config, None, f"{commit}^")
        after = component_expected.state(config, None, commit)
        for host, components in component_expected.moved(before.sources, after.sources).items():
            row = after.playbooks.get(host, {})
            names |= {
                Path(row[c]).stem for c in components if c in row and c not in after.holds.get(host, {})
            }
    return sorted(names)


def run_deploy(names, password, call=subprocess.run):
    done = call([sys.executable, str(ROOT / "scripts/deepops/deploy.py"), "--only", ",".join(names)],
                cwd=ROOT, input=f"{password}\n", text=True)  # fmt: skip
    if done.returncode != 0:
        raise Stopped("the deploy did not finish")


def run_playbook(playbook, variables, password, why, call=subprocess.run):
    """PLAYBOOK with VARIABLES ({name: text}); Stopped with WHY when it fails."""
    tool = shutil.which("ansible-playbook", path=str(Path(sys.executable).parent)) or "ansible-playbook"
    argv = [tool, playbook, "-e", json.dumps(variables)]
    if password:
        argv[1:1] = ["--become-password-file", "-"]
    done = call(
        argv, cwd=ROOT, input=f"{password}\n" if password else "", text=True, env=deploy.environment()
    )
    if done.returncode != 0:
        raise Stopped(why)


def first_password(command, login, say=print, call=subprocess.run):
    """Make LOGIN's first password with COMMAND where they have none, on the directory's
    server. The program itself prints it to this terminal: through Ansible it would be in
    the run's record."""
    if not Path(command).exists():
        say(f"Their first password, on the directory's server: sudo {Path(command).name} --first {login}")
        return
    if call(["sudo", command, "--first", login]).returncode != 0:
        raise Stopped("the first password was not made")


def finish(config, login, commit=None, active=lambda: True, password_command=None, say=print, key=None):
    """Every step after the push, for LOGIN (ACTIVE(): they may log in, asked once the
    config is here), whose first password PASSWORD_COMMAND makes (None: no directory of
    deepops' own). With KEY, their SSH public key, they log in by that: it goes into their
    home, and no password is made."""
    try:
        move_config(config, commit, say)
        names = playbooks_of(config, commit)
        password = deploy.become_password("BECOME password (empty: sudo asks none): ")
        run_deploy(names, password)
        stays = active()
        if stays:
            run_playbook(CHECK, {"people_check_logins": login}, password,
                         f"{login} does not have everything yet: see the failed checks above")  # fmt: skip
            if key:
                run_playbook(KEY, {"people_key_login": login, "people_key": key}, password,
                             f"{login}'s SSH key was not written")  # fmt: skip
                if password_command:
                    say(
                        f"No password was made; if they ask for one: sudo {Path(password_command).name} --first {login}"
                    )
            elif password_command:
                first_password(password_command, login, say)
    except (Stopped, KeyboardInterrupt) as why:
        say(f"\nstopped: {str(why) or 'interrupted'}")
        say(f"What was done stays. Finish it with: uv run scripts/deepops/people.py apply {login}")
        return 1
    say(f"\n{login}: done" + (", ready to use the cluster" if stays else ""))
    return 0
