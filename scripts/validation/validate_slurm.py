#!/usr/bin/env python3
"""Validate a DeepOps Slurm deployment and report a machine-readable verdict.

Run this on a Slurm controller, login, or compute node after deploying
``playbooks/slurm-cluster.yml``. It checks controller reachability, node
health, GPU (GRES) configuration, and optionally runs a GPU batch job.

The default output is one human-readable line per check. With ``--json`` the
script prints a JSON object with stable field names so automation and AI
agents can consume the result directly.

Exit codes: 0 = all checks passed, 1 = one or more checks failed,
2 = usage or environment error (Slurm commands not found).

Note: on DeepOps Slurm clusters, ``nvidia-smi`` in an ordinary SSH session on
a login/compute node may report "No devices were found" because GPUs are
hidden outside Slurm-managed jobs. That is expected; the authoritative GPU
check is the job this script runs: a batch job (sbatch --wait), since a site may refuse
interactive jobs (srun, salloc), of the smallest GPU count the site's submit policy takes
on one node (asked of Slurm with --test-only), in the reservation given (--reservation
or SLURM_RESERVATION), whose nodes then count as available. Its output goes to a file
under the home directory, which the nodes share. Root's home is each host's own, and a
site's submit policy leaves root's jobs alone (roles/slurm job_submit.lua), so root's job
is an srun, whose output Slurm brings back.

A test job that got no GPU within --gpu-job-timeout because every one is in use
(slurm_job.TURN) says nothing against the cluster: it is cancelled, a job without a GPU
runs in its place (cpu_job_ok), and gpu_job_waiting holds Slurm's reason. The verdict
still fails, since no GPU was seen, unless --allow-busy-gpus: an upgrade, which has to go
on while people compute, asks for that.

No GPU configured on any node is a failure too (no_gpus): a GPU cluster lost them. Whoever
knows the cluster is to have none says --allow-no-gpus: a job without a GPU then runs
(cpu_job_ok), and gpu_job_ok stays false.
"""

import argparse
import functools
import json
import os
import pwd
import re
import shutil
import sys
import tempfile
from pathlib import Path

# Slurm is read through the cluster tools' one Slurm module (its JSON, its timeouts,
# its node vocabulary), from this checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import proc, site, slurm, vocab  # noqa: E402

import slurm_job  # noqa: E402


# (rc, stdout, stderr), never raising; bounded (cluster_tools.proc).
run = functools.partial(proc.outcome, timeout=60)


def summarize_nodes(nodes, reservation=""):
    """(details, states, unavailable) from Slurm's node records (scontrol --json),
    classified the way every cluster tool classifies them (cluster_tools.vocab):
    details is [{name, state, gpus_configured}] by name, states {full state: count},
    unavailable the names of nodes no new job (of RESERVATION) can start on."""
    nodes = sorted(nodes, key=lambda n: site.host_key(n["name"]))
    details = [
        {
            "name": n["name"],
            "state": vocab.node_state(n["state"]),
            "gpus_configured": sum(slurm.node_gpus(n["gres"]).values()),
        }
        for n in nodes
    ]
    states = {}
    for d in details:
        states[d["state"]] = states.get(d["state"], 0) + 1
    unavailable = [n["name"] for n in nodes if not slurm_job.schedulable(n, reservation)]
    return details, states, unavailable


def gpu_types(nodes):
    """{gpu type: configured count} over the nodes; "" for untyped GPUs."""
    types = {}
    for n in nodes:
        for gtype, count in slurm.node_gpus(n["gres"]).items():
            types[gtype] = types.get(gtype, 0) + count
    return types


def most_gpus(nodes, gpu_type):
    """The most GPUs of GPU_TYPE ("" any) one node has."""
    counts = [slurm.node_gpus(n["gres"]) for n in nodes]
    return max([(c.get(gpu_type, 0) if gpu_type else sum(c.values())) for c in counts] or [0])


def pick_gpu_type(nodes):
    """The GPU type with the most configured GPUs, "" when no GRES names a type."""
    types = {t: c for t, c in gpu_types(nodes).items() if t}
    return min(types, key=lambda t: (-types[t], t)) if types else ""


