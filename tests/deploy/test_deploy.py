"""scripts/deepops/deploy.py: what is behind, in the deploy's order, each playbook by
itself; a failure stops no other, but a refused password or the package's playbook does;
and the password really reaches sudo."""

import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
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

    def test_the_first_host_prometheus_is_on_at_its_port(self):
        servers = "[server-cluster]\ns1\ns2\ns3\n[server-metric]\ns3\ns2\n"
        self.assertEqual(deploy.monitor(self.config(servers)), ("s2", 9090))
        moved = self.config(servers, {"s2": "prometheus_port: 9191\n"})
        self.assertEqual(deploy.monitor(moved), ("s2", 9191))

    def test_a_config_without_prometheus_is_said(self):
        with self.assertRaises(SystemExit) as said:
            deploy.monitor(self.config("[server-cluster]\ns1\n"))
        self.assertIn("runs Prometheus", str(said.exception))

    def ask(self, stdout, stderr=""):
        argv = []

        def run(a, **kw):
            argv.append(a)
            return subprocess.CompletedProcess(a, 2, stdout, stderr)

        return deploy.ask("s2", 9191, 'count by (a) (b{c="d e"})', run=run), argv[0]

    def answer(self, result):
        return json.dumps({"plays": [{"tasks": [{"hosts": {"s2": result}}]}]})

    def test_the_answer_and_the_loopback_url_asked(self):
        found, argv = self.ask(
            self.answer({"json": {"data": {"result": [{"metric": {"a": "x"}, "value": [1, "1"]}]}}})
        )
        self.assertEqual(found, [{"a": "x"}])
        self.assertEqual(argv[1:4], ["s2", "-m", "ansible.builtin.uri"])
        self.assertIn(
            "url=http://127.0.0.1:9191/api/v1/query?query=count%20by%20%28a%29%20%28b%7Bc%3D%22d%20e%22%7D%29 ",
            argv[5],
        )

    def test_a_failed_query_or_run_is_said(self):
        with self.assertRaises(SystemExit) as said:
            self.ask(self.answer({"failed": True, "msg": "Status code was 400"}))
        self.assertIn("Status code was 400", str(said.exception))
        with self.assertRaises(SystemExit) as said:
            self.ask("", "s2 | UNREACHABLE")
        self.assertIn("UNREACHABLE", str(said.exception))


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
