"""A DGX runs the DGX driver branch (nvidia_dgx_driver_branch, roles/nvidia_versions), not
nvidia_driver_branch: the DGX role installs it, and DCGM (roles/nvidia_dcgm) and the
CUDA toolkit (roles/nvidia_cuda) there follow its CUDA release through the same tables.
roles/nvidia_dcgm also never removed the other DCGM series on a DGX: the list it passed
on was frozen empty before install-dgx.yml computed it."""

import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_defaults, role_variables  # noqa: E402

DGX_FACTS = {
    "product_name": "NVIDIA DGX H100",
    "distribution": "Ubuntu",
    "distribution_version": "24.04",
    "os_family": "Debian",
    "packages": {
        "datacenter-gpu-manager": [{"version": "1:3.3.9"}],
        "datacenter-gpu-manager-4-cuda12": [{"version": "1:4.4.0"}],
    },
    "ansible_local": {"gpus": {"count": 8, "device_ids": ["2330"]}},
}


def run_set_facts(path, variables, stop=None):
    """VARIABLES after the set_fact tasks of PATH, up to the task named STOP, as Ansible
    would leave them: each value rendered when its task runs. Returns the variables and
    the tasks seen."""
    seen = []
    for t in load(path):
        if t.get("name") == stop:
            break
        seen.append(t)
        scope = {**variables, **(t.get("vars") or {})}
        if "set_fact" in t and condition(t.get("when"), scope):
            for key, value in t["set_fact"].items():
                variables[key] = render(value, scope)
    return variables, seen


def dcgm_on_dgx(dgx_os=True, **settings):
    v = {**role_variables("nvidia_dcgm"), **settings, "ansible_facts": DGX_FACTS,
         "dcgm_compute_caps": {"rc": 0, "stdout_lines": ["9.0"] * 8},
         "dcgm_dgx_release": {"stat": {"exists": dgx_os}}}  # fmt: skip
    v, _ = run_set_facts("roles/nvidia_dcgm/tasks/present.yml", v, stop="DGX tasks")
    return v


class DcgmOnDgx(unittest.TestCase):
    def test_the_other_series_is_removed_on_a_dgx(self):
        v = dcgm_on_dgx()
        (remove,) = [t for t in load("roles/nvidia_dcgm/tasks/install-dgx.yml") if "include_role" in t]
        self.assertEqual(remove["include_role"], {"name": "host_baseline", "tasks_from": "absent"})
        self.assertTrue(condition(remove.get("when"), v))
        packages = render(remove["vars"]["host_baseline_absent_packages"], v)
        self.assertIn("datacenter-gpu-manager", packages, "the 3.x series")
        self.assertIn("datacenter-gpu-manager-4-*cuda12*", packages, "DCGM 4 for another CUDA major")
        self.assertNotIn("datacenter-gpu-manager-4-*cuda13*", packages)

    def test_the_dgx_package_follows_the_dgx_driver_not_the_cluster_driver(self):
        # A cluster on an older branch (CUDA 12) still gets the DGX driver's (CUDA 13) DCGM.
        v = dcgm_on_dgx(nvidia_driver_branch="535")
        self.assertEqual(render("{{ dcgm_pkg_name }}", v), "datacenter-gpu-manager-4-cuda13")
        v = dcgm_on_dgx(nvidia_dgx_driver_branch="570")
        self.assertEqual(render("{{ dcgm_pkg_name }}", v), "datacenter-gpu-manager-4-cuda12")

    def test_one_name_for_the_dgx_dcgm_package(self):
        self.assertNotIn("dcgm_dgx_pkg_map", role_defaults("nvidia_dcgm"))
        os7 = yaml.safe_load((ROOT / "roles/nvidia-dgx/vars/ubuntu-24.04.yml").read_text())
        self.assertFalse([p for p in os7["dgx_os7_driver_packages"] if "datacenter-gpu-manager" in p])
        self.assertNotIn("nvidia-dcgm.service", os7["dgx_os7_base_services"])
        (dcgm,) = [p for p in load("playbooks/nvidia-dgx/nvidia-dgx.yml") if "import_playbook" in p]
        self.assertEqual(dcgm["import_playbook"], "../nvidia-software/nvidia-dcgm.yml")
        self.assertEqual(dcgm["vars"]["deepops_phase"], "require", "a DGX whatever the cluster map says")
        imported = load("playbooks/nvidia-software/nvidia-dcgm.yml")
        self.assertIn("nvidia_dcgm", [r.get("role") for p in imported for r in p.get("roles") or []])


