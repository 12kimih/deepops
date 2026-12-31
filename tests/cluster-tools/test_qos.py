"""Tests for qos (cluster_tools.qos) against Slurm 25.11 fixtures."""

import json
import re
import unittest
from unittest import mock

from common import load, run_tool, running
from cluster_tools import order, qos, quota, render, rules

ANSI = re.compile(r"\033\[[0-9;]*m")


def model(who="user14", jobs=None, **kw):
    data = load("jobs")
    data["jobs"] += jobs or []
    return qos.build(load("qos"), load("assoc"), data, who, **kw)


class BuildTests(unittest.TestCase):
    def test_mine_is_the_union_over_every_account(self):
        m = model("user14")
        self.assertEqual(sorted(r["name"] for r in m["qos"] if r["mine"]), ["high_t2", "hotfix", "low"])
        self.assertEqual(m["default_qos"], {"acct1": "low", "acct8": "low"})

    def test_qos_nobody_holds_is_hidden_unless_all(self):
        self.assertNotIn("normal", [r["name"] for r in model()["qos"]])
        self.assertEqual(model()["hidden"], 1)
        self.assertIn("normal", [r["name"] for r in model(show_all=True)["qos"]])

    def test_mine_only(self):
        self.assertEqual(sorted(r["name"] for r in model("user1", mine_only=True)["qos"]), ["high_t1", "low"])

    def test_preempted_by_is_the_reverse_of_preempts(self):
        rows = {r["name"]: r for r in model()["qos"]}
        self.assertEqual(rows["high_t2"]["preempts"], ["low"])
        self.assertIn("hotfix", rows["high_t2"]["preempted_by"])
        self.assertEqual(rows["hotfix"]["preempted_by"], [])

    def test_usage_counts_running_jobs_of_that_qos_only(self):
        jobs = [
            running(1, "high_t2", "cpu=8,gres/gpu=4,gres/gpu:a10=4"),
            running(2, "high_t2", "gres/gpu=1,gres/gpu:a30=1"),
            dict(running(3, "high_t2", "gres/gpu:a10=9"), job_state=["COMPLETED"]),
        ]
        gpu = {r["name"]: r for r in model(jobs=jobs)["qos"]}["high_t2"]["gpu"]
        self.assertEqual((gpu["a10"]["used"], gpu["a30"]["used"]), (4, 1))
        self.assertEqual(gpu["a10"]["limit"], 14)

    def test_each_accounts_job_caps_inherited_as_slurm_applies_them(self):
        """2026-12-14: an account allowed one running job a person, and nothing showed it
        but a pending reason. MaxJobs and MaxSubmitJobs are the user's association's, else
        the nearest account's above it."""

        def cap(n):
            return {"set": True, "infinite": False, "number": n}

        assoc = {"associations": [
            {"account": "root", "user": "", "parent_account": "", "max": {"jobs": {"total": cap(50)}}},
            {"account": "gpu", "user": "", "parent_account": "root", "max": {"jobs": {"active": cap(1)}}},
            {"account": "gpu", "user": "alice", "parent_account": "", "qos": ["normal"]},
            {"account": "cpu", "user": "alice", "parent_account": "", "qos": ["normal"],
             "max": {"jobs": {"active": cap(3), "total": cap(9)}}},
            {"account": "free", "user": "bob", "parent_account": "", "qos": ["normal"]},
        ]}  # fmt: skip
        jobs = {"jobs": [dict(running(7, "normal", "cpu=1", user="alice"), account="gpu")]}
        got = qos.account_limits(assoc, jobs, "alice")
        self.assertEqual(
            got,
            [{"account": "cpu", "running_limit": 3, "submit_limit": 9, "running": 0},
             {"account": "gpu", "running_limit": 1, "submit_limit": 50, "running": 1}],
        )  # fmt: skip
        self.assertEqual(qos.account_limits(assoc, None, "alice")[1]["running"], None, "jobs not read")
        self.assertEqual(qos.account_limits(assoc, jobs, "bob"), [], "no cap: nothing to show")
        m = dict(model(), accounts=got)
        text = ANSI.sub("", qos.show(render.Theme(color=True, cols=120), m))
        self.assertIn(
            "Account gpu: at most 1 running job per person (1 running), at most 50 queued jobs per person.",
            text,
        )

    def test_rows_follow_the_sites_declared_order_the_rest_after(self):
        names = [q["name"] for q in load("qos")["qos"]]
        declared = list(reversed(names))[:-1]
        with mock.patch.object(order, "_rules", lambda path: {"qos_order": declared}):
            rows = model(show_all=True)["qos"]
        self.assertEqual([r["name"] for r in rows if r["name"] in declared], declared)
        self.assertEqual({r["name"] for r in rows}, set(names))

    def test_by_their_tier_where_the_rules_file_cannot_be_read(self):
        with mock.patch.object(rules, "config_path", lambda: "/no/such/usage.json"):
            rows = [r["name"] for r in model(show_all=True)["qos"]]
        self.assertEqual(rows[:3], ["low", "high_t1", "high_t2"])

    def test_no_usage(self):
        m = model(usage=False)
        self.assertTrue(all(q["used"] is None for r in m["qos"] for q in r["gpu"].values()))

    def test_untyped_gpu_quota_is_its_own_column(self):
        q = {"limits": {"max": {"tres": {"total": [{"type": "gres", "name": "gpu", "count": 8},
                                                   {"type": "gres", "name": "gpu:a10", "count": 4}]}}}}  # fmt: skip
        self.assertEqual(qos.gpu_limits(q), {"any": 8, "a10": 4})

    def test_wall_and_types(self):
        rows = {r["name"]: r for r in model()["qos"]}
        self.assertEqual(rows["low"]["max_wall_seconds"], 86400)
        self.assertEqual(qos.duration(86400, short=False), "1-00:00:00")
        self.assertEqual(model()["gpu_types"], ["a10", "a30"])


