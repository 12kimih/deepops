"""Unit tests for cluster_tools.slurm (roles/cluster_tools_lib), no cluster needed."""

import contextlib
import io
import json
import os
import random
import subprocess
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
from cluster_tools import slurm  # noqa: E402


def value(n):
    return {"set": True, "infinite": False, "number": n}


def setUpModule():
    # A host of a cluster has the share of Slurm's replies, which load() asks first: these
    # tests are answered by their stand-ins alone.
    off = mock.patch.dict(os.environ, {slurm.SHARE_ENV: ""})
    off.start()
    unittest.addModuleCleanup(off.stop)


class HostlistTests(unittest.TestCase):
    def test_ranges_lists_padding_and_two_brackets(self):
        self.assertEqual(
            slurm.hostnames("gpu[1,3-5],n[08-10],rack[1-2]-c[1-2],solo"),
            [
                "gpu1",
                "gpu3",
                "gpu4",
                "gpu5",
                "n08",
                "n09",
                "n10",
                "rack1-c1",
                "rack1-c2",
                "rack2-c1",
                "rack2-c2",
                "solo",
            ],
        )

    def test_hostlist_is_the_inverse(self):
        names = [
            "master",
            "gpu5",
            "gpu1",
            "gpu2",
            "gpu3",
            "n08",
            "n09",
            "n10",
            "rack1-c1",
            "rack1-c2",
            "solo",
            "gpu2",
        ]
        short = slurm.hostlist(names)
        self.assertEqual(short, "gpu[1-3,5],master,n[08-10],rack1-c[1-2],solo")
        self.assertEqual(sorted(slurm.hostnames(short)), sorted(set(names)))
        self.assertEqual(slurm.hostlist(["gpu1"]), "gpu1")
        # Of two padded widths the shorter lost its zeros: n01 was listed as n1, another host.
        self.assertEqual(slurm.hostlist(["n01", "n02", "n002", "n1", "n10"]), "n1,n[01-02,10],n002")
        r = random.Random(1)
        for _ in range(300):
            names = {f"{r.choice(('n', 'r1-n'))}{r.randrange(120):0{r.randrange(5)}d}{r.choice(('', '-ib'))}" for _ in range(r.randrange(14))}  # fmt: skip
            listed = slurm.hostlist(names)
            self.assertEqual(sorted(slurm.hostnames(listed)), sorted(names), listed)
        self.assertEqual(slurm.hostlist(["gpu9", "gpu10"]), "gpu[9-10]")
        self.assertEqual(slurm.hostlist([]), "")

    def test_empty_forms(self):
        for empty in ("", "(null)", "None assigned", None):
            self.assertEqual(slurm.hostnames(empty), [])

    def test_plain_list(self):
        self.assertEqual(slurm.hostnames("gpu1,gpu2"), ["gpu1", "gpu2"])

    def test_expand_ranges(self):
        self.assertEqual(slurm.expand_ranges("0-2,5"), [0, 1, 2, 5])


class NumberTests(unittest.TestCase):
    def test_cpu_time_adds_microseconds_past_a_second(self):
        # sacct sums each step's microseconds without carrying them into seconds.
        self.assertEqual(slurm.seconds({"seconds": 95, "microseconds": 1182573}), 96.182573)
        self.assertEqual(slurm.seconds(None), 0)

    def test_slurm_number_objects(self):
        self.assertEqual(slurm.num(value(7)), 7)
        self.assertIsNone(slurm.num({"set": False, "infinite": False, "number": 0}))
        self.assertIsNone(slurm.num({"set": True, "infinite": True, "number": 0}))
        self.assertEqual(slurm.num(3), 3)


