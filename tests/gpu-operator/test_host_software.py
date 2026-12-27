"""Who brings a Kubernetes GPU node its driver, its container toolkit and the nvidia
runtime, each exactly one. The deploy gave no node a toolkit from 2026-12-10 to 2026-12-28
under containerd, the default: the Operator left its own out where the driver is the hosts',
and the hosts were given one under Docker alone. The Operator's documents keep its toolkit
beside a driver on the hosts ("Pre-Installed NVIDIA GPU Drivers")."""

import sys
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_variables  # noqa: E402

OPERATOR, PLUGIN, TOOLKIT = "nvidia-gpu-operator", "nvidia-k8s-gpu-device-plugin", "nvidia_container_toolkit"


def values(role, operator, preinstalled=True, runtime=None, **more):
    return {**role_variables(role), "deepops_gpu_operator_enabled": operator, "group_names": ["k8s_cluster"],
            "gpu_operator_preinstalled_nvidia_software": preinstalled, "groups": {}, "hostvars": {},
            "ansible_facts": {"os_family": "Debian", "architecture": "x86_64"},
            **({"container_manager": runtime} if runtime else {}), **more}  # fmt: skip


def on_hosts(component, v):
    """Whether the deploy installs COMPONENT on the Kubernetes hosts."""
    (rule,) = [r for r in v["deepops_component_registry"][component]["rules"] if r["group"] == "k8s_cluster"]
    return render(f"{{{{ ({rule['switch'][2:-2]}) | bool }}}}", v)


class OneOwner(unittest.TestCase):
    def test_the_driver_is_the_operators_where_the_hosts_have_none(self):
        for preinstalled in (True, False):
            with self.subTest(preinstalled=preinstalled):
                v = values(OPERATOR, True, preinstalled)
                self.assertEqual(on_hosts("nvidia_driver", v), preinstalled)
                self.assertEqual(render(v["gpu_operator_enable_driver"], v), not preinstalled)

    # Every container runtime with each GPU stack that supports it (EarlyRefusals).
    SUPPORTED = (("containerd", True), ("containerd", False), ("crio", True), ("docker", False))

    def test_every_gpu_node_has_one_toolkit_under_each_runtime(self):
        """What a deploy does, not only what one file says: the Operator's value, the hosts' rule
        and the condition on the play that installs it there, together."""
        (play,) = [p for p in load("playbooks/k8s-cluster.yml")
                   if str(p.get("import_playbook")).endswith("/nvidia-container-toolkit.yml")
                   and p["vars"]["deepops_phase"] == "install"]  # fmt: skip
        for runtime, operator in self.SUPPORTED:
            for preinstalled in (True, False):
                with self.subTest(runtime=runtime, operator=operator, preinstalled=preinstalled):
                    v = values(OPERATOR, operator, preinstalled, runtime)
                    v["_k8s_runtime_is_docker"] = runtime == "docker"  # the condition's name until 2026-12-28
                    owners = {
                        "the Operator": operator and render(v["gpu_operator_enable_toolkit"], v),
                        "the hosts' role": on_hosts("nvidia_container_toolkit", v)
                        and condition(play.get("when"), v),
                    }
                    self.assertEqual(sum(map(bool, owners.values())), 1, owners)


class Runtime(unittest.TestCase):
    """Without the Operator: containerd gets the runtime as a class the plugin's pods name,
    Docker as its default; each alone."""

    def test_the_toolkit_and_the_plugin_agree(self):
        for runtime, containerd in ((None, True), ("containerd", True), ("docker", False)):
            with self.subTest(runtime=runtime):
                v = values(TOOLKIT, False, runtime=runtime)
                self.assertEqual(render(v["nvidia_container_toolkit_configure_containerd"], v), containerd)
                self.assertEqual(
                    render(v["nvidia_container_toolkit_set_as_default_runtime"], v), not containerd
                )
                p = values(PLUGIN, False, runtime=runtime)
                self.assertEqual(render(p["_k8s_gpu_plugin_runtime_values"], p).get("runtimeClassName"),
                                 "nvidia" if containerd else None)  # fmt: skip

    def test_a_host_of_no_kubernetes_cluster_gets_neither(self):
        v = values(TOOLKIT, True, group_names=["slurm-node"])
        self.assertFalse(render(v["nvidia_container_toolkit_configure_containerd"], v))
        self.assertFalse(render(v["nvidia_container_toolkit_set_as_default_runtime"], v))

    def test_the_drop_in_names_the_handler_of_the_class(self):
        text = (ROOT / "roles" / TOOLKIT / "templates/containerd-nvidia.toml.j2").read_text()
        runtimes = tomllib.loads(text)["plugins"]["io.containerd.cri.v1.runtime"]["containerd"]
        self.assertEqual(list(runtimes), ["runtimes"], "never the default runtime")
        handler = role_variables(PLUGIN)["_k8s_gpu_plugin_runtime_class"]["handler"]
        self.assertEqual(list(runtimes["runtimes"]), [handler])

    def test_kubesprays_containerd_reads_the_drop_ins(self):
        """Kubespray writes config.toml anew on every run: the import has to be in its settings."""
        example = load("config.example/group_vars/k8s_cluster.yml")["containerd_extra_args"]
        imported = Path(tomllib.loads(example)["imports"][0])
        self.assertTrue(
            Path(role_variables(TOOLKIT)["nvidia_container_toolkit_containerd_dropin"]).match(str(imported))
        )