class WordsTests(unittest.TestCase):
    def test_one_node_is_one_node(self):
        self.assertEqual(qos.tres_words({"node": 1, "cpu": 1}), "1 CPU, 1 node")
        self.assertEqual(qos.tres_words({"node": 2}), "2 nodes")

    def test_a_cap_of_none_is_said_too(self):
        """A QoS nobody may run a job of looked like one without a cap."""
        data = {"qos": [dict(_qos("shut", 1), limits={"max": {"jobs": {
            "active_jobs": {"per": {"user": _cap(0)}}, "per": {"user": _cap(0)}}}})]}  # fmt: skip
        m = qos.build(data, {"associations": []}, None, "u1", False)
        said = ["".join(text for text, _ in line) for line in qos.facts(m)]
        self.assertEqual(said, ["shut: at most 0 running jobs per person, at most 0 queued jobs per person."])


def _cap(n):
    return {"set": True, "infinite": False, "number": n}


def _qos(name, priority, preempt=(), wall=None, per_user=(), flags=()):
    """A QoS as sacctmgr --json shows it, with what qos reads."""
    return {"name": name, "description": "", "priority": _cap(priority), "flags": list(flags),
            "preempt": {"list": list(preempt), "exempt_time": {"set": False}},
            "limits": {"max": {"wall_clock": {"per": {"job": _cap(wall) if wall else {"set": False}}},
                               "tres": {"per": {"user": [{"type": t, "name": n, "count": c} for t, n, c in per_user]},
                                        "total": []},
                               "jobs": {}},
                       "grace_time": 0}}  # fmt: skip


