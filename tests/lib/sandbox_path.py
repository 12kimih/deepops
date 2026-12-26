"""A PATH for code under test that reaches only what the test provides.

A test that puts its fake commands in front of the host's PATH still reaches the host
for every command it did not fake, or where a test removes a fake to check the missing
case. On the controller that is the real thing: slurm-smd-client puts scontrol and
sacctmgr in /usr/bin and the accounting database answers mariadb, so a test meant to
read a fixture read the live cluster instead (and passed or failed by what the cluster
said). Tests run the code with

    sandbox_path(fakes, tools)

instead: FAKES (a directory of fake commands, or None) and a private directory holding
only TOOLS, the ordinary programs the code and its fakes use, linked from the host. A
command neither provides is not found, as on a host without it.

    system(tool)   the system's own program TOOL by its full path

A shell's PATH may put a stand-in before one (a guard on rm, say) that looks for the next
of its name on PATH: linked into a PATH that has no next, it found none, and twenty tests
failed on "rm: command not found" (2026-12-26). So a test names the program it means.
"""

import atexit
import shutil
import tempfile
from pathlib import Path

import host_guard


SYSTEM = "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin"


def system(tool):
    """The full path of TOOL in the system's directories, else as PATH has it, or None; one
    the check keeps off this host (host_guard.py) only as PATH has it, which is its guard."""
    if tool in host_guard.COMMANDS:
        return shutil.which(tool)
    return shutil.which(tool, path=SYSTEM) or shutil.which(tool)


def sandbox_path(fakes=None, tools=()):
    """A PATH string of FAKES (if any) and a private directory holding only TOOLS."""
    holder = tempfile.TemporaryDirectory(prefix="sandbox-path-")
    atexit.register(holder.cleanup)
    for tool in tools:
        found = system(tool)
        if not found:
            raise RuntimeError(f"the test needs {tool}, which this host does not have")
        Path(holder.name, tool).symlink_to(found)
    return ":".join(([str(fakes)] if fakes else []) + [holder.name])
