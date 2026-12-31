#!/usr/bin/env python3
"""Prove, as an ordinary user, that the services the cluster offers its users work.

A deploy that succeeds proves nothing about a user's path: it runs as root. This suite
runs what the user documentation tells people to run, as the person who starts it, and
reports each step as pass, fail or skip with why, the command it ran and the tail of
that command's output.

    validate_user_paths.py [--tiers local,policy,job-cpu,job-gpu] [--json]

Tiers (only local runs unless named):
  local    on this host, with no scheduler job and no load on the shared disks: the
           cluster tools, Slurm's read commands, modules and a compile with each CUDA
           module, uv's documented recipe, enroot import/create/start/remove of a small
           pinned image, the registry credentials file, the environment of login and
           non-login shells, the shared model cache, the dashboards, the documentation links
  policy   no job starts: the rules the cluster enforces on users are in force (the
           limits shown against the ones the docs state, the notice services, this
           login's caps, and each submit rule of the site's job_submit policy asked of
           Slurm with --test-only, its refusal or not the answer)
  job-cpu  small CPU batch jobs one after another (at most two queued at once: the
           array's two tasks): one to its accounting record, with the job's /tmp,
           environment, memory limit, srun steps, MPI, SSH adoption, containers, modules
           and uv inside it; one on the same node after it; an array with a cap; a held
           job cancelled by ID
  job-gpu  ONE batch job with the fewest GPUs the site's submit policy takes on a node (one
           where any count is): nvidia-smi, a CUDA program built here with the
           default module, GPU graphics, GPU containers through Pyxis and Podman, the
           job's automatic CPUs and memory

Every job is a batch job that waits for itself (sbatch --wait), on the QoS --qos names
(a smoke job must not take a team's quota; a site may refuse interactive GPU jobs on any
other QoS). Before each job one read of the nodes and jobs picks the node it is pinned
to: one whose free cores of the kind the job may use (a CPU job never gets the cores
RestrictedCoresPerGPU keeps for GPU jobs), memory and GPUs cover it, or, with
--may-preempt QOS, one where every running job is of that QoS; none, and the step is
skipped. Slurm is then asked the same request with --test-only: it must start now and
preempt no job of another QoS, or the job is not submitted; a job not started within
--start-within seconds is cancelled.

Steps that need a directory the compute nodes see work in a mktemp directory under the
user's scratch directory (the site's scratch root), removed at the end; local steps work
under $TMPDIR or /tmp. Jobs are cancelled on a timeout or an interrupt, containers and
images removed. It refuses to run as root.

Exit codes: 0 every step that ran passed, 1 a step failed or a tier asked for proved
nothing (all its steps were skipped: "unproven"), 2 usage or environment error.
"""

import argparse
import ipaddress
import json
import os
import re
import shlex
import shutil
import signal
import socket
import ssl
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import fstypes, order, proc, site, sizes, slurm, vocab  # noqa: E402

import slurm_job  # noqa: E402
from role_defaults import job_set_names, role_default, role_list, role_list_mapping, role_mapping  # noqa: E402

TIERS = ("local", "policy", "job-cpu", "job-gpu")
JOB_PREFIX = "deepops-user-paths"
# The most jobs the suite has queued at one time (the array's two tasks).
MAX_QUEUED = 2
OUTPUT_TAIL = 15  # lines of a command's output kept in a step's result


# --- Steps -------------------------------------------------------------------------


@dataclass
class Step:
    """One user path. COVERS: the documented commands it proves, as regular expressions
    over a command line (user_paths_coverage.py matches the docs against them). A job
    step has a PROBE (shell run inside the job, its output judged by FUNC) instead of
    running FUNC itself. NEEDS: steps that must have passed first. WHAT: what people have of
    it, in a few words that follow "People cannot use" (UserPathFailed says them); every local
    step has one, and steps of one thing share it."""

    name: str
    tier: str
    func: object
    covers: tuple = ()
    needs: tuple = ()
    probe: str = ""
    doc: str = ""
    what: str = ""


STEPS = {}


def step(name, tier, what="", covers=(), needs=(), probe="", doc=""):
    def register(func):
        if name in STEPS:
            raise ValueError(f"step {name} defined twice")
        if tier == "local" and not what:
            raise ValueError(f"step {name} does not say what people cannot use when it fails")
        said = doc or (func.__doc__ or "").strip()
        STEPS[name] = Step(name, tier, func, tuple(covers), tuple(needs), probe, said, what)
        return func

    return register


class Skip(Exception):
    """The step cannot run here; str() says why."""


class Fail(Exception):
    """The step ran and the user's path is broken; str() says how."""


@dataclass
class Context:
    args: object
    tmp: Path
    results: dict = field(default_factory=dict)
    command: list = field(default_factory=list)
    output: str = ""
    cleanups: list = field(default_factory=list)
    queued: int = 0
    jobs: list = field(default_factory=list)  # the last read of Slurm's jobs
    whole_cores: object = None  # every task takes whole cores (placement), once read
    policy: object = None  # (the site's submit policy,) once read (submit_policy)

    def run(self, argv, timeout=60, env=None, input=None):
        """(rc, out, err) of ARGV, bounded (cluster_tools.proc); remembered as the step's
        command and output."""
        argv = [str(a) for a in argv]
        rc, out, err = proc.outcome(argv, timeout=timeout, env=env, input=input)
        self.command, self.output = argv, "\n".join(x for x in (out, err) if x)
        return rc, out, err

    def must(self, argv, timeout=60, env=None, ok=(0,), what=""):
        rc, out, err = self.run(argv, timeout=timeout, env=env)
        if rc not in ok:
            raise Fail(f"{what or argv[0]} exited {rc}: {last_line(err or out)}")
        return out

    def passed(self, name):
        return (self.results.get(name) or {}).get("status") == "pass"

    def clean_env(self, **extra):
        """A login's environment without this caller's dotfiles: an empty HOME, the
        system PATH, the user's names."""
        home = self.tmp / "home"
        home.mkdir(exist_ok=True)
        env = {
            "HOME": str(home),
            "USER": user(),
            "LOGNAME": user(),
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "TERM": "dumb",
            "LANG": "C.UTF-8",
        }
        env.update(extra)
        return env

    def skeleton_home(self):
        """A home as useradd makes one, the skeleton's files (SKELETON) and no others: what
        a shell that reads only the user's own rc file without a login starts from."""
        home = self.tmp / "skeleton-home"
        if not home.exists():
            shutil.copytree(SKELETON, home, symlinks=True)
        return home


def last_line(text):
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1][:300] if lines else "no output"


def first_error(text):
    """The first line of TEXT that says error (a compiler's), else its last line."""
    found = [
        re.split(r"\berror:\s*", ln.strip(), maxsplit=1)[-1]
        for ln in (text or "").splitlines()
        if "error" in ln.lower()
    ]
    return found[0][:160] if found else last_line(text)


def tail(text, n=OUTPUT_TAIL):
    return "\n".join((text or "").splitlines()[-n:])


def user():
    import pwd

    return pwd.getpwuid(os.getuid()).pw_name


def run_step(ctx, s):
    """Run step S (not a job step) and record its result."""
    missing = [n for n in s.needs if not ctx.passed(n)]
    ctx.command, ctx.output = [], ""
    started = time.monotonic()
    try:
        if missing:
            raise Skip("needs " + ", ".join(missing))
        status, reason = "pass", s.func(ctx) or "ok"
    except Skip as e:
        status, reason = "skip", str(e)
    except Fail as e:
        status, reason = "fail", str(e)
    except Exception as e:  # what a step did not expect is its failure: the others still run
        status, reason = "fail", f"{type(e).__name__}: {e}"
    record(ctx, s, status, reason, ctx.command, ctx.output, time.monotonic() - started)


def record(ctx, s, status, reason, command, output, seconds=0.0):
    ctx.results[s.name] = {
        "name": s.name,
        "tier": s.tier,
        "what": s.what,
        "status": status,
        "reason": reason,
        "command": shlex.join(command) if isinstance(command, list) else command,
        "output": tail(output),
        "seconds": round(seconds, 1),
    }


# --- local: cluster tools and Slurm's read commands ----------------------------------

# (step, argv, exit statuses that mean it worked, the documented commands it proves).
# usage exits 1 when a rule is at act for the user: an answer, not a failure (usage --help).
TOOLS = [
    ("tool_sq", ["sq", "--no-color"], (0,), [r"sq( -[mad]| --me| --all| --detail)*"]),
    ("tool_sq_help", ["sq", "--help"], (0,), [r"sq (--help|-h)"]),
    ("tool_sq_detail", ["sq", "--detail", "--no-color"], (0,), [r"sq (-d|--detail)"]),
    ("tool_qos", ["qos", "--no-color"], (0,), [r"qos( -m| --me)?"]),
    ("tool_qos_help", ["qos", "--help"], (0,), [r"qos (--help|-h)"]),
    ("tool_usage", ["usage", "--no-color"], (0, 1), [r"usage"]),
    ("tool_usage_storage", ["usage", "storage", "--no-color"], (0, 1), [r"usage storage.*"]),
    ("tool_usage_io", ["usage", "io", "--no-color"], (0, 1), [r"usage io.*"]),
    ("tool_usage_gpu", ["usage", "gpu", "--help"], (0,), [r"usage gpu.*"]),
    ("tool_usage_submit", ["usage", "submit", "--no-color"], (0, 1), [r"usage submit.*"]),
    ("tool_usage_login_node", ["usage", "login-node", "--no-color"], (0, 1), [r"usage login-node.*"]),
]
SLURM_READS = [
    ("slurm_sinfo", ["sinfo"], [r"sinfo"]),
    ("slurm_sinfo_nodes", ["sinfo", "-N", "-l"], [r"sinfo -N -l"]),
    ("slurm_sinfo_format", ["sinfo", "-o", "%P %a %D %G %t"], [r"sinfo -o .*"]),
    ("slurm_squeue", ["squeue"], [r"squeue"]),
    ("slurm_squeue_me", ["squeue", "--me"], [r"squeue --me"]),
    ("slurm_squeue_start", ["squeue", "--me", "--start"], [r"squeue --me --start"]),
    ("slurm_show_partition", ["scontrol", "show", "partition"], [r"scontrol show partition.*"]),
    ("slurm_show_config", ["scontrol", "show", "config"], [r"scontrol show config.*"]),
    ("slurm_show_node", ["scontrol", "show", "node"], [r"scontrol show node( \S+)?"]),
    ("slurm_show_hostnames", ["scontrol", "show", "hostnames", "node[1-2]"], [r"scontrol show hostnames.*"]),
    ("slurm_sprio", ["sprio", "-l"], [r"sprio( -j \S+)? -l"]),
    ("slurm_sshare", ["sshare", "-U"], [r"sshare -[Ua]"]),
    (
        "slurm_assoc",
        ["sacctmgr", "-n", "show", "assoc", "user=" + user(), "format=account,qos"],
        [r"sacctmgr show assoc .*"],
    ),
    ("slurm_qos", ["sacctmgr", "-n", "show", "qos", "format=name,priority"], [r"sacctmgr show qos.*"]),
    ("slurm_sacct_mine", ["sacct", "-X", "-S", "now-1days", "-E", "now"], [r"sacct (-S|--starttime).*"]),
    (
        "slurm_sreport",
        ["sreport", "-n", "cluster", "AccountUtilizationByUser", "start=now-1days"],
        [r"sreport cluster .*"],
    ),
]


def _tool(argv, ok):
    def check(ctx):
        if not shutil.which(argv[0]):
            raise Fail(f"{argv[0]} is not on PATH (roles/cluster_tools publishes it)")
        rc, out, err = ctx.run(argv, timeout=120)
        if rc not in ok:
            raise Fail(f"exit {rc} (documented: {', '.join(map(str, ok))}): {last_line(err or out)}")
        return f"exit {rc}"

    return check


def _read(argv):
    def check(ctx):
        rc, out, err = ctx.run(argv, timeout=60)
        if rc != 0:
            raise Fail(f"exit {rc}: {last_line(err or out)}")
        return "answered"

    return check


for _name, _argv, _ok, _covers in TOOLS:
    step(
        _name,
        "local",
        f"the {_argv[0]} command",
        covers=_covers,
        doc=f"`{shlex.join(_argv)}` exits {' or '.join(map(str, _ok))}",
    )(_tool(_argv, _ok))
for _name, _argv, _covers in SLURM_READS:
    step(_name, "local", f"the {_argv[0]} command", covers=_covers, doc=f"`{shlex.join(_argv)}` answers")(
        _read(_argv)
    )


# --- local: modules and CUDA ----------------------------------------------------------

CUDA_PROGRAM = r"""#include <cstdio>
__global__ void k(int *p) { *p = 42; }
int main() {
  int *d, h = 0, driver = 0, runtime = 0;
  cudaDriverGetVersion(&driver);
  cudaRuntimeGetVersion(&runtime);
  printf("driver %d runtime %d\n", driver, runtime);
  if (cudaMalloc(&d, sizeof(int)) != cudaSuccess) { puts("no device"); return 2; }
  k<<<1, 1>>>(d);
  cudaError_t e = cudaMemcpy(&h, d, sizeof(int), cudaMemcpyDeviceToHost);
  printf("%s %d\n", cudaGetErrorString(e), h);
  return e == cudaSuccess && h == 42 ? 0 : 1;
}
"""


def lmod(ctx, script, timeout=120):
    """Run SCRIPT in a login bash (where `module` is defined), clean of the caller's own
    dotfiles; (rc, out, err)."""
    return ctx.run(["bash", "-lc", script], timeout=timeout, env=ctx.clean_env())


def modules(ctx):
    """The modules `module -t avail` lists: (all, the ones it marks default)."""
    rc, out, err = lmod(ctx, "module -t avail 2>&1")
    if rc != 0 or "command not found" in out:
        raise Fail("module avail failed in a login shell: " + last_line(out))
    names = [
        ln.strip() for ln in out.splitlines() if re.fullmatch(r"[\w.+-]+/[\w.+-]+(\(default\))?", ln.strip())
    ]
    return [n.replace("(default)", "") for n in names], [
        n.replace("(default)", "") for n in names if "(default)" in n
    ]


@step("module_avail", "local", "modules", covers=[r"module avail( \S+)?", r"module spider( \S+)?"])
def module_avail(ctx):
    """`module avail` and `module spider` answer in a login shell."""
    names, _ = modules(ctx)
    if not names:
        raise Fail("module avail lists no module")
    ctx.must(["bash", "-lc", "module spider 2>&1"], env=ctx.clean_env(), what="module spider")
    return f"{len(names)} modules"


@step(
    "module_commands",
    "local",
    "modules",
    covers=[r"module (load|unload|list|purge|show) ?\S*", r"module use \S+"],
    needs=("module_avail",),
)
def module_commands(ctx):
    """load, list, show, unload and purge of every listed module, each in a fresh login
    shell."""
    names, _ = modules(ctx)
    (ctx.tmp / "modulefiles").mkdir(exist_ok=True)
    bad = []
    for name in names:
        rc, out, err = lmod(
            ctx,
            f"module load {name} && module list 2>&1 | grep -q {shlex.quote(name.split('/')[0])}"
            f" && module show {name} >/dev/null 2>&1 && module unload {name} && module purge"
            f" && module use {shlex.quote(str(ctx.tmp / 'modulefiles'))}",
        )
        if rc != 0:
            bad.append(f"{name}: {last_line(err or out)}")
    if bad:
        raise Fail("; ".join(bad))
    return f"{len(names)} modules load, show, unload"


def module_version(name):
    found = re.search(r"/(\d+)\.(\d+)", name)
    return (int(found.group(1)), int(found.group(2))) if found else None


@step(
    "cuda_compile",
    "local",
    "the CUDA compiler",
    covers=[r"nvcc --version", r"nvcc .*"],
    needs=("module_avail",),
)
def cuda_compile(ctx):
    """Every module that provides nvcc compiles a small CUDA program with the OS
    compiler, as `module load cuda/<v> && nvcc x.cu` does for a user."""
    names, _ = modules(ctx)
    src = ctx.tmp / "smoke.cu"
    src.write_text(CUDA_PROGRAM)
    tried, bad = [], []
    for name in names:
        rc, out, _ = lmod(ctx, f"module load {name} >/dev/null 2>&1 && command -v nvcc", timeout=60)
        if rc != 0 or not out.strip():
            continue
        tried.append(name)
        rc, out, err = lmod(
            ctx,
            f"module load {name} && cd {shlex.quote(str(ctx.tmp))} && nvcc -o smoke-{os.getpid()} smoke.cu 2>&1",
            timeout=300,
        )
        if rc != 0:
            bad.append(f"{name}: {first_error(out or err)}")
    if not tried:
        raise Skip("no module provides nvcc")
    if bad:
        raise Fail(f"{len(bad)} of {len(tried)} CUDA modules cannot compile: " + "; ".join(bad))
    return f"{len(tried)} CUDA modules compile"


def driver_branches(prom):
    """{host: driver branch} from the nodes' package lists in Prometheus (os_updates)."""
    found = {}
    for r in prom.query('os_updates_package_info{package=~"libnvidia-compute-[0-9]+.*"}'):
        version = r["metric"].get("version", "")
        if re.match(r"\d+\.", version):
            found[r["metric"].get("host", "?")] = int(version.split(".")[0])
    return found


def cuda_release_for_driver(branch):
    """The newest CUDA release (major, minor) driver BRANCH serves, from the repository's
    one table (roles/nvidia_versions nvidia_cuda_release_driver_branch)."""
    pairs = role_mapping("nvidia_versions", "nvidia_cuda_release_driver_branch")
    table = {tuple(int(n) for n in release.split(".")): int(needs) for release, needs in pairs.items()}
    served = sorted(release for release, needs in table.items() if needs <= branch)
    if not served:
        raise ValueError(f"no CUDA release in the table runs on driver branch {branch}")
    return served[-1]


def prometheus(ctx):
    from cluster_tools.prometheus import Prometheus

    url = ctx.args.prometheus or site.info().get("prometheus_url")
    if not url:
        raise Skip("no Prometheus URL (--prometheus, or prometheus_url in the cluster tools' site file)")
    return Prometheus(url)


def loaded_default(ctx, name):
    """The module `module load NAME` loads, as Lmod chooses it (a default a .modulerc names,
    which `module -t avail` does not mark, else the highest version), or None."""
    rc, out, _ = lmod(ctx, f"module load {name} >/dev/null 2>&1 && module -t list 2>&1")
    loaded = [ln.strip() for ln in out.splitlines() if ln.strip().split("/")[0] == name]
    return loaded[0] if rc == 0 and loaded else None


