"""Shared test setup for the cluster tools: import paths, fixtures and a fake Slurm."""

import functools
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROLES = HERE.parents[1] / "roles"
LIB = str(ROLES / "cluster_tools_lib/files")
sys.path.insert(0, LIB)
FIXTURES = HERE / "fixtures/slurm-25.11"

sys.path.insert(0, str(HERE.parent / "lib"))
from sandbox_path import sandbox_path  # noqa: E402

# The tools reach the fake Slurm (bin/) and what the fakes run, never the host's Slurm
# (tests/lib/sandbox_path.py).
FAKE_TOOLS = ("bash", "env", "cat", "sleep")
FAKE_PATH = sandbox_path(HERE / "bin", FAKE_TOOLS)
SYSTEM_PATH = sandbox_path(None, FAKE_TOOLS)
# A site file no host has: the tools read no deploy's facts (run_tool).
NO_SITE = str(HERE / "no-such-site.json")


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def running(job_id, qos, tres, user="user1", partition="a10-1", nodes="gpu1"):
    """A running job in the 25.11 shape. The capture has none (the cluster was
    drained), so running jobs are added by hand with the fields Slurm prints."""
    return {
        "job_id": job_id,
        "name": f"run{job_id}",
        "user_name": user,
        "partition": partition,
        "qos": qos,
        "job_state": ["RUNNING"],
        "nodes": nodes,
        "tres_alloc_str": tres,
        "state_reason": "None",
        "state_description": "",
    }


@functools.lru_cache(maxsize=None)
def ported(binary):
    """The programs BINARY has (rust/crates/cluster-tools), by their module's name."""
    listed = subprocess.run([binary, "--list"], capture_output=True, text=True, check=True).stdout
    return frozenset(listed.split())


def run_tool(module, *args, env=None, path=True, site=None):
    """Run a tool's main() in a fresh interpreter against the fake Slurm; path=False
    takes the fake away, as on a host without Slurm. Either way the host's own
    directories stay out (the controller has Slurm in /usr/bin): tests/lib/sandbox_path.py.
    So does the host's site file (site.PATH): where a deploy wrote one, its Prometheus
    stood in for the one a test leaves out, and a test passed there that failed elsewhere.
    SITE is the site facts file a test gives instead. So does the host's shared Slurm read
    (cluster_tools.slurm.SHARE_ENV): where it runs, its answer stood in for the fake; and
    its rules file, whose order of the site's QoS stood in every list.
    $CLUSTER_TOOLS_BINARY names the Rust programs' binary: the ones it has run in the
    Python's place, so these tests judge them too (rust/tools/check.sh judge)."""
    e = {
        "PATH": FAKE_PATH if path else SYSTEM_PATH,
        "CLUSTER_TOOLS_SLURM_SHARE": "",
        "CLUSTER_TOOLS_USAGE_CONFIG": str(NO_SITE),
        "FIXTURES": str(FIXTURES),
        "LANG": "C.UTF-8",
        "COLUMNS": "120",
        "USER": "user1",
        **(env or {}),
    }
    binary = os.environ.get("CLUSTER_TOOLS_BINARY")
    if binary and module in ported(binary):
        e["CLUSTER_TOOLS_SITE"] = str(site or NO_SITE)
        return subprocess.run([binary, module, *args], env=e, capture_output=True, text=True)
    code = (
        f"import sys; sys.path.insert(0, {LIB!r}); from cluster_tools import site; site.PATH = {str(site or NO_SITE)!r}; "
        f"from cluster_tools import {module}; sys.exit({module}.main())"
    )
    return subprocess.run([sys.executable, "-I", "-c", code, *args], env=e, capture_output=True, text=True)
