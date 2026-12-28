"""Tests deploy_monitoring.sh exit codes using stubbed helm/kubectl (no cluster).

Run with: python3 -m unittest discover scripts/validation/tests
"""

from pathlib import Path
import sys
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(REPO, "scripts", "k8s", "deploy_monitoring.sh")

HELM = r"""#!/bin/bash
echo "helm $*" >> "$STUB_LOG"
case "$1" in
  repo) [ "$2" = list ] && echo prometheus-community; exit 0 ;;
  template) [ -n "$CHART_INGRESS" ] && echo "kind: Ingress"; exit 0 ;;
  list)
    if [[ " $* " == *" --namespace $PLUGIN_NAMESPACE "* ]]; then echo nvidia-device-plugin; exit 0; fi
    [[ " $* " == *" -n monitoring "* ]] || exit 0
    [ "${LIST_RC:-0}" != 0 ] && exit "$LIST_RC"
    [ -n "$STATUS_BEFORE" ] && echo kube-prometheus-stack
    exit 0 ;;
  status)
    [ "${STATUS_RC:-0}" != 0 ] && exit "$STATUS_RC"
    n=$(cat "$STUB_STATE" 2>/dev/null || echo 0)
    [ "$n" -lt 1 ] && [ -z "$STATUS_BEFORE" ] && exit 1
    if [ "$n" -ge 1 ]; then s="$STATUS_AFTER"; else s="$STATUS_BEFORE"; fi
    echo "{\"info\": {\"status\": \"$s\"}}"; exit 0 ;;
  install|upgrade)
    printf '%s\0' "$@" > "$STUB_ARGS"
    echo 1 > "$STUB_STATE"; exit "${UPGRADE_RC:-0}" ;;
esac
exit 0
"""
KUBECTL = r"""#!/bin/bash
echo "kubectl $*" >> "$STUB_LOG"
[ "$1 $2" = "get storageclass" ] && echo "standard (default)"
[ "$1" = wait ] && exit "${WAIT_RC:-0}"
exit 0
"""