@step(
    "cuda_default_vs_driver",
    "local",
    "the default CUDA module",
    covers=[r"module load cuda"],
    needs=("module_avail",),
)
def cuda_default_vs_driver(ctx):
    """The default CUDA module is not newer than what the nodes' driver serves: code
    built with it as PTX for a GPU the toolkit has no SASS for needs a driver at least as
    new (CUDA minor version compatibility). The default is what `module load cuda` loads:
    guessed from `module -t avail` as the highest, it was cuda/13.5 where the site's
    .modulerc named 13.0 (2026-12-15)."""
    names, _ = modules(ctx)
    if not any(n.split("/")[0] == "cuda" for n in names):
        raise Skip("no cuda module")
    default = loaded_default(ctx, "cuda")
    if default is None:
        raise Fail("`module load cuda` loads no cuda module")
    cuda = [default]
    from cluster_tools.prometheus import Error as PromError

    try:
        branches = driver_branches(prometheus(ctx))
    except PromError as e:
        raise Skip(f"the nodes' driver could not be read from Prometheus: {e}") from None
    if not branches:
        raise Skip("no node reports an NVIDIA driver package to Prometheus (os_updates_package_info)")
    oldest = min(branches.values())
    served = cuda_release_for_driver(oldest)
    have = module_version(cuda[0])
    ctx.command, ctx.output = (
        ["module", "load", "cuda"],
        f"default {cuda[0]}; driver branches {sorted(set(branches.values()))}",
    )
    if have is None:
        raise Fail(f"the default module {cuda[0]} names no CUDA release to hold against the driver's")
    if have > served:
        raise Fail(
            f"the default module {cuda[0]} is newer than CUDA {served[0]}.{served[1]}, the newest the"
            f" driver branch {oldest} serves: its PTX does not load on that driver"
        )
    return f"default {cuda[0]} <= CUDA {served[0]}.{served[1]} (driver {oldest})"


# --- local: shells and their environment ---------------------------------------------

# The shells the cluster's environment reaches and the files that carry it, as the
# roles declare them (roles/user_environment_defaults): a step for each shell.
SHELLS = tuple(role_list("user_environment_defaults", "user_environment_shells", "vars"))
ENV_FILES = role_mapping("user_environment_defaults", "user_environment_files", "vars")
# The system file each shell reads without a login, by OS family; a shell with none on this
# family (the RHEL family's bash) has the cluster's environment from the user's own rc
# file, the skeleton's reading the system's (conformance/login_shells.yml, bash-ssh-command).
SYSTEM_RC = role_mapping("user_environment_defaults", "user_environment_system_rc", "vars")
SKELETON = Path("/etc/skel")
PROFILE = Path("/etc/profile.d") / ENV_FILES["cluster_tools"]
LMOD_INIT = Path("/etc/profile.d") / ENV_FILES["lmod"]


def promised_names(path=None):
    """The variables the cluster's profile (PATH, by default PROFILE: roles/cluster_tools)
    exports."""
    text = (path or PROFILE).read_text()
    names = set(re.findall(r"export (\w+)=", text))
    # Each space between the names is one the line has: with it optional ("(?:\w+ ?)+"),
    # `export LONG_NAME=x` split LONG_NAME every way before failing at "=" (2**30 ways for
    # COPILOT_CUSTOM_INSTRUCTIONS_DIRS, 2026-12-15: the suite ran into its timeout).
    for m in re.finditer(r"export (\w+(?: +\w+)*) *$", text, re.M):
        names |= set(m.group(1).split())
    return sorted(names)


# What sshd sets, by which bash tells a command run over ssh (bash(1), INVOCATION).
SSH_CLIENT = "192.0.2.1 50000 22"


def os_family(path=Path("/etc/os-release")):
    """This host's OS family as Ansible names the ones the roles know (Debian, RedHat),
    from os-release's ID and ID_LIKE (os-release(5)); None for another."""
    fields = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip().strip("\"'")
    ids = {fields.get("ID", "")} | set(fields.get("ID_LIKE", "").split())
    if "debian" in ids:
        return "Debian"
    if ids & {"rhel", "centos", "fedora"}:
        return "RedHat"
    return None


def user_rc_only(shell, family):
    """Whether SHELL started without a login on FAMILY reads no system file
    (SYSTEM_RC), only the user's own rc file."""
    return family not in SYSTEM_RC.get(shell, {})


def shell_env(ctx, shell, flags, env=None):
    """{name: value} and whether `module` is defined, in SHELL started with FLAGS (as
    `ssh host cmd` starts the login shell non-interactively), in ENV (by default clean of
    dotfiles)."""
    # an if, not &&: a shell without `module` is an answer, and must not exit 1
    script = "env; if type module >/dev/null 2>&1; then echo MODULE_DEFINED=1; fi"
    env = env or ctx.clean_env(SSH_CLIENT=SSH_CLIENT)
    rc, out, err = ctx.run([shell, *flags, script], timeout=60, env=env)
    if rc != 0:
        raise Fail(f"{shell} exited {rc}: {last_line(err or out)}")
    env = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    return env, env.get("MODULE_DEFINED") == "1"


def _environment(shell, flags):
    def check(ctx):
        path = shutil.which(shell, path="/usr/bin:/bin")
        if not path:
            raise Skip(f"{shell} is not installed")
        if not PROFILE.exists():
            raise Skip(f"{PROFILE} is absent (roles/cluster_tools not deployed here)")
        clean = ctx.clean_env(SSH_CLIENT=SSH_CLIENT)
        own = "-l" not in flags and user_rc_only(shell, os_family())
        if own:
            clean["HOME"] = str(ctx.skeleton_home())
        env, has_module = shell_env(ctx, path, flags, clean)
        missing = [n for n in promised_names() if not env.get(n)]
        problems = []
        if missing:
            problems.append("unset: " + " ".join(missing))
        if not has_module and LMOD_INIT.exists():
            problems.append("`module` is not defined")
        if "-l" not in flags:
            # Nothing but the command's own output: a byte more breaks scp, rsync and git.
            rc, out, err = ctx.run([path, *flags, ":"], timeout=60, env=clean)
            if out or err:
                problems.append(
                    f"`{shell} -c :` printed {len(out) + len(err)} characters: {last_line(err or out)}"
                )
        where = " (a home from the skeleton)" if own else ""
        if problems:
            raise Fail("; ".join(problems) + where)
        return (
            f"{len(promised_names())} variables and module"
            + ("" if "-l" in flags else ", nothing printed")
            + where
        )

    return check


LOGIN_ENVIRONMENT = "the environment of a login"
COMMAND_ENVIRONMENT = "the environment of a command over SSH"
for _shell in SHELLS:
    step(
        f"env_{_shell}_login",
        "local",
        LOGIN_ENVIRONMENT,
        doc=f"a {_shell} login has every variable the cluster promises and `module`",
    )(_environment(_shell, ["-l", "-c"]))
    # `ssh host cmd` and tools that start a non-login, non-interactive shell
    step(
        f"env_{_shell}_command",
        "local",
        COMMAND_ENVIRONMENT,
        doc=f"`{_shell} -c` (as `ssh host cmd` runs) has them too",
    )(_environment(_shell, ["-c"]))


@step("env_sh_from_bash", "local", "modules in an sh script")
def env_sh_from_bash(ctx):
    """A `#!/bin/sh` script started from a bash login has `module` where sh is bash: bash
    as sh reads no BASH_ENV, but takes the function Lmod's bash init exports (Lmod's
    "Bash Shell Scripts"; a zsh session exports none, and dash, Debian's and Ubuntu's
    sh, takes none)."""
    if not LMOD_INIT.exists():
        raise Skip(f"{LMOD_INIT} is absent (roles/lmod not deployed here)")
    bash = shutil.which("bash", path="/usr/bin:/bin")
    if not bash:
        raise Skip("bash is not installed")
    if ctx.run(["sh", "-c", SH_IS_BASH], timeout=30, env=ctx.clean_env())[1].strip() != "bash":
        raise Skip("sh here is not bash: it takes no function bash exported")
    script = 'sh -c "module --version" 2>&1'
    rc, out, err = ctx.run([bash, "-l", "-c", script], timeout=60, env=ctx.clean_env())
    if "Modules based on Lua" not in out + err:
        raise Fail(f"`sh -c module` from a bash login: {last_line(err or out) or f'exit {rc}'}")
    return "module in sh started from a bash login"


NO_LOGIN = "a service account has no login (--service-account)"


@step("env_ssh_command", "local", COMMAND_ENVIRONMENT)
def env_ssh_command(ctx):
    """A command over ssh to this host, as sshd runs it (the caller's own login shell,
    no login): every variable the cluster promises and `module`, and the output is the
    command's alone."""
    if not PROFILE.exists():
        raise Skip(f"{PROFILE} is absent (roles/cluster_tools not deployed here)")
    if ctx.args.service_account:
        raise Skip(NO_LOGIN)
    is_operator, why = operator(ctx.args)
    if is_operator:
        raise Skip(f"an operator's login may differ from a user's; run this as an ordinary user ({why})")
    host = socket.gethostname()
    begin, end = "deepops-begin", "deepops-end"
    script = f"echo {begin}; env; type module >/dev/null 2>&1 && echo MODULE_DEFINED=1; printf {end}"
    argv = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "ConnectTimeout=10",
        host,
        script,
    ]
    rc, out, err = ctx.run(argv, timeout=60)
    if rc == 255:
        raise Skip(f"no ssh to {host} without a password here: {last_line(err)}")
    if rc != 0:
        raise Fail(f"ssh {host} exited {rc}: {last_line(err or out)}")
    before, _, rest = out.partition(begin + "\n")
    body, _, after = rest.rpartition(end)
    extra = before + after + err
    if extra or not rest:
        raise Fail(
            f"{len(extra)} characters beside the command's output (from the shell's startup files,"
            f" the cluster's or the caller's own): {last_line(extra) if extra else 'no output'}"
        )
    env = dict(ln.split("=", 1) for ln in body.splitlines() if "=" in ln)
    missing = [n for n in promised_names() if not env.get(n)]
    if missing:
        raise Fail("unset: " + " ".join(missing))
    if env.get("MODULE_DEFINED") != "1" and LMOD_INIT.exists():
        raise Fail("`module` is not defined")
    return f"{host}: {len(promised_names())} variables and module, nothing printed"


@step("login_private_tmp", "local", "the /tmp of a login")
def login_private_tmp(ctx):
    """This login's /tmp is its own where pam_namespace gives each login one
    (validate_slurm.login_private_tmp, the one reading of it)."""
    if ctx.args.service_account:
        raise Skip(NO_LOGIN)
    import validate_slurm

    expected, own = validate_slurm.login_private_tmp(user())
    if not expected:
        raise Skip("no pam_namespace setting gives this login a /tmp of its own")
    if not own:
        raise Fail("this login's /tmp is the shared one (a session opened before it was deployed?)")
    return "own /tmp"


MEMORY_FSTYPES = {"tmpfs", "ramfs", "rootfs"}


@step("login_tmp_disk", "local", "the /tmp of a login")
def login_tmp_disk(ctx):
    """This login's /tmp is on the host's own disk where /etc/fstab puts it on one
    (roles/local_tmp): mounted there, not memory, and writable."""
    fstab = Path("/etc/fstab")
    entries = [ln.split() for ln in (fstab.read_text().splitlines() if fstab.exists() else [])]
    if not any(len(e) > 1 and not e[0].startswith("#") and e[1] == "/tmp" for e in entries):
        raise Skip("/etc/fstab puts no filesystem at /tmp")
    fstype = ctx.must(["findmnt", "-n", "-o", "FSTYPE", "-T", "/tmp"], timeout=10, what="findmnt").strip()
    if fstype in MEMORY_FSTYPES:
        raise Fail(
            f"/tmp is {fstype}, memory: the disk was not mounted at the last boot (or no boot since the deploy)"
        )
    with tempfile.NamedTemporaryFile(dir="/tmp", prefix="deepops-marker-") as marker:
        marker.write(b"x")
        marker.flush()
    return f"/tmp on {fstype}, writable"


@step("home_links", "local", "the links in home directories")
def home_links(ctx):
    """Each entry roles/home_links keeps of this person's home is a link to their own
    writable directory on the host's data disk (cluster_tools.home_links's config)."""
    try:
        from cluster_tools.home_links import PATH

        cfg = json.loads(Path(PATH).read_text())
    except (ImportError, FileNotFoundError):
        raise Skip("this host keeps no home entries on a data disk") from None
    if ctx.args.service_account:
        raise Skip("only people's homes keep entries on a data disk")
    home, broken = os.path.expanduser("~"), []
    for entry in cfg["entries"]:
        src, dst = os.path.join(home, entry), os.path.join(cfg["root"], user(), entry)
        if not (os.path.islink(src) and os.path.realpath(src) == os.path.realpath(dst)):
            broken.append(f"~/{entry} is not a link to {dst}")
        elif not os.access(dst, os.W_OK):
            broken.append(f"{dst} is not writable")
    if broken:
        raise Fail("; ".join(broken) + " (`sudo home-links plan` says why)")
    return f"{', '.join(cfg['entries'])} on {cfg['root']}"


# --- local: storage ------------------------------------------------------------------


def scratch_root():
    """The scratch space's root, None where the cluster has none (cluster.json)."""
    return site.info().get("scratch_root")


@step("storage_df", "local", "the home and scratch storage", covers=[r"df -h( /\S+)+"])
def storage_df(ctx):
    """/home, and the scratch space where the cluster has one, are mounted and answer df."""
    out = ctx.must(["df", "-h", "/home", *filter(None, [scratch_root()])], timeout=30, what="df")
    return f"{len(out.splitlines()) - 1} filesystems"


def hub_models(cache):
    return sorted(p.name for p in cache.iterdir() if p.name.startswith("models--") and p.is_dir())


@step("model_cache", "local", "the shared model cache", covers=[r"HF_HUB_OFFLINE=1 hf download .*"])
def model_cache(ctx):
    """SHARED_HF_HUB_CACHE (set at login) names a readable cache; a model in it reads
    offline. Models the site promises (--expect-model) must be there."""
    env, _ = shell_env(ctx, "/bin/bash", ["-l", "-c"])
    path = env.get("SHARED_HF_HUB_CACHE")
    if not path:
        raise Skip("SHARED_HF_HUB_CACHE is not set at login (no shared model cache here)")
    cache = Path(path)
    if not cache.is_dir() or not os.access(cache, os.R_OK | os.X_OK):
        raise Fail(f"SHARED_HF_HUB_CACHE={path} is not a readable directory")
    models = hub_models(cache)
    wanted = ["models--" + m.replace("/", "--") for m in ctx.args.expect_model]
    absent = [w for w in wanted if w not in models]
    if absent:
        raise Fail(f"{path} lacks the promised " + ", ".join(absent))
    if not models:
        raise Skip(f"{path} holds no model: nothing to read (--expect-model makes a promised one required)")
    import validate_model_cache

    name = (wanted or models)[0]
    repo = name[len("models--") :].replace("--", "/")
    ref = cache / name / "refs" / "main"
    revision = ref.read_text().strip() if ref.is_file() else ""
    snapshot = cache / name / "snapshots" / revision
    files = sorted(p.name for p in snapshot.iterdir() if p.is_file()) if snapshot.is_dir() else []
    result = validate_model_cache.validate(path, repo, revision, files[:1] or ["config.json"])
    ctx.command, ctx.output = ["validate_model_cache", path, repo, revision], json.dumps(result)
    if not result["ok"]:
        raise Fail(f"{repo}@{revision[:12]}: " + "; ".join(result["errors"]))
    hf = shutil.which("hf")
    if hf:
        rc, out, err = ctx.run(
            [hf, "download", repo, "--cache-dir", path, "--quiet"],
            timeout=120,
            env={**os.environ, "HF_HUB_OFFLINE": "1"},
        )
        if rc != 0 or not out.strip().startswith(str(cache)):
            raise Fail(f"HF_HUB_OFFLINE=1 hf download {repo} --quiet: exit {rc}, {last_line(err or out)}")
    return f"{repo} reads offline" + ("" if hf else " (hf not installed: files read directly)")


# --- local: uv ------------------------------------------------------------------------


@step(
    "uv_recipe",
    "local",
    "uv environments",
    covers=[
        r"uv init.*",
        r"uv lock.*",
        r"uv run .*",
        r"uv venv --relocatable \S+",
        r"uv sync( --frozen)?",
        r"source \S+/bin/activate",
        r'tar -I "?zstd.*-cf \S+ \S+',
        r"tar --zstd -xf \S+ -C \S+",
    ],
)
def uv_recipe(ctx):
    """The documented environment recipe: a uv project, a relocatable venv synced from
    the lock, packed with zstd, unpacked elsewhere and activated. Offline, with a cache of
    its own (no package is downloaded)."""
    uv = shutil.which("uv")
    if not uv:
        raise Skip("uv is not installed for this user (the docs have each user install it)")
    work = ctx.tmp / "uv"
    work.mkdir()
    env = {
        **ctx.clean_env(),
        "PATH": f"{Path(uv).parent}:/usr/bin:/bin",
        "UV_CACHE_DIR": str(work / "cache"),
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_NO_CONFIG": "1",
    }
    python = shutil.which("python3", path="/usr/bin:/bin")
    project = work / "proj"
    ctx.must(
        [uv, "init", "--app", "--vcs", "none", "--python", python, str(project)], env=env, what="uv init"
    )
    for argv, what in (
        ([uv, "lock", "--directory", project], "uv lock"),
        ([uv, "venv", "--relocatable", "--python", python, project / ".venv"], "uv venv --relocatable"),
        ([uv, "sync", "--frozen", "--directory", project], "uv sync --frozen"),
    ):
        ctx.must(argv, env=env, timeout=120, what=what)
    out = ctx.must([uv, "run", "--directory", project, "python", "-c", "print('ok')"], env=env, what="uv run")
    if out.strip() != "ok":
        raise Fail(f"uv run printed {out!r}")
    pack, moved = work / "env.tar.zst", work / "moved"
    moved.mkdir()
    ctx.must(["tar", "-C", project, "-I", "zstd -T2", "-cf", pack, ".venv"], what="tar zstd")
    ctx.must(["tar", "--zstd", "-xf", pack, "-C", moved], what="tar --zstd -x")
    out = ctx.must(
        [
            "bash",
            "-c",
            f"source {shlex.quote(str(moved))}/.venv/bin/activate && python -c 'import sys; print(sys.prefix)'",
        ],
        env=env,
        what="activate",
    )
    if out.strip() != str(moved / ".venv"):
        raise Fail(f"the moved venv's sys.prefix is {out.strip()}, not {moved / '.venv'}")
    return "packed venv runs from its new place"


# --- local: containers ---------------------------------------------------------------


def enroot_uri(image):
    """docker://NAMESPACE/IMAGE:TAG@DIGEST, enroot's standard form (docker.sh _parse_uri)."""
    name = image.split(":", 1)[0]
    return "docker://" + ("library/" + image if "/" not in name else image)


def helper_caps_wanted():
    """{helper path: capabilities} roles/enroot grants (vars enroot_helper_capabilities)."""
    return role_list_mapping("enroot", "enroot_helper_capabilities", "vars")


