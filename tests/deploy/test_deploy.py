"""scripts/deepops/deploy.py: what is behind, in the deploy's order, each playbook by
itself; a failure stops no other, but a refused password or the package's playbook does;
and the password really reaches sudo."""

import base64
import datetime
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import types
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import component_expected  # noqa: E402
import deploy  # noqa: E402
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402


# What main() reads of the Monitoring it asked, with no run of an earlier deploy unfinished.
ASKED = types.SimpleNamespace(
    cluster="a", state=types.SimpleNamespace(playbooks={}, holds={}, sources={}), hosts=[], unported={}
)


def behind(host, component, playbook):
    return {"host": host, "component": component, **({"playbook": playbook} if playbook else {})}


class Plan(unittest.TestCase):
    RANKS = ["playbooks/a/tools.yml", "playbooks/a/one.yml", "playbooks/a/two.yml"]
    SAMPLES = [
        behind("n2", "two", "playbooks/a/two.yml"),
        behind("n1", "two", "playbooks/a/two.yml"),
        behind("n1", "extra", "playbooks/a/two.yml"),
        behind("n1", "other", "playbooks/b/other.yml"),
        behind("n1", "tools", "playbooks/a/tools.yml"),
        behind("n1", "facts", ""),
    ]

    def test_the_deploys_order_then_the_rest(self):
        runs, rest = deploy.plan(self.SAMPLES, self.RANKS)
        self.assertEqual(
            runs,
            [
                ("playbooks/a/tools.yml", ["n1"], ["tools"]),
                ("playbooks/a/two.yml", ["n1", "n2"], ["extra", "two"]),
                ("playbooks/b/other.yml", ["n1"], ["other"]),
            ],
        )
        self.assertEqual(rest, ["facts"])

    def test_limited(self):
        self.assertEqual(
            [r[0] for r in deploy.plan(self.SAMPLES, self.RANKS, limit=("n2",))[0]], [self.RANKS[2]]
        )
        self.assertEqual(
            [r[0] for r in deploy.plan(self.SAMPLES, self.RANKS, only=("two",))[0]], [self.RANKS[2]]
        )
        self.assertNotIn(
            self.RANKS[2], [r[0] for r in deploy.plan(self.SAMPLES, self.RANKS, skip=("two",))[0]]
        )

    def test_a_picked_playbook_brings_the_package_the_rest_need(self):
        """--only roster was refused on every host whose package was behind (2026-12-23)."""
        samples = [
            behind("n1", "two", "playbooks/a/two.yml"),
            behind("n2", "one", "playbooks/a/one.yml"),
            behind("n1", "tools", "playbooks/a/tools.yml"),
            behind("n2", "tools", "playbooks/a/tools.yml"),
        ]

        def picked(**kw):
            return [(p, h) for p, h, _ in deploy.plan(samples, self.RANKS, first=self.RANKS[:1], **kw)[0]]

        self.assertEqual(picked(only=("two",)), [(self.RANKS[0], ["n1"]), (self.RANKS[2], ["n1"])])
        self.assertEqual(picked(only=("two",), skip=("tools",)), [(self.RANKS[2], ["n1"])])
        self.assertEqual(picked(only=("tools",)), [(self.RANKS[0], ["n1", "n2"])])
        self.assertEqual(picked(only=("two",), limit=("n2",)), [], "nothing picked, nothing brought")

    def test_the_repositorys_order(self):
        ranks = deploy.order()
        self.assertEqual(ranks[0], "playbooks/slurm-cluster/cluster-tools.yml")
        self.assertEqual(len(ranks), len(set(ranks)))
        self.assertEqual([p for p in ranks if not (ROOT / p).is_file()], [])
        self.assertLess(
            ranks.index("playbooks/generic/nfs-server.yml"), ranks.index("playbooks/generic/nfs-client.yml")
        )

    def test_an_import_outside_the_tree_is_listed_and_not_read(self):
        """A git tree has no submodule's files: Kubespray's cluster.yml read as None
        stopped the walk with a TypeError (sync.py, 2026-12-13)."""
        files = {
            "playbooks/k8s.yml": "- import_playbook: ../submodules/ks/cluster.yml\n- import_playbook: a/b.yml\n",
            "playbooks/a/b.yml": "- import_playbook: ../c.yml\n",
            "playbooks/c.yml": "",
        }
        self.assertEqual(
            deploy.repo_files.imports(files.get, "playbooks/k8s.yml"),
            ["submodules/ks/cluster.yml", "playbooks/a/b.yml", "playbooks/c.yml"],
        )

    def test_a_site_runs_its_own_kinds_order(self):
        """A standalone servers' site ran in the Slurm deploy's order, which lacks their
        own plays (tigervnc): they came last, after the plays that need them."""
        behind = ["playbooks/generic/tigervnc.yml", "playbooks/generic/locale.yml"]
        ranks = deploy.order(behind=behind)
        server = [
            p
            for p in ranks[1:]
            if p
            in deploy.repo_files.imports(lambda r: (ROOT / r).read_text(), "playbooks/server-cluster.yml")
        ]
        self.assertEqual(ranks[1:], server, "only the server deploy's playbooks, in its order")
        self.assertIn("playbooks/generic/tigervnc.yml", ranks)