class JobTests(unittest.TestCase):
    def test_label(self):
        self.assertEqual(slurm.job_label({"job_id": 5, "array_job_id": value(0)}), "5")
        self.assertEqual(
            slurm.job_label({"job_id": 5, "array_job_id": value(4), "array_task_id": value(0)}), "4_0"
        )

    def test_label_of_a_pending_array_record(self):
        record = {
            "job_id": 9,
            "array_job_id": value(9),
            "array_task_id": {"set": False},
            "array_task_string": "0-11%1",
        }
        self.assertEqual(slurm.job_label(record), "9_[0-11%1]")
        long = {**record, "array_task_string": ",".join(map(str, range(1, 200, 2))) + "%4"}
        self.assertRegex(slurm.job_label(long), r"^9_\[1,3,5,[\d,]+\d,\.\.\.%4\]$")
        self.assertLess(len(slurm.job_label(long)), 75)
        self.assertEqual(slurm.job_tasks(long), 100)

    def test_an_accounting_record_has_the_label_squeue_and_the_metrics_give(self):
        self.assertEqual(
            slurm.accounting_label({"job_id": 5, "array": {"job_id": 0, "task_id": {"set": False}}}), "5"
        )
        task = {"job_id": 83634, "array": {"job_id": 82731, "task_id": value(31), "task": ""}}
        self.assertEqual(slurm.accounting_label(task), "82731_31")
        # The record of an array's unstarted tasks: sacct gives their set as a bitmap.
        pending = {"job_id": 83728, "array": {"job_id": 83728, "task_id": {"set": False}, "task": "0x3"}}
        self.assertEqual(slurm.accounting_label(pending), "83728")

    def test_the_qos_of_jobs_from_the_accounting_by_id_user_and_account(self):
        none = {"job_id": 0, "task_id": {"set": False}}
        records = [
            {"cluster": "c1", "job_id": 7, "array": none, "user": "a", "account": "x", "qos": "high"},
            {"cluster": "c2", "job_id": 7, "array": none, "user": "b", "account": "y", "qos": "low"},
            {"cluster": "c1", "job_id": 83634, "array": {"job_id": 82731, "task_id": value(31)},
             "user": "a", "account": "x", "qos": "low"},
            {"cluster": "c1", "job_id": 9, "array": none, "user": "a", "account": "x", "qos": "high"},
            {"cluster": "c2", "job_id": 9, "array": none, "user": "a", "account": "x", "qos": "low"},
            # Requeued after its QoS changed: each run under its own.
            {"cluster": "c1", "job_id": 6, "array": none, "user": "a", "account": "x", "qos": "low",
             "time": {"start": 100, "end": 200}},
            {"cluster": "c1", "job_id": 6, "array": none, "user": "a", "account": "x", "qos": "high",
             "time": {"start": 300, "end": 0}},
        ]  # fmt: skip
        for r in records:
            r.setdefault("time", {"start": 10, "end": 20})
            r.update(partition="p", tres=[])
        # An array's task recorded with no eligible time: slurmdbd leaves it out of a
        # window's read, and answers for it by id.
        unseen = {"cluster": "c1", "job_id": 101014, "array": {"job_id": 100908, "task_id": value(64)},
                  "user": "a", "account": "x", "qos": "low", "time": {"start": 30, "end": 40},
                  "partition": "p", "tres": []}  # fmt: skip
        asked = []

        def read(*cmd):
            asked.append(cmd)
            by_id = any(c.startswith("--jobs=") for c in cmd)
            return json.dumps({"jobs": [unseen] if by_id else records})

        jobs = {("7", "a", "x"), ("82731_31", "a", "x"), ("9", "a", "x"), ("5", "a", "x"), ("6", "a", "x"),
                ("100908_64", "a", "x")}  # fmt: skip
        start = time.mktime((2026, 12, 1, 0, 0, 0, 0, 0, -1))
        self.assertEqual(
            slurm.accounting_runs(jobs, start, start + 86400, read),
            {("7", "a", "x"): ((10, 20, "high"),), ("82731_31", "a", "x"): ((10, 20, "low"),),
             ("6", "a", "x"): ((100, 200, "low"), (300, 0, "high")), ("100908_64", "a", "x"): ((30, 40, "low"),)},
        )  # fmt: skip
        # One read of the window, then by id the ids it left out; two clusters' records
        # that disagree answer nothing.
        window = ("--starttime=2026-12-01T00:00:00", "--endtime=2026-12-02T00:00:00")
        self.assertEqual(asked, [(*slurm.QUERIES["usage"][0], *window),
                                 (*slurm.QUERIES["usage"][0], "--jobs=100908_64,5")])  # fmt: skip
        self.assertEqual(slurm.accounting_runs(set(), start, start, read), {})
        self.assertEqual(len(asked), 2)
        asked.clear()
        slurm.accounting_runs({("7", "a", "x")}, start, start + 86400, read)
        self.assertEqual(len(asked), 1, "all in the window: one read")

        # The kernel starts no program with an argument past 128 KiB: the ids left out are
        # read in as many calls as that takes, every id once.
        asked.clear()
        many = [str(10_000_000 + n) for n in range(30_000)]
        slurm.accounting_runs({(job, "a", "x") for job in many}, start, start + 86400, read)
        lists = [a[len("--jobs=") :] for cmd in asked for a in cmd if a.startswith("--jobs=")]
        self.assertEqual(",".join(lists).split(","), many)
        self.assertEqual(len(asked), 1 + len(lists))
        for ids in lists:
            subprocess.run(["true", f"--jobs={ids}"], check=True, timeout=bounds.CHILD)

        def down(*cmd):
            raise slurm.Failed("sacct: no answer in 20 s")

        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(slurm.accounting_runs(jobs, start, start, down), {})
        self.assertIn("no answer", err.getvalue())

    def test_gpus_per_node_and_mismatch(self):
        job = {"job_id": 1, "nodes": "gpu[1-2]", "gres_detail": ["gpu:a10:1(IDX:5)", "gpu:a10:2(IDX:0-1)"]}
        gpus, types = slurm.job_gpus(job)
        self.assertEqual(gpus, [("gpu1", 5), ("gpu2", 0), ("gpu2", 1)])
        self.assertEqual(set(types.values()), {"a10"})
        job["gres_detail"] = ["gpu:a10:1(IDX:5)"]
        self.assertEqual(slurm.job_gpus(job), ([], {}))

    def test_each_gpu_has_its_own_type(self):
        job = {
            "job_id": 1,
            "nodes": "gpu[1-2]",
            "gres_detail": ["gpu:a10:1(IDX:0),gpu:a30:2(IDX:2,4)", "gpu:2(IDX:0-1)"],
        }
        gpus, types = slurm.job_gpus(job)
        self.assertEqual(gpus, [("gpu1", 0), ("gpu1", 2), ("gpu1", 4), ("gpu2", 0), ("gpu2", 1)])
        # An untyped GPU has no type; its count is never read as one.
        self.assertEqual([types[g] for g in gpus], ["a10", "a30", "a30", "", ""])

    def test_a_node_holding_none_is_skipped(self):
        job = {"job_id": 1, "nodes": "gpu[1-2]", "gres_detail": ["gpu:a10:1(IDX:0)", "gpu:a10:0(IDX:N/A)"]}
        self.assertEqual(slurm.job_gpus(job)[0], [("gpu1", 0)])


