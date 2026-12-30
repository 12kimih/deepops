"""Tests for sq (cluster_tools.sq) on a busy-cluster scenario built over
the real Slurm 25.11 fixture (see scenario.py). The cases follow the shell version's
regression tests, then the behaviour the Python version adds."""

import io
import json
import re
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import scenario
from cluster_tools import render, site, sq as sq_tool, vocab
from common import run_tool

TMP = tempfile.TemporaryDirectory()
SCENE = Path(TMP.name)
scenario.write(SCENE)
ANSI = re.compile(r"\033\[[0-9;]*m")
TYPOGRAPHIC = re.compile("[–—·…]| -- ")


def sq(*args, env=None, **kw):
    return run_tool("sq", *args, env={"FIXTURES": str(SCENE), "USER": "user1", **(env or {})}, **kw)


def out(*args, env=None, **kw):
    r = sq(*args, env=env, **kw)
    assert r.returncode == 0, r.stderr
    return r.stdout


def model(*args, env=None):
    return json.loads(out("--json", *args, env=env))


def row(data, kind, name):
    return next(r for r in data["resources"] if r["kind"] == kind and r["name"] == name)


class ClosedPools(unittest.TestCase):
    """A pool closed to work shows its state, whether it holds one partition or several
    (a pool of several once showed none while every partition in it was INACTIVE)."""

    def test_every_partition_inactive_reads_down_at_every_level(self):
        own = tempfile.TemporaryDirectory()
        self.addCleanup(own.cleanup)
        scene = Path(own.name) / "scene"
        shutil.copytree(SCENE, scene)
        path = scene / "partitions.json"
        data = json.loads(path.read_text())
        for p in data["partitions"]:
            p["partition"]["state"] = ["INACTIVE"]
        path.write_text(json.dumps(data))
        r = run_tool("sq", "--json", env={"FIXTURES": str(scene), "USER": "user1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        pools = [x for x in json.loads(r.stdout)["resources"] if x["kind"] in ("cluster", "family", "part")]
        self.assertTrue(pools)
        self.assertEqual(
            {x["class"] for x in pools}, {"down"}, [(x["kind"], x["name"], x["class"]) for x in pools]
        )


class ListedPools(unittest.TestCase):
    """The pools are the partitions sinfo lists the reader: a hidden one, or one whose
    AllowGroups names none of the reader's groups, only with -a or when -p names it. Its
    jobs still count on the nodes."""

    def test_closed_partitions_make_no_pool(self):
        hidden = {"name": "admins", "flags": ["HIDDEN"], "groups": {"allowed": ""}}
        theirs = {"name": "urgent", "flags": [], "groups": {"allowed": "lab1,lab2"}}
        everyone = {"name": "open", "flags": [], "groups": {"allowed": ""}}
        self.assertTrue(sq_tool._closed(hidden, {"lab1"}))
        self.assertTrue(sq_tool._closed(theirs, {"other"}))
        self.assertFalse(sq_tool._closed(theirs, {"lab2"}))
        self.assertFalse(sq_tool._closed(everyone, set()))
        self.assertFalse(sq_tool._closed({**theirs, "groups": {"allowed": "ALL"}}, set()))

    def test_every_partition_with_all(self):
        self.assertIsNone(sq_tool.reader_groups(True))


class FigureTests(unittest.TestCase):
    """What the shell version's TSV checks asserted, from the JSON model."""

    @classmethod
    def setUpClass(cls):
        cls.m = model()

    def test_cluster_figures_come_from_the_nodes(self):
        c = self.m["resources"][0]
        self.assertEqual(
            (c["kind"], c["cpu_used"], c["gres_used"]), ("cluster", 40 + 92 + 20 + 48, 4 + 8 + 2 + 3)
        )
        self.assertEqual(c["used_from"], "nodes")

    def test_free_skips_drain_and_down(self):
        c = self.m["resources"][0]
        # gpu1 4, gpu3 8, gpu5 8, gpu6 5, gpu8 4 open; gpu2 full; gpu4 drain, gpu7 down.
        self.assertEqual(c["free_gres"], 4 + 8 + 8 + 5 + 4)
        self.assertEqual(c["off"], 2)

    def test_node_classes(self):
        self.assertEqual(row(self.m, "node", "gpu5")["class"], "idle")
        self.assertEqual(row(self.m, "node", "gpu4")["class"], "drain")
        self.assertEqual(
            (row(self.m, "node", "gpu4")["free_gres"], row(self.m, "node", "gpu4")["free_cpu"]), (0, 0)
        )
        self.assertEqual(row(self.m, "node", "gpu7")["class"], "down")

    def test_a_shared_pool_counts_its_own_jobs(self):
        a30 = row(self.m, "family", "a30")
        self.assertEqual(a30["used_from"], "jobs")
        self.assertEqual((a30["cpu_used"], a30["gres_used"]), (92 + 32 + 20, 8 + 2 + 2))
        self.assertEqual(row(self.m, "part", "debug")["cpu_used"], 16)

    def test_an_exclusive_pool_counts_its_nodes(self):
        self.assertEqual(row(self.m, "family", "a10")["used_from"], "nodes")


class TableTests(unittest.TestCase):
    def test_a_finished_job_is_not_charged_or_listed(self):
        users = {u["user"]: u for u in model()["users"]}
        self.assertNotIn("user9", users)
        self.assertEqual(users["user1"]["running"], 2)
        self.assertEqual(users["user1"]["cpu"], 72)

    def test_reason_code_and_own_jobs_marked(self):
        text = out("-a", "--ascii", "--no-resources", "--no-users")
        self.assertRegex(text, r"\(QOSMaxGRESPerJob\)")
        self.assertRegex(text, r"(?m)^> +90010 ")

    def test_why_is_an_unbroken_tree(self):
        """Every line of the WHY table is a row of it: family, code, leaf, rule or total.
        A sentence between rows breaks the tree lines and the columns."""
        for args in ([], ["-d"]):
            with self.subTest(args=args):
                text = out("-W", "--no-queue", "--no-resources", "--no-users", "--ascii", "--wide", *args)
                body = text.split("\n")[3:-2]  # after heading, header and rule; before the blank
                titles = "|".join(vocab.REASON_TITLE.values())
                for line in body:
                    self.assertRegex(line, rf"^. ((\|  |   )?(\|- |`- )|{titles}|total|-+$)", line)

    def test_filters_split_on_commas_only(self):
        # squeue's rule: a job name may hold spaces.
        name = "x UserId=root(0) JobState=RUNNING Partition=evil"
        self.assertEqual([j["id"] for j in model("-n", name)["jobs"]], [90002])

    def test_an_array_task_is_found_inside_its_pending_record(self):
        self.assertEqual([j["label"] for j in model("-j", "84151_2")["jobs"]], ["84151_[0-3]"])
        self.assertEqual(model("-j", "84151_7")["jobs"], [])

    def test_one_partition_set_is_one_group(self):
        # The fixture has the same pending sets written in both orders.
        why = model()["pending"]
        spellings = {r["partition"] for r in why}
        self.assertIn("a30-1,a30-2", spellings)
        self.assertNotIn("a30-2,a30-1", spellings)
        keys = [(r["code"], r["partition"], r["user"]) for r in why]
        self.assertEqual(len(keys), len(set(keys)))

    def test_detail_goes_in_a_column(self):
        why = out("-W", "-d", "--no-queue", "--no-resources", "--no-users", "--ascii", "--wide")
        self.assertIn("DETAIL", why.split("\n")[1])
        self.assertRegex(why, r"ReqNodeNotAvail .+ReqNodeNotAvail, May be reserved")
        self.assertNotIn("higher-priority jobs are ahead", why)  # family help is --help's

    def test_why_groups_codes_into_families(self):
        text = out("-W", "--no-queue", "--no-resources", "--no-users")
        self.assertRegex(text, r"(?m)^ +request over a limit")
        self.assertIn("QOSMaxGRESPerJob", text)
        self.assertNotIn("USER", text.split("\n")[1], "no USER column without --detail")

    def test_detail_adds_who_and_full_states(self):
        why = out("-W", "-d", "--no-queue", "--no-resources", "--no-users")
        self.assertRegex(why, r"a30-1,a30-2 +user2")
        nodes = out("-d", "-N", "--no-queue", "--no-users")
        self.assertRegex(nodes, r"gpu7 +down\+not_responding")

    def test_a_node_reads_as_one_of_five_states(self):
        """2026-12-05: sinfo's codes (mix-, comp, drng, idle~) asked people to know its
        suffixes. A node's state is its class, the word its colour and the free count
        follow; --detail has Slurm's full state."""
        nodes = ANSI.sub("", out("-N", "--no-queue", "--no-users"))
        for name, state in (
            ("gpu7", "down"),
            ("gpu5", row(model(), "node", "gpu5")["class"]),
            ("gpu4", "drain"),
            ("gpu2", "alloc"),
        ):
            with self.subTest(node=name):
                self.assertRegex(nodes, rf"(?m)^\W*{name} +{state} ")
        states = set(re.findall(r"(?m)^\W*gpu\d+ +(\S+) ", nodes))
        self.assertLessEqual(states, set(vocab.NODE_CLASSES))

    def test_users_by_default_and_no_legends(self):
        text = out()
        self.assertIn("Users", text)
        self.assertNotRegex(text, "closed to new jobs|count nodes|shares nodes")

    def test_pending_array_counts_tasks(self):
        why = model()["pending"]
        tasks = sum(r["jobs"] for r in why)
        records = sum(1 for j in model()["jobs"] if j["state"] == "PD")
        self.assertGreater(tasks, records)

    def test_running_time_is_shown_as_squeue_does(self):
        self.assertRegex(out("--no-users", "--no-resources", "-u", "user4"), r"(?m) 1:0\d:\d\d +1-00:00:00")

    def test_a_hostile_job_name_is_only_a_name(self):
        job = next(j for j in model()["jobs"] if j["id"] == 90002)
        self.assertEqual((job["user"], job["state"], job["partition"][:3]), ("user3", "PD", "a30"))


def _v(n):
    return {"set": True, "infinite": False, "number": n}


def _node(name, partitions, cpus, threads=2, gpus=0, res_cores=0, alloc=0, gpu_used=0):
    """A node as scontrol --json shows it, CPUs counted as threads."""
    gres = f"gpu:b200:{gpus}" if gpus else ""
    return {
        "name": name, "state": ["MIXED" if alloc else "IDLE"], "partitions": partitions, "cpus": cpus,
        "effective_cpus": cpus, "alloc_cpus": alloc, "real_memory": 512000, "alloc_memory": 0,
        "specialized_memory": 0, "threads": threads, "res_cores_per_gpu": res_cores, "gpu_spec": "", "gres": gres,
        "tres": f"cpu={cpus},mem=500G" + (f",gres/gpu={gpus},gres/gpu:b200={gpus}" if gpus else ""),
        "tres_used": f"cpu={alloc},gres/gpu={gpu_used},gres/gpu:b200={gpu_used}" if alloc else "",
        "reason": "", "reason_set_by_user": "", "reason_changed_at": 0, "address": name, "boot_time": _v(0),
        "reservation": "",
    }  # fmt: skip


def _job(job_id, partition, state, cpus, req, alloc="", nodes="", tasks=1, per_task=1, per_tres="", on=None):
    return {
        "job_id": job_id, "name": f"j{job_id}", "user_name": "user1", "account": "cpu", "partition": partition,
        "qos": "low", "job_state": [state], "state_reason": "Priority" if state == "PENDING" else "None",
        "state_description": "", "nodes": nodes, "node_count": _v(1), "cpus": _v(cpus), "tres_req_str": req,
        "tres_alloc_str": alloc, "tres_per_node": "", "array_job_id": _v(0), "array_task_id": {"set": False},
        "array_task_string": "", "het_job_id": _v(0), "het_job_offset": _v(0), "time_limit": _v(60),
        "start_time": _v(0), "submit_time": _v(0), "priority": _v(1), "tasks": _v(tasks),
        "cpus_per_task": _v(per_task), "cpus_per_tres": per_tres, "memory_per_cpu": _v(0), "licenses": "",
        "job_resources": {"nodes": {"allocation": [{"name": h, "cpus": {"count": c}} for h, c in (on or {}).items()]}},
        "end_time": _v(0), "suspend_time": _v(0), "admin_comment": "",
    }  # fmt: skip


class TieredClusterTests(unittest.TestCase):
    """A cluster of CPU nodes and GPU nodes that keep most of their cores for GPU jobs
    (RestrictedCoresPerGPU), where every task takes a core of its own: what a node has
    free for a job with GPUs and for one without, and what a pending job will hold."""

    CONFIG = {"slurm_conf": {"SelectTypeParameters": ["CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"]}}

    def build(self, jobs):
        # g1: 2 sockets x 8 cores x 2 threads, 4 GPUs keeping 3 cores each: 12 of its 16
        # cores, so 4 cores (8 CPUs) are open to jobs without GPUs.
        nodes = {"nodes": [_node("c1", ["cpu"], 32, alloc=4),
                           _node("g1", ["gpu"], 32, gpus=4, res_cores=3, alloc=4 + 12, gpu_used=2)]}  # fmt: skip
        parts = {"partitions": [{"name": p, "partition": {"state": ["UP"]}} for p in ("cpu", "gpu")]}
        sel = sq_tool.Filters()
        return sq_tool.build(nodes, parts, {"jobs": jobs}, sel, "user1", config=self.CONFIG)

    def jobs(self):
        return [
            _job(1, "cpu", "RUNNING", 4, "cpu=4", "cpu=4", "c1", on={"c1": 4}),
            # A job without GPUs on the GPU node: it holds 4 of the node's 8 open CPUs.
            _job(2, "gpu", "RUNNING", 4, "cpu=4", "cpu=4", "g1", on={"g1": 4}),
            _job(3, "gpu", "RUNNING", 12, "cpu=12,gres/gpu=2", "cpu=12,gres/gpu=2,gres/gpu:b200=2", "g1",
                 on={"g1": 12}),
            # Pending: one task of 1 CPU gets a whole core (2); 2 GPUs at 3 cores each get 12.
            _job(4, "cpu", "PENDING", 1, "cpu=1"),
            _job(5, "gpu", "PENDING", 1, "cpu=1,gres/gpu=2,gres/gpu:b200=2", per_tres="gpu:3"),
            _job(6, "cpu", "PENDING", 2, "cpu=2", tasks=2),
        ]  # fmt: skip

    def test_free_cpus_leave_out_the_cores_kept_for_gpu_jobs(self):
        m = self.build(self.jobs())
        g1 = next(n for n in m["nodes"] if n["name"] == "g1")
        c1 = next(n for n in m["nodes"] if n["name"] == "c1")
        self.assertEqual((g1["free_gres"], g1["free_cpu"]), (2, 8 - 4))
        self.assertEqual((c1["free_gres"], c1["free_cpu"]), (0, 32 - 4))
        self.assertEqual((m["pools"]["cluster"]["free_gres"], m["pools"]["cluster"]["free_cpu"]), (2, 4 + 28))

    def test_the_cpu_jobs_partition_counts_what_gpu_jobs_leave_of_a_gpu_node(self):
        """It said every CPU, all the memory and the GPUs of the nodes it shares with the GPU
        jobs, of which its own jobs get a part and no GPU (2026-12-30)."""
        nodes = {"nodes": [_node("c1", ["cpu"], 32, alloc=6),
                           _node("g1", ["cpu", "gpu"], 32, gpus=4, res_cores=3, alloc=4 + 12, gpu_used=2)]}  # fmt: skip
        for n in nodes["nodes"]:
            n["real_memory"], n["alloc_memory"] = _v(32000), n["alloc_cpus"] * 1000
        parts = {"partitions": [{"name": p, "partition": {"state": ["UP"]}} for p in ("cpu", "gpu")]}
        jobs = [
            _job(1, "cpu", "RUNNING", 6, "cpu=6", "cpu=6,mem=6000M", "c1", on={"c1": 6}),
            _job(2, "cpu", "RUNNING", 4, "cpu=4", "cpu=4,mem=4000M", "g1", on={"g1": 4}),
            _job(3, "gpu", "RUNNING", 12, "cpu=12,gres/gpu=2", "cpu=12,mem=12000M,gres/gpu=2,gres/gpu:b200=2",
                 "g1", on={"g1": 12}),
        ]  # fmt: skip
        policy = {"cpu_partitions": "cpu", "gpu_partitions": {"b200": ["gpu"]}}
        with mock.patch.object(site, "info", lambda path=None: {"submit_policy": policy}):
            m = sq_tool.build(nodes, parts, {"jobs": jobs}, sq_tool.Filters(), "user1", config=self.CONFIG)
        cpu, gpu = m["pools"]["families"]
        figures = ("cpu_used", "cpu_total", "mem_used", "mem_total", "gres_used", "gres_total", "free_gres", "free_cpu")  # fmt: skip

        def said(row):
            return tuple(row[k] for k in figures)

        self.assertEqual(said(cpu["part_rows"][0]), (10, 32 + 8, 10000, 32000 + 8000, 0, 0, 0, 26 + 4))
        self.assertEqual(
            [said(r) for r in cpu["family_nodes"]],
            [(6, 32, 6000, 32000, 0, 0, 0, 26), (4, 8, 4000, 8000, 0, 0, 0, 4)],
        )
        self.assertEqual(said(gpu["family_nodes"][0]), (16, 32, 16000, 32000, 2, 4, 2, 4), "the node whole")
        self.assertEqual(
            said(m["pools"]["cluster"]), (22, 64, 22000, 64000, 2, 4, 2, 30), "the cluster whole"
        )

    def test_free_cpus_are_at_most_what_a_partition_leaves_its_cpu_jobs(self):
        """A GPU partition whose CPU jobs have a twin (cluster_tools.slurm.TWIN) is one pool under
        its own name, and its nodes' room for such jobs is the twin's limit."""
        blank = dict.fromkeys(sq_tool.slurm.FIELDS["partitions"], {})
        up = {"state": ["UP"]}
        raw = {"partitions": [{**blank, "name": "cpu", "partition": up}, {**blank, "name": "gpu", "partition": up},
                              {**blank, "name": "gpu.cpu", "partition": up, "nodes": {"configured": "g[1-2]"},
                               "maximums": {"cpus_per_node": _v(10)}}]}  # fmt: skip
        parts = sq_tool.slurm.parse("partitions", json.dumps(raw))
        node = _node("g1", ["gpu", "gpu.cpu"], 32, gpus=4, alloc=4 + 12, gpu_used=2)
        node["partitions"] = [sq_tool.slurm.own_partition(p) for p in node["partitions"]][:1]
        jobs = [j for j in self.jobs() if j["partition"] == "gpu"]
        m = sq_tool.build(
            {"nodes": [node]}, parts, {"jobs": jobs}, sq_tool.Filters(), "user1", config=self.CONFIG
        )
        self.assertEqual([n["free_cpu"] for n in m["nodes"]], [10 - 4])
        self.assertEqual([f["name"] for f in m["pools"]["families"]], ["gpu"])
        self.assertEqual({j["partition"] for j in m["jobs"]}, {"gpu"})

    def test_a_pending_job_shows_the_cpus_it_will_get(self):
        m = self.build(self.jobs())
        cpus = {j["id"]: j["cpus"] for j in m["jobs"]}
        self.assertEqual((cpus[4], cpus[5], cpus[6]), (2, 2 * 3 * 2, 2 * 2))
        self.assertEqual(cpus[3], 12)

    def test_a_pending_job_shows_the_range_its_nodes_give_a_gpu(self):
        """Slurm notes the partition's number at submission and gives the node's at the start; a
        node with too few GPUs, or of another type, says nothing, nor does a job's own number."""
        nodes = [
            _node("g1", ["gpu"], 64, gpus=8),
            _node("g2", ["gpu"], 128, gpus=4),
            _node("g3", ["other"], 64, gpus=8),
        ]
        for node, own in zip(nodes, (20, 32, 4)):
            node["def_cpu_per_gpu"] = own
        kind = next(iter(sq_tool.slurm.node_gpus(nodes[0]["gres"])))

        def cell(gpus, each="gpu:12", of=kind):
            job = _job(7, "gpu", "PENDING", 1, f"cpu=1,gres/gpu={gpus},gres/gpu:{of}={gpus}")
            job["cpus_per_tres"] = each
            return sq_tool.slurm.waiting_cpus(job, nodes)

        self.assertEqual(cell(1), (20, 32))
        self.assertEqual(cell(4), (80, 128))
        self.assertEqual(cell(8), (160, 160))
        self.assertEqual(cell(1, each="gres/gpu:20"), None, "its owner's own number")
        self.assertEqual(cell(2, of="none-has-it"), (24, 24))
        for node in nodes:
            del node["def_cpu_per_gpu"]
        self.assertEqual(cell(1), None)

    def test_a_renamed_partition_is_read_as_the_new(self):
        """One closed until its last job ends is no pool of its own, and its jobs and nodes, those
        of its twin too, are the new one's."""
        slurm, facts = (
            sq_tool.slurm,
            {"partitions_renamed": {"gpu-1": "gpu", "gpu-2": "gpu", "gone": "never"}},
        )
        blank = dict.fromkeys(slurm.FIELDS["partitions"], {})
        names = ("gpu", "gpu-1", "gpu-1.cpu", "gone", "cpu")
        parts = {"partitions": [{**blank, "name": n, "partition": {"state": ["UP"]}} for n in names]}
        with mock.patch.object(slurm.site, "info", lambda path=None: facts):
            read = slurm.parse("partitions", json.dumps(parts))["partitions"]
            self.assertEqual([p["name"] for p in read], ["gpu", "gone", "cpu"])
            self.assertEqual(slurm.own_partition("gpu-2,gpu-1.cpu,cpu,gpu"), "gpu,cpu")
        self.assertEqual(slurm.own_partition("gpu-2", {}), "gpu-2")

    def test_the_gres_cell_is_the_untyped_total_with_its_type(self):
        m = self.build(self.jobs())
        gres = {j["id"]: j["gres"] for j in m["jobs"]}
        self.assertEqual((gres[3], gres[5], gres[1]), ("gpu:b200:2", "gpu:b200:2", ""))
        job = _job(7, "gpu", "PENDING", 1, "cpu=1,gres/gpu=3")  # --gpus=3, no type
        self.assertEqual(sq_tool._gres_label(sq_tool.slurm.tres_str(job["tres_req_str"]), "gpu"), "gpu:3")

    def test_without_the_config_cpus_are_slurms_own(self):
        nodes = {"nodes": [_node("c1", ["cpu"], 32)]}
        parts = {"partitions": [{"name": "cpu", "partition": {"state": ["UP"]}}]}
        m = sq_tool.build(
            nodes, parts, {"jobs": [_job(4, "cpu", "PENDING", 1, "cpu=1")]}, sq_tool.Filters(), "u"
        )
        self.assertEqual(m["jobs"][0]["cpus"], 1)

    def test_the_root_account_is_no_team(self):
        classes = {"low": {"high": False, "team": False}, "high": {"high": True, "team": False}}
        assoc = {"associations": [
            {"account": "root", "parent_account": "", "qos": ["high", "low"]},
            {"account": "cpu", "parent_account": "root", "qos": ["low"]},
            {"user": "u1", "account": "cpu", "qos": ["low"]},
        ]}  # fmt: skip
        self.assertEqual(sq_tool._user_teams(assoc, classes), {})
        self.assertEqual(sq_tool._team_quotas(assoc, classes, {"jobs": []}), ([], []))


class GpuUserTests(unittest.TestCase):
    """USERS on a typed-GPU cluster: the plain table, then each person's team and, per GPU
    type, what they hold under a high QoS and a low one as high/low."""

    def users(self):
        return {u["user"]: u for u in model()["users"]}

    def table(self, *args, env=None):
        return ANSI.sub("", out("--no-queue", "--no-resources", "--no-why", "--ascii", *args, env=env))

    def test_gpus_split_by_type_and_qos_class(self):
        self.assertEqual(
            self.users()["user1"]["gpus"], {"high": {"a10": 4, "a30": 2}, "medium": {}, "low": {}}
        )

    def test_a_medium_column_stands_only_while_someone_holds_a_gpu_under_one(self):
        """medium was counted as low, so the table named a QoS nobody had used."""
        self.assertNotIn("MEDIUM", self.table())
        held = [{"user": "u", "qos": "medium", "alloc_types": {"a30": 2}, "alloc": {"gres": 2}}]
        split = sq_tool._gpu_split(held)
        self.assertEqual(split["u"], {"high": {}, "medium": {"a30": 2}, "low": {}})

    def test_a_qos_beside_the_tiers_is_never_counted_as_one(self):
        """A team's own QoS of the first priority was counted under HIGH, beside the QoS
        high: neither figure was that QoS' own (2026-12-26)."""
        held = [{"user": "u", "qos": q, "alloc_types": {"a30": n}, "alloc": {"gres": n}}
                for q, n in (("lab1", 2), ("high", 1), ("high_t1", 4), ("", 3))]  # fmt: skip
        self.assertEqual(
            sq_tool._gpu_split(held)["u"],
            {"high": {"a30": 5}, "medium": {}, "low": {"a30": 3}, "lab1": {"a30": 2}},
        )

    def test_the_team_is_the_persons_not_the_jobs_account(self):
        u = self.users()
        self.assertEqual(u["user1"]["teams"], ["acct5"])  # their jobs run under acct1
        self.assertEqual(u["user2"]["teams"], ["acct4"])  # theirs under acct1 and acct16

    def test_a_team_is_an_account_granting_a_high_qos_its_parent_does_not(self):
        classes = {"low": {"high": False, "team": False}, "high_a": {"high": True, "team": True}}
        assoc = {"associations": [
            {"account": "root", "parent_account": "", "qos": ["low"]},
            {"account": "admin", "parent_account": "root", "qos": ["low"]},
            {"account": "a", "parent_account": "root", "qos": ["high_a", "low"]},
            {"account": "a1", "parent_account": "a", "qos": ["high_a", "low"]},
            {"user": "lead", "account": "admin", "qos": ["high_a", "low"]},
            {"user": "lead", "account": "a1", "qos": ["high_a", "low"]},
            {"user": "staff", "account": "admin", "qos": ["high_a", "low"]},
        ]}  # fmt: skip
        self.assertEqual(sq_tool._user_teams(assoc, classes), {"lead": ["a1"]})  # staff: no team, "-"

    def test_who_then_jobs_then_tres_order_then_the_share(self):
        text = self.table()
        self.assertRegex(text, r"USER +TEAM +RUN +PEND +NODES +CPU +MEMORY +GPU +LOW +HIGH +LOW +HIGH +SHARE")
        # Each GPU type names its LOW and HIGH columns on the line above, over both.
        lines = text.splitlines()
        head = next(i for i, line in enumerate(lines) if line.split()[:1] == ["USER"])
        group, cols = lines[head - 1], lines[head]
        for label, first in (("A10", cols.index(" LOW ")), ("A30", cols.rindex(" LOW "))):
            self.assertLessEqual(group.index(label) - 2, first + 6, label)
            self.assertGreaterEqual(group.index(label), first, label)
        self.assertRegex(text, r"(?m)^. user1 +acct5 +\d+ +\d+ +\d+ +\d+ +\d+G +6 +- +4 +- +2 ")
        self.assertRegex(text, r"(?m)^  total +\d+ +\d+ +\d+ +\d+ +\d+G +17 +0 +4 +0 +13$")
        self.assertNotRegex(text, r"\(H/L\)|hi/lo|HOLDERS")

    def test_teams_show_each_high_qos_quota_as_the_qos_command_counts_it(self):
        teams = {r["qos"]: r for r in model()["teams"]}
        self.assertEqual(teams["high_t1"], {"team": "t1", "qos": "high_t1",
                                            "gpu": {"a10": {"used": 4, "limit": 0}, "a30": {"used": 13, "limit": 6}}})  # fmt: skip
        qos = run_tool("qos", "--json", "--all", env={"FIXTURES": str(SCENE), "USER": "user1"})
        qos_rows = {r["name"]: r for r in json.loads(qos.stdout)["qos"]}
        for name, r in teams.items():
            self.assertEqual(r["gpu"], qos_rows[name]["gpu"], name)

    def test_teams_rows_line_up_and_add_up(self):
        text = self.table()
        block = text[text.index("Teams") :]
        rows = [line for line in block.splitlines() if re.match(r"  (t\d|total) ", line)]
        self.assertEqual([r.split()[0] for r in rows], ["t1", "t2", "t3", "t4", "t5", "total"])
        # Every quota cell has one shape: its bar starts in the same column on every row.
        starts = {re.search(r"\d+/\d+ [#-]", r).end() - 1 for r in rows}
        self.assertEqual(len(starts), 1, rows)
        self.assertRegex(rows[-1], r"total +4/28 [#-]{10} +13/31 [#-]{10}$")
        self.assertRegex(rows[0], r"t1 +high_t1 +4/0 -{10} +13/6 #{10}")

    def test_without_the_qos_the_split_is_said_to_be_unknown(self):
        broken = SCENE / "noqos"
        if not broken.exists():
            shutil.copytree(SCENE, broken)
            (broken / "qos.json").write_text("{not json")
        r = sq("--no-queue", "--no-resources", "--ascii", env={"FIXTURES": str(broken)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("QoS unread", r.stdout)
        self.assertNotIn("TEAM ", r.stdout)


class ColumnOrderTests(unittest.TestCase):
    """Every table reads alike: who, state, then resources in Slurm's TRES order (nodes,
    CPUs, memory, GPUs and their breakdown), time or the summary last."""

    def header(self, first, *args):
        text = ANSI.sub("", out("--ascii", *args, env={"COLUMNS": "200"}))
        return next(line.split() for line in text.splitlines() if line.split()[:1] == [first])

    def test_jobs(self):
        self.assertEqual(self.header("JOBID", "-a", "--no-users", "--no-resources", "--no-why"),
                         ["JOBID", "NAME", "USER", "ST", "PARTITION", "QOS", "N", "CPU", "GRES", "NODE(REASON)",
                          "TIME", "LIMIT", "PRIO"])  # fmt: skip

    def test_resources(self):
        self.assertEqual(self.header("NAME", "--no-queue", "--no-users", "--no-why"),
                         ["NAME", "STATE", "IDLE", "OFF", "CPU", "MEMORY", "GPU", "GPU", "CPU"])  # fmt: skip

    def test_why(self):
        self.assertEqual(self.header("REASON", "--no-queue", "--no-users", "--no-resources", "-W", "-d")[:5],
                         ["REASON", "USER", "JOBS", "NODES", "CPU"])  # fmt: skip


class QueueTests(unittest.TestCase):
    """The job list shows your own jobs by default; the sections below summarise all."""

    def ids(self, text):
        return set(re.findall(r"(?m)^[ >▌] +(\d+) ", ANSI.sub("", text)))

    def test_default_is_the_whole_queue_and_mine_is_yours(self):
        everyone = self.ids(out("-a", "--ascii", "--no-users", "--no-resources"))
        self.assertEqual(self.ids(out("--ascii", "--no-users", "--no-resources")), everyone)
        self.assertEqual(
            self.ids(out("--queue", "mine", "--ascii", "--no-users", "--no-resources")), {"90010", "90012"}
        )

    def test_all_jobs_on_request(self):
        everyone = self.ids(out("-a", "--ascii", "--no-users", "--no-resources"))
        self.assertTrue({"90010", "90011", "90013", "90001"} <= everyone)
        self.assertEqual(everyone, self.ids(out("--queue", "all", "--ascii", "--no-users", "--no-resources")))
        self.assertEqual(everyone, self.ids(out("--all", "--ascii", "--no-users", "--no-resources")))

    def test_a_job_filter_shows_what_it_selects(self):
        self.assertEqual(self.ids(out("-u", "user4", "--ascii", "--no-users", "--no-resources")), {"90013"})

    def test_the_rest_still_covers_everyone(self):
        self.assertIn("user2", out("--no-resources"))  # USERS lists everyone by default

    def test_none_of_yours_and_none_at_all(self):
        text = out("--queue", "mine", "--no-users", "--no-resources", env={"USER": "nobody"})
        self.assertIn("none of yours", text)
        self.assertNotIn("JOBID", text)
        self.assertNotIn("Jobs", out("--queue", "none", "--no-users", "--no-resources"))
        self.assertNotIn("Jobs", out("--no-queue", "--no-users", "--no-resources"))

    def test_each_gpu_shows_its_holder_and_the_node_says_which_are_used(self):
        """--view gpus: a row a GPU, held by the job whose gres_detail names its index;
        free ones free, a node closed to work off."""
        gpus = {(g["node"], g["index"]): g for g in model()["gpus"]}
        self.assertEqual(len([g for g in gpus.values() if g["node"] == "gpu4"]), 7, "gres gpu:a30:7")
        self.assertEqual((gpus[("gpu6", 2)]["user"], gpus[("gpu6", 2)]["job"]), ("user4", "90013"))
        self.assertEqual({gpus[("gpu6", i)]["state"] for i in (0, 1, 2)}, {"used"})
        self.assertEqual(gpus[("gpu6", 3)]["state"], "free")
        self.assertEqual(gpus[("gpu1", 0)]["type"], "a10")
        text = ANSI.sub("", out("-G", "--ascii", "--no-queue", "--no-users", "-w", "gpu6"))
        self.assertRegex(text, r"(?m)^> +gpu6 +0 +a30 +used +user1 +90012 ", "mine marked")
        self.assertRegex(text, r"(?m)^ +3 +a30 +free")
        self.assertNotIn("gpu1", text, "the node filter applies")
        # The two runs may fall either side of a second: the elapsed times are left out.
        clock = re.compile(r"\d+:\d\d:\d\d")
        self.assertEqual(clock.sub("T", out("--view", "gpus", "--ascii", "--no-queue", "--no-users", "-w", "gpu6")),
                         clock.sub("T", out("-G", "--ascii", "--no-queue", "--no-users", "-w", "gpu6")))  # fmt: skip

    def test_a_gpu_a_hidden_job_holds_is_used_without_a_holder(self):
        """The node's own gres_used says a GPU is in use whether or not the reader sees
        the job (PrivateData): used, the holder unknown."""
        with tempfile.TemporaryDirectory() as d:
            shutil.copytree(SCENE, d, dirs_exist_ok=True)
            jobs = json.loads(Path(d, "jobs.json").read_text())
            jobs["jobs"] = [j for j in jobs["jobs"] if j["job_id"] != 90013]
            Path(d, "jobs.json").write_text(json.dumps(jobs))
            got = run_tool("sq", "--json", env={"FIXTURES": d, "USER": "user1"})
            gpu = next(g for g in json.loads(got.stdout)["gpus"] if (g["node"], g["index"]) == ("gpu6", 2))
            self.assertEqual((gpu["state"], gpu["user"]), ("used", ""))

    def test_json_is_not_narrowed_by_the_view(self):
        self.assertIn(90011, {j["id"] for j in model()["jobs"]})

    def test_queue_values_complete(self):
        self.assertIn('--queue) COMPREPLY=($(compgen -W "$(printf', out("--completion", "bash"))


class LiveGpuTests(unittest.TestCase):
    """--view gpus with the monitoring stack's figures (cluster_tools.gpu_live): what each
    GPU does now, and a free GPU a process outside Slurm uses is unmanaged."""

    LIVE = {
        ("g1", 0): {"busy": 0.42, "memory": 2**30, "capacity": 48 * 2**30, "power": 210.4,
                    "temperature": 61.0, "slowdown": 87.0, "outside": []},
        ("g1", 1): {"busy": 0.9, "memory": None, "capacity": None, "power": None,
                    "outside": [{"user": "lee", "process": "vllm", "bytes": 3 * 2**30},
                                {"user": "user1", "process": "python", "bytes": 2**30}]},
    }  # fmt: skip

    def build(self, live):
        nodes = {"nodes": [_node("g1", ["gpu"], 32, gpus=2)]}
        parts = {"partitions": [{"name": "gpu", "partition": {"state": ["UP"]}}]}
        return sq_tool.build(nodes, parts, {"jobs": []}, sq_tool.Filters(), "user1", live=live)

    def test_a_free_gpu_used_outside_slurm_says_so(self):
        model = self.build(self.LIVE)
        self.assertEqual({g["index"]: g["state"] for g in model["gpus"]}, {0: "free", 1: "unmanaged"})
        self.assertTrue(model["gpus"][1]["mine"], "the reader's own process outside Slurm")
        model["live_read"] = True
        text = sq_tool.show_gpus(render.Theme(color=False, cols=140), model)
        self.assertIn("UNMANAGED", text)
        self.assertRegex(text, r"g1 +0 +b200 +free .*42% .*1G/48G .*61\u00b0C +210W")
        # USER names who uses a GPU no job holds; UNMANAGED each process.
        self.assertRegex(text, r"1 +b200 +unmanaged +lee,user1 .*lee vllm 3G, user1 python 1G")
        self.assertIn("1 unmanaged", text)
        self.assertIn("in use 90% busy", text)
        self.assertIn("210 W", text)

    def test_the_bars_give_way_to_a_narrow_terminal(self):
        model = self.build(self.LIVE)
        model["live_read"] = True
        wide = sq_tool.show_gpus(render.Theme(color=False, cols=160), model)
        narrow = sq_tool.show_gpus(render.Theme(color=False, cols=90), model)
        self.assertIn("\u2588", wide)
        self.assertNotIn("\u2588", narrow)
        self.assertIn("42%", narrow)

    def test_temperature_near_the_slowdown_is_hot(self):
        self.assertEqual(sq_tool._temperature_role(61, 87), "sub")
        self.assertEqual(sq_tool._temperature_role(75, 87), "hot")
        self.assertEqual(sq_tool._temperature_role(83, 87), "crit")
        self.assertEqual(sq_tool._temperature_role(80, None), "hot")
        self.assertEqual(sq_tool._temperature_role(None, 87), "faint")

    def test_without_the_monitoring_stack_slurms_columns_alone(self):
        model = self.build(None)
        self.assertNotIn("live", model["gpus"][0])
        model["live_read"] = None
        self.assertNotIn("UTIL", sq_tool.show_gpus(render.Theme(color=False, cols=140), model))
        model["live_read"] = "http://m:9090: timed out"
        self.assertIn("no live figures: http://m:9090: timed out",
                      sq_tool.show_gpus(render.Theme(color=False, cols=140), model))  # fmt: skip


class FilterTests(unittest.TestCase):
    def jobs(self, *args):
        return {j["id"] for j in model(*args)["jobs"]}

    def test_squeue_filters(self):
        self.assertEqual(self.jobs("-u", "user4"), {90013})
        self.assertEqual(self.jobs("-j", "90011,90013"), {90011, 90013})
        self.assertEqual(self.jobs("--me", "-t", "R"), {90010, 90012})
        self.assertIn(90003, self.jobs("-t", "all"))
        self.assertNotIn(90003, self.jobs())
        self.assertEqual(self.jobs("-n", "toobig"), {90001})
        self.assertTrue(self.jobs("-p", "debug") == {90013})

    def test_filters_apply_to_every_section(self):
        m = model("-u", "user4")
        self.assertEqual([u["user"] for u in m["users"]], ["user4"])
        self.assertEqual(m["pending"], [])

    def test_partition_filter_limits_node_rows(self):
        text = out("-p", "a10*", "-N", "--no-queue", "--no-users")
        self.assertNotIn("gpu2", text)
        self.assertIn("gpu1", text)

    def test_nodelist_takes_a_hostlist(self):
        text = out("-w", "gpu[1-2,8]", "-N", "--no-queue", "--no-users")
        self.assertIn("gpu8", text)
        self.assertNotIn("gpu3 ", text)

    def test_nodelist_hides_pools_with_no_node_left(self):
        text = out("-w", "gpu8", "--no-queue", "--no-users")
        self.assertIn("a10", text)
        self.assertNotRegex(text, r"(?m)^  a30 ")


class OptionTests(unittest.TestCase):
    def test_sq_options_and_the_last_word(self):
        text = out(env={"SQ_OPTIONS": "--no-users --no-queue"})
        self.assertNotIn("Users", text)
        self.assertIn("Resources", text)
        self.assertIn("Users", out("--users", env={"SQ_OPTIONS": "--no-users"}))

    def test_json_ignores_sq_options(self):
        ids = [j["id"] for j in model(env={"SQ_OPTIONS": "-u user4"})["jobs"]]
        self.assertEqual(ids, [j["id"] for j in model()["jobs"]])
        self.assertGreater(len(ids), 1)

    def test_start_lists_the_waiting_jobs_by_when_slurm_expects_them(self):
        text = ANSI.sub("", out("--start", "-a", "--no-users", "--no-resources", "--wide"))
        self.assertIn("START", text)
        self.assertNotIn("RUNNING", text)
        waiting = [j for j in model("-a")["jobs"] if j["state"] == "PD"]
        self.assertTrue(all("expected_start" in j for j in waiting))
        rows = sorted(waiting, key=lambda j: (j["expected_start"] or float("inf"), -j["priority"]))
        places = [text.index(str(j["label"])) for j in rows]
        self.assertEqual(places, sorted(places))

    def test_sort_takes_columns_and_the_largest_first(self):
        text = ANSI.sub(
            "", out("--no-group", "--sort=-prio,id", "-a", "--no-users", "--no-resources", "--wide")
        )
        jobs = sorted(model("-a")["jobs"], key=lambda j: (-j["priority"], j["id"]))
        places = [text.index(str(j["label"])) for j in jobs]
        self.assertEqual(places, sorted(places))
        r = sq("--sort", "colour")
        self.assertEqual(r.returncode, 2)
        self.assertIn("prio", r.stderr)

    def test_an_arrays_waiting_tasks_each_on_a_line(self):
        array = next(j for j in model("-a")["jobs"] if j["state"] == "PD" and j["task_spec"])
        text = ANSI.sub("", out("-r", "-a", "--no-users", "--no-resources", "--wide"))
        self.assertNotIn(array["label"], text)
        lines = [x for x in text.splitlines() if f"{array['array']}_" in x and " PD" in x]
        self.assertEqual(len(lines), array["tasks"])

    def test_squeue_format_options_are_refused_with_a_reason(self):
        for args in (["-o", "%i"], ["-o%i"], ["--format=%i"], ["-l"], ["--noheader"]):
            with self.subTest(args=args):
                r = sq(*args)
                self.assertEqual(r.returncode, 2)
                self.assertIn("use squeue itself", r.stderr)
        self.assertIn("--no-queue", sq("--no-jobs").stderr)

    def test_help_levels_and_keys(self):
        self.assertIn("More: sq --help", out("-h"))
        full = out("--help")
        self.assertRegex(full, r"(?m)^  drain ")
        self.assertRegex(full, r"(?m)^  limit reached")

    def test_interval_floor(self):
        self.assertEqual(sq("-i", "1").returncode, 2)

    def test_no_typographic_punctuation(self):
        for args in ([], ["-W", "-d", "-N"], ["--split"], ["--help"]):
            with self.subTest(args=args):
                self.assertIsNone(TYPOGRAPHIC.search(ANSI.sub("", out("--color", "always", *args))))
        # In ASCII the rules themselves are drawn with "-", so only the characters count there.
        self.assertIsNone(re.search("[\u2013\u2014\u00b7\u2026]", out("--ascii", "-W")))


class FailureTests(unittest.TestCase):
    def test_a_failing_controller_is_one_line_and_exit_3(self):
        r = sq(env={"FAKE_FAIL": "slurm_load_node error: Unable to contact slurm controller"})
        self.assertEqual(r.returncode, 3)
        self.assertEqual(
            r.stderr.strip(), "sq: scontrol: slurm_load_node error: Unable to contact slurm controller"
        )

    def test_a_stalled_controller_is_bounded(self):
        r = sq(env={"FAKE_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 3)
        self.assertIn("no answer in 1 s (slurmctld slow, or rate limiting", r.stderr)

    def test_the_interval_backs_off_while_slurm_fails(self):
        # In-process, the clock and the reads faked: a real process under timeout(1) printed
        # nothing in time on a loaded host (2026-11-24). Doubling from the interval, capped.
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 7:
                raise KeyboardInterrupt

        args, theme = sq_tool.COMMAND.parse(["-i", "2", "--no-color"])
        out = io.StringIO()
        with mock.patch.object(sq_tool, "frame", side_effect=sq_tool.slurm.Error("down")), \
                mock.patch.object(sq_tool.time, "sleep", sleep), mock.patch.object(sq_tool.sys, "stdout", out):  # fmt: skip
            self.assertEqual(sq_tool.watch(theme, args), 0)
        self.assertEqual(waits, [4, 8, 16, 32, 60, 60, 60])
        self.assertIn("Slurm read failed, next try in 4s", out.getvalue())

    def test_no_nodes_is_said_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            for f in SCENE.iterdir():
                (Path(d) / f.name).write_text(f.read_text())
            data = json.loads((Path(d) / "nodes.json").read_text())
            (Path(d) / "nodes.json").write_text(json.dumps({**data, "nodes": []}))
            for args in ((), ("--json",)):
                r = sq(*args, env={"FIXTURES": d})
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertNotIn("Traceback", r.stderr)
            self.assertIn("No node data", sq(env={"FIXTURES": d}).stdout)

    def test_no_scontrol_could_not_run(self):
        self.assertEqual(sq(path=False).returncode, 2)


class SiteDefaultsTests(unittest.TestCase):
    """A cluster sets its own view (cluster_info.command_defaults.sq): one without teams,
    whose job list is everyone's and whose USERS and CPU nodes come with -a. The command line has the last word."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name, "cluster.json")
        self.set(queue="all", users=False, teams=False, cpu_nodes=False)

    def set(self, **defaults):
        self.site.write_text(json.dumps({"command_defaults": {"sq": defaults}}))

    def text(self, *args):
        return ANSI.sub("", out("--ascii", "--no-resources", *args, site=self.site))

    def test_the_cluster_sets_what_shows_and_the_command_line_wins(self):
        ids = QueueTests.ids
        self.assertEqual(
            ids(self, self.text()), ids(self, out("-a", "--ascii", "--no-users", "--no-resources"))
        )
        self.assertNotIn("Users", self.text())
        self.assertEqual(ids(self, self.text("--queue", "mine")), {"90010", "90012"})
        everything = self.text("-a")
        self.assertIn("Users", everything)
        self.assertNotIn("TEAM", everything, "no teams here, -a or not")
        self.assertNotIn("Users", self.text("-a", "--no-users"))
        said = out("--help", site=self.site)
        self.assertRegex(said, r"--queue WHICH .+, or none \(all here\)")
        self.assertRegex(said, r"--users, --no-users .+ \(off here\)")
        self.assertRegex(
            out("--help"), r"--queue WHICH .+, or none \(all here\)", "deepops' own: the whole queue"
        )

    def test_a_value_the_option_refuses_is_said_and_left_out(self):
        self.set(queue="everyone")
        r = sq("--ascii", "--no-resources", "--no-users", site=self.site)
        self.assertIn("this cluster's default queue='everyone' is not one it takes", r.stderr)
        everyone = QueueTests.ids(self, out("-a", "--ascii", "--no-users", "--no-resources"))
        self.assertEqual(QueueTests.ids(self, r.stdout), everyone, "the option's own: the whole queue")


class PoolTests(unittest.TestCase):
    """Partitions over the very same nodes are one pool, as those differing by an index
    are; a pool without GPUs shows its totals alone where the cluster says so."""

    def test_pools_by_index_and_by_node_set(self):
        cpu, big = ["n1", "n2"], ["g1"]
        members = {"cpu-day": cpu, "cpu-week": cpu, "rush-cpu": cpu, "gpu-big": big, "gpu-big-bf": big,
                   "a10-1": ["g2"], "a10-2": ["g3"], "solo": ["n1"]}  # fmt: skip
        self.assertEqual(sq_tool._pools(list(members), members), {
            "cpu,rush-cpu": ["cpu-day", "cpu-week", "rush-cpu"],
            "gpu-big": ["gpu-big", "gpu-big-bf"], "a10": ["a10-1", "a10-2"], "solo": ["solo"]})  # fmt: skip
        both = {"cpu": big, "gpu": big, "gpu-bf": big}
        self.assertEqual(
            sq_tool._pools(list(both), both, {"cpu"}), {"cpu": ["cpu"], "gpu": ["gpu", "gpu-bf"]},
            "the partition of the jobs without GPUs is a place of its own",
        )  # fmt: skip

    def test_pools_by_their_gpus_or_by_their_nodes(self):
        gres = {"n1": [], "n2": [], "n21": ["h200"], "n23": ["h100"], "n28": ["h100"]}
        by_name = {n: {"gres_types": types} for n, types in gres.items()}
        members = {"cpu": ["n2", "n1"], "fast": ["n21"], "half": ["n23"], "new": ["n28"]}
        pools = {p: [p] for p in ("half", "new", "fast", "cpu")}
        self.assertEqual(
            list(sq_tool._ordered(pools, members, by_name, "gpus", set())), ["cpu", "half", "new", "fast"]
        )
        self.assertEqual(
            list(sq_tool._ordered(pools, members, by_name, "nodes", set())), ["cpu", "fast", "half", "new"]
        )

    def test_jobs_go_by_pool_node_and_gpu(self):
        """2026-12-26: the list went by priority, so the jobs of one node stood far apart."""

        def job(id, partition, hosts=(), gpus=(), priority=0, qos="low"):
            return {"id": id, "partitions": partition.split(","), "hosts": list(hosts), "priority": priority,
                    "qos": qos, "gpu_slots": [(hosts[0], g) for g in gpus]}  # fmt: skip

        families = {"cpu": ["cpu"], "fast": ["fast-1", "fast-2"], "new": ["new"]}
        jobs = [
            job(1, "new", ["n28"], [4]), job(2, "new", ["n28"], [0]), job(3, "fast-2", ["n10"], [0]),
            job(4, "fast-1", ["n9"], [2]), job(5, "cpu", ["n2"]), job(6, "cpu", ["n1"]), job(7, "gone", ["n1"]),
            job(8, "cpu", priority=5), job(9, "new,fast-1", priority=1), job(10, "fast-1", priority=9),
            job(11, "fast-1", priority=9),
        ]  # fmt: skip
        placed = [j["id"] for j in sq_tool._placed(jobs, families)]
        self.assertEqual([i for i in placed if i < 8], [6, 5, 4, 3, 2, 1, 7], "n9 before n10, GPU 0 before 4")
        # On one node by QoS, the lowest priority first, or by GPU where the site says so.
        jobs = [job(1, "new", ["n28"], [0], qos="high"), job(2, "new", ["n28"], [4], qos="low")]
        self.assertEqual([j["id"] for j in sq_tool._placed(jobs, families)], [2, 1])
        with mock.patch.object(site, "info", lambda path=None: {"job_order": "gpus"}):
            self.assertEqual([j["id"] for j in sq_tool._placed(jobs, families)], [1, 2])
        self.assertEqual(
            [i for i in placed if i > 7], [8, 9, 11, 10], "in the first pool of each, the last starts next"
        )

    def test_the_table_follows_the_order_asked_for(self):
        # The site counts gpu6 first: of the newer type, so the two orders differ.
        facts = SCENE / "gpu6-first.json"
        facts.write_text(json.dumps({"hosts": ["gpu6"]}))

        def nodes(*options):
            rows = json.loads(sq("--json", *options, site=facts).stdout)["resources"]
            return [r["name"] for r in rows if r["kind"] == "node"]

        by_number = nodes("--pool-order", "nodes")
        first = list(dict.fromkeys(by_number))
        self.assertEqual(sorted(first), sorted(set(nodes())))
        self.assertNotEqual(
            first, list(dict.fromkeys(nodes())), "the fixture has pools the two orders differ on"
        )

    def test_a_pool_without_gpus_lists_its_nodes_only_when_asked(self):
        def pool(name, gres):
            node = {"kind": "node", "name": name + "-n", "partitions": [name]}
            part = {"kind": "part", "name": name, "gres_total": gres}
            return {"name": name, "parts": [name], "row": None, "part_rows": [part], "nodes": {name: [node]},
                    "family_nodes": [node]}  # fmt: skip

        model = {"node_filter": sq_tool.Filters(), "has_gres": True,
                 "pools": {"cluster": {"kind": "cluster", "name": None}, "families": [pool("cpu", 0), pool("gpu", 8)]}}  # fmt: skip
        glyphs = dict.fromkeys(("end", "tee", "gap", "pipe"), "")

        def names(**kw):
            return [
                r["name"]
                for p, r in (x for x in sq_tool.resource_rows(model, "grouped", False, glyphs, **kw) if x)
            ]

        self.assertEqual(names(), [None, "cpu", "cpu-n", "gpu", "gpu-n"])
        self.assertEqual(names(cpu_nodes=False), [None, "cpu", "gpu", "gpu-n"])
        self.assertNotIn("cpu-n", names(cpu_nodes=False))
        self.assertIn("gpu-n", names(cpu_nodes=False))
        self.assertIn("cpu-n", names(cpu_nodes=True))
        model["has_gres"] = False
        self.assertIn("cpu-n", names(cpu_nodes=False), "a cluster without GPUs lists its nodes")

    def test_a_pool_over_smaller_ones_lists_none_of_their_nodes_again(self):
        def names(pools, **more):
            def pool(name, on):
                nodes = [{"kind": "node", "name": n, "partitions": [name]} for n in on]
                part = {"kind": "part", "name": name, "gres_total": 8}
                return {"name": name, "parts": [name], "row": None, "part_rows": [part], "nodes": {name: nodes},
                        "family_nodes": nodes}  # fmt: skip

            model = {"node_filter": sq_tool.Filters(), "has_gres": True,
                     "pools": {"cluster": {"kind": "cluster", "name": None}, "families": [pool(*p) for p in pools.items()]}}  # fmt: skip
            glyphs = dict.fromkeys(("end", "tee", "gap", "pipe"), "")
            rows = [
                r["name"]
                for _, r in filter(None, sq_tool.resource_rows(model, "grouped", False, glyphs, **more))
            ]
            return " ".join(rows[1:])

        types = {"a": ["n1", "n2"], "b": ["n3"]}
        self.assertEqual(names({**types, "cpu": ["n1", "n2", "n3"]}), "a n1 n2 b n3 cpu")
        self.assertEqual(names({"cpu": ["n1", "n2", "n3"], **types}), "cpu a n1 n2 b n3")
        more = ["n1", "n2", "n3", "n4"]  # one of its own: all of them, as nobody else shows it
        self.assertEqual(names({**types, "cpu": more}), "a n1 n2 b n3 cpu n1 n2 n3 n4")
        self.assertEqual(names({"cpu": ["n1", "n2", "n3"]}), "cpu n1 n2 n3", "the only one -p left")
        self.assertEqual(names({"a": ["n1", "n2"], "c": ["n2", "n3"]}), "a n1 n2 c n2 n3")
        whole = names({**types, "cpu": ["n1", "n2", "n3"]}, again=True)
        self.assertEqual(whole, "a n1 n2 b n3 cpu n1 n2 n3", "the JSON's tree is whole")


class TitleTests(unittest.TestCase):
    def test_the_title_is_the_site_facts_not_the_environment(self):
        """CLUSTER_TITLE was set in every user's environment for sq's
        header alone. The title is a site fact (cluster_info.title, cluster_tools.site)."""
        args = mock.Mock(users=False, json=False, interval=None, me=False)
        with mock.patch.object(sq_tool.slurm, "load", return_value={}), \
                mock.patch.object(sq_tool.cli, "me", return_value="alice"), \
                mock.patch.object(sq_tool.site, "info", return_value={"title": "Lab cluster"}), \
                mock.patch.dict("os.environ", {"CLUSTER_TITLE": "from the environment"}), \
                mock.patch.object(sq_tool, "Filters"), \
                mock.patch.object(sq_tool, "build", return_value="model") as build:  # fmt: skip
            self.assertEqual(sq_tool.snapshot(args), "model")
        self.assertEqual(build.call_args.kwargs["title"], "Lab cluster")


class OtherClusters(unittest.TestCase):
    """-a shows, after this cluster, each other one its accounting database serves (one
    database for several clusters, Slurm's multi-cluster operation): each under its
    name, read from its own controller; one that fails says why and the others show."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.scene = Path(cls.dir.name) / "scene"
        shutil.copytree(SCENE, cls.scene)
        here = json.loads((SCENE / "nodes.json").read_text())["meta"]["slurm"]["cluster"]
        served = {"host": "ctl", "port": 6817}
        clusters = [
            {"name": n, "controller": c}
            for n, c in (
                (here, served),
                ("other", served),
                ("retired", {"host": "", "port": 0}),
                ("gone", served),
            )
        ]
        (cls.scene / "clusters.json").write_text(json.dumps({"clusters": clusters, "errors": [], "meta": {}}))
        other = cls.scene / "clusters/other"
        other.mkdir(parents=True)
        for kind in ("nodes", "partitions", "jobs", "config"):
            if not (SCENE / f"{kind}.json").exists():
                continue
            data = json.loads((SCENE / f"{kind}.json").read_text())
            data["meta"]["slurm"]["cluster"] = "other"
            (other / f"{kind}.json").write_text(json.dumps(data))
        (cls.scene / "clusters/gone").mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def run_sq(self, *args, site=None):
        r = run_tool("sq", *args, env={"FIXTURES": str(self.scene), "USER": "user1"}, site=site)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def site(self, **facts):
        path = Path(self.dir.name) / "cluster.json"
        path.write_text(json.dumps(facts))
        return path

    # A cluster's banner (render.Theme.banner): its name in a band of = across the width.
    BANNER = r"(?m)^ *=+ Cluster (\S+) =+$"

    def heads(self, text):
        return re.findall(self.BANNER, text)

    def test_all_shows_every_served_cluster_under_its_name(self):
        text = self.run_sq("-a", "--ascii", "--no-users")
        here = json.loads((SCENE / "nodes.json").read_text())["meta"]["slurm"]["cluster"]
        self.assertEqual(
            self.heads(text), sorted([here, "gone", "other"]), "by name where the site lists none"
        )
        self.assertNotIn("retired", text, "a name no controller serves is history only")
        self.assertIn("scontrol:", text.split("gone", 1)[1], "why the cluster that failed was not read")
        self.assertEqual(text.count("Jobs"), 2, "this cluster's jobs and the other's")

    def test_the_site_orders_them_wherever_it_is_run(self):
        """In the site's order (the failover order), this cluster where that puts it; one
        the site does not list after them."""
        here = json.loads((SCENE / "nodes.json").read_text())["meta"]["slurm"]["cluster"]
        site = self.site(
            clusters=[{"name": "other", "prometheus_url": ""}, {"name": here, "prometheus_url": ""}]
        )
        self.assertEqual(
            self.heads(self.run_sq("-a", "--ascii", "--no-users", site=site)), ["other", here, "gone"]
        )

    def test_each_cluster_is_shown_with_its_own_monitoring(self):
        """Each cluster's GPUs with the live figures of the Prometheus that watches it, as
        this one's: none answers here, so each says its own was not read."""
        here = json.loads((SCENE / "nodes.json").read_text())["meta"]["slurm"]["cluster"]
        site = self.site(
            prometheus_url="http://127.0.0.1:9/here",
            clusters=[
                {"name": here, "prometheus_url": "http://127.0.0.1:9/here"},
                {"name": "other", "prometheus_url": "http://127.0.0.1:9/other"},
            ],
        )
        data = json.loads(self.run_sq("--json", "-a", site=site))
        self.assertIn("127.0.0.1:9", data["live_read"])
        other = next(c for c in data["other_clusters"] if c["cluster"] == "other")
        self.assertIn("127.0.0.1:9", other["live_read"], "the other cluster's own Prometheus was asked")
        text = self.run_sq("-a", "--ascii", "--no-users", "--view", "gpus", site=site)
        parts = re.split(self.BANNER, text)[2::2]
        said = [p for p in parts if "no live figures" in p]
        self.assertEqual(len(said), 2, "this cluster and the other say it alike")

    def test_without_all_this_cluster_alone(self):
        self.assertNotIn("CLUSTER", self.run_sq("--ascii", "--no-users"))

    def test_json_gives_each_other_cluster(self):
        data = json.loads(self.run_sq("--json", "-a"))
        self.assertEqual([c["cluster"] for c in data["other_clusters"]], ["gone", "other"])
        self.assertIn("error", data["other_clusters"][0])
        self.assertEqual(len(data["other_clusters"][1]["jobs"]), len(data["jobs"]))


if __name__ == "__main__":
    unittest.main()
