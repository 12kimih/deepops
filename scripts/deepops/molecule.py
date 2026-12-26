#!/usr/bin/env python3
"""The roles' molecule scenarios: which run on which platform, and one way to run them.

Usage:
  molecule.py list                      the runs CI makes, ROLE/SCENARIO@PLATFORM, as JSON
  molecule.py reached [--from REV]      the scenarios that stand on what changed since REV
                                        (default: where this branch left origin/main), each
                                        with a changed file it runs or reads
  molecule.py test [-j N] [--from REV] [NAME..]
                                        `molecule test` of each run NAME selects (default:
                                        every one, or with --from those reached names); NAME is
                                        ROLE, ROLE/SCENARIO, ROLE@PLATFORM or
                                        ROLE/SCENARIO@PLATFORM; -j: N runs at once

Every scenario lives in roles/<role>/molecule/<scenario>/ and starts from
.config/molecule/config.yml (the driver and Ansible paths, and one platform whose image
is the run's: DEEPOPS_MOLECULE_IMAGE). A scenario runs on every platform of
deepops_platforms (roles/platforms/vars/main.yml) its role is not pending on, in that
platform's image: a role leaves a platform's pending list only with its scenarios
passing there. CI runs each as a job of its own, so one failure never hides the next
(`molecule test --all` stops at the first). A scenario CI does not run is in EXCLUDED
with its reason; every other one is listed.

Running through here names each run's container after the role and the platform
(DEEPOPS_MOLECULE_INSTANCE), and gives each run a working directory of its own
(MOLECULE_EPHEMERAL_DIRECTORY, under molecule's cache): molecule keys its own by the
scenario's name alone, so one scenario on two platforms at once shared its inventory and
state, and one run created or destroyed the other's container. Each run also has an
Ansible home of its own (ANSIBLE_HOME, beside that directory): molecule links the role
there under its Galaxy name, and two runs of one role at once raced to make that link
("File exists"), as did runs from two checkouts of one user. Two runs at once on one
Docker host thus never share. -j runs no more at once than root's inotify instances leave
room for (INOTIFY_PER_RUN), as each container's systemd stops without them; where
Docker keeps its storage in memory (tmpfs), what a container writes is memory, so each
may use its share of the memory that storage has free (memory_share; DEEPOPS_MOLECULE_MEMORY
chooses otherwise). Each container gets the CPUs this run may use
(DEEPOPS_MOLECULE_CPUS, from cluster_tools' cpus.py; set it to choose), shared out among
the runs -j makes at once, each of which writes its output to a log of its own. The container
has SYS_ADMIN and the host's cgroup tree, so `test` refuses on a host DeepOps deployed
(one that has its component or deploy record): never on a cluster's own machines. CI and
local runs take the same path: the list is the repository's, never a hand copy.
"""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import unrecorded  # noqa: E402
from repo_files import ROOT, tracked  # noqa: E402

# The package's parent, never the package's own directory: on the path, its modules
# (rich.py, config.py) would hide the PyPI packages and the modules of those names.
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import cpus  # noqa: E402

# What one run's container takes of root's inotify instances: systemd as its init, with
# journald, udevd and logind, holds about a dozen (11, Rocky Linux 10's systemd 257). The
# kernel bounds them per user (fs.inotify.max_user_instances, 128 by default), and every
# container's processes are root's: past the bound the next container's systemd stops at
# once ("Failed to allocate manager object: Too many open files"), and its run fails at
# its first task as Ansible's "Failed to create temporary directory".
INOTIFY_PER_RUN = 16
INOTIFY_LIMIT = Path("/proc/sys/fs/inotify/max_user_instances")
# Where Docker keeps its storage in memory (a diskless host's tmpfs root), every file a
# container writes is memory charged to it: the default (.config/molecule/config.yml,
# MEMORY_FLOOR) is too little for a scenario that writes a node image (warewulf's, some
# 4 GiB) or installs a CUDA toolkit (its runfile, the unpacked copy and the tree, some
# 19 GiB), and the kernel kills it (rc -9; a fixed 16g did that to CUDA's, 2026-12). Each
# container may use an equal share of what the storage has free, never less than the floor.
MEMORY_FLOOR = 4 << 30

# ROLE/SCENARIO: why CI does not run it.
EXCLUDED = {
    "cluster_tools_lib/shadow": "the box gives up all but two of root's capabilities, one of which a container's "
    "root lacks (capset); its plays run in a virtual machine of each platform instead",
    "mofed/default": "it builds kernel modules and an initramfs for the kernel the platform runs, and a "
    "container has its host's: run playbooks/utilities/mofed.yml on a machine of the platform",
}

# The role defaults that name a DeepOps host's own records: (file, variable).
HOST_RECORDS = (
    ("roles/deepops_paths/defaults/main.yml", "deepops_component_record"),
    ("roles/deploy_record/defaults/main.yml", "deploy_record_fact"),
)