class GresTests(unittest.TestCase):
    def test_items_keep_commas_inside_parentheses(self):
        self.assertEqual(
            slurm.gres_items("gpu:a10:4(S:0-1),gpu:2,gpu:a30:1(IDX:0,2-3),mps:100"),
            [
                ("gpu", "a10", 4, "S:0-1"),
                ("gpu", "", 2, ""),
                ("gpu", "a30", 1, "IDX:0,2-3"),
                ("mps", "", 100, ""),
            ],
        )
        self.assertEqual(slurm.gres_items(""), [])

    def test_node_gpus_by_type(self):
        self.assertEqual(slurm.node_gpus("gpu:a10:4(S:0-1),gpu:a10:2,gpu:3,mps:100"), {"a10": 6, "": 3})
        self.assertEqual(slurm.node_gpus(None), {})

    def test_ranges_refuse_what_is_not_one(self):
        with self.assertRaises(ValueError):
            slurm.expand_ranges("N/A")


class ArrayTests(unittest.TestCase):
    def test_membership_follows_steps_and_ignores_the_throttle(self):
        self.assertEqual(
            [slurm.array_has("0-9:3%2", t) for t in (0, 3, 4, 9, 10)], [True, True, False, True, False]
        )
        self.assertTrue(slurm.array_has("1,5-6", 6))
        self.assertFalse(slurm.array_has("", 0))

    def test_task_counts(self):
        for spec, n in (
            ("1-10%2", 10),
            ("1-9:2", 5),
            ("3,5,7-8", 4),
            ("", 1),
            ("39%2", 1),
            ("0-11%1", 12),
            ("4", 1),
        ):
            with self.subTest(spec=spec):
                self.assertEqual(slurm.array_tasks(spec), n)


FIXTURES = Path(__file__).resolve().parents[1] / "cluster-tools/fixtures"
FIXTURE_FILE = {
    "nodes": "nodes",
    "partitions": "partitions",
    "jobs": "jobs",
    "jobs_detail": "jobs",
    "qos": "qos",
    "config": "config",
    "associations": "assoc",
    "accounting": "accounting",
    # The same sacct reply over a time window instead of job ids: one capture holds both.
    "usage": "accounting",
    "clusters": "clusters",
    "reservations": "reservations",
}


