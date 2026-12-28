"""Tests for cluster_tools.metrics: GPU allocation as node_exporter textfile metrics."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from common import HERE, load, run_tool
from cluster_tools import metrics, slurm_backup


def value(n):
    return {"set": True, "infinite": False, "number": n}


def running(job_id, user, nodes, gres_detail, state="RUNNING", **extra):
    return {"job_id": job_id, "user_name": user, "account": "acct1", "partition": "a10-1", "qos": "normal",
            "job_state": [state],
            "nodes": nodes, "gres_detail": gres_detail, "array_job_id": value(0),
            "array_task_id": {"set": False}, "array_task_string": "", **extra}  # fmt: skip


class Undeclared(unittest.TestCase):
    def test_what_no_file_of_the_site_declares_is_named(self):
        """Slurm's own QoS came back at a restart and people were shown it (2026-12-26)."""
        have = {"qos": "normal\nlow\nhigh\n", "account": "root\ncpu\ncpu\nold\n", "cluster": "c\n"}
        declared = {"qos": ["low", "high"], "accounts": ["root", "cpu"], "clusters": ["c", "d"]}
        text = metrics.undeclared(declared, run=lambda *cmd: have[cmd[3]])
        self.assertEqual(
            [line for line in text.splitlines() if line[0] != "#"],
            ['slurm_accounting_undeclared{kind="qos",name="normal"} 1',
             'slurm_accounting_undeclared{kind="account",name="old"} 1'],
        )  # fmt: skip

    def test_a_database_that_does_not_answer_costs_no_other_metric(self):
        def down(*_cmd):
            raise metrics.slurm.Failed("sacctmgr: no")

        self.assertEqual(metrics.undeclared({"qos": ["low"]}, run=down), "")
        self.assertEqual(metrics.undeclared({}), "", "no file declares any")