class TieredTests(unittest.TestCase):
    """A cluster whose partitions each take their own QoS (AllowQos), whose GPU partitions
    share a QoS of their own (QOS=) that holds a license to one job a person, and whose
    jobs are charged to two accounts, beside the administrators' own."""

    def model(self, **kw):
        qos_data = {"qos": [
            _qos("short", 30, ["long"], wall=1440, per_user=[("cpu", "", 256)]),
            _qos("long", 10, wall=43200),
            _qos("low", 10, wall=1440),
            _qos("high", 20, ["low", "gpuq"], wall=1440),
            _qos("lab", 20, wall=10080, flags=["PARTITION_TIME_LIMIT"]),
            _qos("gpuq", 0, per_user=[("license", "high", 1)]),
        ]}  # fmt: skip
        assoc = {"associations": [
            {"account": "cpu", "user": "u1", "qos": ["short", "long", "low"], "default": {"qos": "short"},
             "max": {"jobs": {"total": _cap(200)}}},
            {"account": "gpu", "user": "u1", "qos": ["high", "low"], "default": {"qos": "low"},
             "max": {"jobs": {"total": _cap(200)}}},
            {"account": "staff", "user": "u1", "qos": ["low"], "max": {"jobs": {"total": _cap(200)}}},
            {"account": "gpu", "user": "u2", "qos": ["lab", "low"]},
        ]}  # fmt: skip

        def part(name, allowed, assigned, minutes):
            return {
                "name": name,
                "qos": {"allowed": allowed, "assigned": assigned},
                "maximums": {"time": _cap(minutes)},
            }

        parts = {"partitions": [part("cpu", "short,long", "", 43200), part("big", "high,low", "gpuq", 1440),
                                part("small", "high,low,lab", "gpuq", 1440)]}  # fmt: skip
        nodes = {"nodes": [{"name": "c1", "partitions": ["cpu"], "threads": _cap(2)},
                           {"name": "g1", "partitions": ["big"], "threads": _cap(2)}]}  # fmt: skip
        jobs = kw.pop("jobs", {"jobs": []})
        return qos.build(qos_data, assoc, jobs, "u1", parts_data=parts, nodes_data=nodes, **kw)

    def test_each_qos_names_the_partitions_that_take_it(self):
        rows = {r["name"]: r for r in self.model()["qos"]}
        self.assertEqual(rows["low"]["partitions"], ["big", "small"])
        self.assertEqual(rows["lab"]["partitions"], ["small"])
        self.assertEqual(rows["short"]["partitions"], ["cpu"])

    def test_the_partitions_own_qos_is_no_row(self):
        m = self.model()
        self.assertNotIn("gpuq", [r["name"] for r in m["qos"]])
        self.assertEqual(
            m["partition_qos"]["gpuq"], {"partitions": ["big", "small"], "per_user": {"license/high": 1}}
        )

    def test_the_partitions_own_qos_is_in_no_list_of_the_others(self):
        """`urgent` named the partitions' QoS among what it preempts: no job runs on that."""
        rows = {r["name"]: r for r in self.model()["qos"]}
        self.assertEqual(rows["high"]["preempts"], ["low"])

    def test_the_longest_time_is_the_partitions_unless_the_qos_holds_over_it(self):
        rows = {r["name"]: r["times"] for r in self.model()["qos"]}
        said = {name: [(t["partitions"], t["seconds"]) for t in times] for name, times in rows.items()}
        self.assertEqual(said["low"], [(["big", "small"], 86400)])
        self.assertEqual(said["lab"], [(["small"], 7 * 86400)])
        self.assertEqual(said["long"], [(["cpu"], 30 * 86400)])

    def test_the_longest_time_by_partition_where_it_differs(self):
        """A QoS of 30 days read so on the GPU partitions too, which end a job after one."""
        month, day = 30 * 86400, 86400
        times = {"cpu": month, "a": day, "b": day, "open": None, "zero": 0}
        self.assertEqual(
            qos.times(["cpu", "a", "b"], times, month, False),
            [{"partitions": ["cpu"], "seconds": 30 * 86400}, {"partitions": ["a", "b"], "seconds": 86400}],
        )
        self.assertEqual(qos.times(["a", "cpu", "b"], times, month, True),
                         [{"partitions": ["a", "cpu", "b"], "seconds": 30 * 86400}])  # fmt: skip
        self.assertEqual(
            qos.times(["open", "a", "zero"], times, None, False),
            [{"partitions": ["open", "zero"], "seconds": None}, {"partitions": ["a"], "seconds": 86400}],
        )
        self.assertEqual(qos.times([], {}, 3600, False), [{"partitions": [], "seconds": 3600}])
        self.assertEqual(qos.times([], {}, None, False), [{"partitions": [], "seconds": None}])

    def test_a_job_takes_the_place_of_its_own_kind_alone(self):
        """One list per QoS told a CPU job that a QoS of GPU jobs alone preempts it."""
        runs = {"low": {"cpu", "gpu"}, "medium": {"cpu"}, "high": {"cpu", "gpu"}, "gone": set()}
        times = [{"partitions": ["cpu", "a"], "seconds": 60}, {"partitions": ["b"], "seconds": 90}]
        said = qos.by_kind(times, runs, ["low", "medium"], ["gone"], {"cpu"})
        self.assertEqual(
            [(t["partitions"], t["seconds"], t["preempts"], t["preempted_by"]) for t in said],
            [
                (["cpu"], 60, ["low", "medium"], ["gone"]),
                (["a"], 60, ["low"], ["gone"]),
                (["b"], 90, ["low"], ["gone"]),
            ],
        )
        # Where both kinds share the partitions, and where none is known, the lists are whole.
        for both, entry in (({"cpu", "a"}, times[0]), ((), {"partitions": [], "seconds": None})):
            self.assertEqual(
                qos.by_kind([entry], runs, ["low", "medium"], [], set() if both else {"cpu"}, both),
                [{"jobs": None, **entry, "preempts": ["low", "medium"], "preempted_by": []}],
            )

    def test_a_line_is_a_kind_of_job_where_its_partitions_are_of_one_kind(self):
        """Where one kind of job has two figures, and where partitions run both, the partitions tell
        the lines apart."""
        runs = {"low": {"cpu", "gpu"}}

        def kinds(times, without):
            return [t["jobs"] for t in qos.by_kind(times, runs, [], [], without)]

        def times(*of):
            return [{"partitions": on, "seconds": 60 * i} for i, on in enumerate(of)]

        self.assertEqual(kinds(times(["cpu"], ["a", "b"]), {"cpu"}), ["cpu", "gpu"])
        self.assertEqual(kinds(times(["a", "b"]), {"cpu"}), ["gpu"])
        self.assertEqual(kinds(times(["cpu"], ["a"], ["b"]), {"cpu"}), [None, None, None])
        self.assertEqual(kinds(times(["cpu", "a"]), set()), [None])

    def test_one_partition_for_every_job_has_a_line_for_each_kind(self):
        """Read as a partition of GPU jobs alone, it said one of the two times, and none of a QoS
        for jobs without GPUs."""
        rules = {"cpu": {"max_wall": 1440}, "gpu": {"max_wall": 10080}}
        limit, week, day = {"main": 14 * 86400}, 7 * 86400, 86400

        def lines(rules, limit=limit):
            parts, walls = qos.of_kinds(["main"], rules, set(), {"main"})
            found = qos.times(parts, limit, None, False, walls, {"main"})
            runs = {"low": {"gpu"}}
            return [(t["jobs"], t["partitions"], t["seconds"], t["preempts"])
                    for t in qos.by_kind(found, runs, ["low"], [], set(), {"main"})]  # fmt: skip

        self.assertEqual(lines(rules), [("cpu", ["main"], day, []), ("gpu", ["main"], week, ["low"])])
        self.assertEqual(lines({"cpu": {"max_wall": 60}}), [("cpu", ["main"], 3600, [])])
        same = {"cpu": {"max_wall": 1440}, "gpu": {"max_wall": 1440}}
        self.assertEqual(lines(same), [(None, ["main"], day, ["low"])])
        self.assertEqual(lines(rules, {"main": day}), [(None, ["main"], day, ["low"])], "the partition's")

    def test_each_kind_of_job_has_its_line(self):
        """Its longest time, the CPUs a person may hold and what may preempt it are its own; what
        holds for the whole QoS is said once."""
        m = self.model(cfg={"cpu_job_license": "cpu"})
        for r in m["qos"]:
            r["times"] = [
                {"jobs": "cpu", "partitions": ["cpu"], "seconds": 86400, "preempts": [], "preempted_by": []},
                {"jobs": "gpu", "partitions": ["big"], "seconds": 7 * 86400, "preempts": ["low"],
                 "preempted_by": []},
            ]  # fmt: skip
        m["qos"][0]["use"]["cpu"] = {"used": 12, "limit": 256}
        name = m["qos"][0]["name"]
        shown = lambda cols: [  # noqa: E731
            ANSI.sub("", x) for x in qos.show(render.Theme(color=False, cols=cols), m).splitlines()
        ]
        lines = shown(200)
        self.assertEqual(lines[1].split()[:5], ["NAME", "JOBS", "MAX", "WALL", "CPU"])
        at = next(i for i, line in enumerate(lines) if name in line.split())
        words = lines[at].split()
        self.assertEqual(words[words.index(name) :][:4], [name, "CPU", "1-00:00:00", "12/256"])
        self.assertEqual(lines[at + 1].split(), ["GPU", "7-00:00:00", "low", "-"])
        self.assertNotIn("PARTITIONS", lines[1])
        self.assertNotIn(f"{name}: at most", " ".join(lines), "said once, in its column")
        self.assertLessEqual(max(map(len, shown(60))), 60)

    def test_each_figure_stands_beside_its_partitions(self):
        m = self.model()
        low = next(r for r in m["qos"] if r["name"] == "low")
        low["times"] = [
            {
                "jobs": None,
                "partitions": ["big"],
                "seconds": 30 * 86400,
                "preempts": [],
                "preempted_by": ["high"],
            },
            {
                "jobs": None,
                "partitions": ["small"],
                "seconds": 86400,
                "preempts": ["long"],
                "preempted_by": [],
            },
        ]
        m["partitions_shown"] = False  # said all the same: a figure needs its partitions
        text = ANSI.sub("", qos.show(render.Theme(color=False, cols=200), m)).splitlines()
        at = next(i for i, line in enumerate(text) if " low " in line)
        self.assertRegex(text[at], r"low +big +30-00:00:00 .* 10( |$)")
        self.assertEqual(text[at + 1].split(), ["small", "1-00:00:00", "long", "-"])
        self.assertEqual(text[at].index("big"), text[at + 1].index("small"))
        narrow = ANSI.sub("", qos.show(render.Theme(color=False, cols=30), m)).splitlines()
        at = next(i for i, line in enumerate(narrow) if line.strip() == "low" or line.endswith(" low"))
        record = narrow[at + 1 : at + 10]
        self.assertEqual([x.split()[-1] for x in record if "PARTITIONS" in x or "MAX WALL" in x],
                         ["big", "30-00:00:00", "small", "1-00:00:00"])  # fmt: skip
        self.assertNotIn("", record)

    def test_under_the_table_only_the_limits_per_person(self):
        """What a job gets when it names none and the GPUs a node gives are told by the user pages
        instead. A license nothing explains stands as it is: until 2026-12-31 every one was left out
        without a word, the one that holds a person to a single GPU job on high with them."""
        cfg = {"job_accounts": ["cpu", "gpu"]}
        license_said = {
            "On big and small (their QoS gpuq): at most license/high=1 per person.": {},
            "high and lab: at most 1 running GPU job per person, counted together.": {"high": "high", "lab": "high"},
            "high: at most 1 running GPU job per person.": {"high": "high"},
        }  # fmt: skip
        for said, licenses in license_said.items():
            with self.subTest(said):
                m = self.model(cfg={**cfg, "qos_licenses": licenses})
                text = ANSI.sub("", qos.show(render.Theme(color=True, cols=200), m))
                self.assertEqual([x.strip() for x in text.split("\n\n")[1].splitlines()], [
                    said,
                    "short: at most 256 CPUs (128 cores) per person.",
                    "Accounts cpu and gpu: at most 200 queued jobs per person, each.",
                ])  # fmt: skip

    def test_the_jobs_of_one_person_against_their_limit(self):
        """The use of the limit people meet first, beside the QoS it is of."""

        def job(user, name, tres, state="RUNNING"):
            return {"user_name": user, "qos": name, "job_state": [state], "tres_alloc_str": tres}

        gpus = "cpu=8,gres/gpu=4,gres/gpu:h100=4"
        jobs = {"jobs": [job("u1", "lab", gpus + ",license/high=1"), job("u1", "low", gpus), job("u1", "low", "cpu=2"),
                         job("u2", "high", gpus + ",license/high=1"), job("u1", "high", gpus, "PENDING")]}  # fmt: skip
        m = self.model(cfg={"qos_licenses": {"high": "high", "lab": "high"}}, jobs=jobs)
        use = {r["name"]: r["use"]["jobs"] for r in m["qos"]}
        one = {"used": 1, "limit": 1}
        self.assertEqual((use["high"]["gpu"], use["lab"]["gpu"], use["lab"]["any"]), (one, one, one))
        self.assertEqual(use["low"], {"any": {"used": 2, "limit": None}, "cpu": {"used": 1, "limit": None},
                                      "gpu": {"used": 1, "limit": None}})  # fmt: skip
        lines = ANSI.sub("", qos.show(render.Theme(color=False, cols=200), m)).splitlines()
        self.assertIn("RUNNING", lines[1])
        self.assertIn("1/1", next(x for x in lines if x.split()[1:2] == ["high"]))
        unread = self.model(cfg={"qos_licenses": {"high": "high"}}, usage=False)
        self.assertEqual(unread["qos"][1]["use"]["jobs"]["gpu"], {"used": None, "limit": 1})
        self.assertNotIn(
            "RUNNING", qos.show(render.Theme(color=False, cols=200), self.model()), "no such limit"
        )

    def test_a_qos_that_limits_every_job_counts_both_kinds(self):
        held = [{"user_name": "u1", "qos": "low", "job_state": ["RUNNING"], "tres_alloc_str": t}
                for t in ("cpu=2", "cpu=8,gres/gpu=4")]  # fmt: skip
        use = qos.own_use("u1", {"jobs": held}, quota.Teams({}, {}, None), {})
        row = {"name": "low", "gpu": {}, "per_user": {"tres": {}, "running_jobs": 3}}
        self.assertEqual(use(row, [])["jobs"], dict.fromkeys(("any", "cpu", "gpu"), {"used": 2, "limit": 3}))

    def test_every_account_where_the_site_names_none_for_jobs(self):
        self.assertEqual([a["account"] for a in self.model()["accounts"]], ["cpu", "gpu", "staff"])

    def test_the_partitions_own_limits_with_its_partitions(self):
        m = self.model(cfg={"qos_licenses": {"high": "high"}})
        m["partition_qos"]["gpuq"]["per_user"]["gres/gpu"] = 8
        text = ANSI.sub("", qos.show(render.Theme(color=True, cols=200), m))
        self.assertIn("On big and small (their QoS gpuq): at most 8 GPUs per person.", text)

    def test_tres_in_words(self):
        self.assertEqual(qos.tres_words({"cpu": 8, "gres/gpu": 2, "gres/gpu:a10": 1, "mem": 2048}),
                         "8 CPUs, 2 GPUs, 1 a10 GPU, 2G memory")  # fmt: skip


