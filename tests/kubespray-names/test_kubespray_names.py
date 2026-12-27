"""Kubespray's plays run with deepops' ansible.cfg, whose search paths have deepops' roles before
Kubespray's (roles_path): a role of one name is deepops' to them. One named download was, from
2026-11-19: playbooks/k8s-cluster.yml stopped on every host once containerd was in, asked for a
checksum by the wrong role, and nothing said so (2026-12-28)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KUBESPRAY = ROOT / "submodules" / "kubespray"
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402
from repo_scan import tracked  # noqa: E402

# Settings of both, one meaning: deepops' Docker role grew out of Kubespray's, and proxy_env is
# the proxies a task runs with in either.
SHARED = {
    "docker_debian_repo_base_url", "docker_debian_repo_gpgkey", "docker_insecure_registries", "docker_log_opts",
    "docker_registry_mirrors", "docker_rh_repo_base_url", "docker_rh_repo_gpgkey", "docker_ubuntu_repo_base_url",
    "docker_ubuntu_repo_gpgkey", "proxy_env",
}  # fmt: skip


def settings(files):
    """The settings FILES (roles' defaults and vars) give a value."""
    found = set()
    for path in files:
        if path.is_file():
            data = load(path)
            found |= set(data) if isinstance(data, dict) else set()
    return found


def asked(value):
    """The roles VALUE (a playbook, a tasks file or a role's meta) runs by name: a play's roles,
    a role's dependencies, include_role and import_role. One named by an expression is left out."""
    found = set()
    if isinstance(value, list):
        for v in value:
            found |= asked(v)
    elif isinstance(value, dict):
        for key, v in value.items():
            if key in ("roles", "dependencies") and isinstance(v, list):
                found |= {
                    n for r in v for n in [r.get("role", r.get("name")) if isinstance(r, dict) else r] if n
                }
            elif key.split(".")[-1] in ("include_role", "import_role") and isinstance(v, dict):
                found.add(v.get("name", ""))
            found |= asked(v)
    return {n for n in found if isinstance(n, str) and n and "{{" not in n}


class Names(unittest.TestCase):
    def setUp(self):
        if not (KUBESPRAY / "cluster.yml").is_file():
            self.skipTest("submodules/kubespray is not checked out: its names were not looked at")

    def test_no_role_has_the_name_of_one_of_kubespray_s(self):
        ours, theirs = ({p.name for p in (r / "roles").iterdir() if p.is_dir()} for r in (ROOT, KUBESPRAY))
        self.assertGreater(len(theirs), 20)
        self.assertEqual(ours & theirs, set(), "Kubespray's plays would run deepops' role")

    def test_no_role_is_one_kubespray_s_plays_run_by_name(self):
        plays = [*KUBESPRAY.glob("*.yml"), *KUBESPRAY.glob("playbooks/**/*.yml")]
        plays += [p for d in ("tasks", "handlers", "meta") for p in KUBESPRAY.glob(f"roles/**/{d}/**/*.yml")]
        run = {name for p in plays if p.is_file() for name in asked(load(p))}
        self.assertIn("kubespray_defaults", run)
        self.assertGreater(len(run), 20)
        self.assertEqual(
            {n for n in run if (ROOT / "roles" / n).is_dir()}, set(), "it is deepops' role to them"
        )

    def test_no_module_or_plugin_has_the_name_of_one_of_kubespray_s(self):
        ours = {p.stem for p in tracked("plugins/*/*.py", "roles/*/library/*.py")}
        theirs = {p.stem for d in ("library/*.py", "plugins/*/*.py") for p in KUBESPRAY.glob(d)}
        self.assertEqual((ours & theirs) - {"__init__"}, set())

    def test_a_setting_of_both_means_one_thing(self):
        ours = settings(tracked("roles/*/defaults/*.yml", "roles/*/vars/*.yml"))
        both = ours & settings(
            p for d in ("defaults", "vars") for p in KUBESPRAY.glob(f"roles/**/{d}/**/*.yml")
        )
        self.assertEqual(both, SHARED, "name deepops' apart, or say here that it is one setting")


if __name__ == "__main__":
    unittest.main()