class TextfileTests(unittest.TestCase):
    def test_one_series_per_allocated_gpu_and_per_node_type(self):
        jobs = {"jobs": [
            running(1, "alice", "gpu1", ["gpu:a10:2(IDX:0-1)"]),
            running(2, "bob", "gpu[2-3]", ["gpu:a30:1(IDX:4)", "gpu:a30:1(IDX:0)"], array_job_id=value(9),
                    array_task_id=value(3)),
            running(3, "carol", "gpu4", ["gpu:a10:1(IDX:0)"], state="COMPLETED"),
            *load("jobs")["jobs"],  # pending: they hold nothing
        ]}  # fmt: skip
        text = metrics.textfile(jobs, load("nodes"))
        allocated = [line for line in text.splitlines() if line.startswith("slurm_gpu_allocated{")]
        self.assertEqual(len(allocated), 4)
        self.assertIn('slurm_gpu_allocated{node="gpu1",gpu="1",gpu_type="a10",user="alice",account="acct1",'
                      'partition="a10-1",qos="normal",job_id="1"} 1', text)  # fmt: skip
        self.assertIn('node="gpu3",gpu="0",gpu_type="a30",user="bob"', text)
        self.assertIn('job_id="9_3"', text)
        self.assertNotIn("carol", text)
        self.assertIn('slurm_gpu_configured{node="gpu4",gpu_type="a30"} 7', text)
        self.assertIn("# TYPE slurm_gpu_allocated gauge", text)

    # Slurm numbers a node's GPUs by NVML only where it finds them through it, everywhere.
    def test_the_gpu_order_is_nvmls_only_with_autodetect_for_every_node(self):
        files = "NodeName=gpu[1-4] Name=gpu File=/dev/nvidia[0-7]\n"
        for text, want in (
            ("AutoDetect=nvml\n" + files, 1),
            ("autodetect = NVML  # found\n", 1),
            (files, 0),
            ("", 0),
            ("AutoDetect=off\n", 0),
            ("#AutoDetect=nvml\n" + files, 0),
            ("AutoDetect=nvml\nNodeName=gpu1 AutoDetect=off Name=gpu File=/dev/nvidia0\n", 0),
        ):
            got = metrics.textfile({"jobs": []}, load("nodes"), gres_conf=text)
            self.assertIn(f'slurm_gpu_nvml_order{{node="gpu4"}} {want}', got, text)

    def test_no_name_is_one_slurmctld_serves(self):
        # slurmctld serves its own metrics (MetricsType=metrics/openmetrics), scraped too:
        # a name both write adds up twice in every sum. slurm_node_gpus did, and the GPU
        # dashboards counted every GPU twice. The served names come from the pinned
        # release's source (scripts/deepops/slurm_names.py), so a Slurm bump that takes
        # one of these names fails here.
        served = {m for names in json.loads((HERE / "slurm-names.json").read_text())["metrics"].values()
                  for m in names}  # fmt: skip
        text = metrics.textfile({"jobs": [running(1, "alice", "gpu1", ["gpu:a10:1(IDX:0)"])]}, load("nodes"))
        written = set(re.findall(r"^# TYPE (\S+) ", text, re.M))
        self.assertGreaterEqual(len(written), 6)
        self.assertEqual(sorted(written & served), [])
        self.assertEqual([m for m in served if m.startswith(slurm_backup.PREFIX)], [], "slurm_backup's names")

    def test_the_file_says_when_it_was_read(self):
        # The stale alerts read this, so they hold whatever the file is called.
        text = metrics.textfile({"jobs": []}, {"nodes": []}, now=1234.9)
        self.assertIn("slurm_metrics_updated_timestamp_seconds{} 1234\n", text)

    def test_no_label_the_scrape_attaches_itself(self):
        # A scraped label named like a target label is renamed exported_*.
        text = metrics.textfile({"jobs": [running(1, "u", "gpu1", ["gpu:a10:1(IDX:0)"])]}, load("nodes"))
        names = set(re.findall(r'[{,]([a-z_]+)="', text))
        self.assertTrue(names)
        self.assertEqual(names & {"job", "instance", "host"}, set())

    def test_label_values_are_escaped(self):
        text = metrics.textfile({"jobs": [running(1, 'a"b\\c', "gpu1", ["gpu:a10:1(IDX:0)"])]}, {"nodes": []})
        self.assertIn('user="a\\"b\\\\c"', text)

    def test_each_gpu_carries_its_own_type_and_joins_its_node(self):
        jobs = {"jobs": [running(1, "u", "gpu[1-2]", ["gpu:a10:1(IDX:0)", "gpu:a30:1(IDX:3)"]),
                         running(2, "u", "gpu3", ["gpu:2(IDX:0-1)"])]}  # fmt: skip
        nodes = {"nodes": [{"name": "gpu3", "gres": "gpu:2", "state": ["IDLE"]}]}
        text = metrics.textfile(jobs, nodes)
        self.assertIn('node="gpu1",gpu="0",gpu_type="a10"', text)
        self.assertIn('node="gpu2",gpu="3",gpu_type="a30"', text)
        # Untyped: the same empty type on the allocation and the node, so the two join.
        self.assertIn('node="gpu3",gpu="1",gpu_type=""', text)
        self.assertIn('slurm_gpu_configured{node="gpu3",gpu_type=""} 2', text)

    def test_node_state_drain_and_schedulable(self):
        nodes = {"nodes": [{"name": "gpu1", "gres": "gpu:a10:4", "state": ["MIXED", "DRAIN"]},
                           {"name": "gpu2", "gres": "gpu:a10:4", "state": ["IDLE"]},
                           {"name": "gpu3", "gres": "", "state": ["DOWN", "NOT_RESPONDING"]}]}  # fmt: skip
        text = metrics.textfile({"jobs": []}, nodes)
        for line in ('slurm_node_state{node="gpu1",state="mixed"} 1', 'slurm_node_drain{node="gpu1"} 1',
                     'slurm_node_schedulable{node="gpu1"} 0', 'slurm_node_state{node="gpu2",state="idle"} 1',
                     'slurm_node_drain{node="gpu2"} 0', 'slurm_node_schedulable{node="gpu2"} 1',
                     'slurm_node_state{node="gpu3",state="down"} 1', 'slurm_node_schedulable{node="gpu3"} 0'):  # fmt: skip
            self.assertIn(line, text)
        # One series per node and metric: no reason text, so no unbounded labels.
        self.assertEqual(len(re.findall(r"^slurm_node_state\{", text, re.M)), 3)

    def test_a_node_out_of_service_says_since_when_why_and_whose_doing(self):
        since = {"set": True, "infinite": False, "number": 1000}
        cases = {
            "a": (["MIXED", "DRAIN"], "Epilog error", "fault"),
            "b": (["IDLE", "DRAIN"], "NHC: check_fs_mount: /x not mounted", "fault"),
            "c": (["DOWN", "NOT_RESPONDING"], "Not responding", "down"),
            "d": (["MIXED", "DRAIN", "REBOOT_REQUESTED"], "rolling-updates 2026-12", "planned"),
            "e": (["IDLE", "DRAIN", "MAINTENANCE", "RESERVED"], "x", "planned"),
            "f": (["IDLE", "DRAIN"], "gpu-diag: memory", "diag"),
            "g": (["IDLE", "DRAIN"], "fan " + "x" * 200, "hand"),
            "h": (["IDLE", "MAINTENANCE", "RESERVED"], "", None),
            "i": (["MIXED"], "an old reason", None),
        }
        nodes = [{"name": n, "gres": "", "state": s, "reason": r, "reason_changed_at": since}
                 for n, (s, r, _) in cases.items()]  # fmt: skip
        text = metrics.textfile({"jobs": []}, {"nodes": nodes})
        got = dict(
            re.findall(
                r'^slurm_node_out_since_seconds\{node="(\w)",kind="(\w+)",reason="[^"]{1,80}"\} 1000$',
                text,
                re.M,
            )
        )
        self.assertEqual(got, {n: kind for n, (_, _, kind) in cases.items() if kind})

    def test_a_job_slurm_judged_never_to_run_says_since_when(self):
        """BadConstraints at priority 0 is Slurm's "non-runnable" (job_scheduler.c); the
        same reason at another priority is one partition's passing try, and a held job
        or one with another reason is no such job."""

        def pending(job_id, reason, priority):
            return running(job_id, "dave", "", [], state="PENDING", state_reason=reason, priority=value(priority),
                           submit_time=value(1700000000))  # fmt: skip

        jobs = {"jobs": [pending(5, "BadConstraints", 0), pending(6, "BadConstraints", 300), pending(7, "JobHeldUser", 0),
                         pending(8, "Priority", 0), running(9, "erin", "gpu1", ["gpu:a10:1(IDX:0)"], state_reason="None",
                                                            priority=value(0))]}  # fmt: skip
        text = metrics.textfile(jobs, {"nodes": []})
        got = [line for line in text.splitlines() if line.startswith("slurm_job_unrunnable{")]
        self.assertEqual(got, ['slurm_job_unrunnable{user="dave",account="acct1",partition="a10-1",qos="normal",'
                               'job_id="5"} 1700000000'])  # fmt: skip
        self.assertIn("# TYPE slurm_job_unrunnable gauge", text)