class OwnUseTests(unittest.TestCase):
    """2026-12-31: under `high` stood the GPUs of every team together, without a limit, and
    nothing of the CPUs one held of the 256 one may; and then under `low`, which has no quota of
    a team, the GPUs of one's team, as if they were one's own."""

    CFG = {"cpu_job_license": "cpu"}
    ASSOC = {"associations": [
        {"account": "root", "user": "", "parent_account": ""},
        *({"account": a, "user": "", "parent_account": "root",
           "max": {"tres": {"total": [{"type": "license", "name": "high_a10", "count": n}]}}}
          for a, n in (("red", 8), ("blue", 4))),
        {"account": "red1", "user": "", "parent_account": "red"},
        {"account": "staff", "user": "", "parent_account": "root"},
        *({"account": a, "user": u, "parent_account": "", "qos": ["low", "high", "lab"]}
          for a, u in (("red1", "ann"), ("red", "bob"), ("staff", "ann"), ("blue", "cat"), ("staff", "dan"))),
    ]}  # fmt: skip

    def use(self, who, **kw):
        tiers = {"qos": [_qos("high", 20, ["low"], per_user=[("license", "cpu", 256)]), _qos("low", 10),
                         dict(_qos("lab", 20), limits={"max": {"tres": {"total": [
                             {"type": "gres", "name": "gpu:a10", "count": 2}]}}})]}  # fmt: skip
        gpu = "cpu=8,gres/gpu={0},gres/gpu:a10={0}".format

        def job(n, tier, tres, user, account):
            return dict(running(n, tier, tres, user=user), account=account)

        jobs = {"jobs": [
            job(1, "high", "cpu=16,license/cpu=16", "ann", "red1"),
            job(2, "high", gpu(2), "ann", "staff"),  # not charged to the team: its quota counts no such job
            job(3, "high", gpu(3), "bob", "red"),
            job(4, "high", gpu(1), "cat", "blue"),
            job(5, "low", gpu(5), "bob", "red"),
            job(6, "low", "cpu=40,license/cpu=40", "bob", "red"),
            job(7, "low", "cpu=4,license/cpu=4", "ann", "red1"),
            job(8, "lab", gpu(1), "cat", "blue"),
            job(10, "low", gpu(2), "ann", "red1"),
            dict(job(9, "low", gpu(4), "ann", "red1"), job_state=["PENDING"], tres_alloc_str=""),
        ]}  # fmt: skip
        nodes = {"nodes": [{"name": "g1", "gres": "gpu:a10:8,gpu:b20:1"}]}
        rows = qos.build(tiers, self.ASSOC, jobs, who, cfg=self.CFG, nodes_data=nodes, **kw)["qos"]
        cell = lambda c: (c["used"], c["limit"])  # noqa: E731
        return {
            r["name"]: (cell(r["use"]["cpu"]), {k: cell(v) for k, v in r["use"]["gpu"].items()}) for r in rows
        }

    def test_ones_own_but_of_a_teams_quota_the_teams(self):
        self.assertEqual(self.use("ann"), {
            "low": ((4, None), {"a10": (2, None), "b20": (0, None)}),
            "high": ((16, 256), {"a10": (3, 8), "b20": (0, None)}),
            "lab": ((0, None), {"a10": (1, 2), "b20": (0, None)}),
        })  # fmt: skip

    def test_in_no_team_ones_own(self):
        self.assertEqual(self.use("dan")["high"], ((0, 256), {"a10": (0, None), "b20": (0, None)}))

    def test_usage_not_read_is_unknown_never_nothing(self):
        self.assertEqual(self.use("ann", usage=False)["high"],
                         ((None, 256), {"a10": (None, 8), "b20": (None, None)}))  # fmt: skip

    def test_a_qos_nobody_holds_is_named_only_beside_its_row(self):
        """A retired QoS stood in PREEMPTED BY, and had no row to look it up in."""
        tiers = {"qos": [_qos("high", 20, ["low"]), _qos("low", 10), _qos("old", 20, ["low"])]}
        by = lambda **kw: {r["name"]: r["preempted_by"]  # noqa: E731
                           for r in qos.build(tiers, self.ASSOC, None, "ann", **kw)["qos"]}["low"]  # fmt: skip
        self.assertEqual(by(), ["high"])
        self.assertEqual(by(show_all=True), ["high", "old"])


