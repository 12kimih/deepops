"""roles/standalone-container-registry: a registry that takes pushes has no
authentication in this role, so anyone who reaches its port could overwrite the images
others pull. The role refuses it unless the site accepts that by name; a pull-through
cache refuses pushes itself and passes. The role's own task, run by Ansible."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import render, role_defaults  # noqa: E402

ROLE = ROOT / "roles/standalone-container-registry"
GUARD = "Refuse a registry anyone can push to"


def guard_task():
    [task] = [t for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text()) if t.get("name") == GUARD]
    return task


class PushGuard(unittest.TestCase):
    def run_guard(self, **over):
        defaults = role_defaults(ROLE.name)  # its port is roles/standalone_container_registry_defaults'
        variables = {k: v for k, v in defaults.items()
                     if k.startswith("standalone_container_registry_") and k != "standalone_container_registry_hosts"}  # fmt: skip
        variables.update(over)
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                 "vars": variables, "tasks": [guard_task()]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
            env = unrecorded.env(
                ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"
            )
            done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", str(Path(d) / "play.yml")], cwd=ROOT,
                                  capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT)  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    def test_the_default_is_refused_with_what_to_set(self):
        code, out = self.run_guard()
        self.assertNotEqual(code, 0, out)
        self.assertIn("standalone_container_registry_allow_unauthenticated_push: true", out)
        self.assertIn("standalone_container_registry_cache_enable: true", out)

    def test_a_pull_through_cache_passes(self):
        code, out = self.run_guard(standalone_container_registry_cache_enable=True)
        self.assertEqual(code, 0, out)

    def test_a_writable_registry_the_site_accepts_passes(self):
        code, out = self.run_guard(standalone_container_registry_allow_unauthenticated_push=True)
        self.assertEqual(code, 0, out)

    def test_removal_and_kept_are_never_refused(self):
        for state in ("absent", "kept"):
            with self.subTest(state=state):
                code, out = self.run_guard(standalone_container_registry_state=state)
                self.assertEqual(code, 0, out)
                self.assertIn("skipped=1", out)

    def test_the_switch_is_off_by_default(self):
        self.assertIs(
            role_defaults(ROLE.name)["standalone_container_registry_allow_unauthenticated_push"], False
        )
        self.assertIs(role_defaults(ROLE.name)["standalone_container_registry_cache_enable"], False)


class ClusterRegistry(unittest.TestCase):
    """roles/k8s-internal-container-registry, open to every host that reaches a node's port:
    refused the same way, by a setting of the same kind."""

    ROLE = "k8s-internal-container-registry"
    SETTING = "container_registry_allow_unauthenticated_push"

    def run_guard(self, **over):
        defaults = role_defaults(self.ROLE)
        variables = {name: defaults[name] for name in (self.SETTING, "container_registry_node_port")}
        return role_tasks.run(f"roles/{self.ROLE}/tasks/main.yml", [GUARD], {**variables, **over})

    def test_the_default_is_refused_with_what_to_set(self):
        self.assertIs(role_defaults(self.ROLE)[self.SETTING], False)
        code, out = self.run_guard()
        self.assertNotEqual(code, 0, out)
        self.assertIn(self.SETTING + ": true", " ".join(out.split()))

    def test_one_the_site_accepts_passes(self):
        code, out = self.run_guard(**{self.SETTING: True})
        self.assertEqual(code, 0, out)

    def test_nothing_is_installed_before_it(self):
        first = yaml.safe_load((ROOT / "roles" / self.ROLE / "tasks/main.yml").read_text())[0]
        self.assertEqual(first["name"], GUARD)


class Config(unittest.TestCase):
    def test_a_browser_shows_no_content_as_html(self):
        """configuration.md, headers: "Including X-Content-Type-Options: [nosniff] is recommended"."""
        for cache in (False, True):
            values = {
                **role_defaults(ROLE.name),
                "standalone_container_registry_cache_enable": cache,
                "ansible_managed": "managed",
            }
            text = render((ROLE / "templates/config.yml").read_text(), values)
            self.assertEqual(yaml.safe_load(text)["http"]["headers"], {"X-Content-Type-Options": ["nosniff"]})


if __name__ == "__main__":
    unittest.main()
