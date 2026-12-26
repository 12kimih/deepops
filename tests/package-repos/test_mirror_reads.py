"""package_mirror_reads names only what is read from the site's mirror: a repository no role
points there went unread, and its hosts read upstream while the site took it for mirrored
(cuda was one, the distribution's own still are, 2026-12-26)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402
from repo_scan import ansible_files, module, tasks  # noqa: E402

FACTS = {"os_family": "RedHat", "distribution": "Rocky", "distribution_major_version": "9", "architecture": "x86_64"}  # fmt: skip
CHECK = load("roles/package_repos/tasks/mirror_reads.yml")[0]
# Repositories the RHEL family's hosts never read from a mirror: this cluster's own packages,
# Ubuntu's alone, and those only removed.
NEVER = {"deepops-slurm", "graphics-drivers-ppa", "maas", "apptainer"}


def refused(*reads, **more):
    """The names refused of READS."""
    values = {**role_variables("package_repos"), "software_extra_repos": [], **more,
              "package_mirror_reads": {name: "x" for name in reads}}  # fmt: skip
    for name in ("_named", "_known", "_unknown"):
        values[name] = render(CHECK["vars"][name], values)
    passes = condition(CHECK["assert"]["that"], values)
    if passes == bool(values["_unknown"]):
        raise AssertionError("the check does not follow what it found")
    return values["_unknown"]


class MirrorReads(unittest.TestCase):
    def test_a_name_no_role_reads_is_refused(self):
        self.assertEqual(
            refused("epel", "epel-cisco-openh264", "OpenHPC", "OpenHPC-updates", "cuda", "docker"), []
        )
        self.assertEqual(
            refused("baseos", "crb", "dockers", "xdocker", "epel"), ["baseos", "crb", "dockers", "xdocker"]
        )

    def test_the_sites_own_repositories_are_known(self):
        self.assertEqual(refused("vendor.tools"), ["vendor.tools"])
        self.assertEqual(refused("vendor.tools", software_extra_repos=[{"name": "vendor.tools"}]), [])
        self.assertEqual(
            refused("vendorXtools", software_extra_repos=[{"name": "vendor.tools"}]), ["vendorXtools"]
        )
        self.assertEqual(refused("code", tigervnc_desktop_apps=[{"repo": {"name": "code"}}]), [])

    def test_every_repository_a_role_adds_is_known(self):
        names = {"cuda"}
        for path in ansible_files():
            parts = path.relative_to(ROOT).parts
            if parts[0] != "roles" or "molecule" in parts or parts[1] == "package_repos":
                continue
            for task in tasks(path):
                name, args = module(task)
                if name != "include_role" or args.get("name") != "package_repos":
                    continue
                asked = task.get("vars") or {}
                values = {**role_variables(parts[1]), "ansible_facts": FACTS}
                if "package_repos_release" in asked:
                    names |= set(asked["package_repos_release"].get("repos", []))
                elif isinstance(asked.get("package_repos_repo"), dict):
                    names.add(asked["package_repos_repo"]["name"])
                elif found := re.match(r"\{\{ (\w+)", str(asked.get("package_repos_repo") or "")):
                    if found[1] in values:  # a loop's is the site's own, by its setting
                        named = values[found[1]]
                        names.add((named if isinstance(named, dict) else render(named, values))["name"])
        names = {n for n in names if "{{" not in n}
        self.assertLessEqual(
            {"docker", "epel", "OpenHPC", "mariadb", "nvidia-container-toolkit"}, names | {"epel"}
        )
        self.assertEqual(sorted(refused(*(names - NEVER))), [])
        self.assertEqual(sorted(NEVER - names), [], "gone: take it out of the list")

    def test_cuda_reads_the_mirror(self):
        task = next(
            t
            for t in load("roles/package_repos/tasks/cuda.yml")
            if t["name"] == "Add the CUDA repository (RHEL family)"
        )
        url = task["yum_repository"]["baseurl"]
        self.assertEqual(
            render(url, {"package_mirror_read": {}, "package_repos_cuda_url": "https://u/rhel9"}),
            "https://u/rhel9/",
        )
        self.assertEqual(
            render(
                url,
                {"package_mirror_read": {"cuda": "file:///m/cuda/"}, "package_repos_cuda_url": "https://u"},
            ),
            "file:///m/cuda/",
        )


if __name__ == "__main__":
    unittest.main()
