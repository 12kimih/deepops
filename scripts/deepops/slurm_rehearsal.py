#!/usr/bin/env python3
"""Slurm's packages tried on a cluster of containers before they reach one of machines.

    scripts/deepops/slurm_rehearsal.py NEW [--from OLD] [--seconds 60] [--platform NAME] [--keep]

NEW and OLD are directories with the role's own packages of one build each, .deb or .rpm files
(slurm_repo_dir keeps them). A controller and nine nodes of unlike size and made-up GPUs, on a
network of their own without a way out, run the slurm.conf and the submit policy roles/slurm
renders for the patches NEW carries (docs/slurm-cluster/slurm-patches.md):

1. With --from: jobs of every kind start on OLD, Slurm is replaced under them, the partitions
   change to one a GPU type, and OLD comes back. No running job may change, and each must end
   well and start its steps throughout.
2. Nodes filled at random, then one more job: with room somewhere it may preempt nobody and must
   go to the node of the lowest Weight with the fewest free GPUs; without, it must preempt, and
   no more jobs than it needs.
3. A full cluster whose jobs have a grace time longer than KillWait: each of a few jobs may
   preempt one, also while that one still runs.
4. GPU jobs and jobs without GPUs that wait on the same nodes: neither may wait for the other, nor
   preempt it.
5. Waiting jobs whose CPUs were set by hand: cleared, each must get those of its own node.

Prints a line for each finding, exits 1 on any that is not as it must be. The host needs Docker;
the image is the role's own build image (slurm_build_images) with the packages installed.
"""

import concurrent.futures
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / part) for part in ("lib", "slurm-conf", "slurm-lua")]
import cli  # noqa: E402
import test_job_share as policies  # noqa: E402
from ansible_yaml import load  # noqa: E402
from test_render import facts, lines, rendered, sc, variables  # noqa: E402

