"""What a role holds at a version stays there through every upgrade, on both families: apt
by a pin of that version, dnf by seeing no other in the repository (includepkgs). The
maintenance's and a rolling update's `dnf upgrade` leave out nothing, and Docker's pin was
Ubuntu's alone: on Rocky Linux each took the newest Engine, past docker_engine_version,
while a node image built the same day kept it (2026-12-26)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402

VERSION_PIN = re.compile(r"""\bpin:\s*["']version\s""")
FACTS = {"os_family": "RedHat", "distribution": "Rocky", "distribution_major_version": "9", "architecture": "x86_64"}  # fmt: skip


def task(path, name):
    return next(t for t in load(path) if t.get("name") == name)


def rendered(role, value, **more):
    return render(value, {**role_variables(role), "ansible_facts": FACTS, **more})


class HeldVersions(unittest.TestCase):
    def test_every_role_that_pins_a_version_for_apt_holds_it_for_dnf(self):
        texts = {}
        for path in tracked("roles/*/tasks/*.yml", "roles/*/vars/*.yml"):
            role = path.relative_to(ROOT / "roles").parts[0]
            texts[role] = texts.get(role, "") + path.read_text(encoding="utf-8")
        pinning = {role for role, text in texts.items() if VERSION_PIN.search(text)}
        self.assertLessEqual({"docker", "nvidia_container_toolkit", "slurm"}, pinning, "the scan finds them")
        self.assertEqual([r for r in sorted(pinning) if not re.search(r"\bincludepkgs:", texts[r])], [])

    def test_dnf_sees_dockers_engine_at_its_pin_alone(self):
        repo = task("roles/docker/tasks/redhat.yml", "Add the Docker CE dnf repository")
        install = task("roles/docker/tasks/redhat.yml", "Install Docker Engine + plugins")
        version = role_variables("docker")["docker_engine_version"]
        seen = rendered("docker", repo["vars"]["package_repos_repo"]["includepkgs"])
        self.assertEqual(
            seen,
            [f"docker-ce-{version}", f"docker-ce-cli-{version}", f"docker-ce-rootless-extras-{version}",
             "containerd.io", "docker-buildx-plugin", "docker-compose-plugin"],
        )  # fmt: skip
        self.assertEqual(rendered("docker", install["repo_package"]["name"]), seen, "and installs just that")

    def test_dnf_sees_the_container_toolkit_at_its_pin_alone(self):
        repo = "{{ nvidia_container_toolkit_package_repo }}"
        version = role_variables("nvidia_container_toolkit")["nvidia_container_toolkit_version"]
        seen = rendered("nvidia_container_toolkit", repo)["includepkgs"]
        self.assertEqual(len(seen), 4)
        self.assertTrue(all(name.endswith(f"-{version}") for name in seen), seen)
        latest = rendered("nvidia_container_toolkit", repo, nvidia_container_toolkit_version="")
        self.assertFalse(latest["includepkgs"], "an empty version follows the newest")
        # The CUDA repository publishes every version of it too.
        cuda = task("roles/package_repos/tasks/cuda.yml", "Add the CUDA repository (RHEL family)")
        self.assertEqual(
            cuda["yum_repository"]["exclude"], ["nvidia-container-toolkit*", "libnvidia-container*"]
        )


if __name__ == "__main__":
    unittest.main()
