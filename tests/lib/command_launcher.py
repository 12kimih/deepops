"""The launcher every cluster command is installed as (roles/cluster_tools_lib,
templates/command.j2), rendered by Ansible's own templating as tasks_from: command
renders it, for tests that run a command the way its callers run it."""

import sys
from pathlib import Path

from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar, trust_as_template

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "roles/cluster_tools_lib/templates/command.j2"
LIB = ROOT / "roles/cluster_tools_lib/files"


def launcher(command, lib_dir=LIB, python=sys.executable, config_dir="/etc/cluster-tools"):
    """The launcher's text for COMMAND (cluster_tools_lib_command: module, args) with its
    package in LIB_DIR and the files that switch it to the Rust below CONFIG_DIR."""
    variables = {
        "cluster_tools_lib_python": python,
        "cluster_tools_lib_dir": str(lib_dir),
        "cluster_tools_lib_config_dir": str(config_dir),
        "cluster_tools_lib_command": command,
        "ansible_managed": "Ansible managed",
    }
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(TEMPLATE.read_text()))


def install(path, command, lib_dir=LIB, python=sys.executable, config_dir="/etc/cluster-tools"):
    """The launcher written to PATH, executable as the role installs it."""
    path = Path(path)
    path.write_text(launcher(command, lib_dir, python, config_dir))
    path.chmod(0o755)
    return path
