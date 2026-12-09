"""roles/prometheus: the query limits. Every user can query Prometheus, and one engine
answers them, Grafana and the rule evaluations, so the role sets --query.timeout,
--query.max-concurrency and --query.max-samples (flags of the pinned v3.16.0: the
prometheus command-line page of that tag) from its defaults, and refuses a value Prometheus would
not start with. Run in Ansible on localhost: the role's own check and command line."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402
from ansible_yaml import condition, load, role_defaults  # noqa: E402

PLAY = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: prometheus
        tasks_from: check
        public: true
    - ansible.builtin.copy:
        content: "{{ _prometheus_args | to_json }}"
        dest: "{{ out }}"
        mode: "0600"
"""


def run(*extra):
    """(exit code, the container's arguments or None, output) of the play with EXTRA vars."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "play.yml").write_text(PLAY)
        env = unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"), ANSIBLE_STDOUT_CALLBACK="default",
                             ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
        out = Path(d) / "args.json"
        argv = [
            str(Path(sys.executable).parent / "ansible-playbook"),
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            f"out={out}",
        ]
        for value in extra:
            argv += ["-e", value]
        # From the repository: its ansible.cfg names the modules the role's tasks use.
        done = subprocess.run([*argv, str(Path(d) / "play.yml")], env=env, cwd=ROOT, capture_output=True, text=True,
                              timeout=unrecorded.TIMEOUT)  # fmt: skip
        args = json.loads(out.read_text()) if out.exists() else None
    return done.returncode, args, done.stdout + done.stderr


class QueryLimits(unittest.TestCase):
    def test_the_defaults_are_on_the_command_line(self):
        code, args, out = run()
        self.assertEqual(code, 0, out)
        defaults = role_defaults("prometheus")
        for flag, var in (("timeout", "prometheus_query_timeout"), ("max-concurrency", "prometheus_query_max_concurrency"),
                          ("max-samples", "prometheus_query_max_samples")):  # fmt: skip
            self.assertIn(f"--query.{flag}={defaults[var]}", args)
        self.assertIn("--config.file=/etc/prometheus/prometheus.yml", args)
        self.assertEqual(
            args[-1], f"--web.listen-address=:{role_defaults('prometheus_paths')['prometheus_port']}"
        )

    def test_an_override_is_rendered(self):
        code, args, out = run("prometheus_query_timeout=1m30s", '{"prometheus_query_max_concurrency": 4}',
                              '{"prometheus_query_max_samples": 1000000}')  # fmt: skip
        self.assertEqual(code, 0, out)
        for flag in ("--query.timeout=1m30s", "--query.max-concurrency=4", "--query.max-samples=1000000"):
            self.assertIn(flag, args)

    def test_a_value_prometheus_refuses_is_refused(self):
        for bad in ("prometheus_query_timeout=2x", "prometheus_query_timeout=0", "prometheus_query_timeout=30s1m",
                    '{"prometheus_query_max_concurrency": 0}', "prometheus_query_max_samples=lots"):  # fmt: skip
            with self.subTest(bad=bad):
                code, args, out = run(bad)
                self.assertNotEqual(code, 0)
                self.assertIsNone(args)
                self.assertIn("prometheus_query_timeout is a Prometheus duration above 0", out)

    def test_the_nfs_operations_the_rules_read_are_kept(self):
        # Trimmed to fewer operations, the scrape dropped READ or WRITE and NfsClientStalled
        # went silent with no error anywhere.
        [check] = [t for t in load("roles/prometheus/tasks/check.yml") if "NFS operations" in t["name"]]
        that = check["assert"]["that"]
        default = role_defaults("prometheus")["prometheus_nfs_client_operations"]
        self.assertTrue(condition(that, {"prometheus_nfs_client_operations": default}))
        for trimmed in (["READ", "WRITE"], ["WRITE", "COMMIT", "GETATTR"], []):
            with self.subTest(trimmed=trimmed):
                self.assertFalse(condition(that, {"prometheus_nfs_client_operations": trimmed}))
        rules = (ROOT / "roles/prometheus/files/rules/io-usage.yml").read_text()
        read = set(re.findall(r'operation=~?"([A-Z|]+)"', rules))
        self.assertEqual({op for ops in read for op in ops.split("|")}, {"READ", "WRITE", "COMMIT"})

    def test_the_container_takes_the_role_s_command_line(self):
        task = next(
            t for t in load("roles/prometheus/tasks/present.yml") if t.get("name") == "Run Prometheus"
        )
        self.assertEqual(task["vars"]["container_service"]["args"], "{{ _prometheus_args }}")
        first = load("roles/prometheus/tasks/present.yml")[0]
        self.assertEqual(first.get("include_tasks"), "check.yml", "checked before anything runs")


if __name__ == "__main__":
    unittest.main()
