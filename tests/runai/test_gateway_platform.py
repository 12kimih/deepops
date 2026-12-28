"""Whole-role offline Gateway install/rerun/remove, not Ansible --check.

Execute a temporary role copy with ONLY root ownership mapped to the invoking
user and /etc/hosts redirected into the fixture. All task logic, shell parsing,
filters, TLS generation and the API helper remain real. External Kubernetes,
Helm and HTTP operations are bounded doubles; nothing contacts a cluster.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import controller_platform  # noqa: E402


@controller_platform.ported("runai")
class PlatformPath(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="runai-platform-")
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        role = self.state / "roles/runai"
        shutil.copytree(ROOT / "roles/runai", role)
        # The roles it depends on (shared defaults such as deepops_paths) and the roles
        # its tasks include (helm_release) come along, as a play would find them.
        deps = list((yaml.safe_load((role / "meta/main.yml").read_text()) or {}).get("dependencies") or [])
        for tasks in sorted((role / "tasks").glob("*.yml")):
            deps += re.findall(r"include_role:\s*\n\s*name:\s*(\S+)", tasks.read_text())
        while deps:
            dep = deps.pop()
            name = dep["role"] if isinstance(dep, dict) else dep
            if not (self.state / "roles" / name).exists():
                shutil.copytree(ROOT / "roles" / name, self.state / "roles" / name)
                meta = ROOT / "roles" / name / "meta/main.yml"
                deps += (
                    (yaml.safe_load(meta.read_text()) or {}).get("dependencies") or []
                    if meta.is_file()
                    else []
                )
        for path in (self.state / "roles").glob("*/tasks/*.yml"):
            text = path.read_text().replace("owner: root", 'owner: "%s"' % os.getuid())
            text = text.replace("group: root", 'group: "%s"' % os.getgid())
            path.write_text(text)
        (self.state / "hosts").write_text("127.0.0.1 localhost\n")
        self.prerequisite = {
            "monitoring/kube-prometheus-stack": {
                "ns": "monitoring",
                "chart": "kube-prometheus-stack-88.6.5",
                "values": {},
            }
        }
        (self.state / "releases.json").write_text(json.dumps(self.prerequisite))
        self.playbook = self.state / "site.yml"
        self.playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": {
                            "ansible_become": False,
                            # Stands in for gathered facts: this host's platform.
                            "ansible_facts": controller_platform.facts(),
                            "ansible_python_interpreter": sys.executable,
                            "runai_kubectl": str(HERE / "bin/kubectl"),
                            "helm_bin": str(HERE / "bin/helm"),
                            "deepops_dir": str(self.state / "deepops"),
                            "runai_work_dir": str(self.state / "work"),
                            "runai_mode": "platform",
                            "runai_platform_exposure": "gateway",
                            "runai_platform_domain": "runai.lab.test",
                            "runai_platform_admin_password": "Offline-test1!",
                            "runai_platform_manage_hosts_entry": True,
                            "runai_platform_coredns_rewrite": True,
                            "runai_platform_address_timeout": 1,
                            # /etc/hosts and its fragments in the fixture (roles/deepops_hosts)
                            "hosts_file": str(self.state / "hosts"),
                            "hosts_fragments_dir": str(self.state / "hosts.d"),
                        },
                        "roles": ["runai"],
                    }
                ]
            )
        )
        self.env = unrecorded.env(
            FAKE_STATE=str(self.state),
            PATH=str(HERE / "bin") + os.pathsep + os.environ["PATH"],
            ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
            ANSIBLE_ROLES_PATH=str(self.state / "roles"),
        )

    def run_role(self, *extra, **env):
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(self.playbook), *extra],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=unrecorded.TIMEOUT,
        )

    def play(self, *extra):
        result = self.run_role(*extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def refused(self, *said, **env):
        """What the role says when it refuses, with nothing installed."""
        before = self.read_json("releases.json")
        extra = env.pop("extra", ())
        result = self.run_role(*extra, **env)
        out = " ".join((result.stdout + result.stderr).split())
        self.assertNotEqual(result.returncode, 0, out)
        for words in said:
            self.assertIn(words, out)
        self.assertEqual(self.read_json("releases.json"), before)

    def with_chart(self, chart):
        installed = {**self.prerequisite, "stack/any-name": {"ns": "stack", "chart": chart, "values": {}}}
        (self.state / "releases.json").write_text(json.dumps(installed))

    def test_a_version_outside_the_support_matrix_is_refused(self):
        self.with_chart("gpu-operator-v26.7.3")
        self.refused("GPU Operator 25.10 to 26.7.1", "has 26.7.3", "Set gpu_operator_chart_version")
        self.with_chart("network-operator-26.10.1")
        self.refused("Network Operator 25.10 to 26.7", "Set nvidia_network_operator_version")
        self.with_chart("network-operator-26.7.0")
        self.refused("Kubernetes 1.35 to 1.37", "has v1.38.0", FAKE_KUBERNETES="v1.38.0")

    def test_a_controller_two_minor_versions_behind_is_not_upgraded(self):
        old = {
            "kgateway-system/" + name: {"ns": "kgateway-system", "chart": name + "-v2.2.9", "values": {}}
            for name in ("kgateway", "kgateway-crds")
        }
        (self.state / "releases.json").write_text(json.dumps({**self.prerequisite, **old}))
        for name in ("kgateway", "kgateway-crds"):  # the role's own records of them
            (self.state / f"deepops-runai-{name}").write_text("1")
        self.refused("kgateway-crds-v2.2.9 is installed", "one minor version at a time")

    def test_a_second_haproxy_controller_is_not_installed(self):
        """scripts/k8s/deploy_ingress.sh's, or the site's own: both would own the class."""
        self.with_chart("kubernetes-ingress-1.58.3")
        ingress = ("-e", "runai_platform_exposure=ingress")
        self.refused("HAProxy Ingress controller already (any-name", extra=ingress)
        self.play(
            *ingress,
            "-e",
            "runai_platform_install_ingress=false",
            "-e",
            "runai_platform_ingress_ip=192.0.2.60",
        )

    def test_versions_within_the_support_matrix_pass(self):
        self.with_chart("gpu-operator-v26.7.1")
        self.play()

    def test_fractions_ask_the_same_of_the_platform(self):
        (self.state / "releases.json").write_text(
            json.dumps(
                {
                    **self.prerequisite,
                    "gpu-operator/nvidia-gpu-operator": {
                        "ns": "gpu-operator",
                        "chart": "gpu-operator-v26.7.1",
                        "values": {},
                    },
                }
            )
        )
        on = ("-e", "runai_kai_gpu_fractioning=true")
        self.refused("needs driver r615", extra=on, FAKE_DRIVER_MAJOR="580")
        self.refused("NRI plugin is on", extra=on, FAKE_DRIVER_MAJOR="615", FAKE_NRI="1")
        self.assertEqual(self.run_role(*on, FAKE_DRIVER_MAJOR="615").returncode, 0)

    def test_plain_http_is_redirected_to_the_port_clients_reach(self):
        self.play("-e", "runai_platform_exposure=ingress")
        (controller,) = [
            r for r in self.read_json("releases.json").values() if r["ns"] == "haproxy-controller"
        ]
        self.assertEqual(controller["values"]["controller"]["config"]["ssl-redirect-port"], "443")

    def read_json(self, name):
        return json.loads((self.state / name).read_text())

    def calls(self, name):
        return [json.loads(line) for line in (self.state / name).read_text().splitlines()]

    def check_round_trip(self, routing):
        extra = ["-e", "runai_gateway_workload_routing=" + routing]
        self.play(*extra)
        releases = self.read_json("releases.json")
        self.assertEqual(
            set(releases) - set(self.prerequisite),
            {
                "kgateway-system/kgateway",
                "kgateway-system/kgateway-crds",
                "runai-backend/runai-backend",
                "runai/runai-cluster",
            },
        )
        cp = releases["runai-backend/runai-backend"]["values"]["global"]
        cluster = releases["runai/runai-cluster"]["values"]
        self.assertFalse(cp["ingress"]["enabled"])
        self.assertTrue(cp["gatewayAPI"]["enabled"])
        self.assertEqual(cluster["controlPlane"]["url"], "https://runai.lab.test")
        self.assertEqual(cluster["cluster"]["uid"], "offline-cluster")
        self.assertEqual(cluster["clusterConfig"]["global"]["subdomainSupport"], routing == "host")
        manifests = self.read_json("manifests.json")
        gateway = manifests["Gateway/runai/runai-gateway"]
        self.assertEqual(len(gateway["spec"]["listeners"]), 2 if routing == "host" else 1)
        policy = manifests["ListenerPolicy/runai/runai-gateway-websocket"]["spec"]
        self.assertEqual([t["name"] for t in policy["targetRefs"]], ["runai-gateway"])
        self.assertEqual(
            policy["default"]["httpSettings"]["upgradeConfig"], {"enabledUpgrades": ["websocket"]}
        )
        for listener in gateway["spec"]["listeners"]:
            for cert in listener["tls"]["certificateRefs"]:
                self.assertIn("Secret/runai/" + cert["name"], manifests)
        for cm in ("coredns", "nodelocaldns"):
            self.assertIn("192.0.2.50 runai.lab.test", (self.state / cm).read_text())
        self.assertIn("192.0.2.50 runai.lab.test", (self.state / "hosts").read_text())
        upgrades = [a for a in self.calls("helm-argv.jsonl") if a[0] == "upgrade"]
        api_calls = self.calls("api-calls.jsonl")
        self.assertEqual(len(upgrades), 4)
        self.assertEqual(len(api_calls), 4)
        # Exercise supplied-certificate selection on the converged rerun too.
        self.play(
            *extra,
            "-e",
            "runai_platform_tls_cert_file=" + str(self.state / "work/tls.crt"),
            "-e",
            "runai_platform_tls_key_file=" + str(self.state / "work/tls.key"),
            "-e",
            "runai_platform_ca_file=" + str(self.state / "work/ca.pem"),
        )
        self.assertEqual([a for a in self.calls("helm-argv.jsonl") if a[0] == "upgrade"], upgrades)
        self.assertEqual(self.calls("api-calls.jsonl"), api_calls)
        self.play("-e", "runai_state=absent")
        self.assertEqual(self.read_json("releases.json"), self.prerequisite)
        self.assertFalse((self.state / "gateway").exists())
        self.assertFalse((self.state / "gwcrds").exists())
        for cm in ("coredns", "nodelocaldns", "hosts"):
            self.assertNotIn("deepops-runai", (self.state / cm).read_text())
        self.play("-e", "runai_state=absent")
        self.assertEqual(self.read_json("releases.json"), self.prerequisite)

    def test_gateway_absent_does_not_delete_ingress_namespace(self):
        self.play("-e", "runai_state=absent")
        deletions = [a[2] for a in self.calls("kubectl-argv.jsonl") if a[:2] == ["delete", "namespace"]]
        self.assertEqual(
            deletions,
            [
                "kai-scheduler",
                "kai-resource-reservation",
                "runai-reservation",
                "runai-scale-adjust",
                "runai",
                "runai-backend",
            ],
        )

    def test_ingress_absent_still_deletes_managed_ingress_namespace(self):
        self.play("-e", "runai_state=absent", "-e", "runai_platform_exposure=ingress")
        deletions = [a[2] for a in self.calls("kubectl-argv.jsonl") if a[:2] == ["delete", "namespace"]]
        self.assertEqual(deletions[-1], "haproxy-controller")
        self.assertEqual(len(deletions), 7)

    def test_path_routing_full_install_rerun_remove(self):
        self.check_round_trip("path")

    def test_host_routing_full_install_rerun_remove(self):
        self.check_round_trip("host")


if __name__ == "__main__":
    unittest.main()