class SchemaTests(unittest.TestCase):
    """FIELDS against every Slurm release we keep a fixture for. After an upgrade, a new
    fixture that fails here names exactly the fields that release renamed."""

    def releases(self):
        found = sorted(FIXTURES.glob("slurm-*"))
        self.assertTrue(found, "no fixtures")
        return found

    def test_every_fixture_has_every_field_the_tools_read(self):
        # A release may hold part of a capture (make_fixtures.py writes what it was given).
        for release in self.releases():
            for kind, name in FIXTURE_FILE.items():
                if not (release / f"{name}.json").exists():
                    continue
                with self.subTest(release=release.name, kind=kind):
                    data = json.loads((release / f"{name}.json").read_text())
                    slurm.check(kind, data)
                    self.assertTrue(data[slurm.QUERIES[kind][1]], "fixture has no records")

    def test_every_query_has_fields_and_a_fixture(self):
        self.assertEqual(set(slurm.QUERIES), set(slurm.FIELDS))
        self.assertEqual(set(slurm.QUERIES), set(FIXTURE_FILE))
        for kind, name in FIXTURE_FILE.items():
            with self.subTest(kind=kind):
                self.assertTrue(any((r / f"{name}.json").exists() for r in self.releases()), "no fixture")

    def test_associations_are_the_replying_clusters(self):
        # The database keeps a renamed cluster's grants under its old name: they are not
        # this cluster's, and reading them as such shows QoS a user no longer has.
        data = json.loads((self.releases()[-1] / "assoc.json").read_text())
        here = slurm.cluster_name(data)
        mine = len(data["associations"])
        old = [dict(a, cluster="oldname", qos=["retired"]) for a in data["associations"]]
        data["associations"] += old
        parsed = slurm.parse("associations", json.dumps(data))
        self.assertEqual(len(parsed["associations"]), mine)
        self.assertEqual({a["cluster"] for a in parsed["associations"]}, {here})
        self.assertNotIn("retired", {q for a in parsed["associations"] for q in a["qos"]})

    def test_a_renamed_field_is_named(self):
        data = json.loads((self.releases()[0] / "jobs.json").read_text())
        data["meta"]["slurm"]["release"] = "26.05.0"
        data["jobs"][0]["user"] = data["jobs"][0].pop("user_name")  # as if renamed upstream
        with self.assertRaises(slurm.SchemaError) as ctx:
            slurm.check("jobs", data)
        self.assertIn("Slurm 26.05.0 jobs lack user_name;", str(ctx.exception))

    def test_a_field_a_tool_acts_on_is_never_taken_for_empty(self):
        """Read with get(), a renamed one said "in no reservation", "never booted" or "no
        end": the tools that reserve, reboot and power-cycle nodes went on without it."""
        for kind, field in (("nodes", "address"), ("nodes", "boot_time"), ("nodes", "reservation"),
                            ("jobs", "end_time"), ("jobs", "suspend_time"), ("jobs", "admin_comment")):  # fmt: skip
            data = json.loads((self.releases()[0] / f"{kind}.json").read_text())
            slurm.check(kind, data)
            data[kind][0].pop(field, None)
            with self.subTest(field=field), self.assertRaisesRegex(slurm.SchemaError, f"lack {field};"):
                slurm.check(kind, data)

    def test_an_error_inside_the_reply_is_raised(self):
        data = {"meta": {}, "errors": [{"description": "Unable to contact slurm controller"}], "jobs": []}
        with self.assertRaisesRegex(slurm.SchemaError, "Unable to contact slurm controller"):
            slurm.check("jobs", data)

    def test_a_missing_list_is_raised(self):
        with self.assertRaisesRegex(slurm.SchemaError, "no 'nodes' list"):
            slurm.check("nodes", {"meta": {}})


class OtherClusterTests(unittest.TestCase):
    """Reads of another cluster of the accounting database: scontrol asks its controller
    (--clusters), the database answers the rest; a cluster no controller serves (a renamed
    one's history) is not one to read."""

    def test_served_leaves_out_a_cluster_without_a_controller(self):
        text = (FIXTURES / "slurm-26.05/clusters.json").read_text()
        with mock.patch.object(slurm, "run", return_value=text):
            self.assertEqual(slurm.served(), ["testcluster"])

    def test_scontrol_names_the_cluster_and_the_database_does_not(self):
        calls = []

        def run(*cmd):
            calls.append(cmd)
            kind = "assoc" if cmd[0] == "sacctmgr" else "config"
            return (FIXTURES / f"slurm-26.05/{kind}.json").read_text()

        with mock.patch.object(slurm, "run", run):
            slurm.load("config", cluster="other")
            assoc = slurm.load("associations", cluster="other")
        self.assertEqual(calls[0][:2], ("scontrol", "--clusters=other"))
        self.assertNotIn("--clusters=other", calls[1])
        self.assertEqual(assoc["associations"], [], "the other cluster's own associations alone")


