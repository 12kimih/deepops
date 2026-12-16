"""roles/docker removes the packages Docker's install page calls conflicting, but never one
another component installed here: podman went with every deploy of Docker on Rocky Linux
and stayed away until podman's own playbook ran (2026-12-16)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

RECORD = {
    "items": {"package:podman": ["podman"], "package:crun": ["podman"], "package:docker-ce": ["docker"]}
}


def removed(os_family, record, desired=None):
    v = {
        **role_variables("docker"),
        "ansible_facts": {"os_family": os_family},
        "component_record_read": record,
        "deepops_components": desired or {},
    }
    return render("{{ _docker_conflicting_packages }}", v)


class Conflicts(unittest.TestCase):
    def test_a_recorded_podman_stays(self):
        names = removed("RedHat", RECORD, {"podman": "present"})
        self.assertNotIn("podman", names)
        self.assertIn("docker-client", names)
        self.assertIn("runc", names)

    def test_a_podman_nothing_records_goes(self):
        self.assertIn("podman", removed("RedHat", {}))
        self.assertIn("podman", removed("RedHat", RECORD, {"podman": "absent"}))

    def test_both_families_read_the_record_before_they_remove(self):
        for path in ("roles/docker/tasks/redhat.yml", "roles/docker/tasks/ubuntu.yml"):
            tasks = load(path)
            names = [t["name"] for t in tasks]
            remove = names.index("Remove the packages that conflict with Docker Engine")
            self.assertLess(names.index("Read the component record"), remove, path)
            self.assertEqual(
                tasks[remove]["vars"]["host_baseline_absent_packages"], "{{ _docker_conflicting_packages }}"
            )


if __name__ == "__main__":
    unittest.main()
