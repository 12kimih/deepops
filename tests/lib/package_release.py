"""The cluster_tools package as a host has it (roles/cluster_tools_lib release.py): its own modules
and those it shares with Ansible's, for a test that runs a program of it outside this checkout.

    package_release.into(directory)     # directory/cluster_tools; a sys.path for its programs

A copy of the role's folder alone lacks the shared ones: every program that asks for a path's
filesystem ends at its import (2026-12-28).
"""

import contextlib
import io
from pathlib import Path

import yaml

import in_tree

ROLE = Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib"
release = in_tree.load("roles/cluster_tools_lib/files/release.py", "package_release_tool")


def modules():
    """The files cluster_tools_lib_modules names."""
    shared = yaml.safe_load((ROLE / "vars/main.yml").read_text())["_cluster_tools_lib_shared_modules"]
    own = (ROLE / "files/cluster_tools").glob("*.py")
    return sorted(
        [*map(str, own), *(str(Path(p.replace("{{ role_path }}", str(ROLE))).resolve()) for p in shared)]
    )


def into(directory):
    """Unpack the release as DIRECTORY, which is made."""
    directory = Path(directory)
    data, _ = release.archive(modules())
    packed = directory.with_name(f"{directory.name}.tar.gz")
    packed.write_bytes(data)
    with contextlib.redirect_stdout(io.StringIO()):
        release.unpack(str(packed), str(directory))
    packed.unlink()