# What the test job reports, one KEY=VALUE line each (job_output): gpu, its name and
# driver, once for each GPU it sees, and after them
#   private_tmp  1 when /tmp is the job's own: Slurm's namespace plugin
#                (slurm_job_private_dirs) mounts it from <base>/<job id>/, so the
#                mount's root names the job
#   vulkan, egl  1 when the job can render on its GPU: NVIDIA's Vulkan driver and EGL
#                vendor (roles/nvidia_driver's full driver; the headless set has
#                neither, and a job then renders on the CPU without an error) and the
#                dispatchers they plug into (the Vulkan loader, glvnd's libEGL), which a
#                package removal can take while NVIDIA's files stay. The Vulkan driver's
#                manifest is nvidia_icd.json from Debian's packages and NVIDIA's runfile,
#                nvidia_icd.<arch>.json from NVIDIA's RPMs (620 on Rocky Linux 9)
PROBES = {
    "private_tmp": 'findmnt -n -o FSROOT --mountpoint /tmp | grep -c "/$SLURM_JOB_ID/"',
    "vulkan": "{ ls /usr/share/vulkan/icd.d/nvidia_icd*.json /etc/vulkan/icd.d/nvidia_icd*.json 2>/dev/null"
    " | grep -q . && ldconfig -p | grep -q 'libvulkan[.]so[.]1 '; } && echo 1 || echo 0",
    "egl": "{ ls /usr/share/glvnd/egl_vendor.d/10_nvidia.json 2>/dev/null"
    " | grep -q . && ldconfig -p | grep -q 'libEGL[.]so[.]1 '; } && echo 1 || echo 0",
}


# The test job's own bound past its start, in seconds: its --time and a margin.
JOB_MINUTES = 5
JOB_BOUND = JOB_MINUTES * 60 + 60


def gpu_job_command(job_name, output, partition="", qos="", reservation=""):
    """The GPU test job without its GPUs (accepted_gpu_count adds them): a batch job on
    one node that sbatch waits for, named, so a timed-out one can be found and cancelled,
    its output in OUTPUT. It runs in OUTPUT's folder, which the nodes see too: the
    caller's may be on this host alone. No OUTPUT (root): an srun, its output on stdout."""
    if output:
        cmd = ["sbatch", "--wait", "--parsable", "--output=" + output, "--chdir=" + os.path.dirname(output)]
    else:
        cmd = ["srun", "--ntasks=1", "--chdir=/"]
    cmd += ["--job-name=" + job_name, "--nodes=1", "--time=%d" % JOB_MINUTES]
    if partition:
        cmd += ["--partition=" + partition]
    if qos:
        cmd += ["--qos=" + qos]
    if reservation:
        cmd += ["--reservation=" + reservation]
    reports = "; ".join('printf "%s=%%s\\n" "$(%s)"' % (key, probe) for key, probe in PROBES.items())
    gpus = "gpus=$(nvidia-smi --query-gpu=name,driver_version --format=csv,noheader) || exit; "
    script = gpus + "printf '%s\\n' \"$gpus\" | sed 's/^/gpu=/'; " + reports
    return cmd + (["--wrap", script] if output else ["/bin/sh", "-c", script])


def run_cpu_job(result, args, base, name):
    """The test job BASE without its GPUs, which proves that jobs start and end, into RESULT
    (cpu_job_ok): what is wrong with it, "" when it ran."""
    argv = [*base[:-1], "true"] if base[0] == "sbatch" else [*base[: base.index("/bin/sh")], "true"]
    rc, out, err, pending = slurm_job.run_started(
        run,
        argv,
        name,
        args.gpu_job_timeout + JOB_BOUND,
        args.gpu_job_timeout,
        functools.partial(slurm_job.states, run),
    )
    result["cpu_job_ok"] = rc == 0
    if rc == 0:
        return ""
    return "not started (%s)" % pending if pending else (err or out).strip() or "rc=%s" % rc