class OffDefault(unittest.TestCase):
    """slurm_job_off_default: what a job holds against what its partition's defaults bring,
    on nodes of two threads a core whose tasks take whole ones, then of one."""

    TEXT = (
        "PartitionName=big Nodes=n1 TotalNodes=1 JobDefaults=DefCpuPerGPU=12 DefMemPerCPU=9280 MaxMemPerNode=UNLIMITED\n"
        "PartitionName=small Nodes=n2 TotalNodes=1 JobDefaults=DefCpuPerGPU=8 DefMemPerCPU=9280 MaxMemPerNode=UNLIMITED\n"
        "PartitionName=whole Nodes=n4 TotalNodes=1 JobDefaults=DefCpuPerGPU=4,DefMemPerGPU=64000 MaxMemPerNode=UNLIMITED\n"
        "PartitionName=cpu Nodes=n3 TotalNodes=1 JobDefaults=(null) DefMemPerCPU=4320 MaxMemPerNode=UNLIMITED\n"
    )
    POLICY = {"gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True}
    CORES = {"slurm_conf": {"SelectTypeParameters": ["CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"]}}

    def job(self, partition, tres, state="RUNNING", **extra):
        return {"job_id": 1, "user_name": "alice", "account": "a", "partition": partition, "qos": "q",
                "job_state": [state], "tres_alloc_str": tres if state == "RUNNING" else "", "tres_req_str": tres,
                "tasks": value(1), "cpus_per_tres": "", "submit_time": value(100), "array_job_id": value(0),
                "array_task_id": {"set": False}, "array_task_string": "", **extra}  # fmt: skip

    def shares(self, *job, threads=2, config=None, policy=None, since=0, policy_of="current", **extra):
        nodes = {"nodes": [{"name": f"n{i}", "partitions": [p], "gres": g, "threads": threads} for i, (p, g) in
                           enumerate((("big", "gpu:x:8"), ("small", "gpu:x:8"), ("whole", "gpu:y:8"), ("cpu", "")), 1)]}  # fmt: skip
        text = metrics.off_default({"jobs": [self.job(*job, **extra)]}, nodes, self.TEXT, config or self.CORES,
                                   self.POLICY if policy is None else policy, since)  # fmt: skip
        return {
            what: float(n)
            for what, n in re.findall(
                rf'^slurm_job_off_default\{{.*what="(\w+)",policy="{policy_of}"\}} (\S+)$', text, re.M
            )
        }

    def test_a_job_with_its_whole_share_has_no_series(self):
        for job in (("big", "cpu=96,mem=870G,node=1,gres/gpu=4,gres/gpu:x=4"),
                    ("big", "cpu=192,mem=1740G,node=1,gres/gpu=8,gres/gpu:x=8"),
                    ("small", "cpu=64,mem=580G,node=1,gres/gpu=4,gres/gpu:x=4"),
                    ("whole", "cpu=16,mem=128000M,node=1,gres/gpu=2,gres/gpu:y=2"),
                    ("cpu", "cpu=6,mem=25920M,node=1,billing=6"),
                    ("cpu", "cpu=2,mem=8640M,node=1,billing=2", "PENDING")):  # fmt: skip
            with self.subTest(job=job):
                self.assertEqual(self.shares(*job), {})
        # Three tasks of whole cores leave some of 96 CPUs, with all the memory.
        self.assertEqual(
            self.shares("big", "cpu=90,mem=870G,node=1,gres/gpu=4,gres/gpu:x=4", tasks=value(5)), {}
        )

    def test_the_faults_of_december_are_seen(self):
        for job, share in (
            (("whole", "cpu=96,mem=435G,node=1,gres/gpu=4,gres/gpu:z=4"), {"cpu": 3.0, "memory": 1.74}),
            (("big", "cpu=48,mem=435G,node=1,gres/gpu=4,gres/gpu:x=4"), {"cpu": 0.5, "memory": 0.5}),
            (("big", "cpu=192,mem=870G,node=1,gres/gpu=8,gres/gpu:x=8"), {"memory": 0.5}),
        ):
            with self.subTest(job=job):
                self.assertEqual(self.shares(*job), share)

    def test_a_gpu_job_is_judged_by_its_own_partition_alone(self):
        """2026-12-26: a job offered to both partitions of its type held the least of them in
        either (8 CPUs a GPU where the partition gives 12), and passed for right."""
        least = "cpu=64,mem=580G,node=1,gres/gpu=4,gres/gpu:x=4"
        self.assertEqual(self.shares("small", least), {})
        self.assertEqual(self.shares("big", least), {"cpu": 0.667, "memory": 0.667})
        plain = {"slurm_conf": {"SelectTypeParameters": ["CR_CORE_MEMORY"]}}
        for cpus, share in (
            (48, {}),
            (47, {"cpu": 0.979, "memory": 0.979}),
            (32, {"cpu": 0.667, "memory": 0.667}),
        ):
            job = ("big", f"cpu={cpus},mem={cpus * 9280}M,node=1,gres/gpu=4,gres/gpu:x=4")
            self.assertEqual(self.shares(*job, threads=1, config=plain, tasks=value(3)), share, cpus)
        self.assertEqual(self.shares("cpu", "cpu=4,mem=100G,node=1,billing=4"), {"memory": 5.926})

    def test_a_gpu_job_that_waits_is_judged_where_it_is_sized_at_submission(self):
        """Two threads a core: the policy works its share out once, and a wrong one was said only
        when the job had started, too late to mend. By any partition it is offered to. One
        thread: Slurm gives it its CPUs when it starts."""
        whole, least = "cpu=192,mem=1740G,node=1,gres/gpu=8", "cpu=128,mem=1160G,node=1,gres/gpu=8"
        for partitions, tres, share in (
            ("big", whole, {}),
            ("big", least, {"cpu": 0.667, "memory": 0.667}),
            ("big,small", least, {}),
            ("big,small", "cpu=120,mem=1160G,node=1,gres/gpu=8", {"cpu": 0.938}),
            ("big", "cpu=192,mem=870G,node=1,gres/gpu=8", {"memory": 0.5}),
        ):
            with self.subTest(partitions=partitions, tres=tres):
                self.assertEqual(self.shares(partitions, tres, "PENDING"), share)
        plain = {"slurm_conf": {"SelectTypeParameters": ["CR_CORE_MEMORY"]}}
        self.assertEqual(
            self.shares("big", "cpu=1,mem=9280M,node=1,gres/gpu=4", "PENDING", threads=1, config=plain), {}
        )

    def test_a_waiting_job_is_judged_by_what_it_will_hold(self):
        """2026-12-26 to 28: four jobs that waited were "1 % of the default". Their CPUs come with
        their GPUs, and Slurm counts such a job at one CPU until it starts, after a preemption
        too; each time one ran it had its 96. The first is Slurm's own reply."""
        asked = "cpu=1,mem=9280M,node=1,billing=96,gres/gpu=4,gres/gpu:x=4"
        more = {"cpus": value(1), "cpus_per_task": value(1), "memory_per_cpu": value(9280)}
        self.assertEqual(self.shares("big", asked, "PENDING", cpus_per_tres="gpu:12", **more), {})
        self.assertEqual(self.shares("big", asked, "PENDING", cpus_per_tres="gres/gpu:12", **more), {})
        self.assertEqual(
            self.shares("big", asked, "PENDING", cpus_per_tres="gpu:6", **more), {"cpu": 0.5, "memory": 0.5}
        )
        half = {**more, "memory_per_cpu": value(4640)}
        self.assertEqual(
            self.shares("big", asked, "PENDING", cpus_per_tres="gpu:12", **half), {"memory": 0.5}
        )
        self.assertEqual(
            self.shares("big", asked, "PENDING", **more),
            {"cpu": 0.01, "memory": 0.01},
            "nothing brings it more",
        )
        # Memory for the node: what it asks is what it will hold.
        of_node = {**more, "memory_per_cpu": value(0)}
        whole = asked.replace("9280M", "870G")
        self.assertEqual(self.shares("big", whole, "PENDING", cpus_per_tres="gpu:12", **of_node), {})
        # Over two nodes, and one that runs: what it has.
        two = "cpu=2,mem=18560M,node=2,gres/gpu=8,gres/gpu:x=8"
        self.assertEqual(
            self.shares(
                "big",
                two,
                "PENDING",
                cpus_per_tres="gpu:12",
                **{**more, "cpus": value(2), "node_count": value(2), "tasks": value(2)},
            ),
            {},
        )
        self.assertEqual(
            self.shares("big", asked, cpus_per_tres="gpu:12", **more), {"cpu": 0.01, "memory": 0.01}
        )

    def test_one_thread_a_core_counts_cpus(self):
        plain = {"slurm_conf": {"SelectTypeParameters": ["CR_CORE_MEMORY"]}}
        job = ("big", "cpu=48,mem=435G,node=1,gres/gpu=4,gres/gpu:x=4")
        self.assertEqual(self.shares(*job, threads=1, config=plain), {})
        self.assertEqual(self.shares(*job, threads=1), {})

    def test_what_cannot_be_judged_is_left_out(self):
        halved = "cpu=16,mem=145G,node=1,gres/gpu=4,gres/gpu:x=4"
        self.assertNotEqual(self.shares("big", halved), {})
        self.assertEqual(self.shares("big", halved, "COMPLETED"), {})
        # From before the policy of today: no fault of this one, but seen until it ends. A node
        # looked half used on 2026-12-26 and nothing named the job.
        self.assertEqual(self.shares("big", halved, since=101), {})
        self.assertEqual(
            self.shares("big", halved, since=101, policy_of="earlier"), self.shares("big", halved)
        )
        self.assertEqual(self.shares("big", halved, policy={"cpu_jobs_use_default_memory": True}), {})
        # Requeued (preempted, say), it has a new submit time and its old size.
        again = {"submit_time": value(200), "restart_cnt": 1}
        self.assertEqual(self.shares("big", halved, since=101, **again), {})
        self.assertNotEqual(self.shares("big", halved, since=101, policy_of="earlier", **again), {})


class WriteTests(unittest.TestCase):
    def test_command_writes_and_keeps_the_old_file_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "slurm_gpu.prom"
            r = run_tool("metrics", str(path))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("slurm_gpu_configured{", path.read_text())
            path.write_text("previous\n")
            r = run_tool("metrics", str(path), env={"FAKE_FAIL": "slurm_load_jobs error: down"})
            self.assertEqual(r.returncode, 3)
            self.assertEqual(path.read_text(), "previous\n")
            self.assertEqual(run_tool("metrics").returncode, 2)

    def test_the_file_says_how_old_it_may_grow(self):
        # The alerts compared the data's age with a fixed 300 s: a 5-minute timer turned
        # GpuBusyWithoutJob off between runs, a 10-minute one kept the data stale forever.
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "slurm_gpu.prom"
            self.assertEqual(run_tool("metrics", "--max-age", "1500", str(path)).returncode, 0)
            self.assertIn("\nslurm_metrics_max_age_seconds{} 1500\n", path.read_text())
            self.assertEqual(run_tool("metrics", str(path)).returncode, 0)
            self.assertIn("\nslurm_metrics_max_age_seconds{} 300\n", path.read_text())
            for bad in (["--max-age"], ["--max-age", "0", str(path)], ["--max-age", "5m", str(path)]):
                self.assertEqual(run_tool("metrics", *bad).returncode, 2, bad)

    def test_the_role_publishes_its_intervals_age(self):
        sys.path.insert(0, str(HERE.parent / "lib"))
        from ansible_yaml import render

        role = HERE.parents[1] / "roles/slurm_metrics"
        unit = (role / "templates/slurm-gpu-metrics.service.j2").read_text()
        self.assertIn("--max-age {{ _slurm_metrics_max_age }}", unit)
        vars_ = yaml.safe_load((role / "vars/main.yml").read_text())
        for interval, age in (("60s", 300), ("10", 300), ("2min", 600), ("5 min", 1500), ("10m", 3000)):
            values = {**vars_, "slurm_metrics_interval": interval}
            self.assertEqual(int(render(vars_["_slurm_metrics_max_age"], values)), age, interval)

    def test_a_file_error_is_not_blamed_on_slurm(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "no-dir" / "slurm_gpu.prom")
            r = run_tool("metrics", path)
            self.assertEqual(
                (r.returncode, r.stderr.strip()), (3, f"metrics: {path}: No such file or directory")
            )


if __name__ == "__main__":
    unittest.main()
