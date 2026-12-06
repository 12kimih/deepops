"""roles/package_repos tasks_from: ubuntu: the suites each source gets, with the
-security suite apart on the distribution's security host by default (as Ubuntu's own
sources) and back in the archive's source when the site names its mirrors for it, and
each source naming the mirror list apt falls back along, in the listed order (a priority
per mirror)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_defaults  # noqa: E402

BLOCK = load("roles/package_repos/tasks/ubuntu.yml")[0]
TASKS = {t["name"]: t for t in BLOCK["block"]}


def values(architecture="x86_64", **settings):
    v = {**role_defaults("package_repos"), **settings, "ansible_facts": {"distribution": "Ubuntu",
         "distribution_release": "noble", "architecture": architecture}}  # fmt: skip
    v["package_repos_ubuntu_security_mirrors"] = render(v["package_repos_ubuntu_security_mirrors"], v)
    v.update({k: render(e, v) for k, e in BLOCK["vars"].items()})
    return v


def sources(**settings):
    v = values(**settings)
    archive = TASKS["Write the Ubuntu archive source"]["deb822_repository"]
    security = TASKS["Write the security source"]["deb822_repository"]
    return render(archive["suites"], v), render(security["state"], v), render(security["uris"], v)


def mirror_list(name, **settings):
    v = values(**settings)
    lists = TASKS["Write the mirror lists apt falls back along"]
    return render(lists["loop"], v), render(lists["copy"]["content"], {**v, "item": name})


class Ubuntu(unittest.TestCase):
    def test_security_comes_from_the_distributions_security_host_by_default(self):
        mirrors = ["https://m.example/ubuntu/"]
        suites, security, uris = sources(package_repos_ubuntu_mirrors=mirrors)
        self.assertEqual(suites, ["noble", "noble-updates", "noble-backports"])
        self.assertEqual((security, uris), ("present", ["mirror+file:/etc/apt/mirrors/ubuntu-security.list"]))
        loop, content = mirror_list("ubuntu-security", package_repos_ubuntu_mirrors=mirrors)
        self.assertEqual(loop, ["ubuntu", "ubuntu-security"])
        self.assertEqual(content, "http://security.ubuntu.com/ubuntu/\tpriority:1\n")

    def test_off_amd64_the_security_host_is_the_ports_archive(self):
        mirrors = ["https://m.example/ubuntu-ports/"]
        _, content = mirror_list(
            "ubuntu-security", architecture="aarch64", package_repos_ubuntu_mirrors=mirrors
        )
        self.assertEqual(content, "http://ports.ubuntu.com/ubuntu-ports/\tpriority:1\n")

    def test_a_site_that_names_its_mirrors_gets_every_suite_in_one_source(self):
        mirrors = ["https://m.example/ubuntu/"]
        suites, security, _ = sources(package_repos_ubuntu_mirrors=mirrors,
                                      package_repos_ubuntu_security_mirrors="{{ package_repos_ubuntu_mirrors }}")  # fmt: skip
        self.assertEqual(suites, ["noble", "noble-updates", "noble-backports", "noble-security"])
        self.assertEqual(security, "absent")
        loop, _ = mirror_list("ubuntu", package_repos_ubuntu_mirrors=mirrors,
                              package_repos_ubuntu_security_mirrors=mirrors)  # fmt: skip
        self.assertEqual(loop, ["ubuntu"])

    def test_security_from_another_mirror_is_its_own_source(self):
        suites, security, uris = sources(
            package_repos_ubuntu_mirrors=["https://m.example/ubuntu/"],
            package_repos_ubuntu_security_mirrors=["http://security.ubuntu.com/ubuntu/"],
        )
        self.assertNotIn("noble-security", suites)
        self.assertEqual((security, uris), ("present", ["mirror+file:/etc/apt/mirrors/ubuntu-security.list"]))

    def test_a_trailing_slash_is_the_same_mirror(self):
        _, security, _ = sources(
            package_repos_ubuntu_mirrors=["https://m.example/ubuntu/"],
            package_repos_ubuntu_security_mirrors=["https://m.example/ubuntu"],
        )
        self.assertEqual(security, "absent")

    def test_the_source_is_a_mirror_list_apt_falls_back_along(self):
        mirrors = ["https://a.example/ubuntu/", "http://archive.ubuntu.com/ubuntu/"]
        v = values(package_repos_ubuntu_mirrors=mirrors)
        archive = TASKS["Write the Ubuntu archive source"]["deb822_repository"]
        self.assertEqual(render(archive["uris"], v), ["mirror+file:/etc/apt/mirrors/ubuntu.list"])
        lists = TASKS["Write the mirror lists apt falls back along"]
        # apt-transport-mirror(1): URI, a tab, then metadata; no priority means random order.
        self.assertEqual(
            render(lists["copy"]["content"], {**v, "item": "ubuntu"}),
            "https://a.example/ubuntu/\tpriority:1\nhttp://archive.ubuntu.com/ubuntu/\tpriority:2\n",
        )

    def test_no_mirror_leaves_the_os_alone(self):
        self.assertFalse(condition(BLOCK["when"], values()))


if __name__ == "__main__":
    unittest.main()
