#!/usr/bin/env python3
"""Refuse a push that silently undoes other commits.

A commit built on an out-of-date copy of a file and committed on top of newer history
puts the file back to an older version of itself: the commits in between are undone
without anyone saying so (it happened twice in one day with several people pushing to
one branch). For each commit being pushed, and each file it changes, this looks at the
file's earlier versions on the first-parent line: content equal to one of them, other
than the parent's own, is a step back and refused. Exactly inverting a hunk of a recent
commit while the file has other edits too is reported as a warning (on its own it is as
often a deliberate reversal). In a refused commit, deleting a file a recent commit added
is listed too (a stale tree lacks the newer files); a deletion alone is the ordinary end
of a refactor and passes.

A reversal that is meant names a commit it undoes in the message (git revert writes
"This reverts commit <hash>."): a word like "revert" alone is not enough, since messages
about backups say "restore". A merge is checked against its first parent, as the change
it lands, and its message includes those of the commits it merges.

  no_silent_revert.py push            as a pre-push hook (the pushed commits)
  no_silent_revert.py range REV...    any rev-list arguments, e.g. origin/main..HEAD
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
from push_range import push_revs  # noqa: E402

# An abbreviated commit hash in a message (git's shortest default is 7 digits).
HASH = re.compile(r"\b[0-9a-f]{7,40}\b")
# How far back a deleted file counts as recently added, and a hunk as recent.
RECENT = 30
# A hunk this many changed lines or more is too specific to be inverted by chance.
HUNK_LINES = 3


def git(*args: str, given: str | None = None) -> str:
    """What git prints, its bytes kept (a file's own line ends too)."""
    done = subprocess.run(
        ["git", *args], input=None if given is None else given.encode(), capture_output=True, check=True
    )
    return done.stdout.decode(errors="surrogateescape")


def raw_changes(fields: list[str]) -> list[tuple[str, str, str | None, str | None]]:
    """(status, path, blob before, blob after) from `--raw --no-abbrev -z` fields, None
    where the file was not there. -z keeps paths as they are: without it git quotes a
    name that is not ASCII ("caf\\351"), which then names no file and passes."""
    out = []
    for meta, path in zip(fields[0::2], fields[1::2]):
        _, _, old, new, status = meta.lstrip("\n:").split(" ")
        out.append((status[0], path, None if set(old) == {"0"} else old, None if set(new) == {"0"} else new))
    return out


FIRST_PARENT = ("--first-parent", "--diff-merges=first-parent", "--no-renames")
# Where a commit, and in it a file, begins in `git log -p`: every line of a file there is
# marked as removed or added, so none of them reads so.
COMMIT_BEGINS = re.compile(r"(?m)^\x01([0-9a-f]+)\n")
FILE_BEGINS = re.compile(r"(?m)^diff --git ")
Change = "tuple[str, str | None, str | None]"  # (status, blob before, blob after)


class Commits:
    """What TIPS and all before them did, read once: each commit's first parent, and what it
    changed against that (a merge: what it lands). One git each for the line of every side
    branch, for every question about a commit and for every pair of commits compared was six
    minutes for a push of 135 commits (2026-12-26)."""

    def __init__(self, tips: list[str]) -> None:
        self.parent: dict[str, str | None] = {}
        self.merges: set[str] = set()
        for line in git("rev-list", "--parents", "--stdin", given="\n".join(tips)).splitlines():
            rev, *parents = line.split()
            self.parent[rev] = parents[0] if parents else None
            if len(parents) > 1:
                self.merges.add(rev)
        self.changed: dict[str, dict[str, Change]] = {}
        self.touching: dict[str, list[str]] = {}  # path -> the commits read that changed it
        self._hunks: dict[str, dict[str, list[tuple[Counter, Counter]]]] = {}

    def line(self, tip: str) -> list[str]:
        """TIP's first-parent line, newest first, with what each commit on it changed read."""
        out, rev = [], tip
        while rev is not None:
            out.append(rev)
            rev = self.parent[rev]
        new = [r for r in out if r not in self.changed]
        for record in self._shown(new, "--raw", "--no-abbrev", "-z").split("\x01")[1:]:
            rev, _, rest = record.partition("\0")
            changes = raw_changes(rest.split("\0")[:-1] if rest else [])
            self.changed[rev] = {path: (status, old, new) for status, path, old, new in changes}
            for path in self.changed[rev]:
                self.touching.setdefault(path, []).append(rev)
        return out

    def _shown(self, revs: list[str], *how: str) -> str:
        """What `git log HOW` shows of each of REVS, by one git; each begins with its hash."""
        if not revs:
            return ""
        return git(
            "log", "--no-walk=unsorted", "--stdin", *FIRST_PARENT, *how, "--format=%x01%H",
            given="\n".join(revs),
        )  # fmt: skip

    def read_hunks(self, revs: list[str]) -> None:
        """What hunks() says of REVS, of all of them by one git."""
        shown = self._shown([r for r in revs if r not in self._hunks], "-p", "-U0", "--no-color")
        records = COMMIT_BEGINS.split(shown)
        for rev, patch in zip(records[1::2], records[2::2]):
            files = FILE_BEGINS.split(patch)[1:]
            # In the order of the raw changes; a file that became a link is two: gone, and new.
            named = [p for p, change in self.changed[rev].items() for _ in range(1 + (change[0] == "T"))]
            if len(files) != len(named):
                raise ValueError(f"{rev}: git shows {len(files)} files of {len(named)} changed")
            self._hunks[rev] = found = {}
            for path, text in zip(named, files):
                found.setdefault(path, []).extend(hunks_of(text))

    def hunks(self, rev: str, path: str) -> list[tuple[Counter, Counter]]:
        """Each hunk of what REV changed in PATH as (removed lines, added lines); none of a root,
        which has no parent to compare with."""
        return self._hunks[rev].get(path, []) if self.parent[rev] else []


class History:
    """A first-parent line, and each path's changes on it. Every commit on the line has its
    parent there too."""

    def __init__(self, commits: Commits, tip: str) -> None:
        self.commits = commits
        self.line = commits.line(tip)
        self.position = {rev: k for k, rev in enumerate(self.line)}

    def changes(self, parent: str, path: str) -> list[tuple[str, str, str | None]]:
        """(commit, status, blob just before it) for each commit on PARENT's first-parent
        line that changed PATH, newest first."""
        start = self.position[parent]
        found = sorted(
            (k, rev)
            for rev in self.commits.touching.get(path, [])
            if (k := self.position.get(rev, -1)) >= start
        )
        return [(rev, *self.commits.changed[rev][path][:2]) for _, rev in found]

    def recent(self, parent: str) -> set[str]:
        start = self.position[parent]
        return set(self.line[start : start + RECENT])


def subject(rev: str) -> str:
    return f"{rev[:12]} {git('log', '-1', '--format=%s', rev).strip()}"


def hunks_of(diff: str) -> list[tuple[Counter, Counter]]:
    """Each hunk of one file's DIFF as (removed lines, added lines)."""
    out, removed, added = [], Counter(), Counter()
    for line in diff.splitlines():
        if line.startswith("@@"):
            if removed or added:
                out.append((removed, added))
            removed, added = Counter(), Counter()
        elif line.startswith("-") and not line.startswith("---"):
            removed[line[1:]] += 1
        elif line.startswith("+") and not line.startswith("+++"):
            added[line[1:]] += 1
    if removed or added:
        out.append((removed, added))
    return out


def inverted_hunk(commits: Commits, commit: str, path: str, revs: list[str]) -> str | None:
    """The first recent commit one of whose hunks `commit` exactly inverts in `path`: the
    hunks of `commit` that remove what it added remove all of it and add back only what
    it removed (nothing new in its place, unlike a rewrite). A stale copy with the
    author's own edits elsewhere in the file does that while the file as a whole is new.
    An own edit inside the same hunk looks like a rewrite and is not caught."""
    commits.read_hunks([commit, *revs])
    mine = commits.hunks(commit, path)
    for rev in revs:
        for their_removed, their_added in commits.hunks(rev, path):
            if sum(their_removed.values()) + sum(their_added.values()) < HUNK_LINES:
                continue
            touched = [(r, a) for r, a in mine if (r & their_added) or (a & their_removed)]
            removed = sum((r for r, _ in touched), Counter())
            added = sum((a for _, a in touched), Counter())
            if (
                touched
                and not (their_added - removed)
                and not (added - their_removed)
                and not (their_removed - added)
            ):
                return rev
    return None


def named(message: str, revs: list[str]) -> bool:
    """Whether the message names one of revs by a hash prefix."""
    words = HASH.findall(message.lower())
    return any(rev.startswith(word) for word in words for rev in revs)


def findings_for(commit: str, history: History) -> tuple[list[str], list[str]]:
    """(refusals, warnings) for one commit. A whole file back to an older version, or a
    recently deleted one back as it was, is a refusal, with the newer files the same
    commit deletes; an exactly inverted hunk alone is a warning (in history it marked
    deliberate reversals as often as not). A finding whose undone commit the message
    names is meant and dropped."""
    commits = history.commits
    parent = commits.parent[commit]
    if not parent:
        return [], []  # a root has nothing to undo
    back, deleted, inverted = [], [], []  # (text, the commits it undoes)
    recent = history.recent(parent)
    for path, (status, _, new) in commits.changed[commit].items():
        earlier = history.changes(parent, path)
        if status == "M":
            touching = [rev for rev, _, _ in earlier]
            for k, (_, _, before) in enumerate(earlier):
                if before == new:
                    undone = touching[: k + 1]
                    text = ", ".join(subject(r) for r in undone)
                    back.append((f"{path} goes back to its content before {text}", undone))
                    break
            else:
                rev = inverted_hunk(commits, commit, path, [r for r in touching if r in recent])
                if rev:
                    inverted.append((f"{path} undoes a change of {subject(rev)}", [rev]))
        elif status == "A":
            # A recently deleted file back exactly as it was: a stale tree resurrects it.
            gone = next(((rev, old) for rev, s, old in earlier if s == "D"), None)
            if gone and gone[0] in recent and gone[1] == new:
                back.append((f"{path} comes back as it was before {subject(gone[0])} deleted it", [gone[0]]))
        elif status == "D":
            added = next((rev for rev, s, _ in earlier if s == "A"), None)
            if added in recent:
                deleted.append((f"{path} is deleted, added by {subject(added)}", [added]))
    if not back and not inverted:
        return [], []
    # A merge lands what it merges: its message stands with theirs.
    said = [f"{parent}..{commit}"] if commit in commits.merges else ["-1", commit]
    message = git("log", "--format=%B", *said)
    back, inverted = ([f for f in found if not named(message, f[1])] for found in (back, inverted))
    head = subject(commit)
    if back:  # a stale tree: everything it undid is part of the refusal
        return [f"{head}: {text}" for text, _ in back + inverted + deleted], []
    return [], [f"{head}: {text}" for text, _ in inverted]


def check(revs: list[str]) -> tuple[list[str], list[str]]:
    refused, warned = [], []
    # One history per line the commits lie on, read from its newest commit: the branch
    # a merge brought in is its own line, which the merge's first parent never passes.
    newest_first = git("rev-list", "--topo-order", *revs).split()
    commits = Commits(newest_first)
    histories: dict[str, History] = {}
    for commit in newest_first:
        if commit not in histories:
            history = History(commits, commit)
            for rev in history.line:
                histories.setdefault(rev, history)
    commits.read_hunks(newest_first)
    for commit in reversed(newest_first):
        r, w = findings_for(commit, histories[commit])
        refused += r
        warned += w
    return refused, warned


def main(argv: list[str]) -> int:
    # Paths and messages keep git's bytes (surrogateescape, so a path goes back to git
    # as it came) and print as those bytes, as git and ls print them; never a traceback.
    sys.stdout.reconfigure(errors="surrogateescape")
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["push", "range"])
    parser.add_argument("revs", nargs=argparse.REMAINDER, metavar="REV", help="range: rev-list arguments")
    args = parser.parse_args(argv)
    if args.command == "push" and args.revs:
        parser.error("push takes no REV")
    if args.command == "range":
        sets = [args.revs]
    else:
        sets = push_revs()
    refused, warned = [], []
    for revs in sets:
        r, w = check(revs)
        refused += r
        warned += w
    if warned:
        print("Check that these reversals are meant (name the commit undone in the message to silence this):")
        print("\n".join(f"  {f}" for f in warned))
    if refused:
        print("A commit undoes newer commits without saying so (an out-of-date copy committed on top?):")
        print("\n".join(f"  {f}" for f in refused))
        print(
            "Rebase onto the remote and redo the change, or name the commit it undoes in the message"
            " if it is meant (git revert does)."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