def judge_busy_gpus(result, args, base, name, reason):
    """The verdict where every GPU was in use for the whole wait (REASON, Slurm's): a job
    without one runs instead; no GPU was seen, which is a failure unless the caller said
    the GPUs may be busy."""
    result["gpu_job_waiting"] = reason
    said = run_cpu_job(result, args, base, name)
    if said:
        result["failures"].append("no GPU was free, and a test job without one failed: %s" % said)
    elif not args.allow_busy_gpus:
        result["failures"].append(
            "no GPU was free within %d s (Slurm: %s), so the GPU test job did not run; a job without"
            " a GPU did" % (args.gpu_job_timeout, reason)
        )


def run_gpu_job(result, args, base, name, output, nodes):
    """Run the test job BASE with the GPUs the site takes on one of NODES and judge it into
    RESULT, its output in OUTPUT (None: on stdout)."""
    result["gpu_job_ran"] = True
    gpu_type = args.gpu_type or pick_gpu_type(nodes)
    count, said = slurm_job.accepted_gpu_count(run, base, gpu_type, most_gpus(nodes, gpu_type))
    if count is None:
        result["failures"].append(
            "Slurm takes no GPU test job of 1 to %d %s GPUs on one node: %s"
            % (
                most_gpus(nodes, gpu_type),
                gpu_type or "untyped",
                said.strip().splitlines()[-1:] or "",
            )
        )
    else:
        result["gpus_in_job"] = count
        cmd = [base[0], "--gres=gpu:%s%d" % (gpu_type + ":" if gpu_type else "", count), *base[1:]]
        # A timed-out or interrupted wait leaves its job queued: slurm_job cancels it.
        rc, out, err, pending = slurm_job.run_started(
            run,
            cmd,
            name,
            args.gpu_job_timeout + JOB_BOUND,
            args.gpu_job_timeout,
            functools.partial(slurm_job.states, run),
        )
        if pending and set(pending.split("; ")) <= slurm_job.TURN:
            judge_busy_gpus(result, args, base, name, pending)
        elif pending:
            result["failures"].append(
                "the GPU test job did not start within %d s: %s" % (args.gpu_job_timeout, pending)
            )
        else:
            if output is None:
                text = out
            else:
                text = output.read_text(errors="replace") if output.exists() else ""
            gpus, seen = job_output(text)
            judge_gpu_job(result, args, rc, out, err, gpus, seen, count)


def job_output(out):
    """(the GPUs, {probe: True, False, or None when unreported}), from the job's own
    KEY=VALUE lines: slurmd and the job's shell write to its output too."""
    pairs = [line.split("=", 1) for line in out.splitlines() if "=" in line]
    gpus = [value for key, value in pairs if key == "gpu" and value.strip()]
    said = {key: value.strip() for key, value in pairs if key in PROBES}
    return gpus, {key: (said[key] not in ("", "0")) if key in said else None for key in PROBES}


def judge_gpu_job(result, args, rc, out, err, gpus, seen, count):
    """The GPU job's verdict into RESULT: it ran, saw its COUNT GPUs, rendered where the
    driver is the full one, and had a /tmp of its own where NamespaceType is set."""
    if rc != 0:
        result["failures"].append("the GPU test job failed: %s" % ((err or out).strip() or "rc=%s" % rc))
        return
    if not gpus:
        said = (err or out).strip()
        result["failures"].append(
            "the GPU test job ran, but reported no GPU%s" % (": " + said if said else "")
        )
        return
    result["gpus_visible_in_job"] = len(gpus)
    if len(gpus) != count:
        result["failures"].append("the GPU test job saw %d GPUs of the %d it was given" % (len(gpus), count))
        return
    result["gpu_job_ok"] = True
    private = result["private_tmp_in_job"] = seen["private_tmp"]
    graphics = seen["vulkan"] and seen["egl"]
    result["graphics_in_job"] = None if seen["vulkan"] is None else bool(graphics)
    result["graphics_expected"] = not args.headless
    if result["graphics_expected"] and not graphics:
        result["failures"].append(
            "the test job sees no NVIDIA Vulkan driver or EGL vendor: GPU rendering falls back"
            " to the CPU (the headless driver; --headless if the site wants it)"
        )
    result["private_tmp_expected"] = bool(namespace_type())
    if result["private_tmp_expected"] and not private:
        result["failures"].append(
            "the test job's /tmp was not its own, though NamespaceType is set"
            " (unless slurm_job_private_dirs leaves /tmp out)"
        )


