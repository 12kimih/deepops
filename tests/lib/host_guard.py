"""What keeps a check off the host it runs on, which may be a live controller.

A test puts stand-ins for the host's commands first in PATH. When one is missing, or
cannot be executed at that moment (a shell then goes on to the next PATH entry: dash on
any error, "Text file busy" included), the host's own command runs instead, as the
person running the check, who may hold the Docker socket (root's equal) or a Slurm
operator's rights. Every container of a live controller was once force-removed while
checks ran, and nothing recorded by whom (2026-12).

    environment()   what scripts/check.sh exports for every step and strict_unittest.py
                    sets for a test run alone: a directory in front of PATH where each
                    command of COMMANDS the host has is tests/lib/host_guard.sh, which
                    refuses and records the call, and DOCKER_HOST/CONTAINER_HOST naming
                    a socket that does not exist, for a command run by its full path
                    and for the API clients; and no shared Slurm read for the cluster
                    tools (CLUSTER_TOOLS_SLURM_SHARE empty)
    real(NAME)      the host's command itself, for the few tests that aim it at something of
                    their own
    path(REST)      for a test that builds a PATH of its own from the host's directories:
                    REST behind that same directory

The tests that need containers use tests/lib/containers.py, the one way past this.
"""

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

GUARD = Path(__file__).resolve().with_name("host_guard.sh")
# What acts on the host, the cluster or another host with the rights of whoever runs the
# check. A command the host lacks gets no guard, so "not installed" stays testable.
COMMANDS = (
    "docker", "podman", "nerdctl", "ctr", "crictl", "kubectl", "helm",
    "systemctl", "systemd-run", "loginctl", "sudo", "su", "pkexec",
    "reboot", "poweroff", "halt", "shutdown", "wall",
    "scontrol", "sbatch", "srun", "salloc", "scancel", "sacctmgr", "strigger",
    "squeue", "sinfo", "sacct", "sshare", "mariadb", "mysql",
    "ssh", "scp", "sftp", "ipmitool",
)  # fmt: skip
SBIN = ("/usr/local/sbin", "/usr/sbin", "/sbin")
NOWHERE = "unix:///nonexistent/a-check-has-no-container-engine.sock"
MARK = "DEEPOPS_HOST_GUARD"  # the guard directory, set where the guard is in force
REAL_HOST = "DEEPOPS_REAL_DOCKER_HOST"  # DOCKER_HOST as it was, for containers.py


def directory(where):
    """WHERE filled with the guard of each command this host has, in the sbin directories
    too (Ansible's modules search them whatever PATH says); its path."""
    have = os.pathsep.join((os.environ.get("PATH", os.defpath), *SBIN))
    for name in COMMANDS:
        link = Path(where, name)
        if shutil.which(name, path=have) and not link.is_symlink():
            link.symlink_to(GUARD)
    return str(where)


def environment(where=None):
    """The variables that put the guard in force, {} where it already is."""
    if os.path.isdir(os.environ.get(MARK, "")):
        return {}
    if where is None:
        where = tempfile.mkdtemp(prefix="host-guard-")
        atexit.register(shutil.rmtree, where, True)
    guard = directory(where)
    return {
        MARK: guard,
        "PATH": guard + ":" + os.environ.get("PATH", os.defpath),
        REAL_HOST: os.environ.get("DOCKER_HOST", ""),
        "DOCKER_HOST": NOWHERE,
        "CONTAINER_HOST": NOWHERE,
        # The cluster tools' shared Slurm read (cluster_tools.slurm.SHARE_ENV).
        "CLUSTER_TOOLS_SLURM_SHARE": "",
    }


def real(name):
    """The host's own command NAME, or None: for a test that must run it, at something of
    its own (ssh into its container, or with a ProxyCommand that reaches nothing)."""
    guard = os.environ.get(MARK)
    entries = [d for d in os.environ.get("PATH", os.defpath).split(os.pathsep) if d != guard]
    return shutil.which(name, path=os.pathsep.join(entries))


def path(rest):
    """PATH entries REST (a string) behind the guard."""
    os.environ.update(environment())
    guard = os.environ[MARK]
    return ":".join([guard, *(d for d in rest.split(":") if d != guard)])


if __name__ == "__main__":  # host_guard.py DIRECTORY: NAME=value lines for scripts/check.sh
    for key, value in environment(sys.argv[1]).items():
        print(f"{key}={value}")