class Monitor(unittest.TestCase):
    """Where deploy.py asks what is behind: the config's own Prometheus, reached through
    Ansible. It read the URL of the machine it ran on, and so told another cluster's
    backlog when run for the standalone servers (2026-12-14). Each question goes to every
    Prometheus in one Ansible run: one per server and question, one after another, took
    seven minutes for five servers (2026-12-14)."""

    def config(self, inventory, host_vars=None, scope=None):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / "inventory").write_text(textwrap.dedent(inventory))
        if host_vars:
            (d / "host_vars").mkdir()
            for host, text in host_vars.items():
                (d / "host_vars" / f"{host}.yml").write_text(text)
        if scope:
            (d / "group_vars").mkdir()
            (d / "group_vars" / "all.yml").write_text(f"monitoring_scope: {scope}\n")
        return d

    SERVERS = "[server-cluster]\ns1\ns2\ns3\n[server-metric]\ns3\ns2\n"
    STATES = {}

    def servers(self, host_vars=None, scope=None):
        """(the servers' config, its expected state): the state, seconds to compute, once
        for each scope (a port does not change it)."""
        config = self.config(self.SERVERS, host_vars, scope)
        if scope not in self.STATES:
            self.STATES[scope] = component_expected.state(config)
        return config, self.STATES[scope]

    def monitoring(self, answer, scope=None):
        """A Monitoring of the servers (monitoring_scope SCOPE) whose ansible runs give
        ANSWER(module, host, args) as each host's result (None: unreachable), and the
        (hosts, module, {host: args}) of each run."""
        runs = []

        def run(a, **kw):
            hosts, module = a[1].split(","), a[3]
            args = json.loads(Path(a[7].removeprefix("@")).read_text())["deploy_args"]
            template = json.loads(a[5])
            self.assertEqual(set(template), {k for v in args.values() for k in v})
            runs.append((hosts, module, args))
            results = {h: answer(module, h, args[h]) for h in hosts}
            out = {h: r for h, r in results.items() if r is not None}
            return subprocess.CompletedProcess(
                a, 0 if len(out) == len(hosts) else 4,
                json.dumps({"plays": [{"tasks": [{"hosts": out}]}]}), "s2 | UNREACHABLE",
            )  # fmt: skip

        config, state = self.servers(scope=scope)
        return deploy.Monitoring(config, run=run, sleep=lambda s: None, state=state), runs

    def test_the_first_host_prometheus_is_on_at_its_port(self):
        config, state = self.servers()
        found = deploy.Monitoring(config, state=state).prometheuses
        self.assertEqual([(p.host, p.port) for p in found], [("s2", 9090)])
        self.assertEqual(found[0].expected, "/var/lib/deepops/expected/component-expected.prom")
        config, state = self.servers({"s2": "prometheus_port: 9191\n"})
        moved = deploy.Monitoring(config, state=state).prometheuses
        self.assertEqual([(p.host, p.port) for p in moved], [("s2", 9191)])

    def test_each_server_watching_itself_is_asked(self):
        """monitoring_scope host: every Prometheus watches its own host alone, so each says
        what of its host is behind; cluster: the first says it for all."""
        config, state = self.servers()
        self.assertEqual([p.host for p in deploy.Monitoring(config, state=state).prometheuses], ["s2"])
        config, state = self.servers(scope="host")
        self.assertEqual([p.host for p in deploy.Monitoring(config, state=state).prometheuses], ["s2", "s3"])

    def test_a_config_without_prometheus_is_said(self):
        with self.assertRaises(SystemExit) as said:
            deploy.Monitoring(self.config("[server-cluster]\ns1\n"), state=mock.Mock(states={}))
        self.assertIn("runs Prometheus", str(said.exception))

    def test_each_question_is_one_run_for_every_prometheus(self):
        found = {"json": {"data": {"result": [{"metric": {"a": "x"}, "value": [1, "1"]}]}}}
        m, runs = self.monitoring(lambda module, host, args: found, scope="host")
        self.assertEqual(m.ask(m.prometheuses, 'count by (a) (b{c="d e"})'), [{"a": "x"}, {"a": "x"}])
        self.assertEqual(len(runs), 1)
        hosts, module, args = runs[0]
        self.assertEqual((hosts, module), (["s2", "s3"], "ansible.builtin.uri"))
        self.assertEqual(
            args["s2"]["url"],
            "http://127.0.0.1:9090/api/v1/query?query=count%20by%20%28a%29%20%28b%7Bc%3D%22d%20e%22%7D%29",
        )

    def test_what_every_prometheus_says_alike_is_said_once(self):
        held = {"json": {"data": {"result": [{"metric": {"host": "s2", "component": "people"}}]}}}
        config, state = self.servers(scope="host")

        def run(a, **kw):
            hosts = a[1].split(",")
            if a[3] == "ansible.builtin.slurp":
                text = base64.b64encode(
                    json.dumps({"components": {"prometheus": {"state": "present"}}}).encode()
                )
                out = {h: {"content": text.decode()} for h in hosts}
            elif a[3] == "ansible.builtin.copy":
                out = {h: {"changed": False} for h in hosts}
            elif "os_updates_component_source_info" in urllib.parse.unquote(
                Path(a[7].removeprefix("@")).read_text()
            ):
                out = {h: {"json": {"data": {"result": []}}} for h in hosts}
            else:
                out = {h: held for h in hosts}
            return subprocess.CompletedProcess(a, 0, json.dumps({"plays": [{"tasks": [{"hosts": out}]}]}), "")

        with mock.patch.object(deploy.Monitoring, "textfile", lambda self: "state"):
            found, *_ = deploy.monitoring(config, run=run, sleep=lambda s: None, state=state)
        self.assertEqual(found, [{"host": "s2", "component": "people"}])

    def test_an_argument_holding_a_template_is_refused(self):
        m, _ = self.monitoring(lambda module, host, args: {})
        with self.assertRaises(ValueError):
            m.tasks("ansible.builtin.stat", {"s2": {"path": "/x/{{ y }}"}})

    def test_a_failed_query_or_run_is_said(self):
        m, _ = self.monitoring(lambda module, host, args: {"failed": True, "msg": "Status code was 400"})
        with self.assertRaises(SystemExit) as said:
            m.ask(m.prometheuses, "up")
        self.assertIn("Status code was 400", str(said.exception))
        m, _ = self.monitoring(lambda module, host, args: None)
        with self.assertRaises(SystemExit) as said:
            m.ask(m.prometheuses, "up")
        self.assertIn("could not reach s2", str(said.exception))
        self.assertIn("UNREACHABLE", str(said.exception))

    def test_a_server_that_is_off_is_said_and_the_rest_deployed(self):
        """Two of five standalone servers lost their power, and nothing could be deployed
        to the other three: one unreachable Prometheus ended the whole command."""
        text = base64.b64encode(json.dumps({"components": {"prometheus": {"state": "present"}}}).encode())
        m, runs = self.monitoring(
            lambda module, host, args: None if host == "s2" else {"content": text.decode()}, scope="host"
        )
        self.assertEqual(m.deployed(), {"s3": True})
        self.assertEqual([p.host for p in m.prometheuses], ["s3"], "no later question goes to it")
        config, state = self.servers(scope="host")

        def deployed(self):
            self.prometheuses = [p for p in self.prometheuses if p.host != "s2"]
            return {"s3": True}

        with mock.patch.object(deploy.Monitoring, "deployed", deployed), \
                mock.patch.object(deploy.Monitoring, "refresh", lambda self, p: {}), \
                mock.patch.object(deploy.Monitoring, "ask", lambda self, p, expr: []):  # fmt: skip
            said = []
            deploy.monitoring(config, say=said.append, state=state)
        self.assertEqual(
            said, ["s2 cannot be reached: nothing is deployed there now. Run this again once back"]
        )
        m, _ = self.monitoring(lambda module, host, args: None, scope="host")
        with self.assertRaises(SystemExit) as every:
            m.deployed()
        self.assertIn("could not reach s2, s3", str(every.exception))

    def test_prometheus_is_deployed_where_the_record_names_it(self):
        """A new cluster's first deploy.py had no monitoring to ask and stopped
        (2026-12-14): the host's component record says whether it has one yet."""

        def record(components):
            text = json.dumps({"components": components}).encode()
            return lambda module, host, args: {"content": base64.b64encode(text).decode()}

        m, runs = self.monitoring(record({"prometheus": {"state": "present"}}))
        self.assertEqual(m.deployed(), {"s2": True})
        self.assertEqual(
            runs[0][1:],
            ("ansible.builtin.slurp", {"s2": {"src": "/etc/ansible/facts.d/deepops_components.fact"}}),
        )
        self.assertEqual(
            self.monitoring(record({"docker": {"state": "present"}}))[0].deployed(), {"s2": False}
        )
        self.assertEqual(
            self.monitoring(record({"prometheus": {"state": "absent"}}))[0].deployed(), {"s2": False}
        )
        gone = {"failed": True, "msg": "file not found: /etc/ansible/facts.d/deepops_components.fact"}
        self.assertEqual(self.monitoring(lambda module, host, args: gone)[0].deployed(), {"s2": False})
        with self.assertRaises(SystemExit) as said:
            self.monitoring(lambda module, host, args: {"failed": True, "msg": "Permission denied"})[
                0
            ].deployed()
        self.assertIn("Permission denied", str(said.exception))

    def test_where_no_prometheus_was_deployed_all_its_hosts_get_is_behind(self):
        config, state = self.servers(scope="host")
        asked = []

        def deployed(self):
            return {p.host: p.host == "s2" for p in self.prometheuses}

        def ask(self, prometheuses, expr):
            asked.append(([p.host for p in prometheuses], expr))
            return (
                [{"host": "s2", "component": "nhc", "playbook": "playbooks/x.yml"}]
                if expr == deploy.BEHIND
                else []
            )

        with mock.patch.object(deploy.Monitoring, "deployed", deployed), \
                mock.patch.object(deploy.Monitoring, "refresh", lambda self, p: {}), \
                mock.patch.object(deploy.Monitoring, "ask", ask):  # fmt: skip
            said = []
            behind, unreported, *_ = deploy.monitoring(config, say=said.append, state=state)
        self.assertEqual([h for h, _ in asked], [["s2"]] * 4)
        self.assertEqual(unreported, ["s3"], "a new host exports no record yet")
        self.assertIn("no Prometheus deployed on s3 yet: all of s3 counts as behind", said)
        self.assertIn({"host": "s2", "component": "nhc", "playbook": "playbooks/x.yml"}, behind)
        new = {s["component"]: s["playbook"] for s in behind if s["host"] == "s3"}
        self.assertEqual(new.get("prometheus"), "playbooks/slurm-cluster/prometheus.yml")
        # The config cannot say whether s3 has GPUs or a BMC: its playbooks look there.
        self.assertEqual(new.get("dcgm_exporter"), "playbooks/slurm-cluster/nvidia-dcgm-exporter.yml")
        self.assertIn("ipmi_exporter", new)
        # As the rule has it: what the deploy only keeps where it is (a server role the
        # site does not switch on) is nobody's to deploy.
        self.assertNotIn("nfs", new)
        self.assertFalse(
            [s for s in behind if s["host"] == "s1"], "s1 is watched by no Prometheus of its own"
        )

    def test_a_host_that_exports_no_record_is_said_and_its_records_start_first(self):
        """No host of a cluster had roles/os_updates, which exports the component
        records: the rules judged none of them, and deploy.py said "nothing is behind"
        while the roster's and cluster.json's changes waited (2026-12-15)."""
        config, state = self.servers()

        def ask(self, prometheuses, expr):
            if expr == deploy.rule(deploy.UNREPORTED):
                return [{"host": "s1"}, {"host": "s3"}]
            if expr == deploy.BEHIND:
                return [{"host": "s1", "component": "os_updates", "reason": "never",
                         "playbook": "playbooks/generic/os-updates.yml"}]  # fmt: skip
            return []

        with mock.patch.object(deploy.Monitoring, "deployed", lambda self: {p.host: True for p in self.prometheuses}), \
                mock.patch.object(deploy.Monitoring, "refresh", lambda self, p: {}), \
                mock.patch.object(deploy.Monitoring, "ask", ask):  # fmt: skip
            said = []
            behind, unreported, *_ = deploy.monitoring(config, say=said.append, state=state)
        self.assertEqual(unreported, ["s1", "s3"])
        # judged here as a new host is: a Prometheus whose rules predate the record says
        # nothing of them
        new = {(s["host"], s["component"]): s["playbook"] for s in behind}
        self.assertEqual(new[("s3", "os_updates")], "playbooks/generic/os-updates.yml")
        self.assertIn(("s1", "sshd"), new)
        self.assertIn("os_updates_component_source_info", deploy.rule(deploy.UNREPORTED))
        with self.assertRaises(KeyError):
            deploy.rule("deepops:no_such:info")
        self.assertEqual(
            said,
            ["s1, s3 export no component record (os_updates not deployed there): nothing there can be "
             "compared, so all it should have counts as behind, os_updates first"],
        )  # fmt: skip
        ranks = deploy.order(behind=[s["playbook"] for s in behind], records_first=True)
        self.assertEqual(
            ranks[:2], ["playbooks/slurm-cluster/cluster-tools.yml", "playbooks/generic/os-updates.yml"]
        )
        self.assertEqual(len(ranks), len(set(ranks)))
        self.assertGreater(deploy.order().index("playbooks/generic/os-updates.yml"), 1, "only then")

    def refresh(self, changed=True, failed=False, scraped_at=50.0, evaluated=None, real=False, scope=None):
        """refresh() over hosts whose Prometheus first scrapes the written file at
        SCRAPED_AT (None: never) and then every 15 s, its clock moved by the waits alone;
        it evaluates the rules 0.25 s before each scrape, as a live one did, or last at
        EVALUATED (Unix time): (its answer, what it wrote, the modules run)."""
        wrote, now = [], [40.0]

        def last(first):  # the latest of first + 15 k at or before now
            return None if first is None or now[0] < first else first + 15 * ((now[0] - first) // 15)

        def stamp(t):
            return (
                datetime.datetime.fromtimestamp(t, datetime.UTC).isoformat(timespec="microseconds")[:-6]
                + "123Z"
            )

        def answer(module, host, args):
            if module == "ansible.builtin.copy":
                wrote.append(Path(args["src"]).read_text())
                return {"failed": True, "msg": "Permission denied"} if failed else {"changed": changed}
            if module == "ansible.builtin.stat":
                return {"stat": {"mtime": 40.7}}
            if "/api/v1/rules" in args["url"]:
                at = evaluated if evaluated is not None else last((scraped_at or 50.0) - 0.25) or 0.0
                groups = [
                    {"rules": [{"name": "x"}]},
                    {"rules": [{"name": deploy.BEHIND}], "lastEvaluation": stamp(at)},
                ]
                return {"json": {"data": {"groups": groups}}}
            url = urllib.parse.unquote(args["url"])
            assert f'node_textfile_mtime_seconds{{host="{host}"' in url and url.endswith(" == 40"), url
            seen = last(scraped_at)
            return {"json": {"data": {"result": [] if seen is None else [{"value": [now[0], "40"]}]}}}

        m, runs = self.monitoring(answer, scope=scope)
        m.sleep = lambda s: now.__setitem__(0, now[0] + s)
        if not real:  # the textfile takes seconds; one test makes it
            m.textfile = lambda: "state"
        done = m.refresh(m.prometheuses, wait=60, every=10)
        return done, wrote, [(r[0], r[1]) for r in runs]

    def test_the_expected_state_is_written_and_read_before_the_list(self):
        """A Prometheus on another machine kept its last prometheus.yml run's export, so
        the list missed every change since (2026-12-14)."""
        done, wrote, runs = self.refresh(real=True)
        self.assertEqual(done, {"s2": True})
        self.assertIn("deepops_component_expected_state_info{", wrote[0])
        self.assertEqual([m for _, m in runs[:2]], ["ansible.builtin.copy", "ansible.builtin.stat"])

    def test_what_is_behind_is_worked_out_in_one_evaluation(self):
        """refresh() waits for the group of BEHIND: a record it reads from another group,
        evaluated at another time, still held the state before (2026-12-24)."""
        groups = [
            g["rules"] for f in deploy.RULES.glob("*.yml") for g in yaml_load.load(f.read_text())["groups"]
        ]
        made = {r["record"]: i for i, rules in enumerate(groups) for r in rules if "record" in r}
        for wanted in (deploy.BEHIND, "deepops:image_component_behind:info"):
            earlier = set()
            for r in groups[made[wanted]]:
                if "record" in r:
                    reads = set(re.findall(r"deepops:\w+:\w+", r["expr"])) - {r["record"]}
                    with self.subTest(record=r["record"]):
                        self.assertEqual(sorted(reads - earlier), [], "made before it, in its group")
                    earlier.add(r["record"])

    def test_every_prometheus_is_waited_for_together(self):
        done, wrote, runs = self.refresh(scope="host")
        self.assertEqual(done, {"s2": True, "s3": True})
        self.assertEqual(len(wrote), 2)
        self.assertTrue(all(hosts == ["s2", "s3"] for hosts, _ in runs), runs)

    def test_an_unchanged_state_is_not_waited_for(self):
        done, _, runs = self.refresh(changed=False)
        self.assertEqual((done, runs), ({"s2": True}, [(["s2"], "ansible.builtin.copy")]))

    def test_rules_not_yet_run_on_the_new_file_are_waited_for_and_said(self):
        with mock.patch("builtins.print") as said:
            self.assertEqual(self.refresh(scraped_at=None)[0], {"s2": False})
            self.assertEqual(self.refresh(evaluated=49.0)[0], {"s2": False})
            # between the scrape (51) and the first answer with it (60), 2026-12-24
            self.assertEqual(self.refresh(scraped_at=51.0, evaluated=55.0)[0], {"s2": False})
            self.assertEqual(self.refresh(failed=True)[0], {"s2": False})
        self.assertEqual(len(said.call_args_list), 4)
        self.assertIn("Permission denied", said.call_args_list[3].args[0])


class Runs(unittest.TestCase):
    RUNS = [(p, ["n1"], []) for p in ("tools", "one", "two")]

    def go(self, codes, first=("tools",), missed=None):
        missed = missed or {}
        ran = []

        def run(playbook, hosts, password):
            ran.append(playbook)
            return codes.get(playbook, 0), set(hosts) - set(missed.get(playbook, ()))

        done = deploy.deploy(self.RUNS, "x", first=first, run=run, say=lambda *a, **k: None)
        self.assertEqual([p for p, _ in done.took], ran)
        return done.failed, ran

    def test_a_failure_stops_no_other(self):
        self.assertEqual(self.go({"one": 2}), ([("one", "exit 2")], ["tools", "one", "two"]))
        self.assertEqual(self.go({"one": 4}), ([("one", "exit 4")], ["tools", "one", "two"]))

    def test_a_run_that_reached_not_every_host_failed(self):
        """A playbook whose plays default to a group the inventory has not ran on no host
        and ended well, its host still behind (2026-12-18)."""
        self.assertEqual(
            self.go({}, missed={"one": ["n1"]}), ([("one", "no play ran on n1")], ["tools", "one", "two"])
        )

    def test_a_refused_password_is_tried_once_and_the_package_goes_first(self):
        left = [("one", "not run"), ("two", "not run")]
        self.assertEqual(self.go({"tools": 4}, first=()), ([("tools", "exit 4"), *left], ["tools"]))
        self.assertEqual(self.go({"tools": 2}), ([("tools", "exit 2"), *left], ["tools"]))

    def test_the_closing_says_each_playbooks_time_slowest_first(self):
        self.assertEqual(
            deploy.times([("a", 5.4), ("b", 754.0), ("c", 61)]),
            ["    12:34  b", "     1:01  c", "     0:05  a"],
        )

    def preview(self, codes=(), at_once=8):
        """deploy() over previews(): (what failed, the playbooks run, how many at once at
        most, what was shown)."""
        codes, ran, now, most = dict(codes), [], set(), []
        lock, together = threading.Lock(), threading.Barrier(2)

        def run(playbook, hosts, password, check, out):
            self.assertTrue(check)
            with lock:
                ran.append(playbook)
                now.add(playbook)
                most.append(len(now))
            if playbook != "tools":
                together.wait(30)  # each waits for the other: they must run side by side
            out.write(f"output of {playbook}\n".encode())
            with lock:
                now.discard(playbook)
            return codes.get(playbook, 0), set(hosts)

        shown = io.TextIOWrapper(io.BytesIO())
        with mock.patch.object(deploy, "run", run), mock.patch.object(sys, "stdout", shown):
            left = deploy.previews(self.RUNS, "x", at_once)
            failed = deploy.deploy(self.RUNS, "x", first=("tools",), run=lambda *_: next(left)).failed
            left.close()
        shown.flush()
        return failed, ran, max(most), shown.buffer.getvalue().decode()

    def test_previews_run_side_by_side_after_the_first_and_are_shown_in_order(self):
        failed, ran, most, shown = self.preview({"one": 2})
        self.assertEqual(
            (failed, ran[0], sorted(ran[1:]), most), ([("one", "exit 2")], "tools", ["one", "two"], 2)
        )
        self.assertEqual(re.findall(r"output of (\w+)", shown), ["tools", "one", "two"])

    def test_a_first_preview_that_fails_ends_the_rest(self):
        failed, ran, _, _ = self.preview({"tools": 4})
        self.assertEqual(ran, ["tools"])
        self.assertEqual(failed, [("tools", "exit 4"), ("one", "not run"), ("two", "not run")])

    def sudo(self, password):
        """What sudo got: (exit code, its arguments, the password it read)."""
        with tempfile.TemporaryDirectory() as d:
            play, hosts = Path(d) / "play.yml", Path(d) / "hosts"
            hosts.write_text("localhost ansible_connection=local\n")
            play.write_text(
                textwrap.dedent(f"""\
                - hosts: localhost
                  gather_facts: false
                  tasks:
                    - ansible.builtin.command: "true"
                      become: true
                      vars: {{ansible_become_exe: {d}/sudo}}
                """)
            )
            fake = Path(d) / "sudo"
            # Its arguments; with a prompt (-p TEXT) TEXT, then the password from its standard input;
            # then the command, from /bin/sh on.
            fake.write_text(
                f'#!/bin/sh\nprintf "%s " "$@" > {d}/args\n'
                'p=; for a; do [ "$p" = -p ] && { printf "%s" "$a" >&2; read -r word; '
                f'printf "%s" "$word" > {d}/got; }}; p=$a; done\n'
                'while [ "$1" != /bin/sh ]; do shift || exit 9; done\nexec "$@"\n'
            )
            fake.chmod(0o755)
            env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_INVENTORY=str(hosts))
            with mock.patch.dict("os.environ", env, clear=True):
                code, reached = deploy.run(str(play), ["localhost"], password)
            self.assertEqual(reached, {"localhost"})
            got = Path(d) / "got"
            return code, (Path(d) / "args").read_text().split(), got.read_text() if got.exists() else None

    def test_the_password_reaches_sudo(self):
        code, _, got = self.sudo("pa ss'w$rd")
        self.assertEqual((code, got), (0, "pa ss'w$rd"))

    def test_an_empty_password_gives_sudo_none(self):
        """Ansible refused an empty password file, so no host whose sudo asks for none
        could be deployed (2026-12-14)."""
        code, args, got = self.sudo("")
        self.assertEqual((code, got), (0, None))
        self.assertIn("-n", args, "sudo never waits for a password")