@step("enroot_version", "local", "enroot containers", covers=[r"enroot version"])
def enroot_version(ctx):
    """enroot is installed."""
    if not shutil.which("enroot"):
        raise Skip("enroot is not installed on this host")
    return ctx.must(["enroot", "version"], what="enroot version")


@step("enroot_helper_caps", "local", "enroot containers", needs=("enroot_version",))
def enroot_helper_caps(ctx):
    """enroot's convert helpers hold the file capabilities an unprivileged import needs
    (the +caps package; roles/enroot enroot_helper_capabilities)."""
    wanted = helper_caps_wanted()
    if not wanted:
        raise Skip("no capabilities listed (roles/enroot/vars) or PyYAML missing")
    bad = []
    for path, caps in sorted(wanted.items()):
        rc, out, _ = ctx.run(["getcap", path], timeout=30)
        have = out.split(" ", 1)[1] if " " in out else ""
        missing = [
            c
            for c in str(caps).replace("+", " ").replace(",", " ").split()
            if c.startswith("cap_") and c not in have
        ]
        if missing:
            bad.append(f"{path}: {have or 'none'} (wants {caps})")
    if bad:
        raise Fail("; ".join(bad))
    return "helpers hold their capabilities"


@step(
    "enroot_import",
    "local",
    "enroot containers",
    covers=[r"enroot import -o \S+ docker://\S+"],
    needs=("enroot_version",),
)
def enroot_import(ctx):
    """`enroot import` of a small pinned image into a squashfs file, as a user."""
    out = ctx.tmp / "small.sqsh"
    ctx.must(["enroot", "import", "-o", out, enroot_uri(ctx.args.image)], timeout=600, what="enroot import")
    if not out.is_file():
        raise Fail("enroot import left no file")
    return f"{out.stat().st_size // 1024} KiB"


@step("apptainer_version", "local", "Apptainer", covers=[r"(apptainer|singularity) (--)?version"])
def apptainer_version(ctx):
    """Apptainer is installed with its singularity command, and without setuid (roles/apptainer)."""
    if not shutil.which("apptainer"):
        raise Skip("apptainer is not installed on this host")
    have = ctx.must(["apptainer", "--version"], what="apptainer --version")
    ctx.must(["singularity", "--version"], what="singularity --version")
    suid = sorted(Path("/usr/libexec/apptainer/bin").glob("starter-suid*"))
    if suid:
        raise Fail(f"a setuid starter is installed: {suid[0]}")
    return have.strip()


def container_name(ctx):
    return f"{JOB_PREFIX}-{os.getpid()}"


@step(
    "enroot_create",
    "local",
    "enroot containers",
    covers=[r"enroot create (--name|-n) \S+ \S+"],
    needs=("enroot_import",),
)
def enroot_create(ctx):
    """`enroot create --name` from that file; removed at the end."""
    name = container_name(ctx)
    ctx.cleanups.append(["enroot", "remove", "-f", name])
    ctx.must(["enroot", "create", "--name", name, ctx.tmp / "small.sqsh"], timeout=300, what="enroot create")
    return name


@step(
    "enroot_start",
    "local",
    "enroot containers",
    covers=[r"enroot start( --rw| --mount \S+)* \S+.*"],
    needs=("enroot_create",),
)
def enroot_start(ctx):
    """`enroot start` runs a command in it, and `--rw --mount` writes to a mounted
    directory."""
    name = container_name(ctx)
    out = ctx.must(["enroot", "start", name, "cat", "/etc/os-release"], timeout=120, what="enroot start")
    if "ID=" not in out:
        raise Fail("no /etc/os-release in the container")
    shared = ctx.tmp / "mnt"
    shared.mkdir()
    ctx.must(
        ["enroot", "start", "--rw", "--mount", f"{shared}:/mnt", name, "sh", "-c", "echo ok > /mnt/marker"],
        timeout=120,
        what="enroot start --rw --mount",
    )
    if (shared / "marker").read_text().strip() != "ok" if (shared / "marker").exists() else True:
        raise Fail("the mounted directory did not receive the container's file")
    return "runs and writes through --mount"


@step(
    "enroot_remove",
    "local",
    "enroot containers",
    covers=[r"enroot remove( -f)? \S+"],
    needs=("enroot_create",),
)
def enroot_remove(ctx):
    """`enroot remove -f` takes it away."""
    name = container_name(ctx)
    ctx.must(["enroot", "remove", "-f", name], timeout=120, what="enroot remove")
    ctx.cleanups = [c for c in ctx.cleanups if c != ["enroot", "remove", "-f", name]]
    out = ctx.must(["enroot", "list"], what="enroot list")
    if name in out.split():
        raise Fail(f"{name} is still listed")
    return "removed"


@step("podman_local", "local", "Podman", covers=[r"podman (run|build|images|rmi|pull) .*"])
def podman_local(ctx):
    """Rootless podman runs and builds where it is installed (the compute nodes: the
    job-cpu tier proves it there)."""
    if not shutil.which("podman"):
        raise Skip("podman is not installed on this host (roles/podman serves the compute nodes)")
    ctx.must(
        ["podman", "run", "--rm", "docker.io/library/" + ctx.args.image, "true"],
        timeout=300,
        what="podman run",
    )
    return "podman runs"


# The sandbox an AI coding agent makes: its own user, PID and network namespaces over a
# read-only root (roles/bubblewrap gives bwrap the AppArmor profile Ubuntu's restriction
# of user namespaces asks for).
BWRAP = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
         "--unshare-user", "--unshare-pid", "--unshare-net", "--die-with-parent"]  # fmt: skip


@step("bwrap_local", "local", "bubblewrap", covers=[r"bwrap .*"])
def bwrap_local(ctx):
    """bubblewrap makes an unprivileged sandbox as a user, where the kernel restricts
    user namespaces too (roles/bubblewrap)."""
    if not shutil.which("bwrap"):
        raise Skip("bubblewrap is not installed on this host (roles/bubblewrap)")
    out = ctx.must([*BWRAP, "sh", "-c", "echo inside"], timeout=60, what="bwrap")
    if out.strip() != "inside":
        raise Fail(f"bwrap ran, but its command said {last_line(out)!r}")
    return "a sandbox with its own user, PID and network namespaces"


def netrc(text):
    """[(machine, login)] of a netrc file's lines; passwords are never kept."""
    entries, tokens = [], text.split()
    for i, tok in enumerate(tokens):
        if tok == "machine" and i + 1 < len(tokens):
            login = tokens[i + 3] if i + 3 < len(tokens) and tokens[i + 2] == "login" else ""
            entries.append((tokens[i + 1], login))
    return entries


def token_realm(registry, timeout=15):
    """The host of REGISTRY's token service (WWW-Authenticate realm of /v2/), "" when
    the registry answers without one, None when it answers no registry API."""
    request = urllib.request.Request(f"https://{registry}/v2/", method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return ""
    except urllib.error.HTTPError as e:
        with e:
            header = e.headers.get("WWW-Authenticate", "")
            if e.code != 401:
                return None
    m = re.search(r'realm="https?://([^/":]+)', header)
    return m.group(1) if m else ""


# Docker Hub's names: enroot looks the user up by its registry host (docker.sh).
DOCKER_HUB = {"docker.io": "registry-1.docker.io", "index.docker.io": "registry-1.docker.io"}


def credential_problems(entries, realm_of=token_realm):
    """Why a credentials file would not log in (enroot 4.x docker.sh): enroot picks the
    user by the REGISTRY host (machine <registry> login ...) and hands the file to curl
    for the token request, which matches the TOKEN host. Each registry named needs both
    lines; a line for a token host alone selects no user."""
    hosts = {m for m, _ in entries if "<" not in m}
    problems, realms = [], {}
    for host in sorted(hosts):
        realm = realm_of(DOCKER_HUB.get(host, host))
        if realm is None:
            continue
        realms[host] = realm
        if DOCKER_HUB.get(host, host) != host:
            problems.append(f"{host}: enroot asks for {DOCKER_HUB[host]}, which has no line")
        if realm and realm != host and realm not in hosts:
            problems.append(f"{host}: its token host {realm} has no line, so the token request is anonymous")
    for host in sorted(hosts - set(realms)):
        users = [r for r, q in realms.items() if q == host]
        if not users and host not in DOCKER_HUB.values():
            hub = host == "auth.docker.io"
            problems.append(
                f"{host} is a token host, not a registry: no line selects a user for it"
                + (" (Docker Hub also needs a registry-1.docker.io line)" if hub else "")
            )
    return problems


@step(
    "enroot_credentials",
    "local",
    "their registry sign-in for enroot",
    covers=[r"(mkdir -p|touch|chmod 600) ~/\.config/enroot.*"],
)
def enroot_credentials(ctx):
    """The registry credentials file would log in: mode 600 and, for every registry it
    names, a line for the registry host and one for its token host. No password is read
    out and no login is attempted (the registries are asked anonymously for their token
    host). --credentials checks another file (the docs' example)."""
    path = Path(ctx.args.credentials or os.path.expanduser("~/.config/enroot/.credentials"))
    if not path.is_file():
        raise Skip(f"{path} does not exist (pass --credentials FILE to check an example)")
    problems = []
    if not ctx.args.credentials and stat.S_IMODE(path.stat().st_mode) & 0o077:
        problems.append(f"{path} is readable by others (chmod 600)")
    entries = netrc(path.read_text())
    if not entries:
        raise Fail(f"{path} has no machine line")
    problems += credential_problems(entries)
    ctx.command, ctx.output = ["check", str(path)], "machines: " + " ".join(m for m, _ in entries)
    if problems:
        raise Fail("; ".join(problems))
    return f"{len(entries)} lines"


# --- local: the dashboards and the documentation --------------------------------------


@step("web", "local", "the dashboards")
def web(ctx):
    """The dashboards answer over TLS with a certificate that is valid now, show the sign-in
    page, and tell a visitor who has not signed in nothing. One near its end still serves
    people: TlsCertificateExpiring speaks of it."""
    from urllib.parse import urlsplit

    url = (ctx.args.web_url or site.info().get("dashboard_url", "")).rstrip("/")
    if not url:
        raise Skip("no dashboards URL (--web-url, or dashboard_url in the cluster tools' site file)")
    ctx.command = ["GET", url + "/login"]
    parts, left = urlsplit(url), None
    if parts.scheme == "https":
        context = tls_context(url)
        with socket.create_connection((parts.hostname, parts.port or 443), timeout=15) as sock:
            with context.wrap_socket(sock, server_hostname=parts.hostname) as tls:
                left = int((ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"]) - time.time()) // 86400)
    page, visitor = http_status(url + "/login"), http_status(url + "/api/search")
    ctx.output = f"/login {page}, /api/search without a sign-in {visitor}"
    if page != 200:
        raise Fail(f"{url}/login answered {page}")
    if visitor != 401:
        raise Fail(f"{url}/api/search answered {visitor} to someone who has not signed in")
    certificate = f", certificate valid {left} days" if left is not None else ""
    unnamed = ", the site has no name: a browser warns" if certificate and is_address(parts.hostname) else ""
    return f"sign-in page at {url}" + certificate + unnamed


def is_address(host):
    try:
        ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return True


def tls_context(url):
    """What checks URL's certificate: who signed it and its dates, and that it names the
    host. A host given by its address has no name to check, as a public certificate names
    none: a site without a name of its own serves one made for another."""
    from urllib.parse import urlsplit

    context = ssl.create_default_context()
    context.check_hostname = not is_address(urlsplit(url).hostname)
    return context


def http_status(url, timeout=15):
    """The HTTP status URL answers with (redirects followed), None when unreachable."""
    request = urllib.request.Request(url, headers={"User-Agent": "deepops-user-paths"})
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=tls_context(url)) as r:
            return r.status
    except urllib.error.HTTPError as e:
        with e:
            return e.code
    except (OSError, ValueError):
        return None


MOTD = [Path("/run/motd.dynamic"), Path("/etc/motd")]
# The cluster's banner, once for each width of terminal (roles/cluster_tools).
BANNER = Path("/etc/profile.d/zz-cluster-login-banner.sh")


def login_message():
    """What a login prints: the system's message and the cluster's banner, at its widest, where
    no path is broken over two lines."""
    text = "".join(p.read_text(errors="replace") for p in MOTD if p.is_file())
    script = BANNER.read_text(errors="replace") if BANNER.is_file() else ""
    widest = re.search(r"<<'BANNER'\n(.*?)^BANNER$", script, re.DOTALL | re.MULTILINE)
    return re.sub(r"\x1b\[[0-9;]*m", "", text + (widest[1] if widest else ""))


@step("docs_links", "local", "the links in the login message")
def docs_links(ctx):
    """Every link and path the login message and the site file give users resolves. Of
    another's site (the distribution's own message) only a page that is gone is ours to fix."""
    text = login_message()
    info = site.info()
    urls = sorted(
        {
            *re.findall(r"https?://[^\s\"'<>)]+", text),
            *(info[k] for k in ("docs_url", "dashboard_url") if info.get(k)),
        }
    )
    paths = sorted(set(re.findall(r"(?<![\w/:.])(/(?:sw|home|scratch)/[\w./-]+)", text)))
    if not urls and not paths:
        raise Skip("the login message and the site file name no link")
    bad = []
    own = {urllib.parse.urlsplit(info[k]).hostname for k in ("docs_url", "dashboard_url") if info.get(k)}
    for url in urls[:20]:
        status = http_status(url)
        if urllib.parse.urlsplit(url).hostname not in own:
            broken = status in (404, 410)
        else:  # 401 and 403: the page is there and asks for a login (the dashboards)
            broken = status is None or (status >= 400 and status not in (401, 403))
        if broken:
            bad.append(f"{url} ({status})")
    bad += [f"{p} (missing)" for p in paths if not Path(p).exists()]
    ctx.command, ctx.output = ["GET", *urls, "stat", *paths], ""
    if bad:
        raise Fail("; ".join(bad))
    return f"{len(urls)} links, {len(paths)} paths"


# --- policy ---------------------------------------------------------------------------


def size_bytes(text):
    """TEXT's bytes as people write a size (sizes.FORMS people: 10T, 1.5TiB)."""
    return sizes.parse(text, "people")


@step("policy_disk_limits", "policy")
def policy_disk_limits(ctx):
    """The limits `usage storage` reports for this user are the documented ones
    (--expect-limit PLACE=SIZE, from the site's docs)."""
    rc, out, err = ctx.run(["usage", "storage", "--json"], timeout=120)
    if rc not in (0, 1):
        raise Fail(f"usage storage --json exited {rc}: {last_line(err or out)}")
    space = {s["where"]: s for s in json.loads(out).get("space") or []}
    if not ctx.args.expect_limit:
        raise Skip(
            "no documented limits given (--expect-limit PLACE=SIZE); reported: " + ", ".join(sorted(space))
        )
    bad = []
    for spec in ctx.args.expect_limit:
        where, _, size = spec.partition("=")
        have = (space.get(where) or {}).get("hard")
        if have is None or abs(have - size_bytes(size)) > 0.01 * size_bytes(size):
            bad.append(f"{where}: reported {have}, documented {size}")
    if bad:
        raise Fail("; ".join(bad))
    return f"{len(ctx.args.expect_limit)} limits as documented"


@step("policy_login_caps", "policy")
def policy_login_caps(ctx):
    """This login's CPU and memory are capped (the per-person caps of the login node)."""
    line = Path("/proc/self/cgroup").read_text().strip().splitlines()[-1]
    m = re.search(r"(/user\.slice/user-\d+\.slice)", line)
    if not m:
        raise Skip(f"this process is in no user slice ({line})")
    base = Path("/sys/fs/cgroup" + m.group(1))
    read = {}
    for name in ("cpu.max", "memory.max", "pids.max", "io.max"):
        try:
            read[name] = (base / name).read_text().strip()
        except OSError:
            read[name] = ""
    ctx.command, ctx.output = ["cat", str(base / "{cpu,memory,pids,io}.max")], json.dumps(read)
    uncapped = [n for n in ("cpu.max", "memory.max") if not read[n] or read[n].startswith("max")]
    if uncapped:
        raise Fail("no cap: " + ", ".join(uncapped))
    return ", ".join(f"{k} {v.split()[0] if v else '-'}" for k, v in read.items())


# What polkit says when asked whether this process may turn lingering on for its own
# user (pkcheck(1)): 0 authorized, 1 not, 2 only after authenticating.
LINGER_ACTION = "org.freedesktop.login1.set-self-linger"


@step("policy_linger", "policy")
def policy_linger(ctx):
    """Only root may turn lingering on (roles/node_user_policy): polkit refuses it to this
    user outright, asked without doing it (pkcheck); and whether this user lingers here,
    which only those the site names do."""
    if not shutil.which("pkcheck"):
        raise Skip("pkcheck (polkit) is not installed here")
    rc, out, err = ctx.run(
        ["pkcheck", "--action-id", LINGER_ACTION, "--process", str(os.getpid())], timeout=30
    )
    if rc != 1:
        raise Fail(f"polkit answers {rc} for {LINGER_ACTION} (1 is refused): {last_line(err or out)}")
    _, lingers, _ = ctx.run(["loginctl", "show-user", user(), "--property=Linger", "--value"], timeout=30)
    return f"refused; this user lingers: {lingers or 'no'}"


@step("job_examples", "policy")
def job_examples(ctx):
    """Slurm would take each script of the job examples (roles/job_examples) as it is
    (sbatch --test-only: no job starts)."""
    root = site.info().get("job_examples_dir")
    if not root:
        raise Skip("this cluster publishes no job examples")
    scripts = sorted(Path(root).glob("*.sbatch"))
    if not scripts:
        raise Fail(f"no example in {root}")
    refused = []
    for script in scripts:
        rc, out, err = ctx.run(["sbatch", "--test-only", str(script)], timeout=60)
        if rc != 0:
            refused.append(f"{script.name}: {last_line(err or out)}")
    if refused:
        raise Fail("; ".join(refused))
    return f"{len(scripts)} scripts"


# The services whose notices the user documentation describes (roles/slurm_usage_report).
NOTICE_UNITS = "slurm-usage-report*.service"
NOTICE_SENDER = "slurm-usage-report"


@step("policy_notices_alive", "policy")
def policy_notices_alive(ctx):
    """The notice services (idle GPUs, I/O, disk) are not failed and sent their last
    round lately (slack_dm_last_success_timestamp_seconds in Prometheus)."""
    rc, out, _ = ctx.run(
        ["systemctl", "list-units", "--all", "--plain", "--no-legend", NOTICE_UNITS], timeout=30
    )
    units = [ln.split()[0] for ln in out.splitlines() if ln.strip()]
    if not units:
        raise Skip(f"no {NOTICE_UNITS} on this host (the notices run on the controller)")
    failed = [ln.split()[0] for ln in out.splitlines() if " failed " in f" {ln} "]
    from cluster_tools.prometheus import Error as PromError

    try:
        found = prometheus(ctx).query(
            f'time() - slack_dm_last_success_timestamp_seconds{{sender="{NOTICE_SENDER}"}}'
        )
    except PromError as e:
        raise Fail(f"Prometheus did not answer: {e}") from None
    age = min((float(r["value"][1]) for r in found), default=None)
    problems = [f"failed: {' '.join(failed)}"] if failed else []
    if age is None:
        problems.append("no last-success metric for the notices")
    elif age > ctx.args.notice_max_age:
        problems.append(f"last notice round {int(age)} s ago (> {ctx.args.notice_max_age})")
    if problems:
        raise Fail("; ".join(problems))
    return f"{len(units)} units, last round {int(age)} s ago"


# --- the job tiers: probes run inside a job, judged afterwards ------------------------
#
# A job step's PROBE is shell run inside the job (bash, set -u off, its own time bound);
# what it prints between the suite's markers is judged by the step's function, which
# gets (ctx, text, rc). $W is the shared work directory, $IMAGE the small image,
# $GPU_IMAGE the GPU image, $NAME this run's job name; $DIGEST_IMAGE and $DIGEST_GPU_IMAGE
# the two by digest alone (Apptainer's form).


def absent(text, rc):
    """The tool a probe says its node does not have (its whole output is NAME=absent, and it
    ended well), or None. Nothing was run then, so the step proves nothing: judged by the
    exit status alone, the Apptainer steps passed on nodes without it (2026-12-26)."""
    m = re.fullmatch(r"(\w+)=absent", text.strip())
    return m.group(1) if m and rc == 0 else None


def judge_rc(ctx, text, rc):
    if rc != 0:
        raise Fail(f"exit {rc}: {last_line(text)}")
    return last_line(text)


def judge_keys(**want):
    """A judge that wants KEY=VALUE lines: each value a regex the line must match."""

    def judge(ctx, text, rc):
        said = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln and re.match(r"\w+=", ln))
        bad = [
            f"{k}={said.get(k, '(none)')}"
            for k, pattern in want.items()
            if not re.fullmatch(pattern, said.get(k, ""))
        ]
        if bad or rc != 0:
            raise Fail(("exit %d; " % rc if rc else "") + ", ".join(bad or [last_line(text)]))
        return ", ".join(f"{k}={said[k]}" for k in want)

    return judge


def judge_gpus(**want):
    """judge_keys(**WANT), and the GPUs the step sees (gpus=) are those the job holds on
    its node (given=, SLURM_GPUS_ON_NODE): as many as the site's policy takes, not always
    one."""
    keys = judge_keys(**want)

    def judge(ctx, text, rc):
        said = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln and re.match(r"\w+=", ln))
        seen, given = said.get("gpus", ""), said.get("given", "")
        if not given or seen != given:
            raise Fail(f"gpus={seen or '(none)'}, the job holds {given or 'an unknown count'}")
        return keys(ctx, text, rc)

    return judge