class OnePlugin(unittest.TestCase):
    """Two device plugins offer a GPU twice: another release is named with its removal."""

    def others(self, *found):
        import json

        v = values(PLUGIN, False)
        v["k8s_gpu_plugin_releases"] = {
            "stdout": json.dumps([dict(zip(("name", "namespace", "chart"), r)) for r in found])
        }
        return render(v["_k8s_gpu_plugin_others"], v)

    def test_only_another_release_of_these_charts_is_named(self):
        ours = ("nvidia-device-plugin", "nvidia-device-plugin", "nvidia-device-plugin-0.20.2")
        self.assertEqual(self.others(), [])
        self.assertEqual(self.others(ours, ("x", "gpu-operator", "gpu-operator-v26.7.3")), [])
        self.assertEqual(
            self.others(ours, ("nvidia-device-plugin", "default", "nvidia-device-plugin-0.20.2"),
                        ("gpu-feature-discovery", "default", "gpu-feature-discovery-0.20.2")),
            ["helm uninstall nvidia-device-plugin --namespace default",
             "helm uninstall gpu-feature-discovery --namespace default"],
        )  # fmt: skip


class EarlyRefusals(unittest.TestCase):
    """playbooks/k8s-cluster.yml says what does not fit before it changes a host."""

    PLAY = next(p for p in load("playbooks/k8s-cluster.yml") if "fit each other" in str(p.get("name")))

    def holds(self, name, **v):
        task = next(t for t in self.PLAY["tasks"] if name in t["name"])
        extra = {k: render(x, v) for k, x in (task.get("vars") or {}).items()}
        return condition(task["assert"]["that"], {**v, **extra})

    def test_the_container_runtimes(self):
        for runtime, operator, fits in (("containerd", True, True), ("containerd", False, True), ("crio", True, True),
                                        ("crio", False, False), ("docker", False, True), ("docker", True, False)):  # fmt: skip
            with self.subTest(runtime=runtime, operator=operator):
                self.assertEqual(self.holds("a container runtime", container_manager=runtime,
                                            deepops_gpu_operator_enabled=operator), fits)  # fmt: skip

    def test_the_import_and_etcd(self):
        example = load("config.example/group_vars/k8s_cluster.yml")["containerd_extra_args"]
        self.assertTrue(self.holds("drop-ins", container_manager="containerd", containerd_extra_args=example))
        self.assertFalse(self.holds("drop-ins", container_manager="containerd"))
        self.assertTrue(self.holds("drop-ins", container_manager="crio"))
        self.assertTrue(self.holds("an etcd", container_manager="containerd", etcd_deployment_type="host"))
        self.assertFalse(
            self.holds("an etcd", container_manager="containerd", etcd_deployment_type="kubeadm")
        )


class Values(unittest.TestCase):
    """The driver container's values: a proxy in both cases, a private registry's login and
    a vGPU licence as Secrets, each only where the site set it."""

    def rendered(self, **more):
        v = values(OPERATOR, True, False, **more)
        return render(v["_gpu_operator_values"], v)["driver"], render(v["_gpu_operator_secrets"], v)

    def test_nothing_asked_for_nothing_made(self):
        driver, secrets = self.rendered(proxy_env={})
        self.assertEqual((driver["env"], driver["imagePullSecrets"], secrets), ([], [], []))
        self.assertEqual(driver["licensingConfig"]["secretName"], "")

    def test_a_proxy_reaches_the_driver_container_in_both_cases(self):
        driver, _ = self.rendered(proxy_env={"http_proxy": "http://p:1", "no_proxy": "a"})
        self.assertEqual({e["name"]: e["value"] for e in driver["env"]},
                         {"http_proxy": "http://p:1", "no_proxy": "a", "HTTP_PROXY": "http://p:1", "NO_PROXY": "a"})  # fmt: skip

    def test_the_token_goes_in_as_downloaded(self):
        import base64

        driver, secrets = self.rendered(proxy_env={}, gpu_operator_vgpu_license_token="aaa.bbb.ccc",
                                        gpu_operator_registry_password="key")  # fmt: skip
        self.assertEqual(
            [s["name"] for s in secrets],
            [*driver["imagePullSecrets"], driver["licensingConfig"]["secretName"]],
        )
        self.assertEqual(
            base64.b64decode(secrets[1]["data"]["client_configuration_token.tok"]), b"aaa.bbb.ccc"
        )

    def test_one_release_for_one_driver_container(self):
        def node(release, gpus):
            return {"ansible_facts": {"distribution": "Ubuntu", "distribution_version": release,
                                      "ansible_local": {"gpus": {"count": gpus}}}}  # fmt: skip

        hosts = {"a": node("24.04", 8), "b": node("26.04", 8), "c": node("22.04", 0), "d": {}}
        v = values(OPERATOR, True, False, groups={"kube_node": list(hosts)}, hostvars=hosts)
        self.assertEqual(render(v["_gpu_operator_gpu_node_releases"], v), ["Ubuntu 24.04", "Ubuntu 26.04"])


if __name__ == "__main__":
    unittest.main()