class Command(unittest.TestCase):
    def test_the_roster_is_applied_by_its_tag(self):
        """Its playbook imports whole component playbooks, for their people's share."""
        self.assertEqual(deploy.command("playbooks/a.yml", ["n1", "n2"]), ["-l", "n1,n2", "playbooks/a.yml"])
        for playbook, tag in deploy.TAGS.items():
            self.assertTrue((ROOT / playbook).is_file(), playbook)
            self.assertEqual(deploy.command(playbook, ["n1"]), ["-l", "n1", playbook, "--tags", tag])

    def test_a_preview_changes_nothing(self):
        for playbook in ("playbooks/a.yml", *deploy.TAGS):
            self.assertEqual(
                deploy.command(playbook, ["n1"], check=True),
                [*deploy.command(playbook, ["n1"]), "--check", "--diff"],
            )

    def test_a_one_play_playbook_is_given_its_hosts_by_name(self):
        """A host outside the play's default group, where the playbook was run with
        -e hostlist, is reached again; a playbook of several plays keeps each play's own."""
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            one = Path(d) / "one.yml"
            one.write_text("- hosts: \"{{ hostlist | default('slurm-nfs') }}\"\n  roles: [r]\n")
            two = Path(d) / "two.yml"
            two.write_text(
                one.read_text() + "- hosts: \"{{ hostlist | default('slurm-node') }}\"\n  roles: [r]\n"
            )
            fixed = Path(d) / "fixed.yml"
            fixed.write_text("- hosts: slurm-nfs\n  roles: [r]\n")
            one, two, fixed = (str(p.relative_to(ROOT)) for p in (one, two, fixed))
            self.assertEqual(deploy.command(one, ["hub"]), ["-l", "hub", "-e", "hostlist=hub", one])
            self.assertEqual(deploy.command(two, ["hub"]), ["-l", "hub", two])
            self.assertEqual(deploy.command(fixed, ["hub"]), ["-l", "hub", fixed])
        playbook = "playbooks/utilities/home-leftovers.yml"
        self.assertIn("hostlist=n1", deploy.command(playbook, ["n1"]))