class ErrorTests(unittest.TestCase):
    """Every Slurm failure is a slurm.Error carrying its line and exit status."""

    def test_a_missing_client_could_not_run(self):
        with self.assertRaises(slurm.Missing) as ctx:
            slurm.run("no-such-slurm-client")
        self.assertEqual((ctx.exception.status, str(ctx.exception)),
                         (2, "no-such-slurm-client not found; run this on a Slurm client."))  # fmt: skip

    def test_the_client_gives_an_arrays_task_list_whole(self):
        """Cut to 64 bytes, an array of 100 tasks counted as 23."""
        self.assertEqual(slurm.run("sh", "-c", "echo $SLURM_BITSTR_LEN"), "0\n")

    def test_failed_client_names_itself(self):
        with self.assertRaises(slurm.Failed) as ctx:
            slurm.run("false")
        self.assertEqual((ctx.exception.status, str(ctx.exception)), (3, "false: false exited with status 1"))

    def test_unreadable_reply_is_a_schema_error(self):
        saved = slurm.run
        try:
            for reply in ("not json", "[]"):
                slurm.run = lambda *cmd, reply=reply: reply
                with self.assertRaises(slurm.SchemaError):
                    slurm.load("nodes")
        finally:
            slurm.run = saved


class FailureTests(unittest.TestCase):
    def test_one_line_for_each_kind_of_failure(self):
        import subprocess

        err = subprocess.CalledProcessError(1, ("scontrol",), stderr="slurm_load_jobs error: down\nmore")
        self.assertEqual(slurm.failure(err), "slurm_load_jobs error: down")
        self.assertEqual(
            slurm.failure(subprocess.CalledProcessError(2, ("sinfo",))), "sinfo exited with status 2"
        )
        self.assertIn("no answer in", slurm.failure(subprocess.TimeoutExpired(("scontrol",), 20)))


class TresTests(unittest.TestCase):
    def test_list_and_string(self):
        self.assertEqual(
            slurm.tres_list(
                [{"type": "gres", "name": "gpu:a10", "count": 6}, {"type": "cpu", "name": "", "count": 8}]
            ),
            {"gres/gpu:a10": 6, "cpu": 8},
        )
        tres = slurm.tres_str("cpu=8,gres/gpu:a10=4,gres/gpu=2")
        self.assertEqual((tres["gres/gpu"], tres["gres/gpu:a10"]), ("2", "4"))
        self.assertEqual(slurm.tres_str(""), {})

    def test_step_usage_is_tres_usage_in(self):
        # sacct's TRESUsageInMax of a batch step, as its JSON carries it (tres.requested).
        step = {"tres": {"requested": {"max": [{"type": "mem", "name": "", "count": 367648768},
                                               {"type": "gres", "name": "gpuutil", "count": 87}],
                                       "average": [{"type": "gres", "name": "gpuutil", "count": 60}]}}}  # fmt: skip
        self.assertEqual(slurm.step_usage(step), {"mem": 367648768, "gres/gpuutil": 87})
        self.assertEqual(slurm.step_usage(step, "average"), {"gres/gpuutil": 60})
        self.assertEqual(slurm.step_usage({}), {})

    def test_memory_units(self):
        for text, mib in (
            ("960G", 983040),
            ("1.50T", 1572864),
            ("512M", 512),
            ("2048K", 2),
            ("515616", 515616),
            ("", 0),
            ("x", 0),
        ):
            with self.subTest(text=text):
                self.assertEqual(slurm.mem_mib(text), mib)

    def test_cluster_name(self):
        self.assertEqual(slurm.cluster_name({"meta": {"slurm": {"cluster": "c1"}}}), "c1")
        self.assertEqual(slurm.cluster_name({}), "")