def namespace_type():
    """The cluster's NamespaceType ("" for none, or when it cannot be read)."""
    rc, out, _ = run(["scontrol", "show", "config"])
    found = re.findall(r"(?m)^NamespaceType\s*=\s*(\S+)", out) if rc == 0 else []
    return "" if not found or found[-1] in ("(null)", "none") else found[-1]


def login_private_tmp(user, settings=Path("/etc/security"), mountinfo=Path("/proc/self/mountinfo")):
    """(expected, own) for this login's /tmp. Expected when pam_namespace's settings
    (namespace.conf(5) and namespace.d, the first /tmp line) give USER an instance of
    their own by user name, as roles/login_private_dirs does on the login nodes; own
    when this session's /tmp is mounted from it (<prefix><user>). (False, None) when no
    setting asks for one."""
    rule = None
    for path in [settings / "namespace.conf", *sorted((settings / "namespace.d").glob("*.conf"))]:
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        rule = rule or next(
            (f for f in (ln.split("#", 1)[0].split() for ln in lines) if f[:1] == ["/tmp"]), None
        )
    if not rule or len(rule) < 3 or rule[2] != "user":
        return False, None
    listed = rule[3].split(",") if len(rule) > 3 else []
    only = bool(listed) and listed[0].startswith("~")  # ~: only the accounts listed get one
    if (user in [listed[0].lstrip("~"), *listed[1:]] if listed else False) != only:
        return False, None
    mounts = [f for f in (ln.split() for ln in mountinfo.read_text().splitlines()) if len(f) > 4]
    tmp = [f for f in mounts if f[4] == "/tmp"]
    if not tmp:
        return True, False
    # The mount's root is relative to its filesystem; any mount of the same filesystem
    # whose root holds it names it too: the instance parent bound from a local disk
    # (/tmp-inst from <disk>/tmp-inst) as well as the filesystem mounted whole (root /).
    device, root = tmp[-1][2], tmp[-1][3]
    want = rule[1].rstrip("/") + "/" + user
    for f in mounts:
        base = f[3].rstrip("/")
        if f[2] == device and f[4] != "/tmp" and (root == base or root.startswith(base + "/")):
            if f[4].rstrip("/") + root[len(base) :] == want:
                return True, True
    return True, False