class Images(unittest.TestCase):
    """A node image is listed whenever it is behind and built only when asked for."""

    SAMPLES = [{"image": "nodes", "component": c} for c in ("slurm", "enroot")]

    def main(self, *argv, behind=(), samples=SAMPLES):
        said, built, ran = io.StringIO(), [], []
        with mock.patch.object(deploy, "monitoring", lambda: [list(behind), [], list(samples), ASKED]), \
                mock.patch.object(deploy, "become_password", lambda prompt: "pw"), \
                mock.patch.object(deploy, "unsynced", list), \
                mock.patch.object(deploy, "build_images", lambda password: built.append(password) or 0), \
                mock.patch.object(deploy, "deploy", lambda runs, *a, **k: ran.extend(runs) or deploy.Outcome([], [], [])), \
                mock.patch("sys.stdout", said):  # fmt: skip
            self.assertEqual(deploy.main(list(argv)), 0)
        return said.getvalue(), built, ran

    def test_a_deploy_says_which_are_behind_and_builds_none(self):
        behind_one = [behind("n1", "sshd", "playbooks/generic/sshd.yml")]
        said, built, ran = self.main(behind=behind_one)
        self.assertIn("node image nodes: enroot, slurm\n", said)
        self.assertIn("deploy.py --images", said)
        self.assertEqual((built, len(ran)), ([], 1))

    def test_asked_for_it_builds_them_and_deploys_nothing(self):
        behind_one = [behind("n1", "sshd", "playbooks/generic/sshd.yml")]
        self.assertEqual(self.main("--images", behind=behind_one)[1:], (["pw"], []))
        self.assertEqual(self.main("--images", "--list")[1:], ([], []))
        said, built, _ = self.main("--images", samples=())
        self.assertEqual((said, built), ("no node image is behind\n", []))

    def test_it_is_never_combined_with_a_choice_of_hosts_or_playbooks(self):
        for more in (("-l", "n1"), ("--only", "sshd"), ("--skip", "sshd"), ("--check",)):
            with self.subTest(more=more), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                self.main("--images", *more)

    def test_the_build_runs_as_root_and_leaves_nothing_of_roots(self):
        calls = []

        def call(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0)

        self.assertEqual(deploy.build_images("se cret", call=call), 0)
        argv, kw = calls[0]
        self.assertEqual(kw["input"], b"se cret\n")
        self.assertNotIn("se cret", " ".join(argv), "the password is never an argument")
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", argv)
        self.assertEqual(argv[-3:], ["-l", deploy.IMAGE_LIMIT, deploy.IMAGE_PLAYBOOK])
        self.assertTrue((ROOT / deploy.IMAGE_PLAYBOOK).is_file())
        self.assertIn("-n", deploy.image_command(""), "sudo never waits for a password")


