#!/usr/bin/env python3
"""Bring the shared checkouts (this clone and its site config) up to their remote, never
under a running deploy.

A deploy reads roles, templates and config files from these checkouts while it runs,
some of them only when a task reaches them; moving the checkout under it can hand it a
mix of two commits. That happened twice in one evening (2026-11-23), each time from a
hand-written "is a run going?" check that was wrong. This holds exclusive the checkouts
locks every ansible-playbook run holds shared for its whole life (previews too;
scripts/deepops/deploy_lock.py): each checkout's own, in the account's directory and in
the one every administrator of the host shares. It refuses while a run of any account reads
them, naming it, or with --wait takes its turn: a wide deploy lets the checkouts go between
two playbooks (deploy.py), and plans the rest again on what this brought. No run can start
while it moves the checkouts. It holds them alone
for the moves only (the fetch comes before, a second at most): the report after them
took minutes on a loaded host, and a deploy started then was refused. The report runs
with them held shared: runs may start, another sync may not move the trees it reads. A
run starting during the moves waits for them (DEEPOPS_SYNC_WAIT, 60 s; run_lock.py).

A checkout whose origin cannot be read (no network, no right to it, no key) stops the sync
with git's own words and status 1, and neither moves: the two are read as one state.

Each checkout moves only forward (git merge --ff-only) and only when its tracked files
are unchanged; anything else is said and left as it is. Its submodules (Kubespray) follow
to the commits it records, but one holding commits of its own. When one moves, it says which
hosts' expected component versions and sources changed and which playbooks deploy them,
and writes the expected component state where the Prometheus host's node_exporter reads
it (component_expected.py; roles/textfile_keep makes the directory on that host), so
ComponentVersionNotPinned and ComponentNotDeployed expect what the checkouts now hold: a
pin bump or a fix cannot pass unseen. Where that directory is not (another machine runs
Prometheus, or prometheus.yml has not run since) it says so and moves on; the next
prometheus.yml run writes it.

  sync.py            fast-forward this clone and its config to origin's branch
  sync.py --wait     the same, between two playbooks of a deploy under way
  sync.py --dry-run  say what would move, move nothing
"""

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import deploy_lock  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BUSY = 75  # EX_TEMPFAIL (sysexits.h): a run reads the checkouts, try again once it ended
WAIT = 3600  # seconds --wait waits by default
REFETCH = 20  # seconds the fetch after a wait may take: it holds the checkouts


def git(repo: Path, *args: str, check: bool = True, timeout=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, errors="replace", check=check, timeout=timeout,
    )  # fmt: skip


