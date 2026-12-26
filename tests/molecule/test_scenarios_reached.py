"""Which scenarios a change needs (scripts/deepops/scenarios_reached.py): read from how the roles
hang together. A change to how roles/component_record removes packages failed eight roles'
scenarios on main while its own passed (2026-12-27)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import component_source  # noqa: E402
import repo_files  # noqa: E402
import scenarios_reached  # noqa: E402
import settings  # noqa: E402

NAMES = sorted("/".join(p.relative_to(ROOT).parts[1:4:2])
               for p in repo_files.tracked("roles/*/molecule/*/molecule.yml"))  # fmt: skip


class Reached(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        closure = component_source.Closure(settings.Tree(ROOT))
        cls.scenarios = [scenarios_reached.Scenario(closure, name) for name in NAMES]

    def ask(self, *changed, given=()):
        return {s.name for s in self.scenarios if s.reached_by(sorted(changed), lambda path: set(given))}

    def test_the_removal_of_packages_reaches_each_role_that_removes_some(self):
        found = self.ask("roles/component_record/tasks/orphans.yml")
        self.assertLessEqual(
            {"apptainer/default", "cuda_host_compiler/default", "enroot/absent", "fail2ban/default",
             "nfs_client/default", "nvidia_container_toolkit/absent", "nvidia_driver/absent", "rdma_core/default"},
            found,
        )  # fmt: skip
        self.assertNotIn("site_secrets/default", found, "it removes none")

    def test_a_roles_own_task_reaches_its_scenarios_alone(self):
        self.assertEqual(self.ask("roles/coredump/tasks/present.yml"), {"coredump/default"})

    def test_a_scenarios_own_playbook_is_its_own(self):
        self.assertEqual(self.ask("roles/enroot/molecule/absent/verify.yml"), {"enroot/absent"})

    def test_a_plugin_reaches_the_scenarios_whose_tasks_name_it(self):
        found = self.ask("plugins/action/repo_package.py")
        self.assertIn("apptainer/default", found)
        self.assertGreater(len(found), 40)

    def test_of_a_file_of_settings_only_what_is_read_counts(self):
        path = "roles/deploy_defaults/defaults/main.yml"
        self.assertEqual(self.ask(path, given=["slurm_backup_destinations_nobody_reads"]), set())
        found = self.ask("roles/deepops_paths/defaults/main.yml", given=["deepops_state_dir"])
        self.assertIn("host_baseline/default", found)

    def test_documentation_reaches_none(self):
        self.assertEqual(self.ask("docs/deepops/testing.md", "roles/coredump/README.md"), set())


if __name__ == "__main__":
    unittest.main()