class Names(unittest.TestCase):
    """2026-12-24: a misspelt --only said "nothing is behind", a misspelt --skip ran it."""

    def test_a_playbook_goes_by_its_name_file_or_path(self):
        for text in ("roster", "roster.yml", "playbooks/roster.yml"):
            with self.subTest(text=text):
                self.assertEqual(deploy.playbook_names(text), ("roster",))
        self.assertEqual(deploy.playbook_names("nhc,fail2ban"), ("nhc", "fail2ban"))
        self.assertEqual(deploy.playbook_names(None), ())

    def test_an_option_given_with_no_name_in_it_is_refused(self):
        # deploy.py -l "$HOST" with HOST unset went to every host.
        for option in ("-l", "--only", "--skip"):
            for text in ("", " , "):
                with (
                    self.subTest(option=option, text=text),
                    mock.patch("sys.stderr", io.StringIO()) as said,
                    self.assertRaises(SystemExit),
                ):
                    deploy.main([option, text])
                self.assertIn("or are left out", said.getvalue())

    def test_one_that_names_nothing_is_refused_with_what_is_near(self):
        with self.assertRaisesRegex(deploy.Unknown, r"host_baseline \(.*host-baseline"):
            deploy.playbook_names("host_baseline")
        with mock.patch("sys.stderr", io.StringIO()) as said, self.assertRaises(SystemExit):
            deploy.main(["--only", "rosterr"])
        self.assertIn("roster", said.getvalue())

    def test_a_group_is_its_hosts_and_an_unknown_host_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "inventory").write_text("n1\nn2\n[gpu]\nn1\nn2\n")
            self.assertEqual(deploy.limited("gpu,n1", Path(tmp)), ("n1", "n2"))
            self.assertEqual(deploy.limited(None, Path(tmp)), ())
            with self.assertRaisesRegex(deploy.Unknown, "n3"):
                deploy.limited("n3", Path(tmp))


