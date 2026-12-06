#!/usr/bin/env python3
"""The roles' molecule scenarios: which there are, and one way to run them.

Usage:
  molecule.py list                      the scenarios CI runs, ROLE/SCENARIO, as JSON
  molecule.py test [ROLE[/SCENARIO]..]  `molecule test` of each (default: every one)

Every scenario lives in roles/<role>/molecule/<scenario>/ and starts from
.config/molecule/config.yml (the platform, driver and Ansible paths). CI runs each
scenario as a job of its own, so one failure never hides the next scenario of the same
role (`molecule test --all` stops at the first). A scenario CI does not run is in
EXCLUDED with its reason; every other one is listed.

Running through here names each role's container after the role
(DEEPOPS_MOLECULE_INSTANCE), so two roles tested at once on one Docker host never share,
or destroy, a container, and gives the container as many CPUs as this run may use
(DEEPOPS_MOLECULE_CPUS, from cluster_tools' cpus.py; set it to choose). The container
has SYS_ADMIN and the host's cgroup tree, so `test` refuses on a host DeepOps deployed
(one that has its component or deploy record): never on a cluster's own machines. CI and
local runs take the same path: the list is the repository's, never a hand copy.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import unrecorded  # noqa: E402
from repo_files import ROOT, tracked  # noqa: E402

sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files/cluster_tools"))
import cpus  # noqa: E402

# ROLE/SCENARIO: why CI does not run it. None is excluded today.
EXCLUDED = {}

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


def listed():
    """The scenarios CI runs: every one not in EXCLUDED."""
    return [s for s in scenarios() if s not in EXCLUDED]


def instance(role):
    """The container (and inventory host) name prefix of ROLE: a valid hostname."""
    return "molecule-" + role.replace("_", "-").lower()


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
        if name in EXCLUDED:
            return None, f"{name} is excluded: {EXCLUDED[name]}"
        found = [s for s in run if name in (s, s.split("/")[0])]
        if not found:
            unknown.append(name)
        chosen += [s for s in found if s not in chosen]
    if unknown:
        return None, f"no molecule scenario: {', '.join(unknown)} (scenarios: {', '.join(run)})"
    return chosen, None


def test(names):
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
    failed = []
    usable = str(cpus.usable(("DEEPOPS_MOLECULE_CPUS",)))
    for name in chosen:
        role, scenario = name.split("/")
        env = unrecorded.env(  # a test, not a run to keep
            PATH=path, DEEPOPS_MOLECULE_INSTANCE=instance(role), DEEPOPS_MOLECULE_CPUS=usable
        )
        print(f"==> {name}", flush=True)
        if subprocess.run(
            ["molecule", "test", "-s", scenario], cwd=ROOT / "roles" / role, env=env
        ).returncode:
            failed.append(name)
    if failed:
        print(f"failed: {' '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["list", "test"])
    parser.add_argument(
        "names", nargs="*", metavar="ROLE[/SCENARIO]", help="test: what to run (default: every one)"
    )
    args = parser.parse_args(argv)
    if args.command == "list":
        if args.names:
            parser.error("list takes no ROLE")
        print(json.dumps(listed()))
        return 0
    return test(args.names)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