# The GPUs the job holds on its node, beside each GPU step's count.
GIVEN = 'echo "given=${SLURM_GPUS_ON_NODE:-}";'


def job_step(name, tier, probe, judge=judge_rc, covers=(), needs=()):
    step(name, tier, covers=covers, needs=needs, probe=probe, doc=JOB_DOCS.get(name, ""))(judge)


JOB_DOCS = {
    "job_tmp": "the job's /tmp is its own, on local disk, writable",
    "job_environment": "thread knobs equal each worker's CPUs, build knobs the job's on the node; caches in its /tmp",
    "job_memory_limit": "a step past its memory limit ends OUT_OF_MEMORY",
    "job_info": "scontrol show job, sstat and srun --jobid --overlap reach the running job",
    "job_srun": "srun runs a step of the batch job to its end",
    "job_tools": "htop and nvtop are on the compute node",
    "job_core_dump": "a crash in a job is stored within ulimit -c, and its owner lists and reads the core",
    "job_mpi_pmix": "srun --mpi=pmix starts two ranks",
    "job_ssh_adopt": "SSH into the job's node lands in the job's cgroup",
    "job_modules": "module load cuda and nvcc work inside a job",
    "job_module_shells": "module in the batch script's bash and sh, an srun step, and a step without Lmod",
    "job_uv_tmp": "the packed uv environment unpacks into the job's /tmp and runs",
    "job_enroot": "enroot import, create, start and remove inside a job",
    "job_apptainer": "apptainer pull of the small image into a SIF file, and exec from it",
    "job_pyxis_registry": "srun --container-image=<registry image>",
    "job_pyxis_squashfs": "srun --container-image=<file.sqsh>",
    "job_pyxis_mounts": "--container-mounts of home (read-only) and a work directory",
    "job_pyxis_save_name": "--container-name reuse across steps and --container-save",
    "job_podman": "podman build and run, and enroot import podman://",
    "job_podman_short_name": "podman build of a Dockerfile with a Docker Hub short name",
    "job_bwrap": "bwrap makes a sandbox with its own user, PID and network namespaces",
    "job_jobs_only_doors": "on a jobs-only node crontab, at, lingering and a user manager are closed to a user",
    "gpu_visible": "nvidia-smi sees exactly the allocated GPUs",
    "gpu_cuda_default": "a CUDA program built with the default module runs on the GPU",
    "gpu_pyxis": "a GPU container through Pyxis sees the GPU",
    "gpu_apptainer": "a GPU container through apptainer exec --nv sees the GPU",
    "gpu_podman_cdi": "a GPU container through Podman and CDI sees exactly the allocated GPUs",
    "gpu_allocation": "the GPU job got its partition's per-GPU CPUs and memory",
}


# job-cpu: the batch job (J1)
job_step(
    "job_tmp",
    "job-cpu",
    'echo "fstype=$(findmnt -n -o FSTYPE -T /tmp)"; echo "own=$(findmnt -n -o FSROOT -T /tmp | grep -c "/$SLURM_JOB_ID/")";'
    ' f=/tmp/deepops-marker-$SLURM_JOB_ID; echo x > "$f" && echo "writable=1"; echo "marker=$f"',
    # The job's own /tmp on the node's own disk: no shared filesystem (the one list).
    judge_keys(fstype=rf"(?!(?:{fstypes.SHARED_PROMQL})$).+", own="1", writable="1"),
)
job_step(
    "job_environment",
    "job-cpu",
    # The rule is cluster_tools.cpus' (per_worker for a thread knob, per_node for a build
    # knob); its deployed command answers it, else Slurm's own figures stand in.
    'set -- $("$CPUS_COMMAND" --job 2>/dev/null); worker=${1:-${SLURM_CPUS_PER_TASK:-}};'
    ' node=${2:-${SLURM_CPUS_ON_NODE:-}}; echo "worker=$worker"; echo "node=$node";'
    ' echo "omp=${OMP_NUM_THREADS:-}"; echo "max_jobs=${MAX_JOBS:-}"; echo "uv=${UV_CACHE_DIR:-}"; echo "pip=${PIP_CACHE_DIR:-}";'
    # The shared model cache's name reaches the job from the login, set or not (a site may
    # have none: model_cache says so).
    ' [ "${SHARED_HF_HUB_CACHE:-}" = "${HUB_AT_LOGIN:-}" ] && echo "hub=match"; [ -n "$worker" ] && [ "${OMP_NUM_THREADS:-}" = "$worker" ] &&'
    ' [ "${MAX_JOBS:-}" = "$node" ] && echo "knobs=match"',
    judge_keys(knobs="match", uv=r"/tmp/.+", pip=r"/tmp/.+", hub="match"),
)
job_step(
    "job_memory_limit",
    "job-cpu",
    'srun --overlap -n1 --mem=256M --job-name="$NAME-oom" python3 -c "b = bytearray(2 * 1024**3)"; echo "rc=$?"',
    judge=lambda ctx, text, rc: "killed (state read from sacct after the job)",
    covers=[r"srun .*--mem=\S+.*"],
)
job_step(
    "job_info",
    "job-cpu",
    'scontrol show job "$SLURM_JOB_ID" | grep -q "JobState=RUNNING" && echo "show=1";'
    ' sstat -n -j "$SLURM_JOB_ID.batch" --format=JobID,MaxRSS | grep -q batch && echo "sstat=1";'
    ' echo "overlap=$(srun --jobid="$SLURM_JOB_ID" --overlap -n1 hostname)"',
    judge_keys(show="1", sstat="1", overlap=r"\S+"),
    covers=[r"scontrol show job \S+", r"sstat -j \S+.*", r"srun --jobid=\S+ --overlap( -n1)? (?!--pty)\S.*"],
)
job_step(
    "job_srun",
    "job-cpu",
    'echo "host=$(srun --overlap -n1 hostname)"',
    judge_keys(host=r"\S+"),
    covers=[r"srun(?!.*--pty)( --?\S+)* \S+.*"],
)
job_step(
    "job_tools",
    "job-cpu",
    'for t in htop nvtop; do command -v "$t" >/dev/null && echo "$t=1" || echo "$t=0"; done',
    judge_keys(htop="1", nvtop="1"),
    covers=[r"htop", r"nvtop"],
)
# Who reads other people's journals and system cores anyway: journald opens its files to
# these groups (systemd-journald.service(8), "Access Control").
JOURNAL_READERS = "root|wheel|adm|systemd-journal"


def judge_core_dump(ctx, text, rc):
    """A pass means that somebody without any right of their own finds their crash, so an
    account that reads everybody's journal proves nothing here."""
    for line in text.splitlines():
        if line.startswith("reads_all="):
            raise Skip(
                f"this account reads the whole journal ({line.partition('=')[2]}), as an ordinary user does "
                "not: run this tier as one"
            )
    return judge_keys(limit=r"unlimited|[1-9]\d*", listed="1", read="1")(ctx, text, rc)


# A person's own crash, as they look for it (roles/coredump): the handler keeps a core only
# within the process's limit, raised here inside the job as the job page tells people to,
# and hands it to its owner alone, who needs no group for it. A `sleep`, so the core that
# stays until the distribution's rule takes it is some tens of KiB.
job_step(
    "job_core_dump",
    "job-cpu",
    "grep -q systemd-coredump /proc/sys/kernel/core_pattern || { echo coredump=absent; exit 0; };"
    f" all=$(id -nG | tr ' ' '\\n' | grep -xE '{JOURNAL_READERS}' | paste -sd, -);"
    ' for f in /var/log/journal/*/system.journal; do [ -z "$all" ] && [ -r "$f" ] && all="$f"; done;'
    ' [ -z "$all" ] || { echo "reads_all=$all"; exit 0; };'
    ' ulimit -S -c "$(ulimit -H -c)"; echo "limit=$(ulimit -S -c)"; sleep 60 & pid=$!; kill -SEGV "$pid";'
    ' wait "$pid" 2>/dev/null; for try in 1 2 3 4 5 6 7 8 9 10; do'
    ' coredumpctl list --no-pager --no-legend "$pid" >/dev/null 2>&1 && break; sleep 1; done;'
    ' coredumpctl list --no-pager --no-legend "$pid" 2>/dev/null | grep -q " present " && echo "listed=1";'
    ' coredumpctl dump --no-pager -o "/tmp/core-$SLURM_JOB_ID" "$pid" >/dev/null 2>&1;'
    ' [ -s "/tmp/core-$SLURM_JOB_ID" ] && echo "read=1"; rm -f "/tmp/core-$SLURM_JOB_ID"',
    judge_core_dump,
    covers=[r"coredumpctl( (list|info|debug|dump).*)?", r"ulimit -c unlimited"],
)
job_step(
    "job_mpi_pmix",
    "job-cpu",
    'srun --mpi=list 2>&1 | grep -q pmix || { echo "pmix=absent"; exit 0; };'
    " echo \"ranks=$(srun --overlap --mpi=pmix -n2 bash -c 'echo $PMIX_RANK' | sort -u | wc -l)\"",
    judge_keys(ranks="2"),
)
# The session is in the job when its directory under Slurm's scope is the batch script's own,
# whatever that is called: the job's SLUID from Slurm 26.05 on, job_<id> before
# (cgroup.conf(5) CgroupJobIdPaths; the cases of tests/lib/slurm_cgroups.json).
job_step(
    "job_ssh_adopt",
    "job-cpu",
    r"""job_dir() { sed -nE 's#^0::(/[^/]+\.slice)+/([^/]+_)?slurmstepd(_[^/]+)?\.scope/([^/]+)/.*#\4#p'; }
mine=$(job_dir </proc/self/cgroup)
theirs=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new "$SLURMD_NODENAME" cat /proc/self/cgroup | job_dir)
[ -n "$mine" ] && [ "$theirs" = "$mine" ] && echo "adopted=1" || echo "adopted=0"
""",
    judge_keys(adopted="1"),
    covers=[r"ssh \S+ .*"],
)
job_step(
    "job_modules",
    "job-cpu",
    'printf "%s\\n" "$CUDA_PROGRAM" > "$W/job.cu"; bash -lc "module load cuda && cd $W && nvcc -o job-cuda job.cu"'
    ' && echo "compiled=1"',
    judge_keys(compiled="1"),
    covers=[r"module load cuda(/\S+)?"],
)
# Whether the `sh` that runs it is bash: bash sets BASH_VERSION as sh too, dash does not.
SH_IS_BASH = "echo ${BASH_VERSION:+bash}"
# `module` in the job's own shells, not a login's (Lmod's "Bash Shell Scripts"): a bash
# batch script and `bash -c` read BASH_ENV, which the submitting session exported; a
# `#!/bin/sh` script has the function a bash session exported where sh is bash (none
# from a zsh one, none in dash); a step whose environment brings no Lmod reads the
# node's (the task prolog's 55-lmod).
MODULE_SHELLS_PROBE = (
    f"[ -r {LMOD_INIT} ] || {{ echo lmod=absent; exit 0; }};"
    """ t='module --version 2>&1 | grep -q "Modules based on Lua" && echo 1 || echo 0';"""
    f""" echo "sh_kind=$(sh -c '{SH_IS_BASH}')";"""
    ' echo "batch_bash=$(bash -c "$t")"; echo "batch_sh=$(sh -c "$t")";'
    ' echo "step_bash=$(srun --overlap -n1 bash -c "$t")";'
    ' echo "step_no_lmod=$(srun --overlap -n1 --export=HOME,PATH,USER bash -c "$t")"'
)


def judge_module_shells(ctx, text, rc):
    said = dict(ln.split("=", 1) for ln in text.splitlines() if re.match(r"\w+=", ln))
    if said.get("lmod") == "absent":
        raise Skip(f"{LMOD_INIT} is absent on the node (roles/lmod not deployed there)")
    want = ["batch_bash", "step_bash", "step_no_lmod"]
    # Lmod exports the function from bash alone (a zsh session's sh script has none), and
    # only an sh that is bash takes it.
    if any(k.startswith("BASH_FUNC_module") for k in os.environ) and said.get("sh_kind") == "bash":
        want.insert(1, "batch_sh")
    missing = [k for k in want if said.get(k) != "1"]
    if missing or rc != 0:
        raise Fail(
            ("exit %d; " % rc if rc else "") + "no `module` in: " + ", ".join(missing or [last_line(text)])
        )
    return "module in " + ", ".join(want)


job_step(
    "job_module_shells",
    "job-cpu",
    MODULE_SHELLS_PROBE,
    judge_module_shells,
    covers=[r"srun( --?\S+)* (bash|sh) -c .*"],
)
job_step(
    "job_uv_tmp",
    "job-cpu",
    'command -v uv >/dev/null || { echo "uv=absent"; exit 0; }; d=$(mktemp -d /tmp/uv-XXXX) && cd "$d" &&'
    " UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never uv init -q --app --vcs none --python /usr/bin/python3 p && cd p &&"
    " UV_OFFLINE=1 uv venv -q --relocatable --python /usr/bin/python3 .venv && UV_OFFLINE=1 uv sync -q &&"
    ' tar -I "zstd -T2" -cf ../e.tar.zst .venv && mkdir ../m && tar --zstd -xf ../e.tar.zst -C ../m &&'
    " . ../m/.venv/bin/activate && python -c \"import sys; print('prefix=' + sys.prefix)\"",
    judge_keys(prefix=r"/tmp/.+/m/\.venv"),
)
job_step(
    "job_enroot",
    "job-cpu",
    'enroot import -o "/tmp/e-$SLURM_JOB_ID.sqsh" "docker://library/$IMAGE" && enroot create --name "$NAME"'
    ' "/tmp/e-$SLURM_JOB_ID.sqsh" && enroot start "$NAME" grep -c ID= /etc/os-release; rc=$?;'
    ' enroot remove -f "$NAME"; cp "/tmp/e-$SLURM_JOB_ID.sqsh" "$W/small.sqsh"; exit $rc',
)
job_step(
    "job_apptainer",
    "job-cpu",
    # Apptainer takes a digest or a tag, not both ($DIGEST_IMAGE); the job's environment puts
    # its cache in the job's /tmp (user_environment_defaults), as a user's job finds it.
    'command -v apptainer >/dev/null || { echo "apptainer=absent"; exit 0; };'
    ' apptainer -q pull "$W/small.sif" "docker://$DIGEST_IMAGE" &&'
    ' apptainer exec "$W/small.sif" grep -c ID= /etc/os-release',
    covers=[r"apptainer pull \S+\.sif docker://\S+", r"apptainer exec \S+\.sif .*"],
)
job_step(
    "job_pyxis_registry",
    "job-cpu",
    'srun --overlap -n1 --container-image="library/$IMAGE" grep -c ID= /etc/os-release',
    covers=[r"srun .*--container-image=\S+ .*", r"srun --help.*"],
)
job_step(
    "job_pyxis_squashfs",
    "job-cpu",
    'srun --overlap -n1 --container-image="$W/small.sqsh" grep -c ID= /etc/os-release',
    covers=[r"srun .*--container-image=\$HOME/\S+\.sqsh .*"],
    needs=("job_enroot",),
)
job_step(
    "job_pyxis_mounts",
    "job-cpu",
    'mkdir -p "$W/m" && srun --overlap -n1 --container-image="$W/small.sqsh"'
    ' --container-mounts="$HOME:$HOME:ro,$W/m:/data" --container-workdir=/data sh -c "ls $HOME >/dev/null && echo ok > marker"'
    ' && echo "marker=$(cat "$W/m/marker")"',
    judge_keys(marker="ok"),
    covers=[r"--container-mounts=\S+", r"srun .*--container-mounts=\S+ .*"],
    needs=("job_enroot",),
)
job_step(
    "job_pyxis_save_name",
    "job-cpu",
    'srun --overlap -n1 --container-image="$W/small.sqsh" --container-name="$NAME" sh -c "echo kept > /kept" &&'
    ' srun --overlap -n1 --container-name="$NAME" cat /kept &&'
    ' srun --overlap -n1 --container-name="$NAME" --container-save="$W/saved.sqsh" true && test -s "$W/saved.sqsh" &&'
    ' echo "saved=1"',
    judge_keys(saved="1"),
    covers=[r"srun .*--container-save=\S+.*"],
    needs=("job_enroot",),
)
job_step(
    "job_podman",
    "job-cpu",
    'command -v podman >/dev/null || { echo "podman=absent"; exit 1; };'
    ' new=$(pulled "docker.io/library/$IMAGE"); trap \'podman rmi -f "localhost/$NAME:1" $new >/dev/null 2>&1\' EXIT;'
    ' printf "FROM docker.io/library/%s\\nRUN echo ok > /ok\\n" "$IMAGE" > "$W/Containerfile" &&'
    ' podman build -q -f "$W/Containerfile" -t "localhost/$NAME:1" "$W" >/dev/null &&'
    ' echo "run=$(podman run --rm "localhost/$NAME:1" cat /ok)" &&'
    ' enroot import -o "/tmp/p-$SLURM_JOB_ID.sqsh" "podman://localhost/$NAME:1" && echo "imported=1"',
    judge_keys(run="ok", imported="1"),
    covers=[r"podman (run|build|images)( .*)?", r"enroot import .*podman://\S+"],
)
# A Docker Hub name with a namespace and no registry, as Dockerfiles carry it, that no
# alias of the distribution's shortnames.conf names (containers-registries.conf(5)).
job_step(
    "job_podman_short_name",
    "job-cpu",
    "command -v podman >/dev/null || exit 1; for n in library/alpine library/busybox; do"
    ' grep -qs "\\"$n\\"" /etc/containers/registries.conf.d/*.conf || break; done;'
    ' new=$(pulled "docker.io/$n:latest"); trap \'podman rmi -f "localhost/$NAME-s:1" $new >/dev/null 2>&1\' EXIT;'
    ' printf "FROM %s:latest\\n" "$n" > "$W/Shortname" && podman build -q -f "$W/Shortname" -t "localhost/$NAME-s:1" "$W"'
    ' && echo "built=1"',
    judge_keys(built="1"),
)
job_step(
    "job_bwrap",
    "job-cpu",
    'command -v bwrap >/dev/null || { echo "bwrap=absent"; exit 1; };'
    ' echo "inside=$(' + shlex.join(BWRAP) + ' sh -c "echo 1")"',
    judge_keys(inside="1"),
)


