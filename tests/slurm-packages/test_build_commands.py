"""roles/slurm tasks/packages-build*.yml: each step of the package build is one docker command,
a flat list of words with the container's name before what runs in it; and no value of the
proxy's, which may hold a password, is among them."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402
from repo_scan import in_container, module, tasks  # noqa: E402

BUILD = load("roles/slurm/tasks/packages-build.yml")
CONTAINER = load("roles/slurm/tasks/packages-build-container.yml")
HOME = "/srv/build"
FILES = [ROOT / f"roles/slurm/tasks/packages-build{part}.yml" for part in ("", "-container", "-deb", "-rpm")]
# What builds, and what installs a build dependency.
BUILDS = ("mk-build-deps", "dpkg-buildpackage", "debuild", "apt-get", "rpmbuild", "builddep")


def walk(tasks, outer):
    """(task, the vars around it) of each task that starts nothing but a command."""
    for task in tasks:
        given = {**outer, **task.get("vars", {})}
        for key in ("block", "always"):
            yield from walk(task.get(key, []), given)
        if "change_command" in task:
            yield task, given


def commands(family, given):
    """{task name: argv} of the build on a host of FAMILY."""
    outer = next(t for t in BUILD if t["name"] == "Build the packages")["vars"]
    around = next(v for t, v in walk(CONTAINER, outer) if t["name"] == "Start the build container")
    values = {**role_variables("slurm"), **around, "deepops_package_download_limit": 1200, **given}
    form = "deb" if family == "Debian" else "rpm"
    found = [*walk(CONTAINER, values), *walk(load(f"roles/slurm/tasks/packages-build-{form}.yml"), values)]
    return {t["name"]: render(t["change_command"]["argv"], {**values, **v}) for t, v in found
            if "docker" in str(t["change_command"]) or "_as_" in str(t["change_command"])}  # fmt: skip


class Commands(unittest.TestCase):
    def test_every_step_is_a_flat_docker_command(self):
        for family, distribution, release in (("Debian", "Ubuntu", "24.04"), ("RedHat", "Rocky", "9.7")):
            given = {
                "ansible_facts": {"os_family": family, "distribution": distribution, "architecture": "x86_64",
                                  "distribution_version": release, "distribution_release": "noble",
                                  "distribution_major_version": release.split(".")[0]},
                "_slurm_build_account": {"home": HOME, "uid": 991}, "cluster_tools_lib_usable_cpus": 6,
                "slurm_repo_dir": "/srv/repo", "slurm_build_image": "image@sha256:1", "_with_requires": [],
                "slurm_build_slurm": True, "slurm_build_pyxis": True, "proxy_env": {"https_proxy": "http://u:s3cret@proxy:3128", "no_proxy": "localhost"},
                "package_repos_cuda_files": {family: ["/etc/cuda.repo", "/etc/cuda.key"]},
                "package_repos_crb_repo": "crb", "os_updates_rocky_minor": "", "os_updates_rocky_vault_url": "v",
                "os_updates_rocky_baseurl_pattern": "^x$",
            }  # fmt: skip
            steps = commands(family, given)
            self.assertGreaterEqual(len(steps), 6, family)
            for name, argv in steps.items():
                with self.subTest(family=family, step=name):
                    self.assertTrue(all(isinstance(word, str) for word in argv), argv)
                    self.assertNotIn("s3cret", " ".join(argv))
                    self.assertEqual(argv[:2], ["docker", "run" if name.startswith("Start") else "exec"])
            start = steps["Start the build container"]
            self.assertEqual(start[-3:], ["image@sha256:1", "sleep", "infinity"])
            for word in ("--env=https_proxy", "--mount=type=bind,src=/etc/cuda.key,dst=/etc/cuda.key,readonly",
                         f"type=bind,src={HOME},dst={HOME}"):  # fmt: skip
                self.assertIn(word, start)
            build = steps["Build the packages"]
            before, after = (
                build[: build.index("deepops-slurm-build")],
                build[build.index("deepops-slurm-build") :],
            )
            self.assertIn("991:991", before)
            self.assertIn(f"HOME={HOME}", before)
            self.assertEqual(after[1], "bash")
            install = steps["Install the packaging tools in the container"]
            self.assertIn("DEBIAN_FRONTEND=noninteractive", install[: install.index("deepops-slurm-build")])
            self.assertNotIn("--user", install, "as root")

    def test_nothing_is_built_or_installed_for_it_on_the_host(self):
        """Whatever the host has installed reaches no package: a retired Slurm under /usr/local
        linked the Perl bindings (2026-11-20)."""
        inside = 0
        for task in (t for path in FILES for t in tasks(path)):
            name, args = module(task)
            if name in ("command", "shell", "change_command", "change_shell"):
                text = f"{args} {task.get('vars', {}).get('_script', '')}"
                if in_container(args):
                    inside += 1
                elif "--simulate" not in text:  # a read-only look at the host's orphans
                    self.assertEqual([c for c in BUILDS if c in text], [], task.get("name"))
            if name in ("apt", "dnf", "repo_package") and args.get("name"):
                self.assertEqual(args["name"], "{{ _slurm_pkg.repo_tools }}", task.get("name"))
        self.assertGreaterEqual(inside, 11)

    def test_the_container_goes_before_the_build_and_however_it_ends(self):
        clean = next(t for t in CONTAINER if "always" in t)
        names = [t["name"] for t in clean["block"]]
        left = names.index("Remove what a build that was stopped left")
        self.assertLess(left, names.index("Start the build container"))
        for task in (clean["block"][left], clean["always"][0]):
            self.assertEqual(task["include_role"], {"name": "container_service", "tasks_from": "removed"})
            self.assertEqual(task["vars"]["container_service_removed"], "{{ slurm_build_container }}")


if __name__ == "__main__":
    unittest.main()