class ShowTests(unittest.TestCase):
    def lines(self, cols, m=None):
        out = qos.show(render.Theme(color=True, cols=cols), m or model())
        return [ANSI.sub("", x) for x in out.splitlines()]

    def test_fits_the_window(self):
        for cols in (70, 90, 120, 200):
            lines = self.lines(cols)
            table = lines[: lines.index("")]  # heading, header, rule and rows
            self.assertGreater(len(table), 5)
            for line in table:
                self.assertLessEqual(render.width(line), cols, (cols, line))

    def test_the_title_says_whose_the_figures_are(self):
        self.assertIn("in use by user14", self.lines(120)[0])
        m = model()
        m["teams_mine"] = ["t1", "t2"]
        self.assertIn("in use by user14 ", self.lines(120, m)[0])  # no quota: nothing is the teams'
        quota = lambda team, tier: {"team": team, "qos": tier, "gpu": {}}  # noqa: E731
        m["teams"] = [quota("t1", "hotfix"), quota("t2", "gone"), quota("t3", "hotfix")]
        self.assertIn("in use by user14, GPUs on hotfix by team t1 ", self.lines(120, m)[0])
        m["teams"].append(quota("t2", "hotfix"))
        self.assertIn("in use by user14, GPUs on hotfix by teams t1 and t2 ", self.lines(120, m)[0])

    def test_without_the_use_only_what_has_a_limit(self):
        rows = [{"use": {"jobs": dict.fromkeys(("any", "cpu", "gpu"), {"used": None, "limit": None}),
                         "cpu": {"used": None, "limit": None},
                         "gpu": {"a10": {"used": None, "limit": 4}, "a30": {"used": None, "limit": None}}}}]  # fmt: skip
        m = model(usage=False)
        for r in m["qos"]:
            r["use"] = rows[0]["use"]
        m["gpu_types"] = ["a10", "a30"]
        lines = self.lines(200, m)
        self.assertEqual(lines[1].split()[3:5], ["A10", "PREEMPTS"])
        self.assertNotIn("in use", lines[0])
        self.assertIn("-/4", lines[3])

    def test_yours_marked_and_data_lines_only(self):
        lines = self.lines(120)
        text = "\n".join(lines)
        self.assertRegex(text, r"(?m)^▌ hotfix ")
        self.assertIn("1 hidden (--all)", lines[0])  # a figure for the heading, not a sentence
        # What the table means is --help's; below the table only facts about this data.
        self.assertNotRegex(text, "MAX WALL means|Usage is every|QOSGrpGRES is waiting|limit of 0")

    def test_nobody(self):
        m = model("nobody")
        m["qos"] = []
        self.assertIn("nobody may not submit", qos.show(render.Theme(color=False), m))