def main():
    parser = argparse.ArgumentParser(description="Validate a DeepOps Slurm deployment.")
    parser.add_argument("--json", action="store_true", help="emit one JSON object")
    parser.add_argument(
        "--skip-gpu-job",
        action="store_true",
        help="skip the GPU test job",
    )
    parser.add_argument(
        "--allow-unavailable-nodes",
        action="store_true",
        help="do not fail when some nodes are down, drained, or unknown",
    )
    parser.add_argument(
        "--partition",
        default="",
        help="partition for the GPU test job (default: cluster default)",
    )
    parser.add_argument(
        "--gpu-type",
        default="",
        help="GPU type for the GPU test job (default: the type with the most configured GPUs)",
    )
    parser.add_argument("--qos", default="", help="QoS for the GPU test job")
    parser.add_argument(
        "--reservation",
        default="",
        help="reservation for the GPU test job (default: SLURM_RESERVATION); its nodes count as available",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="the driver is the compute-only set (nvidia_driver_headless): do not require GPU graphics",
    )
    parser.add_argument(
        "--gpu-job-timeout",
        type=int,
        default=300,
        help="seconds the GPU test job may wait for its GPUs (default: 300)",
    )
    parser.add_argument(
        "--allow-busy-gpus",
        action="store_true",
        help="do not fail when every GPU is in use: a job without one proves that jobs run",
    )
    parser.add_argument(
        "--allow-no-gpus",
        action="store_true",
        help="the cluster is to have no GPUs: a job without one proves that jobs run",
    )
    args = parser.parse_args()

    if not shutil.which("scontrol"):
        print("error: scontrol not found; run this on a Slurm node", file=sys.stderr)
        return 2

    result = {
        "ok": False,
        "slurm_version": "",
        "controller_reachable": False,
        "nodes_total": 0,
        "nodes_available": 0,
        "nodes_unavailable": 0,
        "node_states": {},
        "nodes": [],
        "gpus_configured": 0,
        "no_gpus": False,
        "gpu_job_ran": False,
        "gpu_job_ok": False,
        "gpu_job_waiting": "",
        "cpu_job_ok": None,
        "gpus_visible_in_job": 0,
        "gpus_in_job": 0,
        "reservation": "",
        "private_tmp_expected": False,
        "private_tmp_in_job": None,
        "graphics_expected": False,
        "graphics_in_job": None,
        "private_tmp_login_expected": False,
        "private_tmp_in_login": None,
        "failures": [],
    }

    reservation = result["reservation"] = slurm_job.reservation(args.reservation)
    nodes = []
    try:
        data = slurm.load("nodes")
    except slurm.Error as e:
        result["failures"].append("reading the nodes failed: %s" % e)
    else:
        nodes = data["nodes"]
        result["slurm_version"] = ((data.get("meta") or {}).get("slurm") or {}).get("release", "")
        result["controller_reachable"] = True
        details, states, unavailable = summarize_nodes(nodes, reservation)
        result["nodes"] = details
        result["node_states"] = states
        result["nodes_total"] = len(nodes)
        result["nodes_unavailable"] = len(unavailable)
        result["nodes_available"] = len(nodes) - len(unavailable)
        result["gpus_configured"] = sum(gpu_types(nodes).values())
        if not nodes:
            result["failures"].append("no nodes are defined in Slurm")
        if unavailable and not args.allow_unavailable_nodes:
            down = ", ".join("%s (%s)" % (d["name"], d["state"]) for d in details if d["name"] in unavailable)
            result["failures"].append("%d node(s) unavailable: %s" % (len(unavailable), down))
        result["no_gpus"] = result["gpus_configured"] == 0
        if result["no_gpus"] and not args.allow_no_gpus:
            result["failures"].append("no GPUs (gres/gpu) configured on any node")

    if not args.skip_gpu_job and (result["gpus_configured"] or (result["no_gpus"] and args.allow_no_gpus)):
        job_name = slurm_job.job_name("deepops-validate")
        work = output = None
        if os.geteuid() != 0:
            base = Path.home() / ".cache/deepops-validate"
            base.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=job_name + "-", dir=base))
            output = work / "job.out"
        try:
            cmd = gpu_job_command(job_name, str(output or ""), args.partition, args.qos, reservation)
            if result["no_gpus"]:
                said = run_cpu_job(result, args, cmd, job_name)
                if said:
                    result["failures"].append("the test job without a GPU failed: %s" % said)
            else:
                run_gpu_job(result, args, cmd, job_name, output, nodes)
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)

    login = result["private_tmp_login_expected"], result["private_tmp_in_login"] = login_private_tmp(
        pwd.getpwuid(os.getuid()).pw_name
    )
    if login == (True, False):
        result["failures"].append(
            "this login's /tmp is the shared one, though pam_namespace gives each login its own"
            " (roles/login_private_dirs): a session opened before it was deployed (log in again),"
            " or PAM could not set it up (journalctl -t sshd | grep pam_namespace)"
        )

    result["ok"] = not result["failures"]

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for key in (
            "slurm_version",
            "controller_reachable",
            "nodes_total",
            "nodes_available",
            "nodes_unavailable",
            "gpus_configured",
            "no_gpus",
            "gpu_job_ran",
            "gpu_job_ok",
            "gpu_job_waiting",
            "cpu_job_ok",
            "private_tmp_in_job",
            "graphics_in_job",
            "private_tmp_in_login",
        ):
            print("%s=%s" % (key, result[key]))
        for failure in result["failures"]:
            print("FAIL: %s" % failure)
        print("ok=%s" % result["ok"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