class RustMissing(unittest.TestCase):
    def test_a_release_nobody_judged_is_told_before_it_goes_out(self):
        """A release that came from another clone's push had no judged Rust, and the programs that
        ran it went back to the Python unsaid (2026-12-30)."""
        tools = [(deploy.TOOLS_PLAYBOOK, ["h1"], ["cluster_tools_lib"])]
        with tempfile.TemporaryDirectory() as d:
            builds = Path(d, "builds")
            self.assertIsNone(deploy.rust_missing(tools, builds, "r1"), "a site that keeps no such binaries")
            builds.mkdir()
            self.assertIn("(r1)", deploy.rust_missing(tools, builds, "r1"))
            self.assertIsNone(deploy.rust_missing([("playbooks/x.yml", ["h1"], ["x"])], builds, "r1"))
            Path(builds, "r1").mkdir()
            Path(builds, "r1", "judged.json").write_text("{}")
            self.assertIsNone(deploy.rust_missing(tools, builds, "r1"))
            self.assertRegex(
                deploy.rust_missing(tools, builds), r"\([0-9a-f]{16}\)", "this checkout's own release"
            )


class Unsynced(unittest.TestCase):
    def test_a_change_pushed_and_not_synced_is_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "deepops"
            for repo in (root, root / "config"):
                (repo / ".git").mkdir(parents=True)
            words = {"deepops": "deepops: up to date at a", "config": "config: would move a -> b"}
            pinned = ["collection a.b: want 2, have 1: uv run scripts/deepops/galaxy.py"]
            with mock.patch.object(deploy.sync, "fetch", lambda repo: ""), \
                    mock.patch.object(deploy.sync, "uninstalled", lambda: list(pinned)), \
                    mock.patch.object(deploy.sync, "forward", lambda repo, dry: (words[repo.name], "", "")):  # fmt: skip
                self.assertEqual(
                    deploy.unsynced(root / "config", root),
                    [*pinned, "config: would move a -> b (uv run scripts/deepops/sync.py)"],
                )
            with mock.patch.object(deploy.sync, "fetch", lambda repo: "fatal: no route\n"), \
                    mock.patch.object(deploy.sync, "uninstalled", lambda: []):  # fmt: skip
                self.assertEqual(len(deploy.unsynced(root / "config", root)), 2)


class BecomePassword(unittest.TestCase):
    """Without a terminal the password is standard input's first line, and none is empty."""

    def test_a_pipe_gives_its_first_line_and_an_empty_one_none(self):
        for text, want in (("secret\nmore\n", "secret"), ("\n", ""), ("", "")):
            with self.subTest(text=text):
                self.assertEqual(deploy.become_password("p: ", io.StringIO(text)), want)

    def test_a_terminal_is_asked_only_where_sudo_wants_one(self):
        tty = mock.Mock(isatty=lambda: True)
        for code, want in ((0, ""), (1, "typed")):
            with (
                self.subTest(code=code),
                mock.patch.object(deploy.getpass, "getpass", lambda prompt: "typed"),
            ):
                self.assertEqual(
                    deploy.become_password("p: ", tty, lambda *a, **k: mock.Mock(returncode=code)), want
                )


if __name__ == "__main__":
    unittest.main()