class PrintableTests(unittest.TestCase):
    def test_free_text_cannot_drive_the_terminal(self):
        data = {"jobs": [{"name": "\x1b]0;owned\x07\x1b[2Jx", "comment": "a\tb\nc", "n": 3, "l": ["\x9b1m"]}]}
        clean = slurm.printable(data)
        self.assertEqual(clean["jobs"][0]["name"], "?]0;owned??[2Jx")
        self.assertEqual(clean["jobs"][0]["comment"], "a b c")
        self.assertEqual(clean["jobs"][0]["l"], ["?1m"])
        self.assertEqual(clean["jobs"][0]["n"], 3)
        self.assertEqual(slurm.printable("한글 ok"), "한글 ok")

    def test_a_bad_timeout_is_named_and_ignored(self):
        with mock.patch("sys.stderr"):
            for raw in ("abc", "0", "-5"):
                self.assertEqual(slurm._timeout(raw), slurm.DEFAULT_TIMEOUT)
        self.assertEqual(slurm._timeout("45"), 45)
        self.assertEqual(slurm._timeout(None), slurm.DEFAULT_TIMEOUT)


class StepTests(unittest.TestCase):
    """slurm.step: a long Slurm call whose exit status is its result, never raising."""

    def test_the_status_and_output_are_returned(self):
        self.assertEqual(
            slurm.step("sh", "-c", "echo out; echo err >&2; exit 3", timeout=30), (3, "out", "err")
        )

    def test_a_timeout_and_a_missing_client_are_statuses(self):
        self.assertEqual(slurm.step("sleep", "5", timeout=1)[0], 124)
        self.assertEqual(slurm.step("no-such-slurm-client", timeout=5)[0], 127)


class NearestDefault(unittest.TestCase):
    def test_of_two_defaults_as_near_it_is_the_smaller_in_any_order(self):
        for wants in ([2000, 4000], [4000, 2000]):
            self.assertEqual(slurm._off("memory", 3000, wants), {"memory": 1.5})


class NeverRuns(unittest.TestCase):
    def test_a_job_over_every_partitions_limit_never_runs(self):
        def number(n):
            return {"set": True, "infinite": False, "number": n}

        def twins(name, *limits):  # as _one_pool keeps them, of two nodes each
            return [{"partition": slurm.twin_name(name, i), "nodes": "", "total": 2, "per_node": most}
                    for i, most in enumerate(limits, 1)]  # fmt: skip

        parts = [{"name": n, "nodes": {"total": 2 * len(most)}, "maximums": {"cpu_jobs": twins(n, *most)}}
                 for n, most in (("small", (8,)), ("big", (28,)), ("free", ()), ("mixed", (4, 28)))]  # fmt: skip
        for partition, reason, tres, tasks, a_task, want in (
            ("small", "PartitionCpuLimit", "cpu=12,mem=1G", 1, 12, True),
            ("small", "PartitionConfig", "cpu=12,mem=1G", 1, 12, True),
            ("small", "Resources", "cpu=12,mem=1G", 1, 12, False),
            ("small,big", "PartitionConfig", "cpu=12,mem=1G", 1, 12, False),
            ("small,free", "PartitionConfig", "cpu=12,mem=1G", 1, 12, False),
            ("mixed", "PartitionConfig", "cpu=28,mem=1G", 1, 28, False),
            ("mixed", "PartitionConfig", "cpu=29,mem=1G", 1, 29, True),
            ("mixed", "PartitionCpuLimit", "cpu=60,mem=1G", 60, 1, True),
            ("small", "PartitionCpuLimit", "cpu=16,mem=1G", 16, 1, False),
            ("small", "PartitionCpuLimit", "cpu=17,mem=1G", 17, 1, True),
            ("small", "PartitionCpuLimit", "cpu=18,mem=1G", 2, 9, True),
            ("small", "PartitionConfig", "cpu=12,mem=1G,gres/gpu=1", 1, 12, False),
            ("gone", "PartitionConfig", "cpu=12,mem=1G", 1, 12, False),
        ):
            job = {"job_state": ["PENDING"], "state_reason": reason, "priority": number(5), "partition": partition,
                   "tres_req_str": tres, "tasks": number(tasks), "cpus_per_task": number(a_task)}  # fmt: skip
            with self.subTest(partition=partition, reason=reason, tres=tres, tasks=tasks):
                self.assertEqual(slurm.job_unrunnable(job, parts), want)
                self.assertFalse(slurm.job_unrunnable({**job, "job_state": ["RUNNING"]}, parts))
        self.assertTrue(
            slurm.job_unrunnable({**job, "state_reason": "BadConstraints", "priority": number(0)})
        )


