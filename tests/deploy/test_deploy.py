"""scripts/deepops/deploy.py: what is behind, in the deploy's order, each playbook by
itself; a failure stops no other, but a refused password or the package's playbook does;
and the password really reaches sudo."""

import base64
import datetime
import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import deploy  # noqa: E402
import unrecorded  # noqa: E402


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
    backlog when run for the standalone servers (2026-12-14)."""

    def config(self, inventory, host_vars=None):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / "inventory").write_text(textwrap.dedent(inventory))
        if host_vars:
            (d / "host_vars").mkdir()
            for host, text in host_vars.items():
                (d / "host_vars" / f"{host}.yml").write_text(text)
        return d

    SERVERS = "[server-cluster]\ns1\ns2\ns3\n[server-metric]\ns3\ns2\n"

    def test_the_first_host_prometheus_is_on_at_its_port(self):
        found = deploy.Monitor(self.config(self.SERVERS))
        self.assertEqual((found.host, found.port), ("s2", 9090))
        self.assertEqual(found.expected, "/var/lib/deepops/expected/component-expected.prom")
        moved = deploy.Monitor(self.config(self.SERVERS, {"s2": "prometheus_port: 9191\n"}))
        self.assertEqual((moved.host, moved.port), ("s2", 9191))

    def test_each_server_watching_itself_is_asked(self):
        """monitoring_scope host: every Prometheus watches its own host alone, so each says
        what of its host is behind; cluster: the first says it for all."""
        one = deploy.monitors(self.config(self.SERVERS))
        self.assertEqual([m.host for m in one], ["s2"])
        each = self.config(self.SERVERS)
        (each / "group_vars").mkdir()
        (each / "group_vars" / "all.yml").write_text("monitoring_scope: host\n")
        self.assertEqual([m.host for m in deploy.monitors(each)], ["s2", "s3"])

    def test_a_config_without_prometheus_is_said(self):
        with self.assertRaises(SystemExit) as said:
            deploy.Monitor(self.config("[server-cluster]\ns1\n"))
        self.assertIn("runs Prometheus", str(said.exception))

    def monitor(self, answer):
        """A Monitor of s2 whose ansible runs give ANSWER(module, args) as s2's result
        (None: no output), and the argv of each."""
        argv = []

        def run(a, **kw):
            argv.append(a)
            result = answer(a[3], a[5])
            out = "" if result is None else json.dumps({"plays": [{"tasks": [{"hosts": {"s2": result}}]}]})
            return subprocess.CompletedProcess(a, 2, out, "s2 | UNREACHABLE")

        return deploy.Monitor(self.config(self.SERVERS), run=run, sleep=lambda s: None), argv

    def test_the_answer_and_the_loopback_url_asked(self):
        found = {"json": {"data": {"result": [{"metric": {"a": "x"}, "value": [1, "1"]}]}}}
        prometheus, argv = self.monitor(lambda module, args: found)
        self.assertEqual(prometheus.ask('count by (a) (b{c="d e"})'), [{"a": "x"}])
        self.assertEqual(argv[0][1:4], ["s2", "-m", "ansible.builtin.uri"])
        self.assertIn(
            "url=http://127.0.0.1:9090/api/v1/query?query=count%20by%20%28a%29%20%28b%7Bc%3D%22d%20e%22%7D%29 ",
            argv[0][5],
        )

    def test_a_failed_query_or_run_is_said(self):
        prometheus, _ = self.monitor(lambda module, args: {"failed": True, "msg": "Status code was 400"})
        with self.assertRaises(SystemExit) as said:
            prometheus.ask("up")
        self.assertIn("Status code was 400", str(said.exception))
        prometheus, _ = self.monitor(lambda module, args: None)
        with self.assertRaises(SystemExit) as said:
            prometheus.ask("up")
        self.assertIn("UNREACHABLE", str(said.exception))

    def test_prometheus_is_deployed_where_the_record_names_it(self):
        """A new cluster's first deploy.py had no monitoring to ask and stopped
        (2026-12-14): the host's component record says whether it has one yet."""

        def record(components):
            text = json.dumps({"components": components}).encode()
            return lambda module, args: {"content": base64.b64encode(text).decode()}

        prometheus, argv = self.monitor(record({"prometheus": {"state": "present"}}))
        self.assertTrue(prometheus.deployed())
        self.assertEqual(
            argv[0][3::2], ["ansible.builtin.slurp", "src=/etc/ansible/facts.d/deepops_components.fact"]
        )
        self.assertFalse(self.monitor(record({"docker": {"state": "present"}}))[0].deployed())
        self.assertFalse(self.monitor(record({"prometheus": {"state": "absent"}}))[0].deployed())
        gone = {"failed": True, "msg": "file not found: /etc/ansible/facts.d/deepops_components.fact"}
        self.assertFalse(self.monitor(lambda module, args: gone)[0].deployed())
        with self.assertRaises(SystemExit) as said:
            self.monitor(lambda module, args: {"failed": True, "msg": "Permission denied"})[0].deployed()
        self.assertIn("Permission denied", str(said.exception))

    def test_where_no_prometheus_was_deployed_all_its_hosts_get_is_behind(self):
        config = self.config(self.SERVERS)
        (config / "group_vars").mkdir()
        (config / "group_vars" / "all.yml").write_text("monitoring_scope: host\n")
        asked = []

        def deployed(self):
            return self.host == "s2"

        def ask(self, expr):
            asked.append((self.host, expr))
            return (
                [{"host": "s2", "component": "nhc", "playbook": "playbooks/x.yml"}]
                if expr == deploy.BEHIND
                else []
            )

        with mock.patch.object(deploy.Monitor, "deployed", deployed), \
                mock.patch.object(deploy.Monitor, "refresh", lambda self: True), \
                mock.patch.object(deploy.Monitor, "ask", ask):  # fmt: skip
            said = []
            behind, held = deploy.monitoring(config, say=said.append)
        self.assertEqual([h for h, _ in asked], ["s2", "s2"])
        self.assertIn("no Prometheus deployed on s3 yet: all of s3 counts as behind", said)
        self.assertIn({"host": "s2", "component": "nhc", "playbook": "playbooks/x.yml"}, behind)
        new = {s["component"]: s["playbook"] for s in behind if s["host"] == "s3"}
        self.assertEqual(new.get("prometheus"), "playbooks/slurm-cluster/prometheus.yml")
        # As the rule has it: what the deploy only keeps where it is (a server role the
        # site does not switch on) is nobody's to deploy.
        self.assertNotIn("nfs", new)
        self.assertFalse(
            [s for s in behind if s["host"] == "s1"], "s1 is watched by no Prometheus of its own"
        )

    def refresh(self, changed=True, failed=False, scraped_at=50.0, evaluated=None, real=False):
        """refresh() over a host whose Prometheus first scrapes the written file at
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

        def answer(module, args):
            if module == "ansible.builtin.copy":
                wrote.append(Path(args.split()[0].removeprefix("src=")).read_text())
                return {"failed": True, "msg": "Permission denied"} if failed else {"changed": changed}
            if module == "ansible.builtin.stat":
                return {"stat": {"mtime": 40.7}}
            if "/api/v1/rules" in args:
                at = evaluated if evaluated is not None else last((scraped_at or 50.0) - 0.25) or 0.0
                groups = [
                    {"rules": [{"name": "x"}]},
                    {"rules": [{"name": deploy.BEHIND}], "lastEvaluation": stamp(at)},
                ]
                return {"json": {"data": {"groups": groups}}}
            assert "node_textfile_mtime_seconds" in urllib.parse.unquote(args) and "%3D%3D%2040" in args, args
            seen = last(scraped_at)
            return {"json": {"data": {"result": [] if seen is None else [{"value": [now[0], str(seen)]}]}}}

        prometheus, argv = self.monitor(answer)
        prometheus.sleep = lambda s: now.__setitem__(0, now[0] + s)
        if not real:  # component_expected.py takes seconds; one test runs it
            prometheus.state = lambda: "state"
        return prometheus.refresh(wait=60, every=10), wrote, [a[3] for a in argv]

    def test_the_expected_state_is_written_and_read_before_the_list(self):
        """A Prometheus on another machine kept its last prometheus.yml run's export, so
        the list missed every change since (2026-12-14)."""
        done, wrote, modules = self.refresh(real=True)
        self.assertTrue(done)
        self.assertIn("deepops_component_expected_state_info{", wrote[0])
        self.assertEqual(modules[:2], ["ansible.builtin.copy", "ansible.builtin.stat"])

    def test_an_unchanged_state_is_not_waited_for(self):
        self.assertEqual(self.refresh(changed=False)[::2], (True, ["ansible.builtin.copy"]))

    def test_rules_not_yet_run_on_the_new_file_are_waited_for_and_said(self):
        with mock.patch("builtins.print") as said:
            self.assertFalse(self.refresh(scraped_at=None)[0])
            self.assertFalse(self.refresh(evaluated=49.0)[0])
            self.assertFalse(self.refresh(failed=True)[0])
        self.assertEqual(len(said.call_args_list), 3)
        self.assertIn("Permission denied", said.call_args_list[2].args[0])


class Runs(unittest.TestCase):
    RUNS = [(p, ["n1"], []) for p in ("tools", "one", "two")]

    def go(self, codes, first=("tools",)):
        ran = []

        def run(playbook, hosts, password):
            ran.append(playbook)
            return codes.get(playbook, 0)

        return deploy.deploy(self.RUNS, "x", first=first, run=run, say=lambda *a, **k: None), ran

    def test_a_failure_stops_no_other(self):
        self.assertEqual(self.go({"one": 2}), ([("one", "exit 2")], ["tools", "one", "two"]))
        self.assertEqual(self.go({"one": 4}), ([("one", "exit 4")], ["tools", "one", "two"]))

    def test_a_refused_password_is_tried_once_and_the_package_goes_first(self):
        left = [("one", "not run"), ("two", "not run")]
        self.assertEqual(self.go({"tools": 4}, first=()), ([("tools", "exit 4"), *left], ["tools"]))
        self.assertEqual(self.go({"tools": 2}), ([("tools", "exit 2"), *left], ["tools"]))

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
                code = deploy.run(str(play), ["localhost"], password)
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


if __name__ == "__main__":
    unittest.main()
