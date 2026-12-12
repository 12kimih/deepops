"""Whether a role runs on the host the checks run on, as its platform gate decides.

A test that runs a role's plays against this host (localhost in its inventory) meets
the role's first dependency, roles/platforms: on a platform the role is not ported to,
the play stops before the role, and the test can say nothing of the role's own logic.
Such a test is skipped there, with the gate's own reason (plugins/filter/platforms.py
platform_refusal over roles/platforms deepops_platforms, the host's distribution facts
as Ansible's own collector reads them); it runs once the role is ported.

    @controller_platform.ported("bmc")      on a TestCase class or a test method
    controller_platform.refusal("bmc")      the gate's reason, "" where the role runs
    controller_platform.pkg_mgr()           this host's package manager (apt, dnf, ...)
    python3 tests/lib/controller_platform.py            facts() as JSON, for a test play
                                                        that fakes ansible_facts and still
                                                        meets the platform gate
    python3 tests/lib/controller_platform.py refusal R  refusal(R), for a shell suite
"""

import functools
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

import in_tree

ROOT = Path(__file__).resolve().parents[2]
platforms = in_tree.load("plugins/filter/platforms.py")


class _Module:
    """What Ansible's distribution collector asks of a module: programs and their output."""

    def get_bin_path(self, name, *args, **kwargs):
        return shutil.which(name)

    def run_command(self, command, **kwargs):
        done = subprocess.run(
            command, shell=isinstance(command, str), capture_output=True, text=True, errors="replace", check=False
        )  # fmt: skip
        return done.returncode, done.stdout, done.stderr


@functools.cache
def facts():
    """This host's distribution facts, as the setup module gathers them."""
    from ansible.module_utils.facts.system.distribution import DistributionFactCollector

    return DistributionFactCollector().collect(module=_Module())


@functools.cache
def pkg_mgr():
    """This host's package manager, the pkg_mgr fact the setup module gathers."""
    from ansible.module_utils.facts.system.pkg_mgr import PkgMgrFactCollector

    # Collectors hand each other the facts gathered so far under their ansible_ names.
    gathered = {f"ansible_{name}": value for name, value in facts().items()}
    return PkgMgrFactCollector().collect(module=_Module(), collected_facts=gathered)["pkg_mgr"]


@functools.cache
def refusal(*roles):
    """The gate's reason one of ROLES does not run here; "" where they all do."""
    known = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
    return next((why for why in (platforms.platform_refusal(known, facts(), r) for r in roles) if why), "")


def ported(*roles):
    """Skip a test, or a TestCase, where the platform gate stops ROLES on this host."""
    return unittest.skipIf(bool(refusal(*roles)), refusal(*roles))


if __name__ == "__main__":
    import json
    import sys

    if sys.argv[1:2] == ["refusal"]:
        print(refusal(*sys.argv[2:]))
    else:
        print(json.dumps(facts()))