def jobs_only_file():
    """The rule of a jobs-only host (roles/deepops_paths deepops_jobs_only_file)."""
    return role_default("deepops_paths", "deepops_jobs_only_file")


# Exits 0 when the rule (argv 1) excepts the login (argv 2).
JOBS_ONLY_EXEMPT = "import json, sys; sys.exit(sys.argv[2] not in json.load(open(sys.argv[1]))['exempt'])"


def judge_jobs_only_doors(ctx, text, rc):
    """On a jobs-only node every door that starts work outside a job is closed to an
    ordinary user (roles/node_user_policy); elsewhere there is nothing to prove. The
    node's rule names who is excepted: cron, at and a user manager are theirs to have and
    say nothing of an ordinary user's, while lingering has a list of its own."""
    if "jobs_only=0" in text.splitlines():
        raise Skip("this node is not jobs-only")
    if "exempt=1" in text.splitlines():
        judge_keys(linger="refused")(ctx, text, rc)
        raise Skip(
            "this account may run outside a job here (node_user_policy_jobs_only_users), so cron, at and a "
            "user manager may be open to it (node_user_policy_jobs_only_keepers); run this tier as an ordinary user"
        )
    return judge_keys(cron="closed|absent", at="closed|absent", linger="refused", manager="none")(
        ctx, text, rc
    )


job_step(
    "job_jobs_only_doors",
    "job-cpu",
    f"[ -r {shlex.quote(jobs_only_file())} ] || {{ echo jobs_only=0; exit 0; }};"
    f' python3 -I -c {shlex.quote(JOBS_ONLY_EXEMPT)} {shlex.quote(jobs_only_file())} "$(id -un)"'
    " && echo exempt=1 || echo exempt=0;"
    " if command -v crontab >/dev/null; then crontab -l 2>&1 | grep -q 'not allowed' && echo cron=closed"
    " || echo cron=open; else echo cron=absent; fi;"
    " if command -v at >/dev/null; then at -l 2>&1 | grep -qi permission && echo at=closed || echo at=open;"
    " else echo at=absent; fi;"
    f" pkcheck --action-id {LINGER_ACTION} --process $$ >/dev/null 2>&1; [ $? = 1 ] && echo linger=refused"
    " || echo linger=allowed;"
    " systemd-run --user --quiet true >/dev/null 2>&1 && echo manager=present || echo manager=none",
    judge_jobs_only_doors,
)

# job-gpu: the one GPU job (G1)
job_step(
    "gpu_visible",
    "job-gpu",
    GIVEN + ' echo "gpus=$(nvidia-smi -L | grep -c "^GPU ")"; echo "cuda_visible=${CUDA_VISIBLE_DEVICES:-}";'
    ' nvidia-smi dmon -c 1 >/dev/null && echo "dmon=1"',
    judge_gpus(cuda_visible=r"\d+(,\d+)*", dmon="1"),
    covers=[r"nvidia-smi( -L| dmon.*)?", r"echo \$CUDA_VISIBLE_DEVICES"],
)
job_step(
    "gpu_cuda_default",
    "job-gpu",
    'echo "build: $CUDA_BUILD"; [ -x "$W/gpu-cuda" ] || exit 1;'
    ' LD_LIBRARY_PATH="$CUDA_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" timeout 120 "$W/gpu-cuda"',
    judge=lambda ctx, text, rc: judge_cuda_run(text, rc),
    covers=[r"module load cuda && nvcc .*"],
)
job_step(
    "gpu_pyxis",
    "job-gpu",
    GIVEN
    + ' echo "gpus=$(srun --overlap -n1 --container-image="$GPU_IMAGE" nvidia-smi -L | grep -c "^GPU ")"',
    judge_gpus(),
    covers=[r"srun .*--gres=gpu:\S+ .*--container-image=\S+.*"],
)
job_step(
    "gpu_apptainer",
    "job-gpu",
    'command -v apptainer >/dev/null || { echo "apptainer=absent"; exit 0; }; '
    + GIVEN
    + ' apptainer -q pull "$W/cuda.sif" "docker://$DIGEST_GPU_IMAGE" &&'
    ' echo "gpus=$(srun --overlap -n1 apptainer exec --nv "$W/cuda.sif" nvidia-smi -L | grep -c "^GPU ")"',
    judge_gpus(),
    covers=[r"srun .*apptainer exec --nv \S+ .*"],
)
job_step(
    "gpu_podman_cdi",
    "job-gpu",
    'command -v podman >/dev/null || exit 1; new=$(pulled "docker.io/library/$PY_IMAGE");'
    " trap '[ -z \"$new\" ] || podman rmi -f $new >/dev/null 2>&1' EXIT;"
    " " + GIVEN + ' echo "gpus=$(podman run --rm --device nvidia.com/gpu=all'
    ' "docker.io/library/$PY_IMAGE" nvidia-smi -L | grep -c "^GPU ")"',
    judge_gpus(),
    covers=[r"(srun .* )?podman run .*--device nvidia\.com/gpu=all.*"],
)
job_step(
    "gpu_allocation",
    "job-gpu",
    'scontrol show job "$SLURM_JOB_ID" | tr " " "\\n" | grep -E "^(AllocTRES|TRES)=" | head -1;'
    ' scontrol show partition "$SLURM_JOB_PARTITION" | grep -oE "(DefCpuPerGPU|DefMemPerCPU|DefMemPerGPU)=[0-9]+";'
    # the node's own over them (the patch nodedefaults), which only slurm.conf shows
    " conf=/etc/slurm/slurm.conf; [ -e $conf ] || conf=/run/slurm/conf/slurm.conf;"
    ' grep -E "^NodeName=$SLURMD_NODENAME " "${SLURM_CONF:-$conf}" | grep -oiE "Def(Cpu|Mem)Per(GPU|CPU)=[0-9]+"'
    ' | sed "s/^DefCPU/DefCpu/";'
    ' echo "gpus=${SLURM_GPUS_ON_NODE:-}";'
    ' scontrol show node "$SLURMD_NODENAME" | grep -oE "ThreadsPerCore=[0-9]+";'
    # an if, not &&: a cluster without whole-core tasks must not end the probe with 1
    ' if scontrol show config | grep -q CR_ONE_TASK_PER_CORE; then echo "whole_cores=1"; fi',
    judge=lambda ctx, text, rc: judge_gpu_allocation(text, rc),
)


def graphics_probe():
    """validate_slurm's GPU graphics probes (Vulkan driver and EGL vendor), one line each."""
    import validate_slurm

    return "; ".join(
        'printf "%s=%%s\\n" "$(%s)"' % (key, probe)
        for key, probe in validate_slurm.PROBES.items()
        if key != "private_tmp"
    )


def judge_graphics(ctx, text, rc):
    said = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)
    if ctx.args.headless:
        raise Skip("--headless: the site installs the compute-only driver")
    if said.get("vulkan") != "1" or said.get("egl") != "1":
        raise Fail(f"vulkan={said.get('vulkan')} egl={said.get('egl')}: GPU rendering falls back to the CPU")
    return "Vulkan driver and EGL vendor present"


def judge_cuda_run(text, rc):
    """The program built with the default module wrote 42 on the GPU (cudaMemcpy said
    "no error"): a toolkit newer than the driver fails at the launch instead ("the
    provided PTX was compiled with an unsupported toolchain")."""
    if rc == 0 and "no error 42" in text:
        return last_line(text.replace("no error 42", "").strip() or text) + "; kernel ran"
    raise Fail(f"exit {rc}: {first_error(text) if 'error' in text.lower() else last_line(text)}")


def build_cuda(ctx, work):
    """Build the CUDA program with the default module in a login shell on this host (a
    batch job's own shell may not define `module`); (lib64 of the toolkit, how it went)."""
    (work / "gpu.cu").write_text(CUDA_PROGRAM)
    rc, out, err = lmod(
        ctx,
        f"module load cuda && cd {shlex.quote(str(work))} && nvcc -o gpu-cuda gpu.cu"
        ' && printf "CUDA_LIB=%s\\n" "$CUDA_HOME/lib64" && module -t list 2>&1 | grep ^cuda',
        timeout=300,
    )
    lib = re.search(r"CUDA_LIB=(\S+)", out)
    if rc != 0 or not lib:
        return "", f"the default module did not build it: {first_error(out or err)}"
    module = out.strip().splitlines()[-1]
    return lib.group(1), f"built with {module}"


job_step(
    "gpu_graphics",
    "job-gpu",
    graphics_probe(),
    judge=judge_graphics,
    covers=[r"srun --gres=gpu:\S+ (nvidia-smi|ls) .*"],
)
JOB_DOCS["gpu_graphics"] = "the job sees NVIDIA's Vulkan driver and EGL vendor (unless --headless)"
STEPS["gpu_graphics"].doc = JOB_DOCS["gpu_graphics"]


def judge_gpu_allocation(text, rc):
    """The job's CPUs and memory are the per-GPU defaults of its partition, or of its node
    itself (named last), for its GPUs (the documented automatic allocation): DefCpuPerGPU for each GPU, in whole cores where
    every task takes whole cores (SelectTypeParameters CR_ONE_TASK_PER_CORE: a job naming
    no tasks gets it in cores of ThreadsPerCore CPUs, conformance/slurm.yml
    def-cpu-per-gpu-units), and DefMemPerCPU for each CPU or DefMemPerGPU for each GPU."""
    said = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)
    tres = dict(
        kv.split("=", 1) for kv in (said.get("AllocTRES") or said.get("TRES") or "").split(",") if "=" in kv
    )
    cpu_per_gpu = said.get("DefCpuPerGPU")
    if rc != 0 or not tres or not cpu_per_gpu or not said.get("gpus", "").isdigit():
        raise Fail("could not read the allocation: " + last_line(text))
    gpus = int(said["gpus"])
    threads = int(said.get("ThreadsPerCore") or 1) if said.get("whole_cores") == "1" else 1
    cpus = int(tres.get("cpu", 0))
    if cpus != int(cpu_per_gpu) * gpus * threads:
        raise Fail(
            f"cpu={cpus} for {gpus} GPUs, the partition default is DefCpuPerGPU={cpu_per_gpu} each"
            + (f" in cores of {threads} CPUs" if threads > 1 else "")
        )
    mem = tres.get("mem", "")
    if said.get("DefMemPerCPU") and slurm.mem_mib(mem) != int(said["DefMemPerCPU"]) * cpus:
        raise Fail(f"mem={mem}, the default is {cpus} x DefMemPerCPU={said['DefMemPerCPU']} MiB")
    if said.get("DefMemPerGPU") and slurm.mem_mib(mem) != int(said["DefMemPerGPU"]) * gpus:
        raise Fail(f"mem={mem}, the default is {gpus} x DefMemPerGPU={said['DefMemPerGPU']} MiB")
    return f"cpu={cpus} mem={mem} for {gpus} GPUs"


def job_script(steps, header):
    """The batch script running each job step's probe in turn, its output between
    markers."""
    lines = [
        "#!/bin/bash",
        *header,
        "set +e",
        f"export CUDA_PROGRAM={shlex.quote(CUDA_PROGRAM)}",
        # IMAGE when this step is the one to pull it into the user's podman store (the
        # step removes it on exit), "" when the store held it already (it stays)
        'pulled() { podman image exists "$1" || echo "$1"; }',
        "export -f pulled",
    ]
    for s in steps:
        lines += [
            f"echo '@@begin {s.name}'",
            f"timeout 600 bash -c {shlex.quote(s.probe)} 2>&1 | tail -n 40",
            f'echo "@@end {s.name} rc=${{PIPESTATUS[0]}}"',
        ]
    return "\n".join(lines) + "\n"


def split_output(text):
    """{step: (text, rc)} from a job's output (job_script's markers)."""
    found, current, lines = {}, None, []
    for line in text.splitlines():
        m = re.fullmatch(r"@@(begin|end) (\S+)(?: rc=(\d+))?", line.strip())
        if m and m.group(1) == "begin":
            current, lines = m.group(2), []
        elif m and current == m.group(2):
            found[current] = ("\n".join(lines), int(m.group(3) or 0))
            current = None
        elif current:
            lines.append(line)
    return found


def judge_job_steps(ctx, steps, output, command):
    parts = split_output(output)
    for s in steps:
        if s.name not in parts:
            record(ctx, s, "fail", "the job ended before this step reported", command, tail(output))
            continue
        text, rc = parts[s.name]
        missing = [n for n in s.needs if not ctx.passed(n)]
        try:
            if missing:
                raise Skip("needs " + ", ".join(missing))
            tool = absent(text, rc)
            if tool and tool != "lmod":  # that step's judge names the file it looked for
                raise Skip(f"{tool} is not on the node")
            status, reason = "pass", s.func(ctx, text, rc) or "ok"
        except Skip as e:
            status, reason = "skip", str(e)
        except Fail as e:
            status, reason = "fail", str(e)
        record(ctx, s, status, reason, s.probe, text)


def work_dir(ctx):
    """A directory the compute nodes see, under the user's scratch directory, or their home
    where the cluster has no scratch space; removed at the end."""
    scratch = scratch_root()
    base = Path(ctx.args.work_base or (Path(scratch) / user() if scratch else Path.home()))
    if not base.is_dir():
        raise Skip(f"{base} does not exist: no shared work directory (--work-base)")
    work = Path(tempfile.mkdtemp(prefix=JOB_PREFIX + "-", dir=base))
    ctx.cleanups.append(["rm", "-rf", str(work)])
    return work


# What the cluster sets inside a job (roles/user_environment_defaults): the entries with
# a job value (the task prolog's 60-user-environment), every CPU knob and the two numbers
# the knobs carry (65-thread-counts), read by role_defaults.job_set_names. A value the
# caller set wins in a job by design, so the jobs are submitted without these names:
# what the steps judge is the cluster's.
ENVIRONMENT_TABLE = ROOT / "roles/user_environment_defaults/defaults/main.yml"


# An empty registry login file for podman in the jobs: given explicitly (REGISTRY_AUTH_FILE,
# podman's --authfile), it is the only file read, never the caller's stored logins
# (containers-auth.json(5); containers/image getAuthFilePaths: no fallback when the path
# is user-specified). enroot and Pyxis use stored credentials only for an image named
# with a user (docker://USER@registry#image, enroot docker.sh), which no step does.
def no_registry_login(work):
    path = work / "registry-auth.json"
    path.write_text('{"auths": {}}\n')
    path.chmod(0o600)
    return path


def digest_only(image):
    """NAME@DIGEST of NAME:TAG@DIGEST: containers/image, which Apptainer pulls with, refuses
    a Docker reference with both (docker_transport.go). An image without a digest is kept."""
    name, at, digest = image.partition("@")
    if not at:
        return image
    head, slash, last = name.rpartition("/")
    return f"{head}{slash}{last.split(':', 1)[0]}@{digest}"


def job_env(ctx, work, name, **extra):
    drop = job_set_names()
    return {
        **{k: v for k, v in os.environ.items() if k not in drop},
        "REGISTRY_AUTH_FILE": str(no_registry_login(work)),
        "W": str(work),
        "NAME": name,
        "IMAGE": ctx.args.image,
        "GPU_IMAGE": ctx.args.gpu_image.replace("/", "#", 1)
        if "." in ctx.args.gpu_image.split("/")[0]
        else ctx.args.gpu_image,
        "PY_IMAGE": ctx.args.python_image,
        "DIGEST_IMAGE": digest_only(ctx.args.image),
        "DIGEST_GPU_IMAGE": digest_only(ctx.args.gpu_image),
        "CPUS_COMMAND": ctx.args.cpus_command,
        "HUB_AT_LOGIN": os.environ.get("SHARED_HF_HUB_CACHE", ""),
        **extra,
    }


# How far in the future a dry run may place the start and still mean "now" (seconds). Not
# asked in a reservation: Slurm adds to its estimate the whole run of every job pending in
# the partition with a higher priority, "only a rough estimate ... as it ignores job
# dependencies, feature requirements, specific node requirements" (26.05
# src/slurmctld/job_scheduler.c, _delayed_job_start_time), so also of those the
# reservation keeps out: in a maintenance window every step was skipped on an idle
# cluster (2026-12-16). --start-within bounds the wait all the same.
START_SLACK = 60


# How submit() says that Slurm refuses the request itself. Never a busy cluster: what the
# suite asks for, anyone may ask for, so the job's own step fails (unsubmitted). A skip
# hid a whole tier on a site whose submit policy refused its memory option (2026-12-16).
REFUSED = "Slurm would not take it"


def unsubmitted(ctx, job_step, steps, node, why, argv, text):
    """Record a job submit() did not run: JOB_STEP fails where Slurm refused the request,
    and it and the STEPS the job would have proven are skipped otherwise."""
    for s in [job_step, *(s for s in steps if s is not job_step)]:
        status = "fail" if s is job_step and why.startswith(REFUSED) else "skip"
        record(ctx, s, status, f"{node}: {why}", shlex.join(argv), text)


