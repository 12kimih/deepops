"""scripts/k8s/deploy_ingress.sh and deploy_loadbalancer.sh against stand-ins for helm and
kubectl: a second run changes nothing, another version or other values are applied, and
what the new release would break is named and left alone."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402

# Releases are kept in a file as {name: {namespace, chart, config}}; the values are the
# arguments that give them, which is all the scripts compare.
HELM = """#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
state = Path(os.environ["STATE"]); db = state / "releases.json"
have = json.loads(db.read_text()) if db.exists() else {}
a = sys.argv[1:]
opt = lambda name: a[a.index(name) + 1] if name in a else None
if a[0] == "list":
    found = [dict(name=n, **r) for n, r in have.items()
             if ("--all-namespaces" in a or r["namespace"] == opt("--namespace")) and re.search(opt("--filter") or "", n)]
    print("\\n".join(r["name"] for r in found) if "--short" in a else json.dumps(found, separators=(",", ":")))
elif a[0] == "get":
    print(json.dumps(have[a[2]]["config"]))
elif a[0] == "upgrade":
    a = [x for x in a if x != "--install"]
    config = [[k, v] for k, v in zip(a, a[1:]) if k in ("--values", "--set-string")]
    if "--dry-run=server" in a:
        print(json.dumps({"config": config}))
    else:
        have[a[1]] = {"namespace": opt("--namespace"), "chart": a[2] + "-" + opt("--version"), "config": config}
        db.write_text(json.dumps(have))
        with (state / "changes").open("a") as f:
            f.write("helm " + a[1] + "\\n")
"""
KUBECTL = """#!/usr/bin/env python3
import os, sys
from pathlib import Path
state = Path(os.environ["STATE"]); a = sys.argv[1:]
pool = state / "pool"
if a[:2] == ["get", "crd"] and (state / "legacy").exists():
    print("customresourcedefinition.apiextensions.k8s.io/" + a[2])
elif a[:2] == ["get", "addresspools.metallb.io"]:
    print("addresspool.metallb.io/old")
elif a[:2] == ["get", "ipaddresspools.metallb.io"] and pool.exists():
    print("ipaddresspool.metallb.io/default")
elif a[:2] == ["get", "deployment,daemonset,statefulset"]:
    print("daemonset.apps/one")
elif a[:2] == ["rollout", "status"]:
    sys.exit(int(os.environ.get("ROLLOUT_RC", "0")))
elif a[:3] == ["get", "configmap", "kube-proxy"]:
    print(os.environ.get("KUBE_PROXY", 'mode: ""'))
elif a[0] == "apply":
    pool.write_text("made")
    with (state / "changes").open("a") as f:
        f.write("pool\\n")