class QuotaCellTests(unittest.TestCase):
    """One quota cell, shared by qos and sq's TEAMS: every case has the same shape, a
    figure right-aligned to the column then a trough, so the bars line up."""

    def cell(self, used, limit, figure_width=5, bar=4):
        t = render.Theme(color=False, ascii=True)
        return "".join(text for text, _ in qos.quota_cell(t, used, limit, bar, figure_width))

    def test_every_case_has_the_same_shape(self):
        self.assertEqual(self.cell(3, 6), "  3/6 ##--")
        self.assertEqual(self.cell(0, 0), "  0/0 ----")  # barred: 0, an empty trough
        self.assertEqual(self.cell(2, None), "  2/- ----")  # no limit at all
        dot = render.Theme(color=False, ascii=True).g["dot"]
        self.assertEqual(self.cell(None, 8), f"  {dot}/8 ----")  # usage unread: never 0
        self.assertEqual({len(self.cell(u, lim)) for u, lim in ((3, 6), (0, 0), (2, None), (14, 14))}, {10})

    def test_gpus_held_past_a_barred_quota_are_flagged(self):
        t = render.Theme(color=False, ascii=True)
        self.assertEqual(qos.quota_cell(t, 4, 0, 0)[0][1], "crit")
        self.assertEqual(qos.quota_cell(t, 0, 0, 0)[0][1], "faint")


