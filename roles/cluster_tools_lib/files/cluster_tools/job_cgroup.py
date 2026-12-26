"""job_cgroup: whose a process is, from its /proc/<pid>/cgroup, by the kernel's cgroup
structure, never by a directory's name.

    kind, keys = classify(text)
    path = job_path(text)       the job directory, under the cgroup v2 root
    paths = scopes(root)        every slurmstepd scope under the cgroup v2 root ROOT
    paths = job_dirs(root)      every job directory under them
    uid = owner(counts)         whose a job is, from its processes' uids

Slurm puts every process of a job under one job directory: on cgroup v2 a child of
slurmstepd.scope (or <node>_slurmstepd.scope) other than "system", slurmstepd's waiting
area; on cgroup v1 a child of /slurm/uid_<uid> (or /slurm_<node>/...). That directory's
name is the job's cgroup KEY, opaque here: job_<id> up to Slurm 25.11 (and with
CgroupJobIdPaths=yes), the job's SLUID from 26.05 on. Which job id a key is comes from
Slurm (scontrol listpids), never from the name.

Slurm's scope sits in slices alone (system.slice, or those of cgroup.conf's CgroupSlice),
never below user.slice or inside another unit: those parts of the tree are delegated, and
a person or a container names directories there as it likes (`systemd-run --user --scope
--unit=slurmstepd`).

KIND is job (KEYS: the job directories,
one in practice), slurm (in Slurm's hierarchy, in no job), none (outside it) or bad
(not a cgroup file: fail closed). The one other reader is the epilog's bash
(roles/slurm shared/lib/epilog-job-scope.sh); tests/lib/slurm_cgroups.json is the spec
both are tested on. Python 3.9 or newer, standard library only.
"""

import os
import re

from . import procfs

LINE = re.compile(r"^[0-9]+:[^:]*:(/.*)$")
SCOPE = re.compile(r"^(?:.+_)?slurmstepd(?:_.+)?\.scope$")
V1_ROOT = re.compile(r"^slurm(?:_.+)?$")
V1_USER = re.compile(r"^uid_[0-9]+$")
# How deep in slices Slurm's scope may sit: system.slice/slurmstepd.scope by default, or
# under the slice cgroup.conf's CgroupSlice names (a nested slice is a directory each).
SLICE_DEPTH = 4


def _scope(parts):
    """Where Slurm's scope is among PARTS, a cgroup's path, or None: a directory of its
    name counts only where root alone makes directories."""
    at = next((i for i, part in enumerate(parts) if SCOPE.match(part)), None)
    if at is None or parts[0] == "user.slice" or not all(p.endswith(".slice") for p in parts[:at]):
        return None
    return at


def _path(path):
    """(kind, key) of one hierarchy's PATH."""
    parts = [p for p in path.split("/") if p]
    at = _scope(parts)
    if at is not None:
        below = parts[at + 1] if at + 1 < len(parts) else "system"
        return ("slurm", "") if below == "system" else ("job", below)
    if parts and V1_ROOT.match(parts[0]):
        if len(parts) > 2 and V1_USER.match(parts[1]):
            return "job", parts[2]
        return "slurm", ""
    return "none", ""


def classify(text):
    """(kind, [key]) of the contents of /proc/<pid>/cgroup."""
    lines = procfs.lines(text)
    if not lines:
        return "bad", []
    kinds, keys = set(), []
    for line in lines:
        match = LINE.match(line)
        if not match:
            return "bad", []
        kind, key = _path(match[1])
        kinds.add(kind)
        if key and key not in keys:
            keys.append(key)
    if keys:
        return "job", keys
    return ("slurm" if "slurm" in kinds else "none"), []


def job_path(text):
    """The job directory of the contents of /proc/<pid>/cgroup, as a path under the
    cgroup v2 root ("/system.slice/slurmstepd.scope/job_7"), or None for a process in no
    job, on cgroup v1 (its controllers each have a tree) or with an unreadable file."""
    lines = procfs.lines(text)
    if len(lines) != 1:
        return None
    match = LINE.match(lines[0])
    parts = [p for p in match[1].split("/") if p] if match else []
    at = _scope(parts)
    if at is None or parts[at + 1 : at + 2] in ([], ["system"]):
        return None
    return "/" + "/".join(parts[: at + 2])


def owner(counts):
    """The uid a job runs as: the most common among its processes (COUNTS, a Counter of
    uids) other than root, whose are slurmstepd's; 0 where every one is root's."""
    people = [uid for uid, _ in counts.most_common() if uid != 0]
    return people[0] if people else 0


def scopes(root):
    """Every slurmstepd scope under the cgroup v2 root ROOT, as a path below it
    ("/system.slice/slurmstepd.scope"), searched through the slices only: the one reading
    of where Slurm's jobs are in the tree."""
    found, todo = [], [("", 0)]
    while todo:
        path, depth = todo.pop()
        try:
            names = sorted(
                e.name
                for e in os.scandir(os.path.join(root, path.lstrip("/")))
                if e.is_dir(follow_symlinks=False)
            )
        except OSError:
            continue
        for name in names:
            if SCOPE.match(name):
                found.append(f"{path}/{name}")
            elif name.endswith(".slice") and depth < SLICE_DEPTH and (depth or name != "user.slice"):
                todo.append((f"{path}/{name}", depth + 1))
    return sorted(found)


def job_dirs(root):
    """Every job directory under the cgroup v2 root ROOT, as a path below it
    ("/system.slice/slurmstepd.scope/job_7"): each child of a slurmstepd scope other than
    "system", the structure job_path reads, found without a process of the job. None
    where no such scope is (no slurmd here, or cgroup v1)."""
    found = scopes(root)
    if not found:
        return None
    jobs = []
    for scope in found:
        try:
            names = sorted(
                e.name
                for e in os.scandir(os.path.join(root, scope.lstrip("/")))
                if e.is_dir(follow_symlinks=False)
            )
        except OSError:
            continue
        jobs.extend(f"{scope}/{name}" for name in names if name != "system")
    return sorted(jobs)
