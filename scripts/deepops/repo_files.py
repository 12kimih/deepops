"""The repository's files as git tracks them: the one listing every tool and test reads.

    tracked(*pathspecs, root=ROOT)     -> sorted paths of tracked files present in the tree
    submodules(*pathspecs, root=ROOT)  -> sorted paths of the submodules, checked out or not

What a commit holds, staged files included, never what git ignores or does not know:
Galaxy's roles under roles/galaxy, environments, caches, another session's unfinished
file in a shared tree. A tool that globs the tree sees those too and passes or fails on
what is not the repository. A file deleted but not yet staged is left out, so a check
never fails on a file that is gone. A pathspec's * also matches /, so roles/*/tasks/*.yml
includes subdirectories. DEPLOYS are the whole deploys, one per kind of cluster (KINDS:
each with the inventory group of its hosts), each importing every component's own
playbook in its order (imports()). Standard library only.
"""

import posixpath
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Each kind's whole deploy and the inventory group of its hosts.
KINDS = {
    "playbooks/slurm-cluster.yml": "slurm-cluster",
    "playbooks/k8s-cluster.yml": "k8s_cluster",
    "playbooks/server-cluster.yml": "server-cluster",
}
DEPLOYS = tuple(KINDS)
IMPORT = re.compile(r"(?m)^\s*(?:- )?import_playbook:\s*(\S+)")


def imports(text, playbook):
    """Every playbook PLAYBOOK imports, at any depth, in the order a run reaches them;
    TEXT(path) reads a repository file (each import names a path beside its importer),
    None for one outside the repository's own files (a submodule's: Kubespray's
    cluster.yml), which is listed and not read."""
    out = {}

    def walk(path):
        for name in IMPORT.findall(text(path) or ""):
            child = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
            if child not in out:
                out[child] = None
                walk(child)

    walk(playbook)
    return list(out)


def tracked(*pathspecs, root=ROOT):
    # surrogateescape: a name that is not UTF-8 comes back as the same bytes (os.fsdecode).
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *pathspecs],
        cwd=root,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=True,
    ).stdout
    # A file in conflict is listed once for each of its stages.
    return [root / name for name in sorted(set(filter(None, out.split("\0")))) if (root / name).is_file()]


def submodules(*pathspecs, root=ROOT):
    """The index's entries of mode 160000: a commit of another repository, a directory
    here, so none of tracked()'s files."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--stage", "--", *pathspecs],
        cwd=root,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=True,
    ).stdout
    entries = (entry.split("\t", 1) for entry in out.split("\0") if entry.startswith("160000 "))
    return sorted(root / name for _, name in entries)
