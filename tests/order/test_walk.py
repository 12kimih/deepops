"""Every list of hosts, GPU types, partitions, QoS, teams and jobs that people see stands in
the site's one order (cluster_tools.order), everything ascending: this walks what each program
prints for three made-up sites (made_up_sites) and fails on any list out of order.

A ranking by an amount (people by GPU hours, folders by size) is not such a list."""

import functools
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from made_up_sites import GPUS, ROOT, SITES

sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import component_expected  # noqa: E402
import deploy  # noqa: E402
import scenario  # noqa: E402
from cluster_bot import bans_blocks  # noqa: E402
from cluster_tools import (  # noqa: E402
    alert_notices,
    disk_report,
    energy_ledger,
    gpu_diag_idle,
    gpu_usage,
    io_report,
    maintenance_window,
    node_recovery,
    order,
    person_alerts,
    qos,
    rich,
    rules,
    site,
    site_usage,
    slurm,
    status_mail,
    usage_report,
    vocab,
)
from common import run_tool  # noqa: E402

LIB = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
# What prints one of these kinds and is not walked here, each with why.
ELSEWHERE = {
    "order.py": "the keys themselves (test_keys)",
    "quota.py": "the teams and their GPUs: tests/cluster-tools/test_quota.py, by sq and qos",
    "io_load.py": "a ranking by bytes; the hosts break ties alone",
    "pools.py": "the partitions' own order (tests/cluster-tools-lib/test_pools.py)",
    "rules.py": "its rows of accounts and QoS: tests/cluster-tools/test_usage.py OrderTests; of disks: disk_report",
}


class Answers:
    """A Prometheus that answers every query with one sample for each of METRICS."""

    def __init__(self, *metrics):
        self.metrics = metrics

    def query(self, expr, **_):
        return [{"metric": dict(m), "value": [0, "1"]} for m in self.metrics]


def read(text, names):
    """NAMES in the order TEXT first says each."""
    found = re.findall(r"[\w-]+", text)
    return [n for n in dict.fromkeys(found) if n in names]


def each_site(test):
    """TEST(self, made) for each site as a deploy would leave it, one subtest each."""

    @functools.wraps(test)
    def run(self):
        for made in SITES:
            facts, rule_file = made.write(self.dir)
            with self.subTest(site=made.name), mock.patch.object(site, "PATH", str(facts)), \
                    mock.patch.object(rules, "config_path", lambda path=str(rule_file): path):  # fmt: skip
                test(self, made)

    return run