def submit(ctx, argv, name, timeout, env, jobs=1):
    """Run a job that waits for itself (sbatch --wait) under the queue cap, only where it
    starts at once and displaces no one it may not: (rc, out, err, skipped), SKIPPED
    saying why it was not run or not kept.
      1. Slurm is asked the same request with --test-only first: it must start now (its
         estimate, START_SLACK: outside a reservation only) and preempt only jobs of a --may-preempt QoS (none by default).
      2. The job must start within --start-within seconds (one read of its state);
         still pending, it is cancelled with Slurm's reason.
    It is cancelled on a timeout or an interrupt (slurm_job)."""
    if jobs > MAX_QUEUED:
        raise ValueError(f"{jobs} jobs at once is more than {MAX_QUEUED}")

    def run(a, timeout):
        return proc.outcome(a, timeout=timeout, env={**env, "SLURM_TIME_FORMAT": "standard"})

    rc, start, preempts, text = slurm_job.will_run(run, argv)
    if rc != 0:
        return rc, "", text, f"{REFUSED}: {first_error(text)}"
    if start is None or (start > time.time() + START_SLACK and not ctx.args.reservation):
        return 1, "", text, f"Slurm would not start it now: {last_line(text)}"
    qos_of = {j["job_id"]: j["qos"] for j in ctx.jobs}
    outside = [f"{i} ({qos_of.get(i, '?')})" for i in preempts if qos_of.get(i) not in ctx.args.may_preempt]
    if outside:
        return 1, "", text, "Slurm would preempt " + ", ".join(outside)

    def state(job_name):
        return slurm_job.states(proc.outcome, job_name)

    ctx.queued = jobs
    try:
        rc, out, err, pending = slurm_job.run_started(run, argv, name, timeout, ctx.args.start_within, state)
    finally:
        ctx.queued = 0
    if pending:
        return rc, out, err, f"not started within {ctx.args.start_within} s ({pending}): cancelled"
    return rc, out, err, ""


# sbatch --wait returns once a job's base state is finished, while slurmd may still run
# its epilog (the COMPLETING flag; Slurm's sbatch.c _job_wait tests IS_JOB_FINISHED). An
# epilog that fails drains the node, so a node is judged only once its epilogs are done.
EPILOG_WAIT = 300  # seconds
EPILOG_EVERY = 10  # seconds between the reads while waiting


def epilogs_done(ctx, name):
    """Whether no job named NAME of this user is still COMPLETING, waiting at most
    EPILOG_WAIT seconds: one squeue every EPILOG_EVERY seconds, none once done."""
    deadline = time.monotonic() + EPILOG_WAIT
    while True:
        rc, out, _ = ctx.run(
            ["squeue", "--me", "--name=" + name, "-h", "-t", "COMPLETING", "-o", "%i"], timeout=60
        )
        if rc == 0 and not out.strip():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(EPILOG_EVERY)


def out_of_service(nodes, names, reservation=""):
    """{node: why} of the nodes NAMES Slurm no longer starts jobs (of RESERVATION) on:
    drained, down or failing (slurm_job.schedulable), with the reason and when it was set."""
    found = {}
    for n in nodes:
        if n["name"] in names and not slurm_job.schedulable(n, reservation):
            at = slurm.num(n.get("reason_changed_at"))
            when = time.strftime(" at %Y-%m-%dT%H:%M:%S", time.localtime(at)) if at else ""
            found[n["name"]] = f"{'+'.join(n['state'])}: {n.get('reason') or 'no reason'}{when}"
    return found


def nodes_in_service(ctx, s, name, used):
    """Record step S: every node in USED, where this tier's jobs (named NAME) ran, still
    takes jobs once their epilogs are done (a tier that drained its node is no pass)."""
    if not used:
        record(ctx, s, "skip", "no job of this tier ran", "", "")
        return
    if not epilogs_done(ctx, name):
        record(ctx, s, "fail", f"a job's epilog still runs after {EPILOG_WAIT} s on {', '.join(sorted(used))}",
               ctx.command, ctx.output)  # fmt: skip
        return
    try:
        nodes, _ = read_cluster(ctx)
    except Skip as e:
        record(ctx, s, "skip", str(e), "scontrol --json show nodes", "")
        return
    bad = out_of_service(nodes, used, ctx.args.reservation)
    record(
        ctx,
        s,
        "fail" if bad else "pass",
        "; ".join(f"{k} {v}" for k, v in sorted(bad.items()))
        if bad
        else f"{', '.join(sorted(used))} in service",
        "scontrol --json show nodes",
        "",
    )


def sacct_states(ctx, job_id):
    """{job or step id: (state, exit code)} from the accounting database."""
    rc, out, _ = ctx.run(["sacct", "-j", job_id, "-n", "-P", "-o", "JobID,State,ExitCode"], timeout=60)
    return {f[0]: (f[1].split()[0], f[2]) for f in (ln.split("|") for ln in out.splitlines()) if len(f) == 3}


# The groups whose members a site lets onto its nodes without a job, before
# pam_slurm_adopt (roles/slurm node-access.yml puts the operators' list first): for them
# SSH is never adopted nor refused, whatever the cluster does for users.
OPERATOR_GROUPS = ("sudo", "wheel", "admin")
SSH_STEPS = ("job_ssh_adopt", "job_ssh_refused")


def operator(args):
    """(True or False, why) for --operator / --no-operator, else this caller's groups."""
    if args.operator is not None:
        return args.operator, "--operator" if args.operator else "--no-operator"
    import grp

    names = []
    for gid in os.getgroups():
        try:
            names.append(grp.getgrgid(gid).gr_name)
        except KeyError:
            pass
    found = [g for g in OPERATOR_GROUPS if g in names]
    return (True, f"member of {found[0]}") if found else (False, "in no operator group")


# What pam_slurm_adopt tells the person it refuses (pam_slurm_adopt.c send_user_msg).
ADOPT_REFUSED = "Access denied by pam_slurm_adopt"


def judge_ssh_refused(node, rc, said):
    """(status, reason) of an SSH to NODE by a user without a job there: refused in
    pam_slurm_adopt's own words, or let in. Any other failure (no key, an unknown host, a
    node that does not answer) never came to that check, and passed for a refusal until
    2026-12-26."""
    if rc == 0:
        return "fail", f"let in to {node} with no job there"
    if ADOPT_REFUSED in said:
        return "pass", "refused"
    return "skip", f"SSH to {node} failed before pam_slurm_adopt was asked: {last_line(said)}"


def tier_job_cpu(ctx):
    """The CPU jobs (_job_cpu), then whether the nodes they ran on still take jobs."""
    ran = {"name": "", "nodes": set()}
    _job_cpu(ctx, ran)
    nodes_in_service(ctx, STEPS["job_nodes_in_service"], ran["name"], ran["nodes"])


def _job_cpu(ctx, ran):
    """The CPU jobs; RAN gets their name and the nodes they ran on."""
    is_operator, why = operator(ctx.args)
    if is_operator:
        for name in SSH_STEPS:
            record(
                ctx,
                STEPS[name],
                "skip",
                f"an operator bypasses pam_slurm_adopt on the nodes; run this tier as an ordinary user ({why})",
                "",
                "",
            )
    steps = [s for s in STEPS.values() if s.tier == "job-cpu" and s.probe and s.name not in ctx.results]
    meta = {
        n: STEPS[n]
        for n in (
            "job_batch",
            "job_accounting",
            "job_seff",
            "job_tmp_gone",
            "job_next_on_node",
            "job_ssh_refused",
            "job_array",
            "job_scancel",
        )
    }
    try:
        work = work_dir(ctx)
    except Skip as e:
        for s in [*steps, *meta.values()]:
            record(ctx, s, "skip", str(e), "", "")
        return
    name = slurm_job.job_name(JOB_PREFIX)
    ran["name"] = name
    env = job_env(ctx, work, name)
    script = work / "job-cpu.sh"
    script.write_text(job_script(steps, []))
    qos = job_options(ctx.args)
    try:
        node, how = choose_node(
            *read_cluster(ctx),
            cpus=4,
            mem=8192,
            may_preempt=ctx.args.may_preempt,
            only=ctx.args.node,
            partitions=job_partitions(submit_policy(ctx)),
            **placement(ctx),
        )
    except Skip as e:
        for s in [*steps, *meta.values()]:
            record(ctx, s, "skip", str(e), "", "")
        return
    argv = [
        "sbatch", "--wait", "--parsable", "--job-name=" + name, "--chdir=" + str(work), "--output=" + str(work / "job-cpu.out"),
        "--nodes=1", "--nodelist=" + node, "--ntasks=2", "--cpus-per-task=2", *memory(ctx, "8G"), "--time=30", *qos, str(script),
    ]  # fmt: skip
    started = time.monotonic()
    rc, out, err, skipped = submit(ctx, argv, name, 35 * 60, env)
    if skipped:
        unsubmitted(ctx, meta["job_batch"], [*steps, *meta.values()], node, skipped, argv, err or out)
        return
    ran["nodes"].add(node)
    output = (work / "job-cpu.out").read_text(errors="replace") if (work / "job-cpu.out").exists() else ""
    job_id = out.strip().split(";")[0] if out.strip() else ""
    if rc != 0 and not job_id:
        record(
            ctx,
            meta["job_batch"],
            "fail",
            f"sbatch exited {rc}: {last_line(err or out)}",
            shlex.join(argv),
            err or out,
        )
    else:
        record(
            ctx,
            meta["job_batch"],
            "pass" if rc == 0 else "fail",
            f"job {job_id} exit {rc} on {node} ({how})",
            shlex.join(argv),
            tail(output),
            time.monotonic() - started,
        )
    judge_job_steps(ctx, steps, output, shlex.join(argv))
    if not job_id:
        return
    states = sacct_states(ctx, job_id)
    top = states.get(job_id, ("missing", ""))
    record(
        ctx,
        meta["job_accounting"],
        "pass" if top == ("COMPLETED", "0:0") else "fail",
        f"{job_id}: {top[0]} {top[1]}",
        ctx.command,
        ctx.output,
    )
    oom = [k for k, v in states.items() if v[0] == "OUT_OF_MEMORY"]
    s = STEPS["job_memory_limit"]
    if ctx.results.get(s.name, {}).get("status") == "pass":
        record(
            ctx,
            s,
            "pass" if oom else "fail",
            f"step {oom[0]} OUT_OF_MEMORY" if oom else "no step ended OUT_OF_MEMORY: " + json.dumps(states),
            ctx.command,
            ctx.output,
        )
    rc, sout, serr = ctx.run(["seff", job_id], timeout=60)
    record(
        ctx,
        meta["job_seff"],
        "pass" if rc == 0 and "Job ID" in sout else "fail",
        f"exit {rc}",
        ctx.command,
        ctx.output,
    )

    tmpfs = re.findall(r"(?m)^TmpFS\s*=\s*(\S+)", ctx.run(["scontrol", "show", "config"])[1])
    probe = (
        "import errno, os, sys\n"
        f"p = os.path.join({tmpfs[-1] if tmpfs else '/tmp'!r}, {job_id!r})\n"
        "try:\n    os.stat(p); print('gone=0')\n"
        "except OSError as e:\n    print('gone=1' if e.errno == errno.ENOENT else 'gone=unknown')\n"
    )
    check = [
        "sbatch", "--wait", "--parsable", "--job-name=" + name, "--chdir=" + str(work), "--output=" + str(work / "tmp-gone.out"),
        "--nodes=1", "--nodelist=" + node, "-n1", "--cpus-per-task=1", *memory(ctx, "1G"), "--time=3", *qos,
        "--wrap", "python3 -c " + shlex.quote(probe),
    ]  # fmt: skip
    try:  # the same node, and again only where it displaces no one it may not
        _, how = choose_node(
            *read_cluster(ctx),
            cpus=1,
            mem=1024,
            may_preempt=ctx.args.may_preempt,
            only=[node],
            partitions=job_partitions(submit_policy(ctx)),
            **placement(ctx),
        )
    except Skip as e:
        record(ctx, meta["job_tmp_gone"], "skip", str(e), shlex.join(check), "")
        record(ctx, meta["job_next_on_node"], "skip", str(e), shlex.join(check), "")
    else:
        # The next job of the same user on the node, once the first one's epilog is done:
        # a part of that epilog may leave what the next job's end needs missing.
        first_done = epilogs_done(ctx, name)
        rc, out, err, skipped = submit(ctx, check, name, 10 * 60, env)
        next_on_node(
            ctx, meta["job_next_on_node"], name, node, first_done, rc, out, skipped, shlex.join(check)
        )
        said = (work / "tmp-gone.out").read_text(errors="replace") if (work / "tmp-gone.out").exists() else ""
        gone = re.search(r"gone=(\S+)", said)
        status = {"1": "pass", "0": "fail"}.get(
            gone.group(1) if gone else "", "skip" if rc == 0 or skipped else "fail"
        )
        record(
            ctx,
            meta["job_tmp_gone"],
            status,
            f"exit {rc} on {node} ({how}); {tmpfs[-1] if tmpfs else '/tmp'}/{job_id} after the job: "
            + (gone.group(0) if gone else "unreadable"),
            shlex.join(check),
            said or err or out,
        )

    # pam_slurm_adopt: with no job of this user on the node, SSH is refused (an operator,
    # let in by the list before it, is never asked: recorded as skipped above)
    try:
        mine = [j["job_id"] for j in running_on(read_cluster(ctx)[1], node) if j["user_name"] == user()]
    except Skip as e:
        mine = [f"unknown: {e}"]
    if "job_ssh_refused" in ctx.results:
        pass
    elif mine:
        record(ctx, meta["job_ssh_refused"], "skip", f"this user has jobs on {node}: {mine}", "", "")
    else:
        rc, out, err = ctx.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", node, "true"], timeout=30
        )
        record(
            ctx, meta["job_ssh_refused"], *judge_ssh_refused(node, rc, err or out), ctx.command, ctx.output
        )

    try:
        anode, how = choose_node(
            *read_cluster(ctx),
            cpus=1,
            mem=1024,
            may_preempt=ctx.args.may_preempt,
            only=ctx.args.node,
            partitions=job_partitions(submit_policy(ctx)),
            **placement(ctx),
        )
    except Skip as e:
        record(ctx, meta["job_array"], "skip", str(e), "", "")
        return
    array = [
        "sbatch", "--wait", "--parsable", "--job-name=" + name, "--chdir=" + str(work), "--array=0-1%1", "--time=3", "-n1", "--cpus-per-task=1",
        *memory(ctx, "1G"), "--nodelist=" + anode, "--output=" + str(work / "array-%a.out"), *qos, "--wrap", "echo task=$SLURM_ARRAY_TASK_ID",
    ]  # fmt: skip
    rc, out, err, skipped = submit(ctx, array, name, 15 * 60, env, jobs=2)
    if not skipped:
        ran["nodes"].add(anode)
    if skipped:
        unsubmitted(ctx, meta["job_array"], [], anode, skipped, array, err or out)
        job_scancel(ctx, name, qos, env, work)
        return
    said = sorted(  # its own marker lines only: slurmd may write its own lines there too
        line
        for i in (0, 1)
        if (work / f"array-{i}.out").exists()
        for line in (work / f"array-{i}.out").read_text().splitlines()
        if re.fullmatch(r"task=\d+", line.strip())
    )
    ok = rc == 0 and said == ["task=0", "task=1"]
    record(
        ctx,
        meta["job_array"],
        "pass" if ok else "fail",
        f"exit {rc} on {anode} ({how}), tasks said {said}",
        shlex.join(array),
        err or out,
    )
    job_scancel(ctx, name, qos, env, work)


def next_on_node(ctx, s, name, node, first_done, rc, out, skipped, command):
    """Record step S for the second job on NODE: the first job's epilog was done before
    it, it ended COMPLETED 0:0, its own epilog is done and the node still takes jobs."""
    if skipped:
        record(ctx, s, "skip", f"{node}: {skipped}", command, out)
        return
    job_id = out.strip().split(";")[0] if out.strip() else ""
    state = sacct_states(ctx, job_id).get(job_id, ("missing", "")) if job_id else ("not submitted", "")
    problems = []
    if not first_done:
        problems.append(f"the first job's epilog still ran after {EPILOG_WAIT} s")
    if rc != 0 or state != ("COMPLETED", "0:0"):
        problems.append(f"job {job_id or '?'} exit {rc}, {' '.join(state).strip()}")
    if not epilogs_done(ctx, name):
        problems.append(f"its epilog still ran after {EPILOG_WAIT} s")
    else:
        try:
            nodes, _ = read_cluster(ctx)
            problems += [f"{k} {v}" for k, v in out_of_service(nodes, {node}, ctx.args.reservation).items()]
        except Skip as e:
            problems.append(str(e))
    record(
        ctx,
        s,
        "fail" if problems else "pass",
        "; ".join(problems)
        if problems
        else f"job {job_id} COMPLETED 0:0 after the first one's epilog; {node} in service",
        command,
        out,
    )


def job_scancel(ctx, name, qos, env, work):
    """A held job (it never starts, so it takes nothing) and one that depends on it, each
    cancelled by its ID: at most two queued, neither ever runs."""
    s = STEPS["job_scancel"]
    hold = [
        "sbatch",
        "--parsable",
        "--hold",
        "--job-name=" + name,
        "--chdir=" + str(work),
        "--time=1",
        "-n1",
        *memory(ctx, "100M"),
        *qos,
        "--wrap",
        "true",
    ]
    ids = []
    try:
        rc, out, err = ctx.run(hold, timeout=60)
        if rc != 0:
            raise Fail(f"sbatch --hold exited {rc}: {last_line(err or out)}")
        ids.append(out.split(";")[0])
        dep = [*hold[:3], "--dependency=afterok:" + ids[0], *hold[3:]]
        rc, out, err = ctx.run(dep, timeout=60)
        if rc != 0:
            raise Fail(f"sbatch --dependency exited {rc}: {last_line(err or out)}")
        ids.append(out.split(";")[0])
        for job in reversed(ids):
            ctx.must(["scancel", job], what="scancel")
        ids = []
        record(ctx, s, "pass", "held and dependent jobs cancelled by ID", ctx.command, ctx.output)
    except Fail as e:
        record(ctx, s, "fail", str(e), ctx.command, ctx.output)
    finally:
        for job in ids:
            proc.outcome(["scancel", job], timeout=60)


# The batch job's own results, recorded by tier_job_cpu (no probe).
for _name, _covers, _doc in (
    (
        "job_batch",
        [r"sbatch( --qos=\S+)? \S+", r"#SBATCH .*", r"sbatch --parsable.*"],
        "sbatch --wait runs a batch job to its end",
    ),
    ("job_accounting", [r"sacct( -D)? -j \S+.*"], "the finished job is COMPLETED 0:0 in sacct"),
    (
        "job_scancel",
        [r"scancel (<x>|\d+)", r"sbatch .*--dependency=\S+.*", r"sbatch .*--hold.*"],
        "a held job and one depending on it are cancelled by ID",
    ),
    ("job_seff", [r"seff \S+"], "seff reports the finished job"),
    ("job_tmp_gone", [], "the job's private /tmp is gone after it"),
    (
        "job_next_on_node",
        [],
        "the same user's next job on the node, after the first one's epilog, ends cleanly and leaves it in service",
    ),
    ("job_nodes_in_service", [], "every node the tier's jobs ran on still takes jobs after their epilogs"),
    ("job_ssh_refused", [], "SSH to a node where the user has no job is refused"),
    (
        "job_array",
        [r"#SBATCH --array=\S+", r"sbatch --array=\S+.*"],
        "a job array with a concurrency cap runs every task",
    ),
):
    STEPS[_name] = Step(_name, "job-cpu", None, tuple(_covers), (), "", _doc)