class CommandTests(unittest.TestCase):
    def test_runs_against_fake_slurm(self):
        r = run_tool("qos", "--color", "always")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("QoS", r.stdout)
        self.assertIsNone(re.search("[–—·…]| -- ", r.stdout))

    def test_json_is_the_model(self):
        r = run_tool("qos", "--json", env={"QOS_OPTIONS": "--me"})
        data = json.loads(r.stdout)
        self.assertEqual(data["user"], "user1")
        self.assertGreater(len(data["qos"]), 2, "--json must ignore $QOS_OPTIONS")

    def test_help_explains_the_table(self):
        self.assertIn("A limit of 0 is not a full quota", run_tool("qos", "--help").stdout)

    def test_help_levels(self):
        self.assertIn("More: qos --help", run_tool("qos", "-h").stdout)
        self.assertIn("GrpTRES", run_tool("qos", "--help").stdout)

    def test_unknown_usage_is_not_zero(self):
        out = run_tool("qos", "--no-usage").stdout
        self.assertRegex(out, r" -/14 ")
        self.assertNotIn("Usage is every RUNNING job", out)

    def test_failed_usage_read_is_reported_not_zero(self):
        r = run_tool("qos", env={"FAKE_FAIL": "slurm_load_jobs error: Rate limit exceeded"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(
            "live usage unavailable: scontrol: slurm_load_jobs error: Rate limit exceeded", r.stdout
        )
        self.assertRegex(r.stdout, r" -/14 ")

    def test_stalled_usage_read_is_bounded(self):
        r = run_tool("qos", env={"FAKE_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(
            "live usage unavailable: scontrol: no answer in 1 s (slurmctld slow, or rate limiting", r.stdout
        )

    def test_stalled_accounting_read_fails_in_one_line(self):
        r = run_tool("qos", env={"FAKE_DBD_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 3)
        self.assertEqual(
            r.stderr.strip().splitlines(),
            ["qos: sacctmgr: no answer in 1 s (slurmctld slow, or rate limiting your requests)"],
        )

    def test_exit_codes(self):
        self.assertEqual(run_tool("qos", "--bogus").returncode, 2)
        missing = run_tool("qos", path=False)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("sacctmgr not found", missing.stderr)


if __name__ == "__main__":
    unittest.main()