def fetch(repo: Path, timeout=None) -> str:
    """REPO's remote refs brought up to date; no file a run reads moves. Why it could not,
    or empty: without it a checkout looks up to date at whatever was fetched last."""
    try:
        done = git(repo, "fetch", "--quiet", "origin", check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"git fetch took more than {timeout} s"
    if done.returncode == 0:
        return ""
    return done.stderr.strip() or f"git fetch exited {done.returncode}"


def settle(repo: Path) -> str:
    """REPO's checked-out submodules moved to the commits it records, in words that follow
    its own ("" with none to move). git merge moves the record alone: the checkout then
    read as changed by hand, and every later sync left the clone where it was."""
    said = ""
    for line in git(repo, "submodule", "status").stdout.splitlines():
        if not line.startswith("+"):  # "-": never checked out here, " ": where it belongs
            continue
        path = line[1:].split()[1]
        if git(repo / path, "rev-list", "-1", "HEAD", "--not", "--remotes", "--tags").stdout.strip():
            said += f"; {path} holds commits no remote has, left alone"
            continue
        done = git(repo, "submodule", "update", "--quiet", "--", path, check=False)
        if done.returncode:
            said += f"; {path} not moved: {(done.stderr.strip() or 'git said nothing').splitlines()[-1]}"
        else:
            said += f"; {path} moved too (./scripts/setup.sh builds what is made from it)"
    return said


def in_the_way(repo: Path, upstream: str) -> tuple[list[str], list[str]]:
    """Of the files UPSTREAM brings, those already here untracked: (the same as it brings,
    other ones). A deploy writes a new secret into the config, and its commit comes back
    from another clone: git refuses to move over the file it would write."""
    brought = git(repo, "diff", "--name-only", "-z", "--diff-filter=A", "HEAD", upstream).stdout.split("\0")
    here = [f for f in brought if f and (repo / f).is_file()]
    same = [
        f
        for f in here
        if git(repo, "hash-object", "--", f).stdout == git(repo, "rev-parse", f"{upstream}:{f}").stdout
    ]
    return same, [f for f in here if f not in same]


def forward(repo: Path, dry_run: bool) -> tuple[str, str, str]:
    """Fast-forward REPO's checked-out branch to its fetched upstream: (what happened, in words,
    the commit it was at, the commit it is at now or would be at: equal when it stays)."""
    name = repo.name if repo != ROOT else "deepops"
    head = git(repo, "rev-parse", "HEAD", check=False).stdout.strip()
    branch = git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip()
    if not branch:
        return f"{name}: detached HEAD, left alone", head, head
    if git(repo, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all").stdout.strip():
        return f"{name}: tracked files changed here, left alone (commit or discard them first)", head, head
    upstream = f"origin/{branch}"
    new = git(repo, "rev-parse", "--verify", "--quiet", upstream, check=False).stdout.strip()
    if not new:
        return f"{name}: {branch} is on no remote, left alone", head, head
    if head == new:
        return f"{name}: up to date at {head[:8]}{'' if dry_run else settle(repo)}", head, head
    if git(repo, "merge-base", "--is-ancestor", "HEAD", upstream, check=False).returncode != 0:
        return f"{name}: {branch} has commits {upstream} lacks, left alone", head, head
    same, other = in_the_way(repo, upstream)
    if other:
        return (
            f"{name}: {', '.join(other)} here, untracked, is not what {upstream} brings, left alone",
            head,
            head,
        )
    if dry_run:
        return f"{name}: would move {head[:8]} -> {new[:8]}", head, new
    if same:  # tracked as it comes, so git keeps the file in place
        git(repo, "add", "--force", "--", *same)
    git(repo, "merge", "--ff-only", "--quiet", upstream)
    return f"{name}: moved {head[:8]} -> {new[:8]}{settle(repo)}", head, new


def uninstalled() -> list[str]:
    """What of the collections and Galaxy roles this checkout pins is not installed as it
    pins them, in lines: a move brings the pins alone (scripts/deepops/galaxy.py installs
    them), and a playbook then runs the modules of the versions before."""
    import galaxy

    return [f"{p}: uv run scripts/deepops/galaxy.py" for p in galaxy.problems()]


def expected_report(config: Path, revs: dict, dry_run: bool) -> list[str]:
    """What the move changes in each host's expected component versions and sources,
    the playbooks that deploy them, and (unless DRY_RUN) the expected state written for
    the alerts. REVS: {repo: (old, new)}. After a move the new side is the working
    trees; a dry run reads the commits it would move to."""
    try:
        import component_expected
        import component_playbooks
    except ImportError as e:  # run without the repository's environment (uv run)
        return [f"components: not worked out ({e}; run it as uv run {Path(__file__).name})"]
    (old, new), (cold, cnew) = revs[ROOT], revs.get(config, (None, None))
    before, after = component_expected.moved_states(
        config, (old, cold), (new if dry_run else None, (cnew if dry_run else None) if cold else None)
    )
    playbooks = component_playbooks.playbooks()
    lines = component_expected.report(before, after, playbooks)
    if not dry_run:
        lines += uninstalled()
        lines.append(write_expected(component_expected, config, after, playbooks))
    return lines


def write_expected(component_expected, config: Path, current, playbooks) -> str:
    """Write CURRENT where this machine's node_exporter reads it, or say why not. Never
    fails the sync: the alerts keep the last state written until prometheus.yml runs."""
    where = component_expected.expected_path(config)
    if where is None:
        return "expected component state: not written (component_expected_dir does not resolve)"
    if not where.parent.is_dir():
        return (
            f"expected component state: not written ({where.parent} is not on this machine: "
            "the next prometheus.yml run writes it on the Prometheus host)"
        )
    try:
        component_expected.write(where, component_expected.textfile(current, playbooks))
    except OSError as e:
        return f"expected component state: not written ({e}; the next prometheus.yml run writes it)"
    return f"expected component state: written to {where}"


def main(argv: list[str]) -> int:
    parser = cli.parser(__doc__)
    parser.add_argument("--dry-run", action="store_true", help="say what would move, move nothing")
    parser.add_argument(
        "--config-only",
        action="store_true",
        help="move the site config alone (a change of the roster brings no newer deepops with it)",
    )
    parser.add_argument(
        "--wait",
        type=int,
        nargs="?",
        const=WAIT,
        default=0,
        metavar="SECONDS",
        help=f"take a turn between two playbooks of a deploy under way, waiting this long for it ({WAIT})",
    )
    opts = parser.parse_args(argv[1:])
    if opts.wait < 0:
        parser.error("--wait takes a number of seconds")

    config = [ROOT / "config"] if (ROOT / "config" / ".git").exists() else []
    if opts.config_only and not config:
        parser.error(f"{ROOT / 'config'} is no checkout of its own")
    repos = config if opts.config_only else [ROOT, *config]
    # The fetch moves no file a run reads: before the locks, so they are held for the
    # moves alone (a run starting meanwhile waits for them, DEEPOPS_SYNC_WAIT).
    failed = {repo: why for repo in repos if (why := fetch(repo))}
    for repo, why in failed.items():
        print(f"sync: {repo} could not be fetched, nothing moved:\n{why}", file=sys.stderr)
    if failed:
        return 1
    holder = f"pid {os.getpid()}, scripts/deepops/sync.py moving the shared checkouts, {deploy_lock.since()}"
    asked = time.monotonic()
    held, busy = deploy_lock.hold_checkouts(
        holder, [str(r) for r in repos], wait=opts.wait, say=lambda line: print(f"sync: {line}", flush=True)
    )
    try:
        if busy:
            for by in busy:
                print(f"sync: a run reads the checkouts ({by}); not moving them", file=sys.stderr)
            if not opts.wait:
                print("sync: --wait takes a turn between two playbooks of a deploy", file=sys.stderr)
            return BUSY
        start = time.monotonic()
        if start - asked > REFETCH:  # what was pushed during the wait comes too
            for repo in repos:
                if why := fetch(repo, REFETCH):
                    print(f"sync: {repo} moves to what was fetched before the wait: {why}", file=sys.stderr)
        revs = {}
        if opts.config_only:
            here = git(ROOT, "rev-parse", "HEAD").stdout.strip()
            revs[ROOT] = (here, here)
        for repo in repos:
            said, old, new = forward(repo, opts.dry_run)
            print(said)
            revs[repo] = (old, new)
        # Moved: runs may start; another sync may not move the trees the report reads.
        deploy_lock.share_held(held)
        print(f"sync: the checkouts were held alone for {time.monotonic() - start:.1f} s")
        if any(old != new for old, new in revs.values()):
            print("\n".join(expected_report(ROOT / "config", revs, opts.dry_run)))
        return 0
    finally:
        for fd in held:
            os.close(fd)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
