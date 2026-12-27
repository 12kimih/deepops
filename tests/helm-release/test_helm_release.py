"""roles/helm_release, run by Ansible against stand-ins for helm and kubectl: what it asks
each for, and that a converged run changes nothing."""

import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

CLIENT = """#!{python}
import json, pathlib, sys
here = pathlib.Path({here!r})
args = [pathlib.Path(sys.argv[0]).name, *sys.argv[1:]]
stdin = "" if sys.stdin is None or "-" not in args else sys.stdin.read()
with open(here / "calls", "a") as f:
    f.write(json.dumps([args, stdin]) + "\\n")
for name, reply in json.loads((here / "replies").read_text()).items():
    if " ".join(args).startswith(name):
        print(reply)
        break
"""
RELEASE = {"release": "r", "namespace": "n", "chart": "c", "version": "1", "repo": "https://charts.example",
           "helm_values": {"a": 1}}  # fmt: skip


class HelmRelease(unittest.TestCase):
    def run_role(self, replies=None, **asked):
        """(the clients' calls that are no question, the run's output)."""
        with tempfile.TemporaryDirectory() as d:
            here = Path(d)
            for name in ("helm", "kubectl"):
                (here / name).write_text(CLIENT.format(python=sys.executable, here=d))
                (here / name).chmod(stat.S_IRWXU)
            (here / "replies").write_text(json.dumps(replies or {}))
            play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                     "tasks": [{"ansible.builtin.include_role": {"name": "helm_release"},
                                "vars": {"helm_release": {**RELEASE, **asked}}}]}]  # fmt: skip
            (here / "play.yml").write_text(yaml.safe_dump(play))
            env = unrecorded.env(
                ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"
            )
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-e",
                 json.dumps({"helm_bin": f"{d}/helm", "kubectl_bin": f"{d}/kubectl"}), str(here / "play.yml")],
                cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            calls = [json.loads(line) for line in (here / "calls").read_text().splitlines()]
        return [c for c in calls if c[0][1] not in ("list", "get")], done.stdout

    DEPLOYED = {"helm list": json.dumps([{"name": "r", "status": "deployed", "chart": "c-1"}]),
                "helm get": json.dumps({"a": 1})}  # fmt: skip

    def test_a_release_as_asked_is_left_alone(self):
        calls, out = self.run_role(self.DEPLOYED)
        self.assertEqual(calls, [])
        self.assertIn("changed=0", out)

    def test_the_openapi_check_is_left_out_only_on_request(self):
        for asked, there in (({}, False), ({"openapi_validation": False}, True)):
            with self.subTest(asked=asked):
                ((args, stdin),) = self.run_role(**asked)[0]
                self.assertEqual("--disable-openapi-validation" in args, there)
                self.assertEqual(json.loads(stdin), {"a": 1})

    def test_the_namespace_is_labelled_before_the_chart_and_once(self):
        labels = {"pod-security.kubernetes.io/enforce": "privileged"}
        (namespace, install), _ = self.run_role(namespace_labels=labels)
        self.assertEqual(json.loads(namespace[1])["metadata"], {"name": "n", "labels": labels})
        self.assertEqual(install[0][:2], ["helm", "upgrade"])
        found = {"metadata": {"name": "n", "labels": {**labels, "theirs": "x"}}}
        there = {**self.DEPLOYED, "kubectl get namespace": json.dumps(found)}
        self.assertEqual(self.run_role(there, namespace_labels=labels)[0], [])

    def test_a_secret_travels_on_stdin_and_shows_nowhere(self):
        secret = {"name": "s", "type": "Opaque", "data": {"k": "aGlkZGVu"}}
        calls, out = self.run_role(secrets=[secret])
        self.assertEqual([c[0][:2] for c in calls],
                         [["kubectl", "apply"], ["kubectl", "apply"], ["helm", "upgrade"]])  # fmt: skip
        self.assertEqual(json.loads(calls[1][1])["data"], secret["data"])
        self.assertNotIn("aGlkZGVu", json.dumps([c[0] for c in calls]) + out)

    def test_absent_takes_the_release_and_its_secrets(self):
        calls, _ = self.run_role(self.DEPLOYED, state="absent", secrets=[{"name": "s"}])
        self.assertEqual([c[0][1:4] for c in calls],
                         [["uninstall", "r", "--namespace"], ["delete", "secret", "s"]])  # fmt: skip


if __name__ == "__main__":
    unittest.main()
