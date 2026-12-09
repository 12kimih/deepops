"""roles/nvidia-gpu-operator: the Operator brings the driver and the container toolkit
exactly where the hosts have none. With gpu_operator_preinstalled_nvidia_software (the
default) the deploy installs both on the hosts (deepops_component_registry), yet the
Operator deployed its own toolkit beside the host's; both are now decided by the same
component rule that installs them on the hosts."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

ROLE = "nvidia-gpu-operator"


def values(enabled, preinstalled):
    return {**role_variables(ROLE), "deepops_gpu_operator_enabled": enabled,
            "gpu_operator_preinstalled_nvidia_software": preinstalled}  # fmt: skip


def host_rule(component, v):
    """Whether the deploy installs COMPONENT on the Kubernetes hosts."""
    (rule,) = [r for r in v["deepops_component_registry"][component]["rules"] if r["group"] == "k8s_cluster"]
    return render(f"{{{{ ({rule['switch'][2:-2]}) | bool }}}}", v)


class OneOwner(unittest.TestCase):
    def test_the_operator_takes_what_the_hosts_do_not_have(self):
        for preinstalled in (True, False):
            v = values(True, preinstalled)  # the Operator is deployed only when enabled
            for flag, component in (("gpu_operator_enable_toolkit", "nvidia_container_toolkit"),
                                    ("gpu_operator_enable_driver", "nvidia_driver")):  # fmt: skip
                with self.subTest(preinstalled=preinstalled, flag=flag):
                    on_host = host_rule(component, v)
                    self.assertEqual(on_host, preinstalled)
                    self.assertEqual(render(v[flag], v), not on_host, "exactly one of the two")

    def test_no_task_sets_the_flags_its_own_way(self):
        for t in load(f"roles/{ROLE}/tasks/present.yml"):
            self.assertNotIn("gpu_operator_enable_toolkit", (t.get("set_fact") or {}), t.get("name"))
            self.assertNotIn("gpu_operator_enable_driver", (t.get("set_fact") or {}), t.get("name"))


if __name__ == "__main__":
    unittest.main()