# --- policy: submit-time rules (no job starts) ----------------------------------------


def published_policy():
    """The site's submit policy (slurm_job_submit_policy, which roles/slurm renders into
    job_submit.lua and roles/cluster_tools_lib publishes in cluster.json as submit_policy,
    without who may use which partition) when slurmctld runs it (JobSubmitPlugins lua);
    None when it runs none. Read here, not from job_submit.lua, which a configless login
    does not have. Skip when slurmctld runs one the cluster tools have not published."""
    rc, out, _ = proc.outcome(["scontrol", "show", "config"], timeout=60)
    if rc != 0:
        raise Skip("scontrol show config failed")
    plugins = re.findall(r"(?m)^JobSubmitPlugins\s*=\s*(\S+)", out)
    if not plugins or "lua" not in plugins[-1].split(","):
        return None
    policy = site.info().get("submit_policy")
    if not isinstance(policy, dict):
        raise Skip(
            "slurmctld runs a job_submit.lua policy, but cluster.json has no submit_policy:"
            " deploy the cluster tools (playbooks/slurm-cluster/cluster-tools.yml)"
        )
    return policy


def gpu_counts(policy, gpu_type, qos=""):
    """The GPU counts per node a job of GPU_TYPE may take under POLICY, sorted: its QoS's
    own (gpus_per_node_by_qos), else those of any partition the type is routed to (each
    its own gpus_per_node_by_partition, else gpus_per_node); None for any count."""
    own = (policy.get("gpus_per_node_by_qos") or {}).get(qos)
    if own:
        return sorted(set(own))
    by_partition = [partition_counts(policy, part) for part in routed(policy, gpu_type) or [None]]
    return sorted(set().union(*by_partition)) if all(by_partition) else None


def routed(policy, gpu_type=""):
    """The partitions POLICY sends a job to that names none: those of its GPU_TYPE, or a
    CPU-only job's; a partition reached by name only (named_partitions, partition_access)
    is none of them. Empty where the policy routes no such job."""
    found = (policy.get("gpu_partitions") or {}).get(gpu_type) if gpu_type else policy.get("cpu_partitions")
    found = found.split(",") if isinstance(found, str) else list(found or [])
    named = set(policy.get("named_partitions") or []) | set(policy.get("partition_access") or [])
    return [p for p in found if p not in named]


def partition_counts(policy, part):
    """The GPU counts per node PART takes under POLICY; empty for any."""
    return (policy.get("gpus_per_node_by_partition") or {}).get(part) or policy.get("gpus_per_node") or []


def job_partitions(policy, gpu_type="", count=0, qos=""):
    """The partitions a job of COUNT GPUs of GPU_TYPE a node (none: a CPU-only job) lands
    in (routed): where a QoS has no counts of its own, those taking COUNT. Empty for any:
    no policy, or none that routes."""
    parts = routed(policy or {}, gpu_type)
    if gpu_type and not (policy or {}).get("gpus_per_node_by_qos", {}).get(qos):
        parts = [p for p in parts if count in (partition_counts(policy, p) or [count])]
    return parts


def memory(ctx, size):
    """The memory option of a CPU-only job wanting SIZE: none where the site's policy gives
    memory by the CPUs and refuses the option (cpu_jobs_use_default_memory)."""
    return [] if (submit_policy(ctx) or {}).get("cpu_jobs_use_default_memory") else ["--mem=" + size]


def submit_policy(ctx):
    """published_policy(), read once for the whole run."""
    if ctx.policy is None:
        ctx.policy = (published_policy(),)
    return ctx.policy[0]


def gpu_job_count(policy, gpu_type, qos=""):
    """The fewest GPUs on one node POLICY takes for a job of GPU_TYPE on QOS (1 without a
    policy or a rule)."""
    counts = gpu_counts(policy or {}, gpu_type, qos) if policy else None
    return counts[0] if counts else 1


# Lua's character classes (the 5.1 reference manual, 5.4.1), as what goes inside a
# Python [...] set; the upper-case letter is the class's complement.
LUA_CLASSES = {
    "a": "A-Za-z",
    "c": "\\x00-\\x1f\\x7f",
    "d": "0-9",
    "l": "a-z",
    "p": re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"),
    "s": " \\t\\n\\r\\f\\v",
    "u": "A-Z",
    "w": "A-Za-z0-9",
    "x": "0-9A-Fa-f",
}


def _lua_set(pattern, i):
    """(Python set, index after it) of the Lua set PATTERN[i] opens ("[%w_]", "[^a-z]"): a
    "]" first in it is itself, %x a class, a-b a range, anything else itself."""
    j, out = i + 1, ["["]
    if pattern[j : j + 1] == "^":
        out.append("^")
        j += 1
    first = True
    while j < len(pattern) and (pattern[j] != "]" or first):
        first = False
        c = pattern[j]
        if c == "%" and j + 1 < len(pattern):
            name = pattern[j + 1]
            if name.lower() in LUA_CLASSES and name.isupper():
                raise ValueError(f"Lua pattern {pattern!r}: %{name} inside a set is not translated")
            out.append(LUA_CLASSES.get(name, re.escape(name)))
            j += 2
        elif pattern[j + 1 : j + 2] == "-" and j + 2 < len(pattern) and pattern[j + 2] != "]":
            out.append(f"{re.escape(c)}-{re.escape(pattern[j + 2])}")
            j += 3
        else:
            out.append(re.escape(c))
            j += 1
    if j >= len(pattern):
        raise ValueError(f"Lua pattern {pattern!r}: a set is not closed")
    return "".join(out) + "]", j + 1


def lua_pattern(pattern):
    """A Python regular expression for a Lua pattern (job_submit.lua's QoS patterns): its
    classes, sets and quantifiers. %b, %f and back references have no translation here
    and raise ValueError, never a different pattern."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if c == "%" and i + 1 < len(pattern):
            name = pattern[i + 1]
            if name in "bf" or name.isdigit():
                raise ValueError(f"Lua pattern {pattern!r}: %{name} is not translated")
            inner = LUA_CLASSES.get(name.lower())
            if inner is None:
                out.append(re.escape(name))
            else:
                out.append(f"[^{inner}]" if name.isupper() else f"[{inner}]")
            i += 2
            continue
        if c == "[":
            translated, i = _lua_set(pattern, i)
            out.append(translated)
            continue
        out.append(
            {"-": "*?", ".": ".", "^": "^", "$": "$", "*": "*", "+": "+", "?": "?", "(": "(", ")": ")"}.get(
                c, re.escape(c)
            )
        )
        i += 1
    return "".join(out)


def interactive_qos(policy, qos):
    """Whether the site's submit POLICY lets an interactive GPU job run on QOS."""
    patterns = policy.get("interactive_gpu_qos") or []
    if isinstance(patterns, str):
        patterns = [patterns]
    return bool(qos) and any(re.search(lua_pattern(p), qos) for p in patterns)


def refusal_cases(policy, gpu_type, types, qos=""):
    """[(step name, argv after sbatch/srun --test-only, refused expected, why)] for the
    rules the policy (published_policy) turns on; each is judged by whether Slurm refuses
    it. The GPU rules need GPU_TYPE, a type Slurm has; without one (None) only the CPU-only
    job's are asked. A GPU job asks for the fewest GPUs a node takes for the type on QOS
    (gpu_counts): a site may take only whole nodes or halves."""
    cases = []
    if policy.get("cpu_jobs_use_default_memory"):
        cases += [
            ("cpu_rule_cpus", ["sbatch", "--cpus-per-task=2"], False, "a CPU-only job choosing its CPUs"),
            ("cpu_rule_memory", ["sbatch", "--mem=1G"], True, "a memory option on a CPU-only job"),
        ]
    if not gpu_type:
        return cases
    t, counts = gpu_type, gpu_counts(policy, gpu_type, qos)
    n = counts[0] if counts else 1
    cases += [
        (
            "gpu_rule_baseline",
            ["sbatch", "--gres=gpu:%s:%d" % (t, n)],
            False,
            f"a typed {n}-GPU batch job is accepted",
        )
    ]
    if policy.get("gpu_partitions") or types:
        cases.append(
            (
                "gpu_rule_unknown_type",
                ["sbatch", "--gres=gpu:no-such-type:%d" % n],
                True,
                "an unknown GPU type",
            )
        )
    strict = policy.get("strict_gpu_type") and not policy.get("default_gpu_type")
    # A partition of several GPU types refuses an untyped request, whatever the policy says.
    held = [p for name in policy.get("gpu_partitions") or {} for p in routed(policy, name)]
    several = next((p for p in held if held.count(p) > 1), None)
    cases.append(
        (
            "gpu_rule_untyped",
            ["sbatch", *(["-p", several] if several else []), "--gres=gpu:%d" % n],
            bool(strict or several),
            "a GPU request without a type",
        )
    )
    if counts:
        bad = next(c for c in range(1, 65) if c not in counts)
        cases.append(
            ("gpu_rule_count", ["sbatch", "--gres=gpu:%s:%d" % (t, bad)], True, f"{bad} GPUs per node")
        )
    if policy.get("gpu_jobs_use_defaults"):
        cases.append(
            (
                "gpu_rule_memory",
                ["sbatch", "--gres=gpu:%s:%d" % (t, n), "--mem=1G"],
                True,
                "a memory option on a GPU job",
            )
        )
    others = [x for x in types if x != t]
    if others:
        cases.append(
            (
                "gpu_rule_two_types",
                ["sbatch", "--gres=gpu:%s:%d,gpu:%s:%d" % (t, n, others[0], n)],
                True,
                "two GPU types in one job",
            )
        )
    if policy.get("interactive_gpu_qos"):
        cases.append(
            (
                "gpu_rule_interactive_qos",
                ["srun", "--gres=gpu:%s:%d" % (t, n)],
                True,
                "an interactive GPU job on the default QoS",
            )
        )
    return cases


RULE_STEPS = (
    "cpu_rule_cpus",
    "cpu_rule_memory",
    "gpu_rule_baseline",
    "gpu_rule_unknown_type",
    "gpu_rule_untyped",
    "gpu_rule_count",
    "gpu_rule_memory",
    "gpu_rule_two_types",
    "gpu_rule_interactive_qos",
)
for _name in RULE_STEPS:
    STEPS[_name] = Step(
        _name, "policy", None, (), (), "", "a submit-time rule, through --test-only (no job starts)"
    )
STEPS["gpu_rule_baseline"].covers = (r"--gres=gpu:\S+",)
STEPS["gpu_idle_check"] = Step(
    "gpu_idle_check",
    "job-gpu",
    None,
    (),
    (),
    "",
    "a node the GPU job may run on (one read; idle, or --may-preempt)",
)
STEPS["gpu_job"] = Step("gpu_job", "job-gpu", None, (), (), "", "the one GPU job runs to its end")
STEPS["gpu_node_in_service"] = Step(
    "gpu_node_in_service", "job-gpu", None, (), (), "", "the GPU job's node still takes jobs after its epilog"
)


# --- where a job may run: idle resources, or only what the operator lets it displace ----
#
# The smoke jobs run on the QoS the operator names (--qos), which may preempt others.
# Slurm cannot limit a job's victims to some QoS: its select plugin first tries to start
# a job without preempting, and otherwise simulates preempting candidates "sorted by
# either: QOS priority, Partition priority and job size ..., or Job start time", then
# reorders them, and "may preempt jobs which are not strictly in preemption priority
# order" (Slurm 26.05 doc/html/preempt.shtml, Preemption Design and Operation). So the
# suite picks the node itself, from one read of nodes and jobs, and pins the job to it
# (--nodelist): a node whose free cores (of the kind the job may use: node_free),
# memory and GPUs cover the job, or, only with --may-preempt, a node where EVERY running
# job is of a QoS named there (any job on the node holds CPUs and memory, so any could
# be chosen). No qualifying node: the step is skipped, never submitted. Then submit()
# asks Slurm the same request with --test-only (it must start now and preempt no job
# of another QoS) and cancels a job not started within --start-within seconds. What
# stays open: a job that starts on the node between the dry run and the submission,
# until the --start-within bound cancels ours (sbatch 26.05 has no option that makes an
# allocation fail instead of wait).


def gpus_used(node, gpu_type):
    used = slurm.tres_str(node.get("tres_used")).get("gres/gpu:" + gpu_type)
    if used is None and list(slurm.node_gpus(node["gres"])) == [gpu_type]:
        used = slurm.tres_str(node.get("tres_used")).get("gres/gpu")
    return int(used or 0)