class Walk(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def ascends(self, made, kind, names, what="", least=2):
        """The NAMES of KIND, as a list has them, are in the site's order."""
        names = list(names)
        want = [n for n in made.order[kind] if n in names]
        self.assertGreaterEqual(len(set(names)), least, f"{what}: a list of {names} shows no order")
        self.assertEqual(list(dict.fromkeys(names)), want, what)
        self.assertEqual(names, sorted(names, key=made.order[kind].index), what)

    def tool(self, made, name, *args):
        scene = self.dir / "scene"
        if not scene.exists():
            scenario.write(scene)
        facts, rule_file = made.write(self.dir)
        env = {
            "FIXTURES": str(scene),
            "USER": "user1",
            "COLUMNS": "200",
            "CLUSTER_TOOLS_USAGE_CONFIG": str(rule_file),
        }
        r = run_tool(name, *args, env=env, site=facts)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    # What the deploy publishes, and the keys that read it.

    def test_what_the_deploy_publishes(self):
        for made in SITES:
            with self.subTest(site=made.name):
                self.assertEqual(made.published(), made.order)

    @each_site
    def test_the_keys(self, made):
        for kind, names in made.order.items():
            with self.subTest(kind=kind):
                key = getattr(order, kind)
                self.assertEqual(
                    sorted(["new10", *reversed(names), "new9"], key=key), [*names, "new9", "new10"]
                )

    # sq and qos, and their JSON.

    @each_site
    def test_sq(self, made):
        data = json.loads(self.tool(made, "sq", "--json", "-a"))
        rows = data["resources"]
        self.ascends(made, "gpu_type", data["gpu_types"], "GPU types")
        for user in data["users"]:
            for held in user["gpus"].values():
                self.ascends(made, "gpu_type", held, "a person's GPUs", least=0)
        self.ascends(made, "qos", [r["qos"] for r in data["teams"]], "teams")
        self.ascends(made, "account", [r["team"] for r in data["teams"]], "teams")
        # A pool's partitions, then the nodes of each.
        groups, pool = {}, None
        for r in rows:
            if r["kind"] == "part":
                pool = r["name"]
                groups[pool] = []
            elif r["kind"] == "node" and pool:
                groups[pool].append(r["name"])
        # Partitions of one name are one pool (a10-1 and a10-2); the one that holds another's
        # nodes and more is last.
        a10 = ["a10-1", "a10-2"] if made.pool_order == "gpus" else ["a10-2", "a10-1"]
        self.assertEqual(list(groups), [*a10, "debug", "a30-1", "a30-2"])
        for name, nodes in groups.items():
            self.ascends(made, "host", nodes, name, least=1)
        self.jobs(made, data["jobs"], list(groups))
        # By its text too: the jobs as listed, a pending one above the running.
        listed = re.findall(
            r"(?m)^\W+(\d{5}) .* R ", self.tool(made, "sq", "-a", "--ascii", "--no-resources")
        )
        running = [str(j["id"]) for j in data["jobs"] if j["state"] == "R"]
        self.assertEqual(listed, running)

    def jobs(self, made, jobs, pools):
        """Those that wait, then those that run: each by pool, as the table below them, in it by
        node, QoS, user and job ID."""
        for state, least in (("PD", 2), ("R", 5)):
            listed = [j for j in jobs if j["state"] == state]
            self.assertGreaterEqual(len(listed), least)
            places = [
                (min(pools.index(p) for p in j["partition"].split(",") if p in pools),
                 made.order["host"].index(j["nodes"]) if state == "R" else 0,
                 made.order["qos"].index(j["qos"]), j["user"], j["id"]) for j in listed
            ]  # fmt: skip
            self.assertEqual(places, sorted(places))

    @each_site
    def test_the_jobs_of_one_node(self, made):
        """Slurm's own records, by order.record: what the messages, the bot and a window list."""

        def record(id, partition, nodes, qos, user="kim", state="RUNNING", priority=1):
            return {"job_id": id, "partition": partition, "nodes": nodes, "qos": qos, "job_state": [state],
                    "user_name": user, "priority": {"set": True, "infinite": False, "number": priority}}  # fmt: skip

        jobs = [
            record(1, "a10-1", "gpu8", "low"), record(2, "a10-2", "gpu1", "high_t1"),
            record(3, "a10-2", "gpu1", "low"), record(4, "a10-2", "gpu1", "high_t4"),
            record(5, "a10-2", "", "low", state="PENDING", priority=5),
            record(6, "a10-2", "", "high_t1", state="PENDING", priority=9), record(7, "cpu", "login1", "normal"),
            record(8, "a30-2", "gpu7", "low"), record(9, "a10-2,a30-2", "", "low", state="PENDING", priority=2),
            # Of one QoS by user, of one user by number, whatever Slurm starts first.
            record(12, "a10-2", "gpu1", "low", "ann"), record(10, "a10-2", "gpu1", "low", "lee"),
            record(11, "a10-2", "", "low", "ann", state="PENDING"),
            record(100, "a10-2", "", "low", state="PENDING", priority=99),
            # One that names two waits with the higher one's priority: right after its jobs.
            record(13, "a10-2", "", "high_t1,low", "ann", state="PENDING"),
        ]  # fmt: skip
        low, waits = [12, 3, 10], [11, 5, 9, 100, 6, 13]  # those that wait after those on a node
        want = {
            "nodes": [7, *low, 2, 4, *waits, 1, 8],
            "generations": [7, 1, *low, 2, 4, *waits, 8],
            "teams": [7, *low, 4, 2, *waits, 1, 8],
        }
        self.assertEqual([j["job_id"] for j in sorted(jobs, key=order.record)], want[made.name])
        ids = maintenance_window.affected_ids(jobs, maintenance_window.ALL)
        self.assertEqual([int(i) for i in ids], [i for i in want[made.name] if i not in waits])

    @each_site
    def test_qos(self, made):
        data = json.loads(self.tool(made, "qos", "--json", "--all"))
        self.ascends(made, "qos", [r["name"] for r in data["qos"]], "the QoS", least=8)
        self.ascends(made, "gpu_type", data["gpu_types"], "GPU types")
        for r in data["qos"]:
            self.ascends(made, "pool", r["partitions"], r["name"], least=0)
            self.ascends(made, "qos", r["preempts"], r["name"], least=0)
            self.ascends(made, "qos", r["preempted_by"], r["name"], least=0)
        text = self.tool(made, "qos", "--all", "--ascii")
        self.ascends(made, "qos", re.findall(r"(?m)^\W*(high_t\d|low|normal|hotfix)\b", text), "the table")

    @each_site
    def test_a_qos_quota_in_prometheus_order(self, made):
        gpus = "cpu=1,gres/gpu:a30=2,gres/gpu:a10=1"
        self.ascends(
            made,
            "gpu_type",
            read(qos.tres_words({"gpu:a30": 2, "gpu:a10": 1, "cpu": 3}), GPUS.values()),
            gpus,
        )

    # The messages and reports.

    def on_each(self, made, **more):
        """A sample for each host, the last first."""
        return [{"host": h, "node": h, **more} for h in reversed(made.order["host"])]

    @each_site
    def test_the_status_mail(self, made):
        api = Answers(*self.on_each(made))
        self.ascends(made, "host", [r[0] for r in status_mail.machines(api, [], 0)], "machines")
        self.ascends(made, "host", [r[0] for r in status_mail.gpu_nodes(api)], "GPU nodes")
        each = Answers(*({**m, "mountpoint": "/", "device": m["host"]} for m in self.on_each(made)))
        with mock.patch.object(status_mail, "percent", str):
            rows = [r[0].partition(":")[0] for r in status_mail.storage(each, ["/"]) if ":" in r[0]]
        self.ascends(made, "host", rows, "storage")
        fires = [{"state": "firing", "activeAt": "2026-01-01T00:00:00Z", "annotations": {"summary": f"{h} is down"},
                  "labels": {"alertname": "Down", "severity": "critical", "host": h}}
                 for h in reversed(made.order["host"])]  # fmt: skip
        each.get = lambda *_: {"data": {"alerts": fires}}
        with mock.patch.object(status_mail, "EXAMPLES", 99):
            said = status_mail.alerts(each)[1][0][2]
        self.ascends(made, "host", read(said, made.order["host"]), "alerts")

    @each_site
    def test_the_usage_report(self, made):
        rows = [
            {"user": u, "gpu_type": t, "qos": q, "held": 9.0, "idle": 0.0, "source": "s"}
            for u in ("ann", "bob") for t in ("a30", "a10") for q in ("high_t4", "low", "high_t1", "hotfix")
        ]  # fmt: skip
        table = rich.read(usage_report.hours_part(rows))
        head = next(line for line in table.splitlines() if "User" in line)
        self.ascends(made, "qos", read(head, made.order["qos"]), "the columns")
        self.ascends(
            made,
            "gpu_type",
            re.findall(r"(?m)^ann.*?\b(a\d0)\b|^ {3,}(a\d0)\b", table)[0][:1] + ("a30",),
            "types",
        )
        kinds = usage_report.kinds(rows)
        self.ascends(made, "gpu_type", [r["gpu_type"] for r in kinds], "types")
        for t in ("a10", "a30"):
            self.ascends(made, "qos", [r["qos"] for r in kinds if r["gpu_type"] == t], t)

    @each_site
    def test_the_nodes_out_and_a_persons_jobs(self, made):
        hosts = made.order["host"][1:]
        down = {"nodes": [{"name": h, "state": ["DOWN"], "gres": "", "reason": "x"} for h in reversed(hosts)]}
        self.ascends(made, "host", [r[0] for r in usage_report.parse_nodes(down)[1]], "nodes out")
        jobs = [{"user": "ann", "label": str(i), "order": order.job(["a10-2"], [h], id=i)}
                for i, h in enumerate(("gpu5", "gpu3", "gpu1"))]  # fmt: skip
        mine = usage_report.by_owner([*jobs, {"user": "ann", "label": "9"}])["ann"]
        place = {str(i): h for i, h in enumerate(("gpu5", "gpu3", "gpu1"))}
        self.ascends(made, "host", [place[j["label"]] for j in mine[:3]], "a person's jobs")
        self.assertEqual(mine[-1]["label"], "9", "one a rule ended holds no node: last")

    @each_site
    def test_the_disk_and_io_reports(self, made):
        keys = [(h, "/data") for h in reversed(made.order["host"])]
        self.ascends(made, "host", [h for h, _ in sorted(keys, key=disk_report.place_key)], "disks")
        hosts = made.order["host"]
        item = {
            "user": "ann",
            "mount": "/data",
            "share": 1.0,
            "seconds": 3.0,
            "logins": [],
            "nodes": [],
            "jobs": [(h, "7", 1.0) for h in reversed(hosts)],
        }
        self.ascends(made, "host", io_report.parts(item)[0]["hosts"], "a job's nodes")

    @each_site
    def test_the_energy_ledger(self, made):
        lines = [f"{h}: wall 3 min" for h in reversed(made.order["host"])]
        days = [x.partition(":")[0] for x in sorted(lines, key=energy_ledger._of_host)]
        self.ascends(made, "host", days, "what was not measured")

    @each_site
    def test_a_sites_other_servers(self, made):
        sources = [{"name": h, "url": f"http://{h}:9090"} for h in reversed(made.order["host"])]
        loaded = site_usage.load(sources, "c.json")
        self.ascends(made, "host", [s.name for s in loaded], "sources")

    @each_site
    def test_the_alerts_of_people_and_the_open_ones(self, made):
        rule = next(iter(person_alerts.TEXTS))
        each = Answers(*self.on_each(made, user="kim", user_rule=rule))
        self.ascends(made, "host", [i["host"] for i in person_alerts.collect(each)], "a person's alerts")
        group = {"labels": {"alertname": "HostDown"}, "alerts": [
            {"labels": {"host": h, "severity": "critical"}, "startsAt": "2026-01-01T00:00:00Z"}
            for h in reversed(made.order["host"])]}  # fmt: skip
        with mock.patch.object(alert_notices, "OPEN_HOSTS", 99):
            line = alert_notices._row(group)[3]
        self.ascends(made, "host", read(line, made.order["host"]), "an open alert's hosts")

    @each_site
    def test_the_nodes_gone_at_once_and_the_ones_to_diagnose(self, made):
        said, hosts = [], made.order["host"]
        found = dict.fromkeys(reversed(hosts), "capped")
        kept = {n: {"since": 0, "cycles": [], "total": 0, "last": 0, "status": ""} for n in found}
        nodes = [{"name": n, "state": ["DOWN"], "reason": ""} for n in found]
        cfg = {"mode": "enforce", "max_cycles": 3, "window_seconds": 86400}
        node_recovery.act(found, nodes, kept, cfg, 60, log=said.append,
                          down=lambda name, why, said=said: said.append(name))  # fmt: skip
        self.ascends(made, "host", [n for n in said if n in found], "nodes that did not answer")
        self.ascends(
            made,
            "gpu_type",
            read(gpu_diag_idle.node_gres({"gres": "gpu:a30:1,gpu:a10:2"}), GPUS.values()),
            "a request",
        )

    @each_site
    def test_the_gpus_of_a_job(self, made):
        gpus = [{"host": h, "device": f"nvidia{i}"} for h in ("gpu3", "gpu2") for i in (10, 9)]
        rows = [r["where"] for r in gpu_usage.prometheus_rows(Answers(*gpus), "7", 0, 600)]
        self.ascends(made, "host", [r.partition("/")[0] for r in rows], "a job's GPUs")
        self.assertEqual([r.partition("/")[2] for r in rows], ["nvidia9", "nvidia10"] * 2)

    @each_site
    def test_a_short_host_list(self, made):
        hosts = [slurm.hostnames(part)[0] for part in slurm.hostlist(["gpu7", "login1"]).split(",")]
        self.ascends(made, "host", hosts, "a host list")

    @each_site
    def test_the_bans(self, made):
        said = bans_blocks.by_reason({h: ValueError(h[::-1]) for h in reversed(made.order["host"])})
        self.ascends(made, "host", read(said, made.order["host"]), "hosts whose bans could not be read")

    # What an administrator's programs say.

    @each_site
    def test_the_deploys_plan_and_what_a_change_moves(self, made):
        hosts = made.order["host"]
        behind = [{"host": h, "component": "nhc", "playbook": "p/nhc.yml"} for h in reversed(hosts)]
        self.ascends(made, "host", deploy.plan(behind, [], hosts=hosts)[0][0][1], "the plan")
        after = {h: {"nhc": "b"} for h in reversed(hosts)}
        self.ascends(made, "host", component_expected.changes({}, after, hosts), "changes")
        self.ascends(made, "host", component_expected.moved({}, after, hosts), "moved")

    def test_a_host_no_site_names_goes_by_its_number(self):
        with mock.patch.object(site, "info", lambda path=None: {"hosts": ["zhead"]}):
            self.assertEqual(
                sorted(["node10", "zhead", "node2"], key=order.host), ["zhead", "node2", "node10"]
            )
            self.assertEqual(slurm.hostlist(["node10-ib", "node2-ib", "a"]), "a,node[2,10]-ib")

    def test_the_gpu_generations(self):
        """The oldest first, the consumer cards before the others of one generation."""
        types = [
            "titan_v",
            "v100",
            "2080_ti",
            "rtx_8000",
            "a40",
            "a10",
            "h100",
            "h200",
            "4090",
            "rtx_6000_ada",
            "b200",
        ]
        with mock.patch.object(site, "info", lambda path=None: {}):
            self.assertEqual(sorted(reversed(types), key=vocab.gpu_order), types)


class Walked(unittest.TestCase):
    def test_every_program_that_sorts_one_of_these_kinds_is_walked(self):
        said = Path(__file__).read_text()
        for path in sorted(LIB.glob("*.py")):
            text = path.read_text()
            if re.search(r"\border\.(host|gpu_type|pool|account|qos|job|waiting|record)\b", text):
                with self.subTest(path.name):
                    walked = re.search(rf"\b{path.stem}\.|\"{path.stem}\"", said) is not None
                    self.assertTrue(
                        walked or path.name in ELSEWHERE, "walk what it prints, or say where that is"
                    )


if __name__ == "__main__":
    unittest.main()