class DriverBranch(unittest.TestCase):
    def test_one_branch_for_both_dgx_paths(self):
        v = {**role_variables("nvidia-dgx"), "ansible_facts": DGX_FACTS}
        os7 = yaml.safe_load((ROOT / "roles/nvidia-dgx/vars/ubuntu-24.04.yml").read_text())
        branch = role_defaults("nvidia_versions")["nvidia_dgx_driver_branch"]
        self.assertIn(f"nvidia-driver-{branch}-open", render(os7["dgx_os7_driver_packages"], v))
        self.assertEqual(str(render("{{ dgx_redhat_driver_branch }}", v)), branch)

    def test_a_red_hat_stream_of_another_branch_is_refused(self):
        check = next(t for t in load("roles/nvidia-dgx/tasks/redhat-el8-plus.yml")
                     if t["name"] == "Check the driver stream is the DGX driver branch")  # fmt: skip
        v = role_variables("nvidia-dgx")
        self.assertTrue(condition(check["assert"]["that"], v))
        self.assertTrue(condition(check["assert"]["that"], {**v, "dgx_redhat_driver_branch": "580-dkms"}))
        self.assertFalse(condition(check["assert"]["that"], {**v, "dgx_redhat_driver_branch": "570"}))


class DgxWithAnotherSystem(unittest.TestCase):
    """2026-12-16: DCGM went by the product name. A DGX H200 running Rocky Linux took the
    DGX OS path, which set out to remove the packages NVIDIA's repository had given it,
    and its DCGM service was left stopped."""

    def test_it_takes_dcgm_as_any_host_does(self):
        v = dcgm_on_dgx(dgx_os=False)
        tasks = {t.get("name"): t for t in load("roles/nvidia_dcgm/tasks/present.yml")}
        self.assertFalse(condition(tasks["DGX tasks"]["when"], v))
        self.assertTrue(condition(tasks["Install DCGM from the CUDA repository"]["when"], v))
        self.assertIn("unit:nvidia-dcgm.service", render(v["dcgm_items"], v))

    def test_no_role_takes_the_hardware_for_dgx_os(self):
        for role in ("nvidia_cuda", "nvidia_dcgm", "nvidia_driver"):
            text = "".join(
                (ROOT / "roles" / role / "tasks" / name).read_text(encoding="utf-8")
                for name in ("main.yml", "present.yml", "absent.yml")
            )
            self.assertIn("/etc/dgx-release", text, role)
            self.assertNotIn("product_name", text, role)


class CudaOnDgx(unittest.TestCase):
    def variables(self, **settings):
        return {**role_variables("nvidia_cuda"), **settings, "is_dgx": {"stat": {"exists": True}},
                "ansible_facts": DGX_FACTS}  # fmt: skip

    def installed(self, v):
        tasks = [t for t in load("roles/nvidia_cuda/tasks/install-dgx.yml") if condition(t.get("when"), v)]
        return [render(t["repo_package"]["name"], v) for t in tasks if "repo_package" in t]

    def test_every_dgx_model_gets_a_toolkit(self):
        # DGX OS 7's models matched no task: nothing was installed, yet recorded present.
        for model in ("NVIDIA DGX H100", "NVIDIA DGX B200", "DGX Station A100", "NVIDIA DGX GB200"):
            v = self.variables(ansible_facts={**DGX_FACTS, "product_name": model})
            self.assertEqual(len(self.installed(v)), 1, model)

    def test_the_toolkit_is_no_newer_than_the_dgx_driver(self):
        v = self.variables()
        (package,) = self.installed(v)
        self.assertEqual(package, "cuda-toolkit-13-0", "R580 ships with CUDA 13.0")
        release = render("{{ nvidia_cuda_release_driver_branch['13.0'] }}", v)
        self.assertEqual(str(release), role_defaults("nvidia_versions")["nvidia_dgx_driver_branch"])

    def test_the_record_names_what_was_installed(self):
        (record,) = [
            t
            for t in load("roles/nvidia_cuda/tasks/present.yml")
            if t["name"] == "Record the CUDA toolkit as present"
        ]
        v = self.variables()
        self.assertEqual(render(record["vars"]["component_record_version"], v), "cuda-toolkit-13-0")
        self.assertEqual(
            render(record["vars"]["component_record_version"], {**v, "is_dgx": {"stat": {"exists": False}}}),
            render("{{ cuda_version }}", v),
        )


if __name__ == "__main__":
    unittest.main()