def scenarios():
    """Every tracked scenario, ROLE/SCENARIO, sorted."""
    return sorted(
        "/".join(p.relative_to(ROOT).parts[1:4:2]) for p in tracked("roles/*/molecule/*/molecule.yml")
    )


def platforms():
    """deepops_platforms (roles/platforms/vars/main.yml): {key: entry}."""
    import platforms as table

    return table.table()


def listed():
    """The runs CI makes, ROLE/SCENARIO@PLATFORM: every scenario not in EXCLUDED, on each
    platform its role is not pending on."""
    import platforms as table

    every = platforms()
    return [
        f"{s}@{key}"
        for s in scenarios()
        if s not in EXCLUDED
        for key in table.ported(every, [s.split("/")[0]])
    ]


def instance(role, platform):
    """The container (and inventory host) name prefix of ROLE on PLATFORM: a valid hostname."""
    return "-".join(["molecule", role.replace("_", "-"), platform.replace(".", "")]).lower()


def workdir(role, scenario, platform):
    """The working directory of one run (MOLECULE_EPHEMERAL_DIRECTORY): molecule's cache,
    one directory per role, scenario and platform."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "molecule" / "deepops" / f"{instance(role, platform)}-{scenario}"


def host_records():
    """The records of a DeepOps deploy present on this host."""
    import yaml_load

    found = []
    for rel, name in HOST_RECORDS:
        path = Path(yaml_load.load((ROOT / rel).read_text())[name])
        if path.exists():
            found.append(str(path))
    return found


def select(names):
    """NAMES (ROLE or ROLE/SCENARIO) as (the scenarios to run, None) or (None, an error)."""
    run = listed()
    if not names:
        return run, None
    chosen, unknown = [], []
    for name in names:
        if name.partition("@")[0] in EXCLUDED:
            return None, f"{name} is excluded: {EXCLUDED[name.partition('@')[0]]}"
        found = [s for s in run if name in names_of(s)]
        if not found:
            unknown.append(name)
        chosen += [s for s in found if s not in chosen]
    if unknown:
        return None, f"no molecule scenario: {', '.join(unknown)} (scenarios: {', '.join(run)})"
    return chosen, None


def left_main():
    """The commit this branch left origin/main at; HEAD where there is none."""
    for argv in (["merge-base", "HEAD", "origin/main"], ["rev-parse", "HEAD"]):
        done = subprocess.run(
            ["git", "-C", str(ROOT), *argv], capture_output=True, text=True, errors="replace"
        )
        if done.returncode == 0:
            return done.stdout.strip()
    raise SystemExit("molecule.py: no git repository to read the change from")


def reached(rev=None):
    """{ROLE/SCENARIO: a changed file it stands on} (scenarios_reached.py), of those CI runs."""
    import scenarios_reached

    return scenarios_reached.reached([s for s in scenarios() if s not in EXCLUDED], rev or left_main())


def say_reached(found, rev):
    """FOUND for a person, and as check.sh repeats it (summary:)."""
    if not found:
        return "no molecule scenario stands on this change"
    width = max(map(len, found))
    since = f" --from {rev}" if rev else " --from $(git merge-base HEAD origin/main)"
    return "\n".join(
        [f"{name:<{width}}  {why}" for name, why in sorted(found.items())]
        + [f"summary: {len(found)} molecule scenarios stand on this change: CI runs them on every "
           f"platform; before a push, on a machine of their own: molecule.py test -j 4{since}"]
    )  # fmt: skip


def names_of(run):
    """Every NAME that selects RUN (ROLE/SCENARIO@PLATFORM)."""
    scenario, _, platform = run.partition("@")
    role = scenario.split("/")[0]
    return {run, scenario, role, f"{role}@{platform}"}


def inotify_room():
    """How many more runs' containers root's inotify instances leave room for on this
    host, with its limit: (room, limit). None where the containers run elsewhere
    (DOCKER_HOST) or the limit cannot be read. Instances this user cannot see (another
    user's processes, when not root) are not counted."""
    if os.environ.get("DOCKER_HOST", "unix://").split("://")[0] != "unix":
        return None
    try:
        limit = int(INOTIFY_LIMIT.read_text())
    except (OSError, ValueError):
        return None
    used = 0
    for fds in Path("/proc").glob("[0-9]*/fd"):
        try:
            if fds.parent.stat().st_uid == 0:
                used += sum(os.readlink(fd) == "anon_inode:inotify" for fd in fds.iterdir())
        except OSError:  # gone, or another user's
            continue
    return (limit - used) // INOTIFY_PER_RUN, limit


def docker_memory_room():
    """The bytes this host's Docker can still write where it keeps its storage on tmpfs:
    the lesser of the file system's free space and the memory the kernel has available.
    None where the storage is no tmpfs, or Docker runs elsewhere (DOCKER_HOST) or cannot
    say."""
    if os.environ.get("DOCKER_HOST", "unix://").split("://")[0] != "unix":
        return None
    try:
        root = subprocess.run(
            ["docker", "info", "--format", "{{.DockerRootDir}}"],
            capture_output=True,
            text=True,
            errors="surrogateescape",  # a path
            check=True,
        ).stdout.strip()
        fstype = subprocess.run(
            ["findmnt", "--noheadings", "--output", "FSTYPE", "--target", root],
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
        ).stdout.split()
        if fstype[:1] != ["tmpfs"]:
            return None
        disk = os.statvfs(root)
        meminfo = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        available = int(meminfo["MemAvailable"].split()[0]) * 1024
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError):
        return None
    return min(disk.f_bavail * disk.f_frsize, available)


