"""required_secret refuses empty and placeholder secrets (plugins/filter/required_secret.py)."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "secrets_filter", ROOT / "plugins" / "filter" / "required_secret.py"
)
secrets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(secrets)


class RequiredSecret(unittest.TestCase):
    def test_placeholders_are_refused(self):
        for value in (
            "",
            None,
            "ReplaceWithASecurePasswordInTheVault",
            "AlsoReplaceWithASecurePasswordInTheVault",
            "deepops",
            "changeme",
            " Password ",
        ):
            self.assertTrue(secrets.is_placeholder(value), value)

    def test_real_values_pass(self):
        for value in ("x9!kQ2-long", "deepops-2026-random"):
            self.assertFalse(secrets.is_placeholder(value), value)

    def test_the_unset_ones_are_named(self):
        values = {"b_pass": "", "a_pass": "deepops", "c_pass": "x9!kQ2-long"}
        self.assertEqual(secrets.unset_secrets(values), ["a_pass", "b_pass"])

    def test_the_first_play_asks_for_every_password_a_role_requires(self):
        """A bare deploy ran for an hour before the controller's role refused its database
        password (2026-12-26)."""
        import re

        sys.path.insert(0, str(ROOT / "tests" / "lib"))
        from repo_scan import tracked

        used = set()
        for path in tracked("roles/**/*.yml", "roles/**/*.j2"):
            used |= set(re.findall(r"required_secret\('(\w+)'\)", path.read_text()))
        self.assertGreaterEqual(used, {"slurm_db_password", "grafana_cfg_pass"})
        play = (ROOT / "playbooks/slurm-cluster/site-secrets.yml").read_text()
        self.assertEqual({name for name in used if f"['{name}']" not in play}, set())

    def test_a_deploy_without_them_stops_before_any_host_changes(self):
        import subprocess
        import tempfile

        sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
        import unrecorded

        with tempfile.TemporaryDirectory() as config:
            inventory = Path(config) / "inventory"
            inventory.write_text(
                "[slurm-master]\nc1\n[slurm-metric]\nc1\n[slurm-node]\nn1\n"
                "[slurm-cluster:children]\nslurm-master\nslurm-node\n"
            )
            done = subprocess.run(
                ["ansible-playbook", "-c", "local", "-i", str(inventory),
                 str(ROOT / "playbooks/slurm-cluster/site-secrets.yml")],
                cwd=ROOT, env=unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default"), capture_output=True,
                text=True, errors="replace", timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertNotEqual(done.returncode, 0, done.stdout)
            self.assertIn(
                "grafana_cfg_pass, slurm_db_password: not set in config/group_vars",
                " ".join(done.stdout.split()),
            )
            self.assertEqual(
                sorted(p.name for p in Path(config).iterdir()), ["inventory"], "nothing was made"
            )

    def test_role_defaults_and_example_are_placeholders(self):
        # The shipped values must be refused, or a site that forgets to set them deploys them.
        # config.example shows them set or commented: either way a site copying it gets that.
        sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
        import settings

        for path, names in (
            ("roles/slurm/defaults/main.yml", ("slurm_db_password",)),
            ("roles/grafana/defaults/main.yml", ("grafana_cfg_pass",)),
            ("config.example/group_vars/slurm-cluster.yml", ("slurm_db_password",)),
        ):
            data = {e.name: e.value for e in settings.entries((ROOT / path).read_text())}
            for name in names:
                self.assertTrue(secrets.is_placeholder(data[name]), f"{path}: {name}")

    def test_the_first_task_to_use_a_placeholder_secret_refuses_it(self):
        # A default that is a placeholder must be refused where it is first used, not by a
        # later file render: the slurm database account was created with the published
        # password before slurmdbd.conf refused it.
        import re

        import yaml

        sys.path.insert(0, str(ROOT / "tests" / "lib"))
        from repo_scan import tracked

        def tasks(items):
            for t in items or []:
                if isinstance(t, dict):
                    yield t
                    for key in ("block", "rescue", "always"):
                        yield from tasks(t.get(key))

        for role, name in (("slurm", "slurm_db_password"), ("grafana", "grafana_cfg_pass")):
            # Read in an expression ({{ }}, or a condition's raw one), not set.
            used = re.compile(r"\{\{[^}]*\b" + name + r"\b|\b" + name + r" \| required_secret")
            for path in sorted(tracked(f"roles/{role}/tasks/*.yml")):
                first = next(
                    (t for t in tasks(yaml.safe_load(path.read_text())) if used.search(str(t))), None
                )
                if first is not None:
                    self.assertIn(
                        f"{name} | required_secret('{name}')", str(first), f"{path.name}: {first.get('name')}"
                    )


if __name__ == "__main__":
    unittest.main()