class DefaultsOfTheCluster(unittest.TestCase):
    """2026-12-26: a default slurm.conf sets for every partition is in no partition's own line
    (Slurm 26.05.6 and 26.11.1: JobDefaults=(null) DefMemPerNode=UNLIMITED), so where a site
    set them so, no job's size was judged at all."""

    CONFIG = {
        "slurm_conf": {
            "SelectTypeParameters": ["CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"],
            "DefMemPerCPU": value(1000),
            "JobDefaults": [{"type": ["DefCpuPerGPU"], "value": 12}],
        }
    }
    LINES = (
        "PartitionName=gpu Nodes=n1 JobDefaults=(null) DefMemPerNode=UNLIMITED MaxMemPerNode=UNLIMITED\n"
        "PartitionName=own Nodes=n1 JobDefaults=DefCpuPerGPU=4,DefMemPerGPU=9000 MaxMemPerNode=UNLIMITED\n"
        "PartitionName=node Nodes=n1 JobDefaults=(null) DefMemPerNode=5000 MaxMemPerNode=UNLIMITED\n"
    )
    NODES = {"nodes": [{"name": "n1", "threads": 2, "partitions": ["gpu", "own", "node"]}]}

    def judged(self, partition, tres, config=None):
        job = {"job_state": ["RUNNING"], "partition": partition, "tres_alloc_str": tres, "tasks": value(1)}
        return slurm.off_default(job, slurm.partition_defaults(self.LINES), self.NODES, config or self.CONFIG)

    def test_they_judge_where_a_partition_sets_none(self):
        self.assertEqual(self.judged("gpu", "cpu=48,mem=48000M,gres/gpu=2"), {})
        self.assertEqual(self.judged("gpu", "cpu=24,mem=24000M,gres/gpu=2"), {"cpu": 0.5, "memory": 0.5})
        self.assertEqual(self.judged("gpu", "cpu=4,mem=2000M"), {"memory": 0.5})
        self.assertEqual(self.judged("gpu", "cpu=4,mem=2000M", {"slurm_conf": {}}), {})

    def test_a_partitions_own_stand_for_them(self):
        self.assertEqual(self.judged("own", "cpu=16,mem=18000M,gres/gpu=2"), {})
        self.assertEqual(self.judged("own", "cpu=4,mem=9000M"), {}, "per GPU: none for a CPU job")
        self.assertEqual(self.judged("node", "cpu=4,mem=5000M"), {}, "per node: nothing to say per CPU")

    def test_a_diagnosis_of_a_node_of_two_models_is_no_job_sized_wrong(self):
        """Root's alone, over every GPU of the node: whole, whatever the GPUs would bring."""
        self.assertEqual(self.judged("gpu", "cpu=176,mem=900000M,gres/gpu=8,gres/gpu:a=4,gres/gpu:b=4"), {})
        self.assertNotEqual(self.judged("gpu", "cpu=176,mem=900000M,gres/gpu=8,gres/gpu:a=8"), {})