"""


class Scripts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        shutil.copytree(REPO / "scripts/k8s", self.root / "scripts/k8s")
        shutil.copy(REPO / "scripts/common.sh", self.root / "scripts")
        shutil.copytree(REPO / "config.example/helm", self.root / "config.example/helm")
        shutil.copytree(REPO / "workloads/examples/k8s", self.root / "workloads/examples/k8s")
        for role in ("runai", "deploy_defaults"):
            (self.root / "roles" / role / "defaults").mkdir(parents=True)
            shutil.copy(REPO / "roles" / role / "defaults/main.yml", self.root / "roles" / role / "defaults")
        self.program(self.root / "scripts/k8s/install_helm.sh", "#!/bin/sh\n")
        self.program(self.root / "bin/helm", HELM)
        self.program(self.root / "bin/kubectl", KUBECTL)

    @staticmethod
    def program(path, text):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def run_script(self, name, **env):
        (self.state / "changes").unlink(missing_ok=True)
        done = subprocess.run(
            ["bash", str(self.root / "scripts/k8s" / name)],
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
                "DEEPOPS_CONFIG_DIR": str(self.root / "config"),  # never the site's own
                "STATE": str(self.state),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        )
        changes = self.state / "changes"
        return done, changes.read_text().split("\n")[:-1] if changes.exists() else []

    def releases(self, **have):
        (self.state / "releases.json").write_text(json.dumps(have))

    def chart(self, release):
        return json.loads((self.state / "releases.json").read_text())[release]["chart"]


class Ingress(Scripts):
    def test_the_pin_is_the_run_ai_platforms_and_a_second_run_changes_nothing(self):
        done, changes = self.run_script("deploy_ingress.sh")
        self.assertEqual((done.returncode, changes), (0, ["helm haproxy-ingress"]), done.stderr)
        pin = role_defaults("runai")["runai_platform_ingress_chart_version"]
        self.assertEqual(self.chart("haproxy-ingress"), f"kubernetes-ingress-{pin}")
        done, changes = self.run_script("deploy_ingress.sh")
        self.assertEqual((done.returncode, changes), (0, []), done.stderr)

    def test_it_is_done_when_its_pods_run(self):
        """helm --wait asks nothing of a DaemonSet on one node, where a lab saw the controller
        at 0/1 after the script had ended (2026-12-28); a second run asks again."""
        for _ in range(2):
            self.assertNotEqual(self.run_script("deploy_ingress.sh", ROLLOUT_RC="1")[0].returncode, 0)
        self.assertEqual(self.run_script("deploy_ingress.sh")[0].returncode, 0)

    def test_other_values_are_applied(self):
        self.run_script("deploy_ingress.sh")
        _, changes = self.run_script("deploy_ingress.sh", HAPROXY_INGRESS_IMAGE="mirror.example/haproxy")
        self.assertEqual(changes, ["helm haproxy-ingress"])

    def test_an_ingress_nginx_is_named_and_left_alone(self):
        old = {"namespace": "deepops-ingress", "chart": "ingress-nginx-4.15.1", "config": {}}
        self.releases(**{"ingress-nginx": old})
        done, changes = self.run_script("deploy_ingress.sh")
        self.assertEqual((done.returncode, changes), (1, []))
        self.assertIn("helm uninstall ingress-nginx --namespace deepops-ingress", done.stderr)
        self.assertEqual(self.chart("ingress-nginx"), "ingress-nginx-4.15.1")


class LoadBalancer(Scripts):
    def test_a_pool_is_made_once_and_a_second_run_changes_nothing(self):
        done, changes = self.run_script("deploy_loadbalancer.sh")
        self.assertEqual((done.returncode, changes), (0, ["helm metallb", "pool"]), done.stderr)
        self.assertEqual(self.run_script("deploy_loadbalancer.sh")[1], [])

    def test_an_older_release_is_upgraded_and_keeps_its_pool(self):
        self.releases(metallb={"namespace": "deepops-loadbalancer", "chart": "metallb-0.13.9", "config": {}})
        (self.state / "pool").write_text("the site's")
        done, changes = self.run_script("deploy_loadbalancer.sh")
        self.assertEqual((done.returncode, changes), (0, ["helm metallb"]), done.stderr)
        pin = role_defaults("deploy_defaults")["k8s_metallb_chart_version"]
        self.assertEqual(self.chart("metallb"), f"metallb-{pin}")
        self.assertEqual((self.state / "pool").read_text(), "the site's")

    def test_a_sites_values_lie_over_ours(self):
        """A lab's copy of an older metallb.yml brought BGP daemons, and no node would have
        announced the addresses (2026-12-28)."""
        site = self.root / "config/helm/metallb.yml"
        site.parent.mkdir(parents=True)
        site.write_text("controller: {}\n")
        self.run_script("deploy_loadbalancer.sh")
        config = json.loads((self.state / "releases.json").read_text())["metallb"]["config"]
        files = [value.removeprefix(str(self.root / "scripts/k8s/../../")).lstrip("/") for _, value in config]
        self.assertEqual([Path(f).parts[-3] for f in files], ["config.example", "config"])

    def test_ipvs_without_strict_arp_stops_it(self):
        for strict, changed in (("false", []), ("true", ["helm metallb", "pool"])):
            with self.subTest(strict=strict):
                proxy = f"mode: ipvs\nipvs:\n  strictARP: {strict}"
                done, changes = self.run_script("deploy_loadbalancer.sh", KUBE_PROXY=proxy)
                self.assertEqual(changes, changed)
                self.assertEqual("kube_proxy_strict_arp" in done.stderr, strict == "false")

    def test_pools_of_the_kind_the_new_release_drops_stop_it(self):
        self.releases(metallb={"namespace": "deepops-loadbalancer", "chart": "metallb-0.13.9", "config": {}})
        (self.state / "legacy").touch()
        done, changes = self.run_script("deploy_loadbalancer.sh")
        self.assertEqual((done.returncode, changes), (1, []))
        self.assertIn("AddressPool", done.stderr)


if __name__ == "__main__":
    unittest.main()