NAME = "slurm-rehearsal"
# (cores of a socket, GPUs, their type, cores a GPU) of nodes with two sockets of two threads.
SHAPES = {f"n{i}": (48, 8, "a" if i % 2 else "b", 10) for i in range(1, 6)} | {
    "n6": (72, 8, "b", 16), "n7": (72, 8, "b", 16), "n8": (40, 6, "a", 8), "n9": (48, 1, "b", 10),
}  # fmt: skip
HOSTS = ["ctl", *SHAPES]
APART = {"a-1": ("n[1,3,5]", 10), "a-2": ("n8", 8), "b-1": ("n[2,4,9]", 10), "b-2": ("n[6-7]", 16)}
ONE = {"a": "n[1,3,5,8]", "b": "n[2,4,6,7,9]"}
# By a package's file name ending: the first of files is the package whose version names the build,
# install puts every file of /packages and what the containers need into the image, replace the
# files it is given over the ones there, newer or older; platform is the image unless --platform
# names one.
PACKAGINGS = {
    ".deb": {
        "files": [f"slurm-smd{part}_*.deb" for part in ("", "-client", "-slurmctld", "-slurmd", "-slurmdbd")],
        "install": "export DEBIAN_FRONTEND=noninteractive; apt-get -qq update && apt-get -qq install -y"
        " --no-install-recommends /packages/*.deb mariadb-server munge",
        "replace": "dpkg -i --force-downgrade",
        "platform": "ubuntu-24.04",
    },
    ".rpm": {
        "files": [f"slurm{part}-[0-9]*.rpm" for part in ("", "-slurmctld", "-slurmd", "-slurmdbd")],
        "install": "dnf -y -q install epel-release && dnf -y -q install /packages/*.rpm mariadb-server munge procps-ng",
        "replace": "rpm --upgrade --oldpackage --replacepkgs",
        "platform": "rocky-9",
    },
}
HEAD = """ClusterName=rehearsal
SlurmctldHost=ctl
AuthType=auth/munge
CredType=cred/munge
SlurmUser=root
SlurmdUser=root
StateSaveLocation=/var/spool/slurmctld
SlurmdSpoolDir=/var/spool/slurmd
SlurmctldLogFile=/var/log/slurm/slurmctld.log
SlurmdLogFile=/var/log/slurm/slurmd.log
ProctrackType=proctrack/linuxproc
TaskPlugin=task/none
MpiDefault=none
ReturnToService=2
KillWait=10
GresTypes=gpu
SelectType=select/cons_tres
SelectTypeParameters=CR_Core_Memory,CR_CORE_DEFAULT_DIST_BLOCK
SlurmdParameters=config_overrides
JobSubmitPlugins=lua
AccountingStorageType=accounting_storage/slurmdbd
AccountingStorageHost=ctl
AccountingStorageEnforce=associations,limits,qos
AccountingStorageTRES=gres/gpu,gres/gpu:a,gres/gpu:b
PriorityType=priority/multifactor
PriorityWeightQOS=1
PreemptType=preempt/qos
PreemptMode=REQUEUE
SchedulerParameters=bf_interval=3,sched_interval=3,bf_window=10080,bf_resolution=600,bf_continue
"""
DATABASE = """set -e
mkdir -p /run/mysqld /run/mariadb; chown mysql /run/mysqld /run/mariadb
[ -d /var/lib/mysql/mysql ] || mariadb-install-db --user=mysql >/dev/null
(mariadbd-safe --skip-networking >/dev/null 2>&1 &)
for i in $(seq 60); do mariadb -e 'select 1' >/dev/null 2>&1 && break; sleep 0.5; done
slurmdbd; for i in $(seq 30); do sacctmgr -n show cluster >/dev/null 2>&1 && break; sleep 0.5; done
sacctmgr -i add cluster rehearsal
sacctmgr -i add qos low Priority=0; sacctmgr -i add qos high Priority=10000 Preempt=low
sacctmgr -i add qos firm Priority=5000
sacctmgr -i add account a cluster=rehearsal
for u in root u1; do
  sacctmgr -i add user $u account=a cluster=rehearsal; sacctmgr -i modify user $u set qos=low,firm,high defaultqos=low
done
"""
# A job that starts a step every three seconds and says at its end how many failed: some may while
# its node's slurmd or slurmctld is replaced.
STEPS = (
    "f=0; e=$(($(date +%s)+SECONDS_)); while [ $(date +%s) -lt $e ]; do srun -n1 true || f=$((f+1)); sleep 3; done; "
    "echo ended $f"
)
KINDS = (
    ("high", "--gres=gpu:a:2"), ("high", "--gres=gpu:a:4"), ("high", "--gres=gpu:b:1"), ("low", "--gres=gpu:b:8"),
    ("high", "-N2 --gres=gpu:a:1"), ("low", "-c 8"), ("high", "-c 16"), ("low", "--gres=gpu:b:1 --array=0-7%2"),
    ("high", "--gres=gpu:a:1 --array=0-5"),
)  # fmt: skip