class SizesOfANode(unittest.TestCase):
    """Unlike nodes in one partition, each with its own DefCpuPerGPU and DefMemPerCPU (the
    patch nodedefaults), which slurm.conf alone shows."""

    CONF = (
        "NodeName=DEFAULT ThreadsPerCore=2\n"
        "NodeName=n[1-2] CPUs=192 DefCPUPerGPU=20 DefMemPerCPU=2528 Weight=8\n"
        "nodename=n3 CPUs=160 \\\n defcpupergpu=16 DefMemPerCPU=3040 # DefMemPerCPU=1\n"
        "NodeName=n4 CPUs=192\n"
        "PartitionName=gpu Nodes=n[1-4] DefCpuPerGPU=16 DefMemPerCPU=2528\n"
    )
    LINES = (
        "PartitionName=gpu Nodes=n[1-4] JobDefaults=DefCpuPerGPU=16 DefMemPerCPU=2528\n"
        "PartitionName=bare Nodes=n[1-4] JobDefaults=(null) DefMemPerNode=UNLIMITED\n"
    )
    CONFIG = {"slurm_conf": {"SelectTypeParameters": ["CR_CORE_MEMORY"]}}

    def nodes(self):
        data = {"nodes": [{"name": f"n{i}", "threads": 2, "partitions": ["gpu", "bare"], "gres": f"gpu:a:{gpus}",
                           "effective_cpus": cpus} for i, gpus, cpus in ((1, 8, 184), (2, 8, 184), (3, 6, 152), (4, 1, 184))]}  # fmt: skip
        return slurm.own_sizes(data, self.CONF)

    def judged(self, tres, nodes="n1", partition="gpu", cpus=None, state="RUNNING", **job):
        held = [{"name": n, "cpus": {"count": c}} for n, c in (cpus or {}).items()]
        job = {"job_state": [state], "partition": partition, "tres_alloc_str": tres, "tres_req_str": tres,
               "tasks": value(1), "nodes": nodes, "job_resources": {"nodes": {"allocation": held}}, **job}  # fmt: skip
        return slurm.off_default(job, slurm.partition_defaults(self.LINES), self.nodes(), self.CONFIG)

    def test_the_node_lines_of_slurm_conf(self):
        own = {n["name"]: (n.get("def_cpu_per_gpu"), n.get("def_mem_per_cpu")) for n in self.nodes()["nodes"]}
        self.assertEqual(own, {"n1": (20, 2528), "n2": (20, 2528), "n3": (16, 3040), "n4": (None, None)})
        self.assertEqual(slurm.conf_nodes(self.CONF)["n3"]["threadspercore"], "2", "the DEFAULT line's")

    def test_what_they_leave_jobs_without_gpus(self):
        nodes = self.nodes()["nodes"]
        self.assertEqual([slurm.node_gpu_cores(n) for n in nodes], [80, 80, 48, 0])
        self.assertEqual(slurm.cpu_jobs_limits([], nodes), {"n1": 24, "n2": 24, "n3": 56})

    def test_a_job_that_runs_is_judged_by_its_nodes(self):
        self.assertEqual(self.judged("cpu=40,mem=101120M,gres/gpu=2"), {})
        self.assertEqual(self.judged("cpu=32,mem=97280M,gres/gpu=2", "n3"), {})
        self.assertEqual(self.judged("cpu=32,mem=80896M,gres/gpu=2", "n4"), {}, "the partition's")
        self.assertEqual(self.judged("cpu=32,mem=80896M,gres/gpu=2"), {"cpu": 0.8, "memory": 0.8})
        self.assertEqual(self.judged("cpu=36,mem=99200M,gres/gpu=2", "n[1,3]"), {}, "one GPU on each")
        self.assertEqual(self.judged("cpu=4,mem=12160M", "n3"), {})
        self.assertEqual(self.judged("cpu=4,mem=10112M", "n3"), {"memory": 0.832})
        self.assertEqual(self.judged("cpu=12,mem=32384M", "n[1,3]", cpus={"n1": 8, "n3": 4}), {})
        self.assertEqual(self.judged("cpu=12,mem=32384M", "n[1,3]"), {}, "not known how many on each")
        self.assertEqual(self.judged("cpu=4,mem=100M", "n1", "bare"), {}, "a partition without the default")

    def test_one_that_waits_by_any_node_of_its_partition(self):
        for memory, want in ((10112, {}), (12160, {}), (5056, {"memory": 0.5})):
            with self.subTest(memory=memory):
                self.assertEqual(self.judged(f"cpu=4,mem={memory}M", "", state="PENDING"), want)

    def test_one_that_waits_with_cpus_somebody_set_is_judged_by_every_node(self):
        """2026-12-31: seventeen jobs waited with the CPUs of a partition there had been, half way
        between those of the nodes there are; only one that ran was ever named."""

        def waits(cpus, gpus=2, noted="", partition="gpu"):
            tres = f"cpu={cpus},mem=80000M,node=1,gres/gpu={gpus},gres/gpu:a={gpus}"
            return self.judged(tres, "", partition, state="PENDING", node_count=value(1), cpus_per_tres=noted)

        self.assertEqual(waits(36), {"cpu": 1.125}, "neither 40 nor 32: as far from 32 as it is")
        self.assertEqual(waits(40), {"cpu": 1.25}, "right on n1 alone")
        self.assertEqual(waits(1), {"cpu": 0.025})
        self.assertEqual(waits(160, gpus=8), {}, "no other node has eight")
        self.assertEqual(waits(1, noted="gpu:16"), {}, "its node sizes it as it starts")
        self.assertEqual(self.judged("cpu=40,mem=9M,gres/gpu=2", "", "gone", state="PENDING"), {})


if __name__ == "__main__":
    unittest.main()