def node_cores(node):
    """(usable core ids, those restricted to GPU jobs, threads per core), or None when
    Slurm's reply lacks the layout. A node's cores are numbered socket by socket
    (sockets x cores per socket); specialized_cpus are CPU ids of cores no job gets
    (CoreSpecCount, CpuSpecList); gpu_spec the cores RestrictedCoresPerGPU keeps for
    GPU jobs: "If a job does not request a GPU it will not have access to these cores"
    (slurm.conf(5), 26.05)."""
    try:
        per, sockets, threads = int(node["cores"]), int(node["sockets"]), int(node["threads"]) or 1
        restricted = set(slurm.expand_ranges(node["gpu_spec"])) if node.get("gpu_spec") else set()
        spec_cpus = slurm.expand_ranges(node["specialized_cpus"]) if node.get("specialized_cpus") else []
    except (KeyError, TypeError, ValueError):
        return None
    if not spec_cpus and slurm.num(node.get("specialized_cores")):
        return None  # a CoreSpecCount without its list: which cores Slurm took is not said
    usable = set(range(per * sockets)) - {cpu // threads for cpu in spec_cpus}
    return usable, restricted & usable, threads


def cores_held(jobs, name, per_socket):
    """The core ids the jobs on node NAME hold (scontrol -d --json show jobs,
    job_resources), or None when a job holding resources there does not say which."""
    held = set()
    for job in running_on(jobs, name):
        allocation = ((job.get("job_resources") or {}).get("nodes") or {}).get("allocation")
        if allocation is None:
            return None
        for node in allocation:
            if node.get("name") != name:
                continue
            for board in node.get("sockets") or []:
                for core in board.get("cores") or []:
                    if "ALLOCATED" in (core.get("status") or []):
                        held.add(board["index"] * per_socket + core["index"])
    return held


def node_free(node, jobs, gpu_type=""):
    """(CPUs, memory MiB, GPUs of GPU_TYPE) free on NODE for a job of that kind, or None
    when Slurm's replies do not show it. A job without GPUs gets only cores neither
    specialized nor restricted to GPU jobs, and no more than its partition leaves such jobs
    on a node (cpu_jobs_room, read_cluster); a GPU job is counted on the restricted ones
    alone where a node has any (which of them pair with which GPU is gres.conf's, not in
    the reply), else on every usable one.
    Memory: what neither the jobs nor MemSpecLimit (specialized_memory) take."""
    layout = node_cores(node)
    held = cores_held(jobs, node["name"], int(node.get("cores") or 0)) if layout else None
    if layout is None or held is None:
        return None
    usable, restricted, threads = layout
    cores = ((restricted or usable) if gpu_type else usable - restricted) - held
    cpus = len(cores) * threads
    if not gpu_type and node.get("cpu_jobs_room") is not None:
        cpus = max(0, min(cpus, node["cpu_jobs_room"]))
    mem = (
        (slurm.num(node["real_memory"]) or 0)
        - (slurm.num(node.get("specialized_memory")) or 0)
        - (slurm.num(node["alloc_memory"]) or 0)
    )
    gpus = slurm.node_gpus(node["gres"]).get(gpu_type, 0) - gpus_used(node, gpu_type) if gpu_type else 0
    return cpus, mem, gpus


def node_cpus(node, cpus, whole_cores):
    """The CPUs CPUS asked for take on NODE: in whole cores of its threads where every task
    takes whole cores (WHOLE_CORES, SelectTypeParameters CR_ONE_TASK_PER_CORE)."""
    threads = int(node.get("threads") or 1) if whole_cores else 1
    return -(-cpus // threads) * threads


def gpu_need(node, defaults, gpus=1, whole_cores=False):
    """(CPUs, memory MiB) a job of GPUS GPUs gets on NODE by its partition's defaults (the
    largest over the node's partitions): DefCpuPerGPU for each GPU, counted in cores where
    every task takes whole cores (a job naming no tasks, as the smoke job does)."""
    threads = int(node.get("threads") or 1) if whole_cores else 1
    cpus = mem = 0
    for part in node.get("partitions") or []:
        d = defaults.get(part, {})
        per_gpu, per_cpu = d.get("DefCpuPerGPU", 1), d.get("DefMemPerCPU", 0)  # a node's own over them
        c = (d.get("DefCpuPerGPU") and node.get("def_cpu_per_gpu") or per_gpu) * gpus * threads
        cpus = max(cpus, c)
        per_cpu = per_cpu and node.get("def_mem_per_cpu") or per_cpu
        mem = max(mem, d["DefMemPerGPU"] * gpus if "DefMemPerGPU" in d else per_cpu * c)
    return cpus, mem


def running_on(jobs, name):
    """The jobs holding resources on node NAME (running, suspended or completing)."""
    held = {"RUNNING", "SUSPENDED", "COMPLETING"}
    return [j for j in jobs if held & set(j["job_state"]) and name in slurm.hostnames(j.get("nodes") or "")]


def choose_node(
    nodes,
    jobs,
    cpus,
    mem,
    gpu_type="",
    gpus=0,
    may_preempt=(),
    only=None,
    defaults=None,
    reservation="",
    whole_cores=False,
    partitions=(),
):
    """(node, how): the node a smoke job may be pinned to, and how it fits ("idle" or
    which jobs it would displace). CPUS and MEM may be None for a GPU job: its
    partition's defaults then decide (DEFAULTS). ONLY limits the choice to those nodes
    (--node): one that does not fit is a skip, never a reason to take another. Skip when
    no node qualifies, or ONLY names a node Slurm does not have. A job in RESERVATION
    (--reservation) takes that reservation's nodes alone, in maintenance too; WHOLE_CORES:
    each task takes whole cores (node_cpus). PARTITIONS: where the job lands
    (job_partitions), so only their nodes can run it; empty for any."""
    unknown = sorted(set(only or ()) - {n["name"] for n in nodes}, key=site.host_key)
    if unknown:
        raise Skip(f"Slurm has no node {', '.join(unknown)}")
    idle, displace, why = [], [], {}
    for n in sorted(nodes, key=lambda n: site.host_key(n["name"])):
        name = n["name"]
        if only and name not in only:
            continue
        if not slurm_job.schedulable(n, reservation):
            why[name] = "not schedulable"
            continue
        if reservation and reservation not in str(n.get("reservation") or "").split(","):
            why[name] = f"not in the reservation {reservation}"
            continue
        if partitions and not set(partitions) & set(n.get("partitions") or ()):
            why[name] = f"not in {', '.join(partitions)}"
            continue
        if gpu_type and slurm.node_gpus(n["gres"]).get(gpu_type, 0) < gpus:
            why[name] = f"no {gpus} {gpu_type} GPU"
            continue
        need_cpus, need_mem = (
            (node_cpus(n, cpus, whole_cores), mem)
            if cpus is not None
            else gpu_need(n, defaults or {}, gpus, whole_cores)
        )
        free = node_free(n, jobs, gpu_type)
        if free is None:
            why[name] = "its cores or the jobs' cores are not in Slurm's reply"
            continue
        free_cpus, free_mem, free_gpus = free
        if free_cpus >= need_cpus and free_mem >= need_mem and free_gpus >= gpus:
            idle.append(
                (
                    name,
                    f"idle: {free_cpus} {'GPU-restricted' if gpu_type else 'unrestricted'} CPUs, {free_mem} MiB"
                    + (f", {free_gpus} {gpu_type} GPUs" if gpu_type else "")
                    + " free",
                )
            )
            continue
        holders = running_on(jobs, name)
        others = sorted({j["qos"] for j in holders} - set(may_preempt), key=order.qos)
        if may_preempt and holders and not others:
            ids = ", ".join(f"{j['job_id']} ({j['qos']})" for j in holders)
            displace.append(
                (
                    len(holders),
                    name,
                    f"would displace only {', '.join(sorted(may_preempt, key=order.qos))} jobs: {ids}",
                )
            )
        else:
            why[name] = "busy" + (f", held by {', '.join(others)} jobs" if others else "")
    if idle:
        return idle[0]
    if displace:
        return min(displace)[1:]
    allowed = "idle resources" + (f" or only {', '.join(may_preempt)} jobs" if may_preempt else "")
    raise Skip(
        f"no node with {allowed} for {cpus if cpus is not None else 'the default'} CPUs"
        + (f" and {gpus} {gpu_type} GPU" if gpu_type else "")
        + ": "
        + "; ".join(f"{k} {v}" for k, v in why.items())
    )


def job_options(args):
    """The options every job takes from the command line: its QoS and reservation."""
    return (["--qos=" + args.qos] if args.qos else []) + (
        ["--reservation=" + args.reservation] if args.reservation else []
    )


def placement(ctx):
    """choose_node's arguments from the cluster: the reservation the jobs run in, and
    whether every task takes whole cores (read once)."""
    if ctx.whole_cores is None:
        rc, out, _ = proc.outcome(["scontrol", "show", "config"], timeout=60)
        ctx.whole_cores = rc == 0 and "CR_ONE_TASK_PER_CORE" in out
    return {"reservation": ctx.args.reservation, "whole_cores": ctx.whole_cores}


def read_cluster(ctx):
    """One read of the nodes and the jobs on them (the cluster tools' Slurm module), each
    node with what its partitions still let jobs without GPUs hold there (cpu_jobs_room),
    where one limits them."""
    try:
        nodes, ctx.jobs = slurm.load("nodes")["nodes"], slurm.load("jobs_detail")["jobs"]
        limits = slurm.cpu_jobs_limits(slurm.load("partitions")["partitions"], nodes)
    except slurm.Error as e:
        raise Skip(f"Slurm did not answer: {e}") from None
    for n in nodes:
        if n["name"] in limits:
            held = sum(
                slurm.job_node_cpus(j).get(n["name"], 0)
                for j in running_on(ctx.jobs, n["name"])
                if not slurm.tres_str(j["tres_alloc_str"]).get("gres/gpu")
            )
            n["cpu_jobs_room"] = limits[n["name"]] - held
    return nodes, ctx.jobs


def gpu_type_of(ctx, nodes):
    """The GPU type a tier uses: --gpu-type, else the one with the most configured GPUs
    (validate_slurm.pick_gpu_type, the one choice)."""
    import validate_slurm

    return ctx.args.gpu_type or validate_slurm.pick_gpu_type(nodes)


# What Slurm's clients say when slurmctld gave no answer (slurm_errno.c).
NO_ANSWER = re.compile(r"Unable to contact slurm controller|Socket timed out|Zero Bytes were transmitted")


def tier_policy_rules(ctx):
    """The submit-time rules the site's policy turns on (job_submit.lua [1] block), each
    asked of Slurm with --test-only: no job starts, the answer is the refusal or not."""
    try:
        nodes, _ = read_cluster(ctx)
    except Skip as e:
        for name in RULE_STEPS:
            record(ctx, STEPS[name], "skip", str(e), "scontrol --json show nodes", "")
        return
    types = sorted({t for n in nodes for t in slurm.node_gpus(n["gres"]) if t}, key=vocab.gpu_order)
    gpu_type = gpu_type_of(ctx, nodes)
    try:
        policy = submit_policy(ctx)
    except Skip as e:
        for name in RULE_STEPS:
            record(ctx, STEPS[name], "skip", str(e), "scontrol show config", "")
        return
    if policy is None:
        for name in RULE_STEPS:
            record(
                ctx,
                STEPS[name],
                "skip",
                "slurmctld runs no job_submit.lua policy",
                "scontrol show config",
                "",
            )
        return
    if not gpu_type:
        for name in RULE_STEPS:
            if name.startswith("gpu_"):
                record(ctx, STEPS[name], "skip", "no typed GPU in Slurm", "", "")
    qos = job_options(ctx.args)
    for name, argv, refused, why in refusal_cases(policy, gpu_type, types, ctx.args.qos):
        own = qos
        if name == "gpu_rule_interactive_qos":
            # the smoke QoS (or the default one) is none a session may run on: interactive GPU jobs are refused on it
            try:
                refused = not interactive_qos(policy, ctx.args.qos)
            except ValueError as e:  # a pattern this cannot read: no verdict guessed
                record(ctx, STEPS[name], "skip", str(e), "", "")
                continue
        cmd = [argv[0], "--test-only", "--time=1", *own, *argv[1:]] + (
            ["--wrap", "true"] if argv[0] == "sbatch" else ["true"]
        )
        rc, out, err = ctx.run(cmd, timeout=60)
        said = last_line(err or out)
        # A refusal is the rule's only where Slurm answers, and takes the same job without
        # what the rule is about (its kind's first case): with the default account or the QoS
        # refused, every rule passed (2026-12-26).
        plain = {"cpu": "cpu_rule_cpus", "gpu": "gpu_rule_baseline"}[name[:3]]
        unasked = NO_ANSWER.search(err or out) or rc == 124
        if rc and refused and (unasked or not ctx.passed(plain)):
            why_not = "Slurm did not answer" if unasked else f"Slurm refuses the plain job too ({plain})"
            record(ctx, STEPS[name], "skip", f"{why}: {why_not}: {said}", ctx.command, ctx.output)
            continue
        ok = (rc != 0) == refused
        record(
            ctx,
            STEPS[name],
            "pass" if ok else "fail",
            f"{why}: {'refused' if rc else 'accepted'} (expected {'refused' if refused else 'accepted'}): {said}",
            ctx.command,
            ctx.output,
        )
    for name in RULE_STEPS:
        if name not in ctx.results:
            record(ctx, STEPS[name], "skip", "the site's submit policy does not have this rule", "", "")


def tier_job_gpu(ctx):
    """The GPU job (_job_gpu), then whether its node still takes jobs."""
    ran = {"name": "", "nodes": set()}
    _job_gpu(ctx, ran)
    nodes_in_service(ctx, STEPS["gpu_node_in_service"], ran["name"], ran["nodes"])


def _job_gpu(ctx, ran):
    """One batch job with the fewest GPUs the site's policy takes on a node (gpu_job_count:
    one where any count is), pinned to a node chosen from one read; the CUDA
    program built on this host first. Batch, because a site may refuse interactive GPU
    jobs on any QoS but a team's (gpu_rule_interactive_qos), and the smoke QoS is none.
    RAN gets its name and node."""
    gpu_steps = [s for s in STEPS.values() if s.tier == "job-gpu" and s.probe]
    head = [STEPS["gpu_idle_check"], STEPS["gpu_job"]]
    try:
        nodes, jobs = read_cluster(ctx)
        gpu_type = gpu_type_of(ctx, nodes)
        if not gpu_type:
            raise Skip("no typed GPU in Slurm (--gpu-type)")
        policy = submit_policy(ctx)
        count = gpu_job_count(policy, gpu_type, ctx.args.qos)
        defaults = slurm.partition_defaults(ctx.run(["scontrol", "show", "partition", "-o"], timeout=60)[1])
        node, how = choose_node(
            nodes,
            jobs,
            None,
            None,
            gpu_type,
            count,
            ctx.args.may_preempt,
            only=ctx.args.node,
            defaults=defaults,
            partitions=job_partitions(policy, gpu_type, count, ctx.args.qos),
            **placement(ctx),
        )
    except Skip as e:
        for s in [*head, *gpu_steps]:
            record(ctx, s, "skip", str(e), "scontrol --json show nodes; scontrol -d --json show jobs", "")
        return
    record(ctx, STEPS["gpu_idle_check"], "pass", f"{node}: {how}", "scontrol --json show nodes", "")
    try:
        work = work_dir(ctx)
    except Skip as e:
        for s in [STEPS["gpu_job"], *gpu_steps]:
            record(ctx, s, "skip", str(e), "", "")
        return
    lib, built = build_cuda(ctx, work)
    name = slurm_job.job_name(JOB_PREFIX + "-gpu")
    ran["name"] = name
    script = work / "job-gpu.sh"
    script.write_text(job_script(gpu_steps, []))
    qos = job_options(ctx.args)
    argv = [
        "sbatch", "--wait", "--parsable", "--job-name=" + name, "--chdir=" + str(work), "--output=" + str(work / "job-gpu.out"),
        "--gres=gpu:%s:%d" % (gpu_type, count), "--nodes=1", "--nodelist=" + node, "--time=20", *qos, str(script),
    ]  # fmt: skip
    rc, out, err, skipped = submit(
        ctx, argv, name, 25 * 60, job_env(ctx, work, name, CUDA_LIB=lib, CUDA_BUILD=built)
    )
    if skipped:
        unsubmitted(ctx, STEPS["gpu_job"], gpu_steps, node, skipped, argv, err or out)
        return
    ran["nodes"].add(node)
    output = (work / "job-gpu.out").read_text(errors="replace") if (work / "job-gpu.out").exists() else ""
    record(
        ctx,
        STEPS["gpu_job"],
        "pass" if rc == 0 else "fail",
        f"exit {rc} on {node} ({how}): {last_line(err or out)}",
        shlex.join(argv),
        tail(output),
    )
    judge_job_steps(ctx, gpu_steps, output, shlex.join(argv))


# --- running ---------------------------------------------------------------------------


def summary(ctx, tiers):
    checks = list(ctx.results.values())
    failed = [c["name"] for c in checks if c["status"] == "fail"]
    # A tier whose every step was skipped says nothing of the user's path: no pass.
    unproven = [t for t in tiers if not any(c["tier"] == t and c["status"] != "skip" for c in checks)]
    return {
        "schema_version": 1,
        "ok": not failed and not unproven,
        "host": socket.gethostname(),
        "user": user(),
        "at": int(time.time()),
        "tiers": tiers,
        "counts": {s: sum(c["status"] == s for c in checks) for s in ("pass", "fail", "skip")},
        "failed": failed,
        "unproven": unproven,
        "checks": checks,
    }


def parse_args(argv):
    p = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(__doc__.splitlines()[2:]),
    )
    p.add_argument("--tiers", default="local", help="comma list of %s (default: local)" % ", ".join(TIERS))
    p.add_argument(
        "--only", action="append", default=[], metavar="STEP", help="run only these steps (repeatable)"
    )
    p.add_argument("--json", action="store_true", help="print one JSON object")
    p.add_argument("--list", action="store_true", help="list the steps and exit")
    p.add_argument("--image", default=None, help="the small image (default: validation_small_container)")
    p.add_argument(
        "--gpu-image",
        default=None,
        help="the GPU tier's container (default: roles/deploy_defaults ngc_ready_cuda_container)",
    )
    p.add_argument(
        "--python-image",
        default=None,
        help="the GPU tier's Podman image (default: validation_python_container)",
    )
    p.add_argument("--gpu-type", default="", help="the GPU type of the GPU tier (default: the only one)")
    p.add_argument(
        "--qos", default="", help="the QoS of every smoke job, CPU and GPU (default: the user's default QoS)"
    )
    p.add_argument(
        "--reservation",
        default="",
        help="the reservation every job runs in, whose nodes alone it takes, in maintenance too"
        " (default: SLURM_RESERVATION)",
    )
    p.add_argument(
        "--may-preempt",
        action="append",
        default=[],
        metavar="QOS",
        help="a QoS whose jobs a smoke job may displace (repeatable; default: none, idle resources only)",
    )
    p.add_argument(
        "--work-base", default="", help="where job tiers make their directory (default: <scratch>/$USER)"
    )
    p.add_argument("--prometheus", default="", help="Prometheus URL (default: the cluster tools' site file)")
    p.add_argument(
        "--web-url", default="", help="the dashboards' URL (default: the site file's dashboard_url)"
    )
    p.add_argument(
        "--credentials",
        default="",
        help="a credentials file to check instead of ~/.config/enroot/.credentials",
    )
    p.add_argument(
        "--expect-model",
        action="append",
        default=[],
        metavar="ORG/NAME",
        help="a model the shared cache must hold",
    )
    p.add_argument(
        "--expect-limit",
        action="append",
        default=[],
        metavar="PLACE=SIZE",
        help="a documented disk limit (e.g. /home=10T)",
    )
    p.add_argument(
        "--node",
        action="append",
        default=[],
        metavar="NAME[,NAME]",
        help="run every job of the job tiers only on these nodes (repeatable): a canary node a fix"
        " reached first; one that does not fit skips the step",
    )
    p.add_argument(
        "--cpus-command",
        default=None,
        help="the deployed cluster_tools.cpus command (default: user_environment_cpus_command)",
    )
    p.add_argument(
        "--operator",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="the caller is let onto nodes without a job, so the SSH steps cannot judge (default: a member"
        " of %s)" % ", ".join(OPERATOR_GROUPS),
    )
    p.add_argument(
        "--service-account",
        action="store_true",
        help="the caller is a service account (roles/user_path_check): the steps that judge a login are skipped",
    )
    p.add_argument(
        "--start-within",
        type=int,
        default=15,
        help="seconds a submitted job may wait to start before it is cancelled (default 15)",
    )
    p.add_argument(
        "--headless", action="store_true", help="the driver is the compute-only set: no GPU graphics"
    )
    p.add_argument(
        "--record", default="", help="write the run's record (what it proved, from which sources) here"
    )
    p.add_argument("--textfile", default="", help="write the record as node_exporter textfile metrics here")
    p.add_argument(
        "--notice-max-age",
        type=int,
        default=2 * 3600,
        help="seconds since the notices' last round (default 7200)",
    )
    args = p.parse_args(argv)
    args.tiers = [t.strip() for t in args.tiers.split(",") if t.strip()]
    args.node = [n.strip() for spec in args.node for n in spec.split(",") if n.strip()]
    args.reservation = slurm_job.reservation(args.reservation)
    unknown = [t for t in args.tiers if t not in TIERS]
    if unknown:
        p.error("unknown tier: " + ", ".join(unknown))
    if not args.tiers:
        p.error("--tiers names no tier")
    strays = [n for n in args.only if n not in STEPS or STEPS[n].tier not in args.tiers]
    if strays:
        p.error("no such step in the tiers " + ", ".join(args.tiers) + " (--list): " + ", ".join(strays))
    args.image = args.image or role_default("deploy_defaults", "validation_small_container")
    args.cpus_command = args.cpus_command or role_default(
        "user_environment_defaults", "user_environment_cpus_command"
    )
    args.gpu_image = args.gpu_image or role_default("deploy_defaults", "ngc_ready_cuda_container")
    args.python_image = args.python_image or role_default("deploy_defaults", "validation_python_container")
    return args


def write_record(ctx, result):
    """The run's record (user_paths_record): the components it proved and the sources
    their hosts were deployed from, read from Prometheus at the end of the run."""
    import user_paths_record
    from cluster_tools.prometheus import Error as PromError

    try:
        sources = user_paths_record.deployed_sources(
            prometheus(ctx).query("os_updates_component_source_info")
        )
    except (Skip, PromError) as e:
        sources, result["record_error"] = {}, f"no deployed sources: {e}"
    rec = user_paths_record.record(result, ctx.results, sources)
    if ctx.args.record:
        user_paths_record.write(ctx.args.record, rec)
    if ctx.args.textfile:
        user_paths_record.write_atomic(ctx.args.textfile, user_paths_record.textfile(rec))


def interrupted(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.list:
        for s in STEPS.values():
            print(f"{s.tier:8} {s.name:28} {s.doc.splitlines()[0] if s.doc else ''}")
        return 0
    # The point is the unprivileged path: root passes where users fail (the calibration
    # defect: enroot's helpers need capabilities root always has).
    if os.geteuid() == 0:
        print("validate_user_paths.py: run as an ordinary user, not root", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    tmp = Path(tempfile.mkdtemp(prefix=JOB_PREFIX + "-"))
    ctx = Context(args, tmp)
    try:
        for tier in TIERS:
            if tier not in args.tiers:
                continue
            if tier == "job-cpu":
                tier_job_cpu(ctx)
            elif tier == "job-gpu":
                tier_job_gpu(ctx)
            else:
                for s in STEPS.values():
                    if s.tier == tier and s.func and not s.probe and (not args.only or s.name in args.only):
                        run_step(ctx, s)
                if tier == "policy" and (not args.only or set(args.only) & set(RULE_STEPS)):
                    tier_policy_rules(ctx)
    finally:
        for argv_ in reversed(ctx.cleanups):
            proc.outcome(argv_, timeout=120)
        shutil.rmtree(tmp, ignore_errors=True)
    if args.only:
        ctx.results = {k: v for k, v in ctx.results.items() if k in args.only}
        args.tiers = [t for t in args.tiers if any(STEPS[n].tier == t for n in args.only)]
    result = summary(ctx, args.tiers)
    if args.record or args.textfile:
        write_record(ctx, result)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for c in result["checks"]:
            print(f"{c['status']:4} {c['tier']:8} {c['name']}: {c['reason']}")
        print(f"ok={result['ok']} " + " ".join(f"{k}={v}" for k, v in result["counts"].items()))
        if result["unproven"]:
            print("every step was skipped, so nothing is proved: " + ", ".join(result["unproven"]))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
