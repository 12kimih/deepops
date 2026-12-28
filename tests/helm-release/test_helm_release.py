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
    def run_role(self, replies=None, check=False, **asked):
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
                 json.dumps({"helm_bin": f"{d}/helm", "kubectl_bin": f"{d}/kubectl"}), str(here / "play.yml"), *(["--check"] if check else [])],
                cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            calls = [json.loads(line) for line in (here / "calls").read_text().splitlines()]
        self.calls = calls
        self.asked = [" ".join(args) for args, _ in calls]
        return [c for c in calls if c[0][1] not in ("list", "get", "rollout")], done.stdout

    DEPLOYED = {"helm list": json.dumps([{"name": "r", "status": "deployed", "chart": "c-1"}]),
                "helm get": json.dumps({"a": 1})}  # fmt: skip

    def test_a_release_as_asked_is_left_alone(self):
        calls, out = self.run_role(self.DEPLOYED)
        self.assertEqual(calls, [])
        self.assertIn("changed=0", out)

    MANIFEST = """
apiVersion: apps/v1
kind: DaemonSet
metadata: {name: on-each, labels: {a: b}}
---
apiVersion: v1
kind: Secret
metadata: {name: s}
stringData: {k: hidden}
---
# an empty document, as charts leave them
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: d, namespace: other}
"""

    @staticmethod
    def workloads(ready):
        """What kubectl says of the two: one node, READY pods of the DaemonSet."""
        each = {"desiredNumberScheduled": 1, "updatedNumberScheduled": 1, "observedGeneration": 2}
        return json.dumps({"kind": "List", "items": [
            {"kind": "DaemonSet", "metadata": {"name": "on-each", "namespace": "n", "generation": 2},
             "spec": {}, "status": {**each, "numberAvailable": ready}},
            {"kind": "Deployment", "metadata": {"name": "d", "namespace": "other", "generation": 1},
             "spec": {"replicas": 2},
             "status": {"observedGeneration": 1, "updatedReplicas": 2, "availableReplicas": 2}}]})  # fmt: skip

    def waited(self):
        return [call.split(" --timeout")[0] for call in self.asked if "rollout" in call]

    def test_it_is_done_when_its_pods_run_in_every_run(self):
        """helm --wait asks nothing of a DaemonSet on one node, and calls a release whose
        wait failed deployed: a lab saw a pod at 0/1 after such a run (2026-12-28)."""
        for before in ({}, self.DEPLOYED):  # installed now, and found as asked
            with self.subTest(before=before):
                found = {"helm get manifest": self.MANIFEST, **before}
                calls, out = self.run_role({**found, "kubectl get": self.workloads(ready=0)})
                self.assertEqual(self.waited(), ["kubectl rollout status daemonset/on-each --namespace n"])
                (question,) = [given for args, given in self.calls if args[:2] == ["kubectl", "get"]]
                self.assertEqual([w["metadata"] for w in json.loads(question)["items"]],
                                 [{"name": "on-each"}, {"name": "d", "namespace": "other"}])  # fmt: skip
                self.assertNotIn("hidden", question)
                calls, out = self.run_role({**found, "kubectl get": self.workloads(ready=1)})
                self.assertEqual(self.waited(), [])
                self.assertIn("changed=0" if before else "changed=1", out)

    def test_a_preview_asks_and_waits_for_nothing(self):
        found = {"helm get manifest": self.MANIFEST, "kubectl get": self.workloads(ready=0)}
        self.run_role({**found, **self.DEPLOYED}, check=True)
        self.assertTrue(any(call.startswith("kubectl get") for call in self.asked))
        self.assertEqual(self.waited(), [])
        self.run_role(found, check=True)
        self.assertFalse([c for c in self.asked if "manifest" in c], "a release that is not there yet")

    def test_wait_false_asks_nothing(self):
        self.run_role({"helm get manifest": self.MANIFEST}, wait=False)
        self.assertFalse([c for c in self.asked if "rollout" in c or "manifest" in c])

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