def memory_share(room, jobs):
    """Each of JOBS containers' memory, as Docker takes it, from ROOM free bytes."""
    return f"{max(room // jobs, MEMORY_FLOOR) >> 30}g"


def test(names, jobs=1):
    chosen, error = select(names)
    if error:
        print(error, file=sys.stderr)
        return 2
    records = host_records()
    if records:
        print(
            f"refused: this host has a DeepOps deploy record ({', '.join(records)}); molecule's "
            "containers get SYS_ADMIN and the host's cgroup tree: run them in CI or on a workstation",
            file=sys.stderr,
        )
        return 2
    # molecule and ansible-* from the same environment as this interpreter.
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    jobs = max(1, min(jobs, len(chosen)))
    room = inotify_room()
    if room is not None and room[0] < jobs:
        raise_it = (
            f"fs.inotify.max_user_instances ({room[1]}) leaves root room for {max(room[0], 0)} more "
            f"systemd containers; `sysctl -w fs.inotify.max_user_instances=<n>` raises it "
            "(docs/deepops/testing.md)"
        )
        if room[0] < 1:
            print(f"refused: {raise_it}", file=sys.stderr)
            return 2
        print(f"{room[0]} runs at once, not {jobs}: {raise_it}", file=sys.stderr)
        jobs = room[0]
    share = str(max(1, cpus.usable(("DEEPOPS_MOLECULE_CPUS",)) // jobs))
    memory = os.environ.get("DEEPOPS_MOLECULE_MEMORY", "")
    room = None if memory else docker_memory_room()
    if room is not None:
        memory = memory_share(room, jobs)
        print(
            f"Docker keeps its storage in memory here (tmpfs, {room >> 30}g free): "
            f"each of {jobs} containers may use {memory}",
            file=sys.stderr,
        )
    images = {key: entry["image"] for key, entry in platforms().items()}

    def run(name):
        scenario_path, _, platform = name.partition("@")
        role, scenario = scenario_path.split("/")
        work = workdir(role, scenario, platform)
        work.mkdir(parents=True, exist_ok=True)
        env = unrecorded.env(  # a test, not a run to keep
            PATH=path,
            DEEPOPS_MOLECULE_INSTANCE=instance(role, platform),
            DEEPOPS_MOLECULE_IMAGE=images[platform],
            DEEPOPS_MOLECULE_CPUS=share,
            **({"DEEPOPS_MOLECULE_MEMORY": memory} if memory else {}),
            MOLECULE_EPHEMERAL_DIRECTORY=str(work),
            ANSIBLE_HOME=str(work.with_suffix(".ansible")),
        )
        argv, cwd = ["molecule", "test", "-s", scenario], ROOT / "roles" / role
        if jobs == 1:
            print(f"==> {name}", flush=True)
            return subprocess.run(argv, cwd=cwd, env=env).returncode
        log = work.with_suffix(".log")
        print(f"==> {name} ({log})", flush=True)
        with log.open("w") as out:
            code = subprocess.run(argv, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT).returncode
        print(f"{'failed' if code else 'passed'}: {name}", flush=True)
        return code

    with ThreadPoolExecutor(jobs) as pool:
        codes = list(pool.map(run, chosen))
    failed = [name for name, code in zip(chosen, codes) if code]
    if failed:
        print(f"failed: {' '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["list", "reached", "test"])
    parser.add_argument("--from", dest="rev", metavar="REV", help="reached, test: the change since REV")
    parser.add_argument("-j", "--jobs", type=int, default=1, help="test: how many runs at once (default 1)")
    parser.add_argument(
        "names", nargs="*", metavar="ROLE[/SCENARIO]", help="test: what to run (default: every one)"
    )
    args = parser.parse_args(argv)
    if args.names and args.command != "test":
        parser.error(f"{args.command} takes no ROLE")
    if args.command == "list":
        print(json.dumps(listed()))
        return 0
    if args.command == "reached":
        print(say_reached(reached(args.rev), args.rev))
        return 0
    if args.rev:
        if args.names:
            parser.error("--from chooses the scenarios: name none")
        args.names = sorted(reached(args.rev))
        if not args.names:
            print(say_reached({}, args.rev))
            return 0
    if args.jobs < 1:
        parser.error("--jobs takes a positive number")
    return test(args.names, args.jobs)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
