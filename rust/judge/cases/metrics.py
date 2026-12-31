"""metrics: what a cluster's jobs, nodes and defaults become, on the queue's recorded and
made-up clusters, and with every figure of a job off its default."""

import itertools
import json
import os
import random

import world
from cases.sq import (
    NOW,
    REPLIES,
    UNSET,
    Case,
    busy_cluster,
    clusters,
    drained_cluster,
    edited,
    made_up,
    scene,
    team_cluster,
    value,
)
from cluster_tools import slurm

# The queue's stand-in serves no partitions in text.
SCONTROL = """[ -z "$FAKE_FAIL" ] || { echo "$FAKE_FAIL" >&2; exit 1; }
[ -z "$FAKE_SLURM_SLEEP" ] || sleep "$FAKE_SLURM_SLEEP"
case "$*" in *nodes*) exec cat "$FIXTURES/nodes.json";; *jobs*) exec cat "$FIXTURES/jobs.json";; *config*) exec cat "$FIXTURES/config.json";;
*"show partition -o"*) exec cat "$FIXTURES/partitions.txt";; *partitions*) exec cat "$FIXTURES/partitions.json";; esac
echo "unsupported call: $*" >&2; exit 1
"""
# The accounting database's names, a file for each kind it is asked for.
SACCTMGR = """[ ! -e "$FIXTURES/$3.fails" ] || { echo "$3" >&2; exit 1; }
[ "$1 $2 $4" = "-nP show format=$(echo "$3" | sed 's/./\\U&/')" ] || { [ "$3 $4" = "qos format=Name" ] || exit 2; }
exec cat "$FIXTURES/$3.names"
"""
PARTITIONS = """PartitionName=big Nodes=n1 TotalNodes=1 JobDefaults=DefCpuPerGPU=12 DefMemPerCPU=9280 MaxMemPerNode=UNLIMITED
PartitionName=small Nodes=n2 TotalNodes=1 JobDefaults=DefCpuPerGPU=8 DefMemPerCPU=9280 MaxMemPerNode=UNLIMITED
PartitionName=whole Nodes=n4 TotalNodes=1 JobDefaults=DefCpuPerGPU=4,DefMemPerGPU=64000 MaxMemPerNode=UNLIMITED
PartitionName=cpu Nodes=n3 TotalNodes=1 JobDefaults=(null) DefMemPerCPU=4320 MaxMemPerNode=UNLIMITED
"""
POLICY = {"gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True}


def job(
    number=1, state="RUNNING", partition="big", tres="cpu=96,mem=870G,node=1,gres/gpu=4,gres/gpu:x=4", **more
):
    return {"job_id": number, "name": "run", "user_name": "user1", "account": "lab", "partition": partition, "qos": "high", "job_state": [state], "state_reason": "None", "state_description": "", "nodes": "n1" if state == "RUNNING" else "",
            "node_count": value(1), "cpus": value(4), "tres_req_str": tres, "tres_alloc_str": tres if state == "RUNNING" else "", "tres_per_node": "", "array_job_id": value(0), "array_task_id": UNSET, "array_task_string": "", "het_job_id": value(0),
            "het_job_offset": value(0), "time_limit": value(60), "start_time": value(NOW - 5), "submit_time": value(NOW - 60), "priority": value(5), "tasks": value(1), "cpus_per_task": value(1), "cpus_per_tres": "", "memory_per_cpu": value(0), "licenses": "", "job_resources": None,
            "gres_detail": ["gpu:x:4(IDX:0-3)"] if state == "RUNNING" else [], "end_time": value(NOW + 3595), "suspend_time": value(0), "admin_comment": "", **more}  # fmt: skip


def node(name, partition, gres="gpu:x:8", state=("MIXED",), threads=2, **more):
    return {"name": name, "state": list(state), "partitions": [partition], "cpus": 192, "effective_cpus": 192, "alloc_cpus": 0, "real_memory": 64000, "alloc_memory": 0, "specialized_memory": 0, "threads": threads, "res_cores_per_gpu": 0, "gpu_spec": "",
            "gres": gres, "gres_used": "", "tres": "", "tres_used": "", "reason": "", "reason_set_by_user": "", "reason_changed_at": value(0), "address": name, "boot_time": value(NOW - 86400), "reservation": "", **more}  # fmt: skip


NODES = [node("n1", "big"), node("n2", "small"), node("n3", "cpu", ""), node("n4", "whole", "gpu:y:8")]


def cluster(
    jobs, nodes=None, partitions=PARTITIONS, select=("CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"), **conf
):
    """The files of a cluster's replies; CONF more of its slurm.conf."""
    meta = {"slurm": {"release": "26.05.6", "cluster": "made"}}
    config = {
        "slurm_conf": {"SelectTypeParameters": list(select), "PreemptType": "", "PreemptMode": [], **conf}
    }
    replies = {
        "jobs": {"jobs": jobs},
        "nodes": {"nodes": NODES if nodes is None else nodes},
        "config": config,
    }
    files = {
        f"slurm/{name}.json": json.dumps({"meta": meta, "errors": [], **data}, ensure_ascii=False)
        for name, data in replies.items()
    }
    return {**files, "slurm/partitions.txt": partitions}


def cases():
    out = []

    def add(
        name,
        replies,
        args=("gpu.prom",),
        env=None,
        site=None,
        etc=None,
        ages=(100, 100),
        bare=False,
        programs=None,
        **kw,
    ):
        """REPLIES: files, or a directory of recorded ones; ETC the files of /etc/slurm, written
        AGES seconds ago (slurm.conf, job_submit.lua)."""
        etc = {"slurm.conf": "", **(etc or {})}
        files = {
            **({"slurm": replies} if not isinstance(replies, dict) else replies),
            **{f"etc/slurm/{n}": t for n, t in etc.items() if t is not None},
        }
        if site is not None:
            files["site.json"] = site if isinstance(site, str) else json.dumps(site)

        def aged(top):
            for file, age in zip(("slurm.conf", "job_submit.lua"), ages):
                if (top / "etc/slurm" / file).exists():
                    os.utime(top / "etc/slurm" / file, (NOW - age + 0.5, NOW - age + 0.5))

        own = {"FIXTURES": "{dir}/slurm", "CLUSTER_TOOLS_SITE": "{dir}/site.json", **(env or {})}
        spec = {
            "mounts": {"/etc": "etc", "/run": "run"},
            "dirs": ["etc/slurm", "run"],
            "programs": {} if bare else programs or {"scontrol": SCONTROL, "sacctmgr": SACCTMGR},
        }
        out.append(
            Case(
                name,
                "metrics",
                args,
                own,
                world.files(spec, **files),
                fakes="",
                through=world.THROUGH,
                prepare=aged,
                **kw,
            )
        )

    busy, recorded = busy_cluster(), REPLIES / "slurm-26.05"
    for args in ((), ("-h",), ("a", "b"), ("--max-age", "1500", "gpu.prom"), ("--max-age", "0", "gpu.prom"), ("--max-age", "5m", "gpu.prom"), ("--max-age",), ("--max-age", "5"), ("gpu.prom", "--max-age", "5"), ("--max-age=5", "gpu.prom"), ("--max-age", "007", "gpu.prom"),
                 ("--max-age", "٣", "gpu.prom"), ("none/gpu.prom",), ("/proc/gpu.prom",)):  # fmt: skip
        add(f"arguments {args}", busy, args)
    policy = {"submit_policy": POLICY}
    for name, replies in {
        "busy": busy,
        "recorded": recorded,
        "drained": drained_cluster(),
        "several": scene("several", clusters),
    }.items():
        add(name, replies)
        whole = {f"slurm/{file.name}": file.read_bytes() for file in replies.glob("*.json")}
        add(f"{name}, by a policy", {**whole, "slurm/partitions.txt": PARTITIONS}, site=policy)
    for seed in range(50):
        made = scene(f"made-{seed}", made_up(seed))
        kinds = [p["name"] for p in json.loads((made / "partitions.json").read_text())["partitions"]]
        r = random.Random(seed)
        sizes = (
            "(null)",
            f"DefCpuPerGPU={r.randint(1, 16)}",
            f"DefCpuPerGPU=4,DefMemPerGPU={r.randint(1, 9)}000",
        )
        lines = "".join(f"PartitionName={k} JobDefaults={r.choice(sizes)} DefMemPerCPU=4320\n" for k in kinds)
        whole = {f"slurm/{file.name}": file.read_bytes() for file in made.glob("*.json")}
        add(
            f"made up {seed}", {**whole, "slurm/partitions.txt": lines}, site=r.choice((None, policy, policy))
        )
    failures(add, busy)
    node_cases(add)
    job_cases(add)
    over_the_cpus(add)
    off_default(add)
    # One that is no UTF-8 is a traceback, on what no site writes.
    for name, conf in {"NVML": "AutoDetect=nvml\nNodeName=gpu[1-4] Name=gpu File=/dev/nvidia[0-7]\n", "in other letters": "autodetect = NVML  # found\n", "files alone": "Name=gpu File=/dev/nvidia0\n", "nothing": "", "off": "AutoDetect=off\n", "a comment": "#AutoDetect=nvml\n", "off after": "AutoDetect=nvml\nAutoDetect=off\n",
                       "a node's own": "AutoDetect=nvml\nNodeName=gpu1 AutoDetect=off Name=gpu\n", "a node's own NVML": "AutoDetect=nvml\nNodeName=gpu1 AutoDetect=nvml Name=gpu\n", "within a word": "XAutoDetect=nvml\n", "after a dash": "x-AutoDetect=nvml\n", "no value": "AutoDetect=\n", "Korean": "가AutoDetect=nvml\n", "a node's name in a word": "xNodeName=a AutoDetect=nvml\n"}.items():  # fmt: skip
        add(f"a gres.conf of {name}", busy, etc={"gres.conf": conf})
    add(
        "the gres.conf SLURM_CONF names",
        {**cluster([job()]), "own/gres.conf": "AutoDetect=nvml"},
        env={"SLURM_CONF": "own/slurm.conf"},
    )
    add("a gres.conf that is a directory", busy, etc={"gres.conf/x": ""})
    add("another clock", busy, env={"JUDGE_NOW": str(NOW + 99999)})
    teams(add)
    undeclared(add, busy)
    return out


def failures(add, busy):
    add("Slurm fails", busy, env={"FAKE_FAIL": "slurm_load_jobs error: Unable to contact slurm controller"})
    add("Slurm is silent", busy, env={"FAKE_SLURM_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
    add("no Slurm client", busy, bare=True)
    broken = {
        "no JSON": {"jobs": "{not"},
        "no jobs": {"jobs": lambda d: d.update(jobs=[])},
        "no nodes": {"nodes": lambda d: d.update(nodes=[])},
        "a missing field": {"nodes": lambda d: d["nodes"][0].pop("state")},
        "an error": {"jobs": lambda d: d.update(errors=[{"description": "down"}])},
    }
    for name, edit in broken.items():
        why = "a node without its fields" if name == "a missing field" else ""
        add(
            f"replies with {name}",
            scene(f"metrics-{name.replace(' ', '-')}", edited(busy, **edit)),
            abrupt=why,
        )
    sites = {
        "no policy": {},
        "a policy of null": {"submit_policy": None},
        "a policy of nothing": {"submit_policy": {}},
        "a policy that is off": {"submit_policy": {"gpu_jobs_use_defaults": False}},
        "no JSON": "{",
        "for GPU jobs": {"submit_policy": {"gpu_jobs_use_defaults": True}},
        "for CPU jobs": {"submit_policy": {"cpu_jobs_use_default_memory": 1}},
    }
    for name, site in sites.items():
        add(
            f"a site of {name}",
            cluster(
                [
                    job(tres="cpu=9,mem=1G,gres/gpu=4,gres/gpu:x=4"),
                    job(2, partition="cpu", tres="cpu=4,mem=100G"),
                ]
            ),
            site=site,
        )
    add(
        "no partitions",
        {k: v for k, v in cluster([job()]).items() if "partitions" not in k},
        site={"submit_policy": POLICY},
        abrupt="a reply that is not there",
    )


def node_cases(add):
    """Why a node is out, and its states."""
    out_of = [("DOWN",), ("IDLE", "DRAIN"), ("MIXED", "DRAIN"), ("DOWN", "DRAIN"), ("ERROR",), ("FAIL",), ("UNKNOWN",), ("IDLE",), ("DOWN", "NOT_RESPONDING"), ("IDLE", "DRAIN", "REBOOT_REQUESTED"), ("DOWN", "REBOOT_ISSUED"), ("IDLE", "DRAIN", "MAINTENANCE"), ("IDLE", "MAINTENANCE"), ("DOWN", "POWERING_DOWN"),
              ("IDLE", "POWERED_DOWN"), ("DOWN", "POWERING_UP"), (), ("FUTURE",), ("idle", "drain"), ("ALLOCATED", "COMPLETING", "DRAIN")]  # fmt: skip
    add(
        "nodes of every state",
        cluster(
            [],
            [
                node(f"n{i}", "big", state=s, reason="NHC: x", reason_changed_at=value(NOW - i))
                for i, s in enumerate(out_of)
            ],
        ),
    )
    reasons = ("", "NHC: check_hw", "NHC", "NHCx", "Not responding", "Not responding [slurm@2026-12-01T00:00:00]", "Node unexpectedly rebooted", "reboot timed out", "batch job complete failure", "Kill task failed", "Prolog error", "Epilog error", "Duplicate jobid", "Low RealMemory (x)", "Low TmpDisk", "Low CPUs", "Low socket*core",
               "Low spirits", "gres/gpu count reported lower than configured (7 < 8)", "\ngres/gpu count reported lower", "gpu-diag: failed", "gpu-diag:", "disk replaced by 김 " * 9, 'a "quote" \\ and\nline', "by hand : Not responding", "x" * 79 + "가나", "nhc: small", None)  # fmt: skip
    for state in (("IDLE", "DRAIN"), ("DOWN",)):
        add(
            f"reasons of nodes that are {'+'.join(state)}",
            cluster(
                [],
                [
                    node(f"n{i}", "big", state=state, reason=reason, reason_changed_at=value(NOW - i))
                    for i, reason in enumerate(reasons)
                ],
            ),
        )
    add(
        "times of reasons",
        cluster(
            [],
            [
                node(f"n{i}", "big", state=("DOWN",), reason="x", reason_changed_at=at)
                for i, at in enumerate((value(5), UNSET, 7, None, value(0)))
            ],
        ),
    )
    add(
        "GRES of every form",
        cluster(
            [],
            [
                node(f"n{i}", "big", gres)
                for i, gres in enumerate(
                    (
                        "",
                        None,
                        "gpu:2",
                        "gpu:a:1,gpu:b:2(S:0-1)",
                        "shard:4",
                        "gpu:a:x",
                        "gpu:가:1",
                        "gpu:b:1,gpu:a:3",
                        "gpu:0",
                        "(null)",
                    )
                )
            ],
        ),
    )


def job_cases(add):
    """What jobs hold, wait for, and can never have."""
    held = [job(1, gres_detail=["gpu:a10:2(IDX:0-1)"]), job(2, nodes="n[2-3]", gres_detail=["gpu:a30:1(IDX:4)", "gpu:a30:1(IDX:0)"], array_job_id=value(9), array_task_id=value(3)), job(3, "COMPLETED", gres_detail=["gpu:a10:1(IDX:0)"], nodes="n1"), job(4, gres_detail=["gpu:2(IDX:0-1)"], user_name='a"b\\c', account="", qos=""),
            job(5, gres_detail=[]), job(6, nodes="n1,n2", gres_detail=["gpu:x:1(IDX:0)"]), job(7, gres_detail=["gpu:x:4(IDX:N/A)"]), job(8, job_state=["RUNNING", "COMPLETING"]), job(9, "SUSPENDED", gres_detail=["gpu:x:1(IDX:1)"], nodes="n1"), job(10, het_job_id=value(10), het_job_offset=value(0)), job(11, partition=None, account=None, qos=None)]  # fmt: skip
    add("jobs that hold", cluster(held))
    waits = [
        ("BadConstraints", 0),
        ("BadConstraints", 300),
        ("JobHeldUser", 0),
        ("Priority", 0),
        ("Resources", 5),
    ]
    waiting = [
        job(i, "PENDING", state_reason=reason, priority=value(priority))
        for i, (reason, priority) in enumerate(waits)
    ]
    waiting += [
        job(20, "PENDING", array_job_id=value(20), array_task_string="1-10%2"),
        job(
            21,
            "PENDING",
            array_job_id=value(21),
            array_task_string="1,5,9-12",
            state_reason="BadConstraints",
            priority=value(0),
        ),
        job(22, "PENDING", tres="cpu=4,mem=1G"),
        job(23, "PENDING", state_reason="BadConstraints", priority=value(0), submit_time=UNSET),
    ]
    add("jobs that wait", cluster(waiting))


def over_the_cpus(add):
    """Jobs without GPUs that wait for more CPUs than their partitions leave them on a node."""

    def partition(name, most=None, total=2, **more):
        blank = dict.fromkeys(slurm.FIELDS["partitions"], "")
        return {**blank, "name": name, "nodes": {"total": total}, "maximums": {} if most is None else {"cpus_per_node": value(most)}, **more}  # fmt: skip

    parts = [partition("small"), partition("small.cpu", 8), partition("big"), partition("big.cpu", 4), partition("big.cpu2", 28), partition("free"), partition("alone.cpu", 1)]  # fmt: skip
    asks = [("small", "cpu=12", 1, 12), ("small", "cpu=8", 1, 8), ("small,big", "cpu=12", 1, 12), ("small,big", "cpu=29", 1, 29), ("small,free", "cpu=12", 1, 12), ("small", "cpu=16", 16, 1), ("small", "cpu=17", 17, 1), ("small", "cpu=18", 2, 9),
            ("small", "cpu=12,gres/gpu=1", 1, 12), ("gone", "cpu=12", 1, 12), ("small.cpu", "cpu=12", 1, 12), ("", "cpu=12", 1, 12), ("alone.cpu", "cpu=12", 1, 12), ("small", "cpu=12", 1, 1)]  # fmt: skip
    for reason in ("PartitionCpuLimit", "PartitionConfig", "Resources"):
        waiting = [
            job(
                n,
                "PENDING",
                part,
                f"{tres},mem=1G",
                state_reason=reason,
                tasks=value(tasks),
                cpus_per_task=value(each),
            )
            for n, (part, tres, tasks, each) in enumerate(asks, 1)
        ]
        running = job(99, partition="small", tres="cpu=99,mem=1G", state_reason=reason)
        files = cluster([*waiting, running])
        files["slurm/partitions.json"] = json.dumps({"meta": {}, "errors": [], "partitions": parts})
        add(f"jobs over the CPUs of their partition, {reason}", files)
    lone = cluster([job(1, "PENDING", "small", "cpu=12,mem=1G", state_reason="PartitionConfig")])
    add("the partitions do not answer", lone, abrupt="a reply that is not there")


def off_default(add):
    """Each job against its partition's defaults."""
    halved = "cpu=96,mem=435G,node=1,gres/gpu=4,gres/gpu:{}=4"
    jobs = [job(1), job(2, tres="cpu=192,mem=1740G,gres/gpu=8,gres/gpu:x=8"), job(3, tres="cpu=64,mem=580G,gres/gpu=4,gres/gpu:x=4"), job(4, "PENDING", "big,small", "cpu=64,mem=580G,gres/gpu=4,gres/gpu:x=4"), job(5, partition="whole", tres="cpu=16,mem=128000M,gres/gpu=2,gres/gpu:y=2"), job(6, partition="cpu", tres="cpu=6,mem=25920M"),
            job(7, "PENDING", "cpu", "cpu=2,mem=8640M"), job(8, tres="cpu=90,mem=870G,gres/gpu=4,gres/gpu:x=4", tasks=value(5)), job(9, partition="whole", tres=halved.format("z")), job(10, "PENDING", "whole", halved.format("z")), job(11, tres="cpu=32,mem=290G,gres/gpu=4,gres/gpu:x=4"), job(12, tres="cpu=192,mem=870G,gres/gpu=8,gres/gpu:x=8"),
            job(13, partition="cpu", tres="cpu=4,mem=100G"), job(14, "PENDING", tres="cpu=16,mem=145G,gres/gpu=4,gres/gpu:x=4", cpus_per_tres="gpu:12"), job(15, "COMPLETED", tres="cpu=16,mem=145G,gres/gpu=4"), job(16, tres="cpu=16,mem=145G,gres/gpu=4", submit_time=value(NOW - 5000)), job(17, tres=""), job(18, partition="none", tres="cpu=4,mem=1G"),
            job(19, partition="", tres="cpu=4,mem=1G,gres/gpu=1"), job(20, "PENDING", "cpu", "cpu=3,mem=1.5G", array_job_id=value(20), array_task_string="1-3"), job(21, tres="cpu=95,mem=861.3G,gres/gpu=4,gres/gpu:x=4"), job(22, tres="cpu=97,mem=879G,gres/gpu=4,gres/gpu:x=4")]  # fmt: skip
    site = {"submit_policy": POLICY}
    of_the_cluster(add, site)
    of_the_node(add, site)
    # Two threads a core: the policy sizes a job at its submission, for any partition it is offered to.
    offers = ("big", "small", "whole", "big,small", "small,big", "big,cpu", "big,none", "big,small,whole", "")
    asked = ("cpu=192,mem=1740G", "cpu=128,mem=1160G", "cpu=120,mem=1160G", "cpu=192,mem=870G", "cpu=160,mem=1450G", "cpu=1,mem=9280M", "cpu=64,mem=512000M")  # fmt: skip
    offered = [
        job(100 * i + j, "PENDING", parts, f"{tres},gres/gpu=8", tasks=value(1 + j % 3))
        for i, parts in enumerate(offers)
        for j, tres in enumerate(asked)
    ]
    for name, select in {"whole cores": ("CR_ONE_TASK_PER_CORE",), "one thread": ("CR_CORE",)}.items():
        add(f"GPU jobs that wait, {name}", cluster(offered, select=select), site=site)
    # A waiting job whose CPUs come with its GPUs is counted at one CPU until it starts.
    waiting = [
        job(n, "PENDING", parts, f"cpu={cpus},mem={mem},node={nodes},gres/gpu={gpus}{kind}", cpus=value(cpus), cpus_per_tres=each,
            memory_per_cpu=per_cpu, node_count=value(nodes), tasks=value(tasks), cpus_per_task=value(per_task))
        for n, (parts, cpus, mem, nodes, gpus, kind, each, per_cpu, tasks, per_task) in enumerate((
            ("big", 1, "9280M", 1, 4, ",gres/gpu:x=4", "gpu:12", value(9280), 1, 1), ("big", 1, "9280M", 1, 4, "", "gres/gpu:12", value(9280), 1, 1),
            ("big", 1, "9280M", 1, 4, ",gres/gpu:x=4", "gpu:6", value(9280), 1, 1), ("big", 1, "4640M", 1, 4, "", "gpu:12", value(4640), 1, 1),
            ("big", 1, "9280M", 1, 4, "", "", value(9280), 1, 1), ("big", 1, "870G", 1, 4, "", "gpu:12", value(0), 1, 1), ("big", 1, "100G", 1, 4, "", "gpu:12", UNSET, 1, 1),
            ("big", 2, "18560M", 2, 8, "", "gpu:12", value(9280), 2, 1), ("big", 4, "37120M", 1, 4, "", "gpu:12", value(9280), 4, 1), ("big", 4, "37120M", 1, 4, "", "gpu:2", value(9280), 4, 24),
            ("big,small", 1, "9280M", 1, 4, "", "gpu:8", value(9280), 1, 1), ("small,big", 1, "9280M", 1, 4, "", "gpu:9", value(9280), 1, 1), ("whole", 1, "128000M", 1, 2, ",gres/gpu:y=2", "gpu:4", UNSET, 1, 1),
            ("cpu", 1, "4320M", 1, 0, "", "gpu:12", value(4320), 1, 1), ("big", 1, "9280M", 1, 4, "", "x:12", value(9280), 1, 1),
        ), 1)
    ]  # fmt: skip
    for name, select in {"whole cores": ("CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"), "one thread": ("CR_CORE_MEMORY",)}.items():  # fmt: skip
        add(f"GPU jobs whose CPUs come with the GPUs, {name}", cluster(waiting, select=select), site=site)
    one_right = job(1, "PENDING", "big,small", "cpu=128,mem=1160G,gres/gpu=8", tasks=value(1))
    add("a GPU job that waits, right in one of two", cluster([one_right]), site=site)
    for name, on in {"for GPU jobs": {"gpu_jobs_use_defaults": True}, "for CPU jobs": {"cpu_jobs_use_default_memory": True}}.items():  # fmt: skip
        add(f"GPU jobs that wait, a policy {name}", cluster(offered), site={"submit_policy": on})
    # A waiting job's memory halfway between two partitions' (4320 and 9280 MiB a CPU): the smaller.
    for offered in ("cpu,small", "small,cpu"):
        halfway = job(1, "PENDING", offered, "cpu=2,mem=13600M")
        add(f"as near to two defaults, {offered}", cluster([halfway]), site=site)
    for name, select in {
        "whole cores": ("CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"),
        "one thread": ("CR_CORE_MEMORY",),
    }.items():
        add(f"jobs off their default, {name}", cluster(jobs, select=select), site=site)
    for ages in ((10000, 10000), (10000, 100), (59, 10000), (60, 10000), (61, 10000), (10000, 10)):
        add(f"a policy written {ages} s ago", cluster(jobs), site=site, etc={"job_submit.lua": ""}, ages=ages)
    add("no policy written", cluster(jobs), site=site, etc={"slurm.conf": None})
    odd = "x\nPartitionName=\nPartitionName=big DefMemPerCPU=1 xDefMemPerCPU=7 DefMemPerCPU=9280\n  PartitionName=small MaxDefCpuPerGPU=3 DefCpuPerGPU=x\nName=PartitionName=cpu DefMemPerCPU=4320\nPartitionName=whole\n"
    add("odd partitions", cluster(jobs, partitions=odd), site=site)
    for seed in range(40):
        r = random.Random(seed)
        some = []
        for n in range(r.randint(1, 30)):
            gpus, cpus = r.choice((0, 1, 2, 4, 8)), r.choice((1, 2, 7, 8, 16, 24, 48, 96))
            kind = r.choice(("x", "y", "z"))
            tres = f"cpu={cpus},mem={r.choice((1, 4.22, 9, 58, 290, 435, 870))}G" + (
                f",gres/gpu={gpus}" + (f",gres/gpu:{kind}={gpus}" if r.random() < 0.8 else "") if gpus else ""
            )
            parts = r.sample(("big", "small", "whole", "cpu"), r.randint(1, 3))
            some.append(
                job(
                    n + 1,
                    r.choice(("RUNNING", "PENDING")),
                    ",".join(parts),
                    tres,
                    tasks=r.choice((value(1), value(3), UNSET)),
                )
            )
        add(f"made up off default {seed}", cluster(some), site=site)


def of_the_node(add, site):
    """Nodes with a DefCpuPerGPU and DefMemPerCPU of their own (roles/slurm's patch
    nodedefaults), which slurm.conf alone shows, and one without."""
    conf = """NodeName=DEFAULT DefMemPerCPU=4000
NodeName=n[1-2] DefCPUPerGPU=20
nodename=n3 \\
  defcpupergpu=16 DefMemPerCPU=3040 # DefMemPerCPU=1
NodeName=n4 DefCpuPerGPU=x DefMemPerCPU=0
"""
    nodes = [{**NODES[0], "name": f"n{i}", "partitions": ["p", "bare"]} for i in range(1, 5)]
    lines = "PartitionName=p JobDefaults=DefCpuPerGPU=16 DefMemPerCPU=2528\nPartitionName=bare JobDefaults=(null)\n"
    tres = ("cpu=40,mem=160000M,gres/gpu=2", "cpu=32,mem=97280M,gres/gpu=2", "cpu=32,mem=80896M,gres/gpu=2", "cpu=36,mem=128640M,gres/gpu=2",
            "cpu=4,mem=16000M", "cpu=4,mem=12160M", "cpu=4,mem=10112M", "cpu=3,mem=9G,gres/gpu=1")  # fmt: skip
    where = ("n1", "n3", "n4", "n[1,3]", "n[1-4]", "n9", "")
    held = [{"name": "n1", "cpus": {"count": 1}}, {"name": "n3", "cpus": {"count": 3}}]
    jobs = [
        job(
            n, state, partition, size, nodes=on, tasks=value(1), job_resources={"nodes": {"allocation": told}}
        )
        for n, (state, partition, size, on, told) in enumerate(
            itertools.product(("RUNNING", "PENDING"), ("p", "bare"), tres, where, ([], held)), 1
        )
    ]
    for name, select in {"whole cores": ("CR_ONE_TASK_PER_CORE",), "one thread": ("CR_CORE",)}.items():
        files = cluster(jobs, nodes, lines, select=select)
        add(f"nodes with sizes of their own, {name}", files, site=site, etc={"slurm.conf": conf})


def of_the_cluster(add, site):
    """The defaults slurm.conf sets for every partition, and a partition's own over them."""
    lines = """PartitionName=gpu Nodes=n1 JobDefaults=(null) DefMemPerNode=UNLIMITED MaxMemPerNode=UNLIMITED
PartitionName=gpu.cpu Nodes=n1 JobDefaults=DefCpuPerGPU=99 DefMemPerCPU=7 MaxMemPerNode=UNLIMITED
PartitionName=own Nodes=n1 JobDefaults=DefCpuPerGPU=4,DefMemPerGPU=9000 MaxMemPerNode=UNLIMITED
PartitionName=node Nodes=n1 JobDefaults=(null) DefMemPerNode=5000 MaxMemPerNode=UNLIMITED
PartitionName=nothing Nodes=n1 JobDefaults=DefCpuPerGPU=0 DefMemPerCPU=0 MaxMemPerNode=UNLIMITED
"""
    kinds = ("gpu", "own", "node", "nothing", "gpu.cpu", "gpu.cpu,gpu", "none")
    sizes = ("cpu=48,mem=48000M,gres/gpu=2", "cpu=24,mem=24000M,gres/gpu=2,gres/gpu:x=2", "cpu=16,mem=18000M,gres/gpu=2", "cpu=4,mem=2000M", "cpu=4,mem=4000M", "cpu=4,mem=5000M",
             "cpu=176,mem=900000M,gres/gpu=8,gres/gpu:a=4,gres/gpu:b=4", "cpu=176,mem=900000M,gres/gpu=8,gres/gpu:a=8")  # fmt: skip
    jobs = [
        job(100 * i + 2 * j + (state == "PENDING"), state, kind, size)
        for i, kind in enumerate(kinds)
        for j, size in enumerate(sizes)
        for state in ("RUNNING", "PENDING")
    ]
    nodes = [node("n1", "gpu", threads=2, partitions=["gpu", "gpu.cpu", "own", "node", "nothing"])]
    per_gpu = [{"type": ["DefCpuPerGPU"], "value": 12}]
    for name, conf in {
        "of its CPUs and GPUs": {"DefMemPerCPU": value(1000), "JobDefaults": per_gpu},
        "plain numbers": {"DefMemPerCPU": 1000, "JobDefaults": [{"type": ["DefCpuPerGPU"], "value": value(12)}]},
        "memory for each GPU": {"DefMemPerCPU": value(1000), "JobDefaults": [*per_gpu, {"type": ["DefMemPerGPU"], "value": 12000}]},
        "the last of two": {"JobDefaults": [{"type": ["DefCpuPerGPU", "DefMemPerGPU"], "value": 3}, {"type": ["DefCpuPerGPU"], "value": 12}]},
        "one unset": {"DefMemPerCPU": UNSET, "JobDefaults": [*per_gpu, {"type": ["DefCpuPerGPU"], "value": UNSET}]},
        "none": {"DefMemPerCPU": value(0), "JobDefaults": None},
    }.items():  # fmt: skip
        add(f"defaults of the cluster, {name}", cluster(jobs, nodes, lines, **conf), site=site)
    # Requeued, a job has a new submit time and the size it was first submitted with.
    again = [
        job(i, partition="cpu", tres="cpu=4,mem=100G", **more)
        for i, more in enumerate(({"restart_cnt": n} for n in (0, 1, 2, value(1), value(0), UNSET, None)), 1)
    ]
    add(
        "jobs that were requeued",
        cluster([*again, job(9, partition="cpu", tres="cpu=4,mem=100G")]),
        site=site,
    )


def undeclared(add, busy):
    """What the accounting database has and the site's files do not declare."""
    whole = {f"slurm/{file.name}": file.read_bytes() for file in busy.glob("*.json")}
    names = {"qos": "normal\nlow\nhigh\n", "account": "root\ncpu\ncpu\n gpu \nold\n", "cluster": "a\nb\n"}
    own = {"qos": ["low", "high"], "accounts": ["root", "cpu", "gpu"], "clusters": ["a", "b"]}
    for name, declared, more in (
        ("some", own, {}), ("nothing said", {}, {}), ("null", None, {}), ("all there", {**own, "qos": ["normal", "low", "high"], "accounts": ["root", "cpu", "gpu", "old", "new"]}, {}),
        ("no accounts said", {"qos": ["low"], "accounts": []}, {}), ("a database without any", own, {"qos": "", "account": "", "cluster": ""}),
        ("one that fails", own, {"account.fails": ""}), ("one that fails at first", own, {"qos.fails": ""}), ("a name with a quote", own, {"qos": 'a"b\\c\n'}),
    ):  # fmt: skip
        said = {f"slurm/{k if '.' in k else k + '.names'}": v for k, v in {**names, **more}.items()}
        for policy in ({}, {"submit_policy": POLICY}):
            files = {**whole, **said, "slurm/partitions.txt": PARTITIONS}
            add(
                f"undeclared: {name}{', by a policy' if policy else ''}",
                files,
                site={"accounting": declared, **policy},
            )


def teams(add):
    """Whose GPU quota each person's jobs count against."""
    names = "".join(f'case "$*" in *"--json show {k}"*) [ -e "$FIXTURES/{f}.json" ] || exit 1; exec cat "$FIXTURES/{f}.json";; esac\n' for k, f in (("assoc", "assoc"), ("qos", "qos")))  # fmt: skip
    of_teams = {"scontrol": SCONTROL, "sacctmgr": names + SACCTMGR}
    for seed in range(6):
        add(f"people of teams {seed}", team_cluster(seed), programs=of_teams)
    for name, file in (("associations", "assoc"), ("QoS", "qos")):
        files = {f"slurm/{f.name}": f.read_bytes() for f in team_cluster().glob("*.json") if f.stem != file}
        add(f"people of teams, no {name}", files, programs=of_teams)


BREAKS = [
    ("metrics", 'if a.get("user") and teams.of(a["user"])}', 'if a.get("user")}'),
    ("metrics", '"teams": ", ".join(teams.of(u))', '"teams": ",".join(teams.of(u))'),
    # A waiting job whose CPUs somebody set.
    ("slurm", "each = _own_cpus(job, nodes[\"nodes\"])\n        if each:", "each = []\n        if each:"),
    ("slurm", "[max(each, key=lambda want: (abs(1 - cpus / want), want))]", "each"),
    ("slurm", "return [gpus * per_gpu for per_gpu in each if per_gpu]", "return [gpus * per_gpu for per_gpu in each]"),
    ("slurm", "        if not holds:\n            cpus, memory = waiting_size(job, core, config)\n", ""),
    ("slurm", "return cpus, cpus * (num(job.get(\"memory_per_cpu\")) or 0) or mem_mib(tres.get(\"mem\"))", "return cpus, mem_mib(tres.get(\"mem\"))"),
    ("slurm", "return cpus, cpus * (num(job.get(\"memory_per_cpu\")) or 0) or mem_mib(tres.get(\"mem\"))", "return cpus, cpus * (num(job.get(\"memory_per_cpu\")) or 0)"),
    ("slurm", "    if not _per_gpu(job):\n        return int(", "    if False:\n        return int("),
    ("metrics", "for name in sorted(set(names) - set(declared.get(key) or names)):", "for name in sorted(set(names) - set(declared.get(key) or ())):"),
    ("metrics", '    except slurm.Error:\n        return ""\n', "    except slurm.Error:\n        pass\n"),
    ("metrics", "    if not declared:\n        return \"\"\n", ""),
    ("slurm", ' or bool(num(job.get("restart_cnt")))', ""),
    ("slurm", "or not (holds or core > 1):", "or not holds:"),
    ("slurm", "or not (holds or core > 1):", "or False:"),
    ("slurm", "(holds and len(named) > 1)", "len(named) > 1"),
    ("slurm", "return min(found, key=lambda off: sum(abs(1 - share) for share in off.values()), default={})", "return found[0]"),
    ("slurm", "sum(abs(1 - share) for share in off.values())", "sum(off.values())"),
    ("slurm", "            if not off:\n                return {}\n", "            if not off:\n                continue\n"),
    ("slurm", "return [] if gpus % len(hosts) else", "return"),
    ("slurm", "if all(d == each[0] for d in each):", "if True:"),
    ("slurm", 'return own_sizes(data) if kind == "nodes" else data', "return data"),
    ("slurm", "default = {**default, **fields}", "default = {}"),
    ("slurm", 'line.split("#")[0].split()', "line.split()"),
    ("slurm", 'return judged or over_cpu_limit(job, partitions)', "return judged"),
    ("slurm", "all(p and cpus_over(job, p) for p in named)", "any(p and cpus_over(job, p) for p in named)"),
    ("slurm", 'if on_one <= t["per_node"] and cpus <= t["per_node"] * (t["total"] or 1)', 'if on_one <= t["per_node"]'),
    ("slurm", 'on_one = cpus if (num(job.get("tasks")) or 1) <= 1 else', "on_one = 0 if False else"),
    ("vocab", '{"PartitionCpuLimit", "PartitionConfig"}', '{"PartitionCpuLimit"}'),
    ("metrics", "if slurm.job_unrunnable(job, partitions):", "if slurm.job_unrunnable(job):"),
    ("metrics", 'slurm.load("partitions")["partitions"] if over else ()', 'slurm.load("partitions")["partitions"]'),
    ("slurm", 'or sum(k.startswith("gres/gpu:") for k in tres) > 1:', "or False:"),
    ("slurm", 'out["DefMemPerCPU"] = num(conf.get("DefMemPerCPU"))', "pass"),
    ("slurm", 'for item in conf.get("JobDefaults") or []:', "for item in []:"),
    ("slurm", 'if any(k.startswith("DefMemPer") for k in own):', "if False:"),
    ("slurm", "DefMemPerGPU|DefMemPerNode)=", "DefMemPerGPU)="),
    ("slurm", "return {**{k: v for k, v in out.items() if v}, **own}", "return {**own, **{k: v for k, v in out.items() if v}}"),
    ("slurm", 'return ",".join(dict.fromkeys(renamed.get(n, n) for n in names))', 'return ",".join(renamed.get(n, n) for n in names)'),
    ("slurm", 'j["partition"] = own_partition(j["partition"], renamed)', 'j["partition"] = j["partition"] or ""'),
    ("slurm", "(abs(got - w), w)", "(abs(got - w), -w)"),
    ("metrics", "if flags & PLANNED:", "if flags & PLANNED and not down:"),
    ("metrics", 'reason.startswith("gpu-diag: ")', 'reason.startswith("gpu-diag")'),
    ("metrics", 'r"NHC\\b|Not', 'r"NHC|Not'),
    ("metrics", "REASON_LENGTH = 80", "REASON_LENGTH = 79"),
    ("metrics", "MAX_AGE = 300", "MAX_AGE = 301"),
    ("metrics", 'found = kind[1].lower() == "nvml"', "found = True"),
    ("metrics", 'if kind and re.search(r"(?i)\\bNodeName\\s*=", line):', "if False:"),
    ("metrics", 'for name in ("slurm.conf", "job_submit.lua"):', 'for name in ("slurm.conf",):'),
    ("slurm", '(num(job.get("submit_time")) or 0) < since', '(num(job.get("submit_time")) or 0) <= since + 1'),
    ("metrics", 'sorted(slurm.node_gpus(node.get("gres")).items())', 'slurm.node_gpus(node.get("gres")).items()'),
    ("metrics", "sum(w[1] for w in waiting)", "sum(w[1] for w in waiting[:1])"),
    ("metrics", '"cpu_jobs": bool(policy.get("cpu_jobs_use_default_memory"))', '"cpu_jobs": True'),
    ("metrics", 'if not vocab.job_holds(job["job_state"]):', 'if "RUNNING" not in job["job_state"]:'),
    ("metrics", '"earlier" if', '"current" if'),
    ("metrics", '"policy": of', '"policy": what'),
    ("slurm", "abs(got - near) <= near * 0.01", "abs(got - near) <= near * 0.02"),
    ("slurm", "want - spare < cpus <= want", "cpus == want"),
]  # fmt: skip