def run(*argv, check=True, **kw):
    done = subprocess.run(argv, capture_output=True, text=True, **kw)
    if check and done.returncode:
        sys.exit(f"{' '.join(map(str, argv))[:200]}: {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout


def on(host, script, check=True):
    return run("docker", "exec", f"{NAME}-{host}", "bash", "-c", script, check=check)


def everywhere(script, hosts=HOSTS):
    with concurrent.futures.ThreadPoolExecutor(len(hosts)) as pool:
        list(pool.map(lambda host: on(host, script), hosts))


# --- What Slurm reads ---------------------------------------------------------------


def configuration(patches, one):
    """(slurm.conf, job_submit.lua) of the role for a cluster whose packages carry PATCHES: ONE
    partition a GPU type beside the closed ones, or a partition for each kind of node."""
    installed = {
        "slurm_installed_version": policies.DEFAULTS["slurm_version"],
        "slurm_installed_patches": patches,
    }
    each = "nodedefaults" in patches and one
    hosts = {
        name: {
            "ansible_facts": facts(cpus=cores * 4, sockets=2, cores=cores, threads=2, mb=515572, gpus=gpus),
            "slurm_gres": [{"Name": "gpu", "Type": of, "Count": gpus}],
            "slurm_node_conf": {"DefCpuPerGPU": per_gpu} if each else {},
            **installed,
        }
        for name, (cores, gpus, of, per_gpu) in SHAPES.items()
    }
    apart = [{"PartitionName": n, "Nodes": on_, "DefCpuPerGPU": c} for n, (on_, c) in APART.items()]
    policy = {
        "default_gpu_type": "a", "force_gpu_partition": True, "gpu_jobs_use_defaults": True, "gpu_nodes_shared": True,
        "cpu_jobs_use_default_memory": True, "cpu_partitions": ",".join(APART),
        "gpu_partitions": {of: [n for n in APART if n.startswith(of)] for of in ONE},
    }  # fmt: skip
    node_policy = {"CoreSpecCount": 4, "MemSpecLimit": 49152}
    partitions = apart
    if one:
        partitions = [{"PartitionName": n, "Nodes": on_} for n, on_ in ONE.items()]
        partitions += [{"PartitionName": "cpu", "Nodes": "n[1-9]", "PriorityTier": 0}]
        partitions += [{**p, "State": "DRAIN"} for p in apart]
        policy |= {
            "cpu_partitions": "cpu",
            "force_cpu_partition": True,
            "gpu_partitions": {of: [of] for of in ONE},
        }
    else:
        node_policy |= {"DefCpuPerGPU": None, "DefMemPerCPU": None}
    v = variables({"slurm_cluster_hosts": ["ctl01", *hosts], "slurm_patches": patches, "slurm_node_policy": node_policy,
                   "slurm_partitions": partitions, "slurm_job_submit_policy": policy}, hosts=hosts)  # fmt: skip
    v["hostvars"]["ctl01"] = {
        **{k: x for k, x in v.items() if k != "hostvars"},
        "ansible_facts": facts(),
        **installed,
    }
    v["slurm_nodes_release"] = dict.fromkeys(hosts, installed["slurm_installed_version"])
    records = [x for x in lines(rendered("slurm.conf", v)) if x.startswith(("NodeName", "PartitionName"))]
    names = [x.split()[0].partition("=")[2] for x in records if x.startswith("PartitionName")]
    values = {**policies.DEFAULTS, **v, "job_submit_holds_max_age": 1800, "job_submit_holds_file": "",
              "_slurm_conf_partitions": names}  # fmt: skip
    return HEAD + "\n".join(records) + "\n", policies.render(policies.TEMPLATE, values)


def gres_conf():
    out = ["AutoDetect=off"]
    for name, (cores, gpus, of, _) in SHAPES.items():
        half = max(gpus // 2, 1)
        for first, last, core in ((0, half - 1, 0), (half, gpus - 1, cores)):
            if last >= first:
                out.append(
                    f"NodeName={name} Name=gpu Type={of} File=/g/g[{first}-{last}] Cores={core}-{core + cores - 1}"
                )
    return "\n".join(out) + "\n"


# --- The cluster --------------------------------------------------------------------


def packaging(directory):
    """The kind of packages (PACKAGINGS) DIRECTORY holds one build of."""
    found = {end: [f.name for f in directory.glob(kind["files"][0])] for end, kind in PACKAGINGS.items()}
    if sorted(map(len, found.values())) != [0, 1]:
        sys.exit(f"{directory}: the packages of one build, please, not {sum(found.values(), []) or 'none'}")
    return next(end for end, files in found.items() if files)


def image(packages, top, platform):
    """An image of the role's build image for PLATFORM with the PACKAGES and what the controller needs."""
    context, kind = top / "image", PACKAGINGS[packaging(packages)]
    (context / "packages").mkdir(parents=True)
    for pattern in kind["files"]:
        for file in packages.glob(pattern):
            shutil.copy(file, context / "packages")
    base = load("roles/slurm/defaults/main.yml")["slurm_build_images"][platform]
    (context / "Dockerfile").write_text(
        f"FROM {base}\nCOPY packages /packages\nRUN {{ {kind['install']}; }} >/dev/null\n"
        "RUN useradd -m u1; mkdir -p /etc/slurm /var/spool/slurmctld /var/spool/slurmd /var/log/slurm /run/slurm /g /out;"
        " chmod 1777 /out; touch /g/g0 /g/g1 /g/g2 /g/g3 /g/g4 /g/g5 /g/g6 /g/g7\n"
    )
    run("docker", "build", "-q", "-t", f"{NAME}:1", str(context))


def start(top, new):
    run("docker", "network", "create", "--internal", NAME)
    for host in HOSTS:
        run("docker", "run", "-d", "--rm", "--init", "--name", f"{NAME}-{host}", "--hostname", host, "--network", NAME,
            "--network-alias", host, "--cpus", "1.5", "--memory", "2g", "-v", f"{top / 'conf'}:/conf:ro",
            "-v", f"{new}:/new:ro", f"{NAME}:1", "sleep", "2h")  # fmt: skip
    everywhere(
        "cp /conf/{gres.conf,cgroup.conf,slurmdbd.conf} /etc/slurm/; chmod 600 /etc/slurm/slurmdbd.conf;"
        " install -o munge -m 400 /conf/munge.key /etc/munge/; install -d -o munge /run/munge; runuser -u munge munged"
    )


def configure(step, tell=True):
    everywhere(f"cp /conf/{step}.conf /etc/slurm/slurm.conf; cp /conf/{step}.lua /etc/slurm/job_submit.lua")
    if tell:
        on("ctl", "scontrol reconfigure")


def replace(packages, kind):
    """The PACKAGES, a directory in the containers, of KIND on every host, its daemons down
    meanwhile, the controller first."""
    files = " ".join(f"{packages}/{pattern}" for pattern in kind["files"])
    stop = "pkill -x '{0}'; while pgrep -x '{0}' >/dev/null; do sleep .1; done; {1} {2} >/dev/null 2>&1 || exit 1"
    on("ctl", stop.format("slurmctld|slurmdbd", kind["replace"], files) + "; slurmdbd; sleep 1; slurmctld")
    everywhere(stop.format("slurmd", kind["replace"], files) + "; slurmd", list(SHAPES))
    settle()


def settle(seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        states = on("ctl", "sinfo -h -N -o '%N %T'", check=False).split("\n")
        up = {x.split()[0] for x in states if x and re.match(r"(idle|mixed|allocated)[-+]?$", x.split()[1])}
        if up == set(SHAPES):
            return
        time.sleep(0.5)
    sys.exit(f"not every node came up: {states}")


def jobs(form="%i|%q|%T|%P|%N|%S|%b"):
    return [x.split("|") for x in on("ctl", f"squeue -h -o '{form}'").split("\n") if x]


def submit(qos, options, script="sleep 600", minutes=60):
    text = f"sbatch --parsable -t {minutes} -q {qos} {options} -o /out/%j.out --wrap '{script}'"
    return run("docker", "exec", "-u", "u1", "-w", "/out", f"{NAME}-ctl", "bash", "-c", text).strip()


def clear():
    on("ctl", "scancel -u u1")
    while jobs():
        time.sleep(0.2)


# --- What is tried ------------------------------------------------------------------


class Findings:
    def __init__(self):
        self.bad = 0

    def __call__(self, right, text):
        self.bad += not right
        print(f"{'ok  ' if right else 'FAIL'} {text}", flush=True)


def running():
    return {j[0]: tuple(j[1:6]) for j in jobs() if j[2] == "RUNNING"}


def replaced(say, kind, old_step, new_step, back_step):
    """Jobs of every kind over the change of packages, that of the partitions and the way back."""
    for qos, options in KINDS:
        submit(qos, options, STEPS.replace("SECONDS_", "75"))
    time.sleep(6)
    before = running()
    for text, change in (
        ("the new packages, slurm.conf as it was", lambda: replace("/new", kind)),
        ("one partition a GPU type", lambda: configure(new_step)),
        ("the partitions as they were", lambda: configure(back_step)),
        ("the old packages", lambda: replace("/packages", kind)),
    ):
        change()
        time.sleep(3)
        now = running()
        other = [j for j, was in before.items() if now.get(j) != was]
        say(
            before and not other,
            f"{text}: {len(before)} jobs run on" + (f", not {', '.join(other)}" if other else ""),
        )
    end = time.monotonic() + 300  # they last as long as their steps wait for the daemons
    while set(before) & set(running()) and time.monotonic() < end:
        time.sleep(2)
    ended = []
    for host in SHAPES:
        ended += re.findall(r"^ended (\d+)$", on(host, "cat /out/*.out 2>/dev/null; true"), re.MULTILINE)
    say(len(ended) >= len(before) and max(map(int, ended)) <= 4, f"{len(ended)} jobs ended well, steps refused meanwhile: {max(map(int, ended or [99]))} at most")  # fmt: skip
    clear()


def placed(say, seconds, seed=1):
    """One more job on nodes filled at random, again and again for SECONDS."""
    draw, end = random.Random(seed), time.monotonic() + seconds
    weight = {n: int(x) for n, x in (y.split() for y in on("ctl", "sinfo -h -N -o '%N %w'").split("\n") if y)}
    room = needless = elsewhere = none = waits = over = 0
    while time.monotonic() < end:
        clear()
        of, wanted = draw.choice("ab"), 0
        for node, (_, gpus, kind, _) in SHAPES.items():
            left = max(gpus - draw.choice((0, 0, 0, 0, 1, 2, 4)), 0) if kind == of else 0
            while left:
                size = max(k for k in (1, 2, 4) if k <= min(left, draw.choice((1, 2, 4))))
                submit(draw.choice(("low", "low", "high")), f"--gres=gpu:{of}:{size} -w {node}")
                left, wanted = left - size, wanted + 1
        until = time.monotonic() + 10
        while time.monotonic() < until and len(running()) < wanted:
            time.sleep(0.2)
        free = {n: gpus for n, (_, gpus, kind, _) in SHAPES.items() if kind == of}
        held = {j[0]: int(j[6].rpartition(":")[2]) for j in jobs() if j[2] == "RUNNING"}
        for job, (_, _, _, node, _) in running().items():
            free[node] -= held[job]
        low = {j[0] for j in jobs() if j[1:3] == ["low", "RUNNING"]}
        size = draw.choice((1, 2, 4))
        one = submit("high", f"--gres=gpu:{of}:{size}")
        until = time.monotonic() + 8
        while time.monotonic() < until and one not in running():
            time.sleep(0.1)
        now = running()
        node = now[one][3] if one in now else ""
        fits = {n: (weight[n], f) for n, f in free.items() if f >= size}
        if fits:
            room += 1
            needless += bool(low - set(now))
            elsewhere += fits.get(node) != min(fits.values())
        elif low:
            none, waits = none + 1, waits + (not node)
            gone = [held[j] for j in low - set(now)]
            spare = free.get(node, 0) + sum(gone) - size  # more than one of them held: it need not have gone
            over += bool(gone) and spare >= min(gone)
    clear()
    say(room and not needless, f"{room} jobs with room somewhere: {needless} preempted another")
    say(room and not elsewhere, f"{room} jobs with room somewhere: {elsewhere} not on the fullest node")
    say(not over, f"{none} jobs without room: {over} preempted more than they needed")
    say(not waits, f"{none} jobs without room: {waits} left waiting beside jobs they may preempt")


def waited(say, grace=40, wanted=4):
    """WANTED jobs on a cluster full of jobs with GRACE seconds to end in, each of one GPU."""
    on("ctl", f"sacctmgr -i modify qos low set gracetime={grace}")
    full = 0
    for _, gpus, of, _ in SHAPES.values():
        full += gpus
        submit("low", f"--gres=gpu:{of}:1 --array=1-{gpus}")
    until = time.monotonic() + 30
    while time.monotonic() < until and len(running()) < full:
        time.sleep(0.5)
    low = set(running())
    high = {submit("high", f"--gres=gpu:{of}:1") for of in "ab" * (wanted // 2)}
    until = time.monotonic() + 4 * grace
    while time.monotonic() < until and not high <= set(running()):
        time.sleep(1)
    started = high & set(running())
    time.sleep(grace + 32)  # one told to go meanwhile is gone by then (PERIODIC_TIMEOUT)
    gone = len(low - set(running()))
    say(
        len(low) == full and started == high,
        f"{len(started)} of {wanted} jobs started once a grace time was over",
    )
    say(gone <= wanted, f"{gone} jobs preempted for {wanted}, with a grace time of {grace} s")
    clear()
    on("ctl", "sacctmgr -i modify qos low set gracetime=0")


def started(ids, seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until and not set(ids) <= set(running()):
        time.sleep(0.5)
    return set(ids) & set(running())


def apart(say, days=2):
    """Every GPU held by jobs that nobody preempts, one more of each kind of job waiting for all of a
    node's GPUs, for longer than the held ones last; then jobs without GPUs that run DAYS longer."""
    of_all = {name: gpus for name, (_, gpus, _, _) in SHAPES.items()}
    held = [
        submit("firm", f"--gres=gpu:{SHAPES[n][2]}:{gpus} -w {n}", "sleep 900", 120)
        for n, gpus in of_all.items()
    ]
    say(started(held, 30) == set(held), f"{len(held)} jobs hold every GPU")
    waiting = [
        submit("firm", f"--gres=gpu:{SHAPES[n][2]}:{gpus} -w {n}", minutes=days * 1440)
        for n, gpus in of_all.items()
    ]
    time.sleep(8)  # the waiting GPU jobs have their places in the plan
    long = [submit("low", f"-c 4 -w {n}", minutes=2 * days * 1440) for n in of_all]
    got = started(long, 20)
    say(
        len(got) == len(long),
        f"{len(got)} of {len(long)} long jobs without GPUs start beside waiting GPU jobs",
    )
    # And the other way: jobs without GPUs hold all they may, more of them wait, a GPU is freed.
    fill = [submit("low", "-c 4", "sleep 900", 120) for _ in range(120)]
    time.sleep(10)
    queued = [j[0] for j in jobs() if j[0] in set(fill) and j[2] == "PENDING"]
    more = submit("firm", "-c 32", minutes=days * 1440)
    time.sleep(6)
    on("ctl", f"scancel {' '.join(waiting)} {held[0]}")
    one = submit("low", f"--gres=gpu:{SHAPES['n1'][2]}:1 -w n1", minutes=2 * days * 1440)
    say(
        bool(queued) and more not in running() and started([one], 20) == {one},
        "a long GPU job starts beside waiting jobs without GPUs",
    )
    # Who preempts whom: with the nodes full of both kinds, each takes the place of its own.
    clear()
    gpu = [
        submit("low", f"--gres=gpu:{SHAPES[n][2]}:1 -w {n}")
        for n, gpus in of_all.items()
        for _ in range(gpus)
    ]
    started(gpu, 30)
    cpu = [submit("low", "-c 4") for _ in range(200)]
    time.sleep(12)
    before = running()
    gpu, cpu = set(gpu) & set(before), set(cpu) & set(before)
    asks = [submit("high", "-c 16") for _ in range(4)] + [
        submit("high", "--gres=gpu:a:1"),
        submit("high", "--gres=gpu:b:2"),
    ]
    here = started(asks, 40)
    left = set(running())
    say(len(here) == len(asks), f"{len(here)} of {len(asks)} jobs of a QoS that preempts start on full nodes")
    lost = sorted(before[j][3] for j in gpu - left)
    say(len(lost) == 3, f"{len(lost)} GPU jobs preempted for 3 GPUs, by GPU jobs alone: on {' '.join(lost)}")
    say(len(cpu - left) == 16, f"{len(cpu - left)} jobs without GPUs of 4 CPUs preempted for 4 of 16")
    clear()


def given_back(say):
    """Jobs that wait, whose CPUs an administrator fixed, get what their node gives again."""
    kind = SHAPES["n1"][2]
    fixed = "CPUsPerTask={0} MinCPUsNode={0} NumCPUs={0}"
    ids = {}
    for name, (_, gpus, of, per_gpu) in SHAPES.items():
        if of == kind and gpus > 1:
            ids[submit("low", f"-H --gres=gpu:{of}:2 -w {name}")] = str(2 * 2 * per_gpu)
    for job in ids:
        for change in (fixed.format(20), "CpusPerTres=", fixed.format(1), "CpusPerTres="):
            on("ctl", f"scontrol update jobid={job} {change}")
        on("ctl", f"scontrol release {job}")
    started(ids, 30)
    got = {j[0]: j[1] for j in jobs("%i|%C|%T") if j[2] == "RUNNING"}
    say(
        got == ids,
        f"{len(got)} jobs whose CPUs were fixed get their node's own again: {sorted(got.values())}",
    )
    clear()


def main():
    parser = cli.parser(__doc__)
    parser.add_argument("new", type=Path, metavar="NEW")
    parser.add_argument("--from", dest="old", type=Path, metavar="OLD")
    parser.add_argument("--seconds", type=int, default=60, help="how long to place jobs (60)")
    parser.add_argument(
        "--platform", help="what the packages were built for (.deb: ubuntu-24.04, .rpm: rocky-9)"
    )
    parser.add_argument("--keep", action="store_true", help="leave the containers running")
    args = parser.parse_args()
    kinds = {d: packaging(d) for d in (args.new, args.old) if d}
    if len(set(kinds.values())) != 1:
        sys.exit("packages of one kind, please: .deb or .rpm files in both directories")
    kind = PACKAGINGS[kinds[args.new]]
    patches = {d: sc.slurm_built_patches([next(d.glob(kind["files"][0])).name]) for d in kinds}
    new, old = patches[args.new], patches.get(args.old, [])
    say = Findings()
    with tempfile.TemporaryDirectory(prefix=f"{NAME}-", dir="/var/tmp") as tmp:
        top = Path(tmp)
        (top / "conf").mkdir()
        steps = {"apart": (new, False), "one": (new, True)} | ({"old": (old, False)} if args.old else {})
        for step, (of, one) in steps.items():
            conf, lua = configuration(of, one)
            (top / "conf" / f"{step}.conf").write_text(conf)
            (top / "conf" / f"{step}.lua").write_text(lua)
        (top / "conf/gres.conf").write_text(gres_conf())
        (top / "conf/cgroup.conf").write_text("CgroupPlugin=disabled\n")
        (top / "conf/munge.key").write_bytes(random.SystemRandom().randbytes(1024))
        (top / "conf/slurmdbd.conf").write_text(
            "AuthType=auth/munge\nDbdHost=ctl\nSlurmUser=root\nStorageType=accounting_storage/mysql\n"
            "StorageUser=root\nStorageHost=localhost\nStorageLoc=acct\nPidFile=/run/slurm/dbd.pid\nLogFile=/var/log/slurm/slurmdbd.log\n"
        )
        try:
            image(args.old or args.new, top, args.platform or kind["platform"])
            start(top, args.new.resolve())
            configure("old" if args.old else "one", tell=False)
            on("ctl", DATABASE + "slurmctld")
            everywhere("slurmd", list(SHAPES))
            settle()
            if args.old:
                replaced(say, kind, "old", "one", "old")
                replace("/new", kind)
                configure("one")
                settle()
            placed(say, args.seconds)
            waited(say)
            apart(say)
            if "nodedefaults" in new:
                given_back(say)
        finally:
            if not args.keep:
                for host in HOSTS:
                    run("docker", "rm", "-f", f"{NAME}-{host}", check=False)
                run("docker", "network", "rm", NAME, check=False)
                run("docker", "image", "rm", "-f", f"{NAME}:1", check=False)
    return 1 if say.bad else 0


if __name__ == "__main__":
    sys.exit(main())