class TestDeployMonitoringExit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        k8s = os.path.join(self.tmp, "scripts", "k8s")
        os.makedirs(k8s)
        os.makedirs(os.path.join(self.tmp, "config"))
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        shutil.copy(SCRIPT, k8s)
        # The pins and names the script shares with the roles, read from the roles themselves.
        shutil.copy(os.path.join(REPO, "scripts", "common.sh"), os.path.join(self.tmp, "scripts"))
        for role in ("deploy_defaults", "nvidia-dcgm-exporter", "nvidia-k8s-gpu-device-plugin"):
            defaults = os.path.join("roles", role, "defaults")
            os.makedirs(os.path.join(self.tmp, defaults))
            shutil.copy(os.path.join(REPO, defaults, "main.yml"), os.path.join(self.tmp, defaults))
        shutil.copytree(
            os.path.join(REPO, "config.example/helm"), os.path.join(self.tmp, "config.example/helm")
        )
        manifest = os.path.join("workloads", "services", "k8s")
        os.makedirs(os.path.join(self.tmp, manifest))
        shutil.copy(os.path.join(REPO, manifest, "dcgm-exporter.yml"), os.path.join(self.tmp, manifest))
        for name in ("deploy_ingress.sh", "install_helm.sh"):
            self.write(os.path.join(k8s, name), f'#!/bin/bash\necho "{name}" >> "$STUB_LOG"\n')
        self.write(os.path.join(self.bin, "helm"), HELM)
        self.write(os.path.join(self.bin, "kubectl"), KUBECTL)
        self.log = os.path.join(self.tmp, "log")
        self.state = os.path.join(self.tmp, "state")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    @staticmethod
    def write(path, text):
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def run_script(self, args=(), **env):
        e = dict(
            os.environ,
            PATH=self.bin + ":" + os.environ["PATH"],
            DEEPOPS_CONFIG_DIR=os.path.join(self.tmp, "config"),  # never the site's own
            STUB_LOG=self.log,
            STUB_STATE=self.state,
            STUB_ARGS=os.path.join(self.tmp, "helm-args"),
            **env,
        )
        r = subprocess.run(
            ["bash", os.path.join(self.tmp, "scripts", "k8s", "deploy_monitoring.sh"), *args],
            cwd=self.tmp,
            env=e,
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        )
        calls = ""
        if os.path.exists(self.log):
            with open(self.log) as log:
                calls = log.read()
        return r, calls

    def test_reset_deletes_all_monitoring_crds(self):
        r, calls = self.run_script(args=("-d",))
        self.assertEqual(r.returncode, 0, r.stderr)
        deleted = {
            line.removeprefix("kubectl delete crd ")
            for line in calls.splitlines()
            if line.startswith("kubectl delete crd ")
        }
        self.assertEqual(
            deleted,
            {
                name + ".monitoring.coreos.com"
                for name in (
                    "alertmanagerconfigs",
                    "alertmanagers",
                    "podmonitors",
                    "probes",
                    "prometheusagents",
                    "prometheuses",
                    "prometheusrules",
                    "scrapeconfigs",
                    "servicemonitors",
                    "thanosrulers",
                )
            },
        )

    def test_the_exporter_goes_with_the_device_plugin_wherever_its_role_puts_it(self):
        namespace = role_defaults("nvidia-k8s-gpu-device-plugin")["k8s_gpu_plugin_namespace"]
        _, calls = self.run_script(STATUS_AFTER="deployed", PLUGIN_NAMESPACE=namespace)
        self.assertIn("get configmap dcgm-custom-metrics", calls)
        self.assertIn("kubectl rollout status daemonset/dcgm-exporter", calls)
        os.remove(self.log)
        os.remove(self.state)
        _, calls = self.run_script(STATUS_AFTER="deployed", PLUGIN_NAMESPACE="none")
        self.assertNotIn("dcgm-custom-metrics", calls, "the GPU Operator has an exporter of its own")

    def test_an_ingress_controller_only_where_one_is_needed(self):
        for args, env, wanted in (
            ((), {}, False),
            (("-i",), {}, True),
            ((), {"CHART_INGRESS": "1"}, True),
        ):
            with self.subTest(args=args, env=env):
                for path in (self.log, self.state):
                    if os.path.exists(path):
                        os.remove(path)
                r, calls = self.run_script(args=args, STATUS_AFTER="deployed", **env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual("deploy_ingress.sh" in calls, wanted)
                self.assertEqual("grafana.ingress.enabled=true" in calls, "-i" in args)

    def test_the_published_password_is_refused_before_anything_is_installed(self):
        example = os.path.join(self.tmp, "config.example/helm/monitoring.yml")
        with open(example) as f:
            values = f.read()
        self.assertNotIn("adminPassword:", values)
        os.makedirs(os.path.join(self.tmp, "config/helm"))
        site = os.path.join(self.tmp, "config/helm/monitoring.yml")
        for line, refused in (("deepops", True), ('"deepops"', True), ("deepops-not", False)):
            with self.subTest(line=line):
                if os.path.exists(self.log):
                    os.remove(self.log)
                self.write(site, values.replace("\ngrafana:\n", f"\ngrafana:\n  adminPassword: {line}\n"))
                r, calls = self.run_script(STATUS_AFTER="deployed")
                self.assertEqual(r.returncode != 0, refused, r.stderr)
                if refused:
                    self.assertEqual(calls, "")
                    self.assertIn("grafana.adminPassword", r.stderr)

    def test_fresh_install_succeeds(self):
        r, calls = self.run_script(STATUS_AFTER="deployed")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("helm install", calls)
        self.assertNotIn("helm upgrade", calls)
        self.assertNotIn("kubectl apply", calls)

    def test_it_ends_when_the_pages_can_answer(self):
        """The first lab with a warm cache got 503 from all three pages after a run that said
        it was done (2026-12-28)."""
        r, calls = self.run_script(STATUS_AFTER="deployed")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(calls, r"helm install .* --wait ")
        self.assertIn("kubectl wait prometheus,alertmanager", calls)
        os.remove(self.state)
        r, _ = self.run_script(STATUS_AFTER="deployed", WAIT_RC="1")
        self.assertNotEqual(r.returncode, 0)

    def test_already_deployed_skips_install(self):
        r, calls = self.run_script(STATUS_BEFORE="deployed", STATUS_AFTER="deployed")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("helm upgrade", calls)
        self.assertNotIn("helm install", calls)
        self.assertNotIn("kubectl apply", calls)

    def test_helm_upgrade_failure_exits_nonzero(self):
        r, _ = self.run_script(UPGRADE_RC="1", STATUS_AFTER="failed")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("failed", r.stderr)

    def test_release_left_failed_exits_nonzero(self):
        r, _ = self.run_script(STATUS_AFTER="failed")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not in 'deployed' state", r.stderr)

    def test_existing_unhealthy_release_requires_manual_crd_first_retry(self):
        # An existing 88.6.5 release must never reach a workload upgrade
        # without the manually reviewed exact-package CRD-first procedure.
        for state in ("failed", "pending-upgrade", "uninstalled", "unknown"):
            with self.subTest(state=state):
                r, calls = self.run_script(STATUS_BEFORE=state, STATUS_AFTER="deployed")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("CRD-first", r.stderr)
                self.assertIn("monitoring-upgrade-92.md", r.stderr)
                self.assertNotIn("helm upgrade", calls)
                self.assertNotIn("helm install", calls)
                self.assertNotIn("kubectl apply", calls)

    def test_release_list_failure_does_not_install(self):
        r, calls = self.run_script(LIST_RC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("helm install", calls)
        self.assertNotIn("helm upgrade", calls)

    def test_existing_release_status_failure_does_not_install(self):
        r, calls = self.run_script(STATUS_BEFORE="failed", STATUS_RC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("helm install", calls)
        self.assertNotIn("helm upgrade", calls)

    def test_explicit_chart_version_is_used(self):
        r, calls = self.run_script(STATUS_AFTER="deployed", HELM_PROMETHEUS_CHART_VERSION="88.6.5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--version 88.6.5", calls)

    def test_invalid_mirror_fails_before_workload_install(self):
        for reference in (
            "https://mirror.example/image",
            "mirror.example/",
            "mirror.example/image,other=value",
        ):
            with self.subTest(reference=reference):
                r, calls = self.run_script(STATUS_AFTER="deployed", PROMETHEUS_REPO=reference)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("helm install", calls)
                self.assertNotIn("helm upgrade", calls)


if __name__ == "__main__":
    unittest.main()
