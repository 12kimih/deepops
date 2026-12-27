"""The held-back list means the same thing to apt and to dnf.

os_updates_held_back is written once as shell globs. dnf-automatic reads the
globs as they are; unattended-upgrades needs regular expressions, which the
template derives. A package must be held back by both or by neither.
"""

from fnmatch import fnmatchcase
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

ROLE = ROOT / "roles" / "os_updates"
SAMPLES = [
    "linux-image-6.8.0-150-generic",
    "linux-firmware",
    "kernel-core",
    "nvidia-driver-620-open",
    "libnvidia-compute-620",
    "nvidia-container-toolkit",
    "cuda-toolkit-13-5",
    "libcudnn9-cuda-13",
    "libnccl2",
    "datacenter-gpu-manager-4-cuda13",
    "slurm-smd-slurmd",
    "munge",
    "libmunge2",
    "nfs-kernel-server",
    "nfs-common",
    "docker-ce",
    "containerd.io",
    "enroot",
    "systemd",
    "systemd-sysv",
    "libsystemd0",
    "udev",
    "libc6",
    "libc6-dev",
    "glibc-common",
    "dbus",
    "openssl",
    "openssh-server",
    "curl",
    "python3.12",
    "tzdata",
    "libssl3t64",
    "mariadb-server",
    "slapd",
    "389-ds-base",
]
# The distribution packages of stateful data stores (databases, directories, key-value
# stores): their maintainer scripts stop and start them and may migrate their data on an
# upgrade, so each one a role installs is held back.
STATEFUL = re.compile(
    r"\b(mariadb-server|mysql-server|postgresql(?:-\d+)?|redis-server|valkey-server|slapd|389-ds-base|etcd(?:-server)?"
    r"|mongodb(?:-org)?(?:-server)?|influxdb2?|memcached|clickhouse-server)\b"
)


def apt_patterns(distribution="Ubuntu"):
    variables = {
        **load(ROLE / "defaults" / "main.yml"),
        **load(ROLE / "vars" / "main.yml"),
        "deepops_dpkg_conffile_option": role_defaults("deepops_paths")["deepops_dpkg_conffile_option"],
        "ansible_facts": {"distribution": distribution},
    }
    text = render((ROLE / "templates" / "52deepops-unattended-upgrades.j2").read_text(), variables)
    block = text.split("Package-Blacklist {", 1)[1].split("};", 1)[0]
    return re.findall(r'"(.+)";', block), text


class ConffileTests(unittest.TestCase):
    """What becomes of a configuration file changed on the host that an upgrade changes too."""

    def test_the_unattended_run_keeps_it_and_holds_no_package_back_for_it(self):
        # unattended-upgrades reads --force-confold or --force-confnew as "nothing asks".
        self.assertIn('Dpkg::Options { "--force-confold"; };', apt_patterns()[1])

    def test_the_answer_is_written_once(self):
        # Host-wide --force-confdef would overrule nginx's own --force-confnew (dpkg(1)).
        written = {
            str(p.relative_to(ROOT))
            for p in tracked("roles", "plugins", "playbooks", "scripts")
            if re.search(r"^[^#]*--force-conf(old|def|new)", p.read_text(errors="replace"), re.MULTILINE)
        }
        self.assertEqual(written, {"roles/deepops_paths/defaults/main.yml", "plugins/action/repo_package.py"})


class HeldBackTests(unittest.TestCase):
    def test_apt_and_dnf_hold_back_the_same_packages(self):
        globs = load(ROLE / "defaults" / "main.yml")["os_updates_held_back"]
        patterns, _ = apt_patterns()
        self.assertEqual(len(patterns), len(globs))
        for name in SAMPLES:
            with self.subTest(package=name):
                by_dnf = any(fnmatchcase(name, g) for g in globs)
                by_apt = any(re.match(p, name) for p in patterns)
                self.assertEqual(by_apt, by_dnf)

    def test_security_fixes_still_flow(self):
        globs = load(ROLE / "defaults" / "main.yml")["os_updates_held_back"]
        for name in ("openssl", "openssh-server", "libssl3t64", "curl"):
            self.assertFalse(any(fnmatchcase(name, g) for g in globs), name)

    def test_pid1_and_libc_are_held_back(self):
        # Their upgrade re-executes systemd or restarts core daemons under running jobs.
        globs = load(ROLE / "defaults" / "main.yml")["os_updates_held_back"]
        for name in ("systemd", "libsystemd0", "udev", "libc6", "dbus"):
            self.assertTrue(any(fnmatchcase(name, g) for g in globs), name)

    def test_every_held_pattern_has_its_reason(self):
        held = load(ROLE / "defaults" / "main.yml")["os_updates_held_back"]
        self.assertIsInstance(held, dict, "glob: reason")
        for glob, reason in held.items():
            with self.subTest(glob=glob):
                self.assertTrue(isinstance(reason, str) and len(reason.split()) >= 3, reason)

    def test_the_stateful_stores_the_roles_install_are_held_back(self):
        held = load(ROLE / "defaults" / "main.yml")["os_updates_held_back"]
        found = {}
        for path in tracked("roles/*/tasks/*.yml", "roles/*/vars/*.yml"):
            for name in STATEFUL.findall(path.read_text()):
                found.setdefault(name, path.relative_to(ROOT).as_posix())
        self.assertTrue({"mariadb-server", "slapd"} <= set(found), found)
        for name, path in sorted(found.items()):
            with self.subTest(package=name, role=path):
                self.assertTrue(any(fnmatchcase(name, g) for g in held), f"{name} ({path}) is not held back")

    def test_stateless_daemons_take_their_own_security_updates(self):
        held = load(ROLE / "defaults" / "main.yml")["os_updates_held_back"]
        for name in ("openssh-server", "chrony", "unbound", "sssd-common", "apache2", "rsyslog", "cron",
                     "fail2ban", "polkitd"):  # fmt: skip
            self.assertFalse(any(fnmatchcase(name, g) for g in held), name)

    def test_only_security_archives(self):
        for distribution in ("Ubuntu", "Debian"):
            _, text = apt_patterns(distribution)
            origins = text.split("Origins-Pattern {", 1)[1].split("};", 1)[0]
            with self.subTest(distribution=distribution):
                self.assertIn("security", origins)
                self.assertNotRegex(origins, r"-updates\b|-proposed|-backports")


if __name__ == "__main__":
    unittest.main()
