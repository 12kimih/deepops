"""plugins/module_utils/dpkg_status.py and its filters (plugins/filter/dpkg.py): dpkg-query's
${db:Status-Abbrev} is three characters, so a line '${db:Status-Abbrev} ${binary:Package}
${Version}' has two spaces after "ii". roles/open_ondemand matched one space and its
rebuild branch never ran. The lines marked "captured" are dpkg-query output on an Ubuntu
24.04 host, byte for byte; the others are dpkg-query(1)'s own examples ("ii ", "iHR") and
--list states, which that host had none of."""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
from ansible_yaml import condition, load, render  # noqa: E402

spec = importlib.util.spec_from_file_location("dpkg_status", ROOT / "plugins/module_utils/dpkg_status.py")
dpkg_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dpkg_status)

# captured: dpkg-query -W -f '${db:Status-Abbrev} ${binary:Package} ${Version}\n' ondemand ondemand-release-web
CAPTURED_OOD = "ii  ondemand 4.2.5\nii  ondemand-release-web 4.0.0-jammy\n"
# captured: the same format; a name dpkg knows from a dependency, never installed, has no version
CAPTURED_UNKNOWN = "un  sudo-rs \nii  rclone 1.60.1+dfsg-3ubuntu0.24.04.6\n"
# captured: an architecture-qualified name (binary:Package of a Multi-Arch: same package)
CAPTURED_ARCH = "ii  libc6:amd64 2.39-0ubuntu8.12\n"
# captured: dpkg-query -W -f '${db:Status-Abbrev}' ondemand (no newline, nothing after)
CAPTURED_BARE = "ii "
# dpkg-query(1) and --list: removed with its configuration kept, held, half-installed and
# reinst-required (iHR)
DOCUMENTED = "rc  linux-image-6.8.0-1-generic 6.8.0-1.1\nhi  slurm-smd 25.05.3-1\niHR broken-pkg 1.0\n"


class Parse(unittest.TestCase):
    def test_the_status_is_three_characters_and_the_rest_its_fields(self):
        self.assertEqual(dpkg_status.entries(CAPTURED_OOD), [
            {"want": "i", "state": "i", "error": " ", "fields": ["ondemand", "4.2.5"]},
            {"want": "i", "state": "i", "error": " ", "fields": ["ondemand-release-web", "4.0.0-jammy"]},
        ])  # fmt: skip

    def test_a_bare_status_and_an_empty_version(self):
        self.assertEqual(
            dpkg_status.parse(CAPTURED_BARE), {"want": "i", "state": "i", "error": " ", "fields": []}
        )
        self.assertEqual(dpkg_status.entries(CAPTURED_UNKNOWN)[0]["fields"], ["sudo-rs"])
        self.assertEqual(dpkg_status.entries(["", "x"]), [])

    def test_states(self):
        text = CAPTURED_OOD + CAPTURED_UNKNOWN + CAPTURED_ARCH + DOCUMENTED
        self.assertEqual(dpkg_status.packages(text, "installed"), [
            "ondemand", "ondemand-release-web", "rclone", "libc6:amd64", "slurm-smd",
        ])  # fmt: skip
        self.assertEqual(
            dpkg_status.packages(text.splitlines(), "config-files"), ["linux-image-6.8.0-1-generic"]
        )
        self.assertNotIn("sudo-rs", dpkg_status.packages(text, "known"))
        self.assertIn("linux-image-6.8.0-1-generic", dpkg_status.packages(text, "known"))
        self.assertIn("broken-pkg", dpkg_status.packages(text, "known"))  # iHR: half-installed, not installed
        with self.assertRaises(ValueError):
            dpkg_status.packages(text, "ii")

    def test_the_one_space_pattern_this_replaces_never_matched(self):
        self.assertIsNone(re.search(r"(?m)^.i ondemand ", CAPTURED_OOD))


@unittest.skipUnless(shutil.which("dpkg-query"), "not a Debian-family host")
class Live(unittest.TestCase):
    def test_dpkg_itself_reads_as_installed(self):
        out = subprocess.run(["dpkg-query", "-W", "-f", "${db:Status-Abbrev} ${binary:Package} ${Version}\n", "dpkg"],
                             capture_output=True, text=True, check=True).stdout  # fmt: skip
        self.assertEqual(dpkg_status.packages(out, "installed"), ["dpkg"])


class Filters(unittest.TestCase):
    def test_the_filters_run_in_ansible(self):
        play = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.copy:
        dest: "{{ out }}"
        mode: "0600"
        content: "{{ {'installed': lines | dpkg_packages('installed'), 'known': lines | dpkg_packages('known'),
                      'first': (lines | dpkg_status | first).fields} | to_json }}"
      vars:
        lines: ['ii  ondemand 4.2.5', 'un  sudo-rs ', 'rc  old 1']
"""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "play.yml").write_text(play)
            env = unrecorded.env(ANSIBLE_FILTER_PLUGINS=str(ROOT / "plugins/filter"), ANSIBLE_LOCALHOST_WARNING="false",
                                 ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
            done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c",
                                   "local", "-e", f"out={d}/out.json", str(Path(d) / "play.yml")], env=env,
                                  capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            got = json.loads((Path(d) / "out.json").read_text())
        self.assertEqual(
            got, {"installed": ["ondemand"], "known": ["ondemand", "old"], "first": ["ondemand", "4.2.5"]}
        )


def task(path, name):
    def walk(tasks):
        for t in tasks or []:
            if t.get("name") == name:
                return t
            for key in ("block", "rescue", "always"):
                found = walk(t.get(key))
                if found:
                    return found
        return None

    found = walk(load(path))
    assert found, f"{path}: no task {name!r}"
    return found


class Readers(unittest.TestCase):
    """Each role's own expression, rendered by Ansible on dpkg-query output as it is."""

    def lines(self, text):
        return {"stdout_lines": text.splitlines(), "stdout": text.rstrip("\n"), "rc": 0}

    def test_the_portal_verifies_an_installed_ondemand_and_rebuilds_on_missing_files_only(self):
        check = task("roles/open_ondemand/tasks/install.yml", "Check the existing install's files")
        decide = task("roles/open_ondemand/tasks/install.yml", "Decide whether the install must be rebuilt")
        self.assertTrue(condition(check["when"], {"open_ondemand_installed": self.lines(CAPTURED_OOD)}))
        self.assertFalse(
            condition(check["when"], {"open_ondemand_installed": self.lines("rc  ondemand 4.2.5\n")})
        )
        rebuild = decide["set_fact"]["open_ondemand_rebuild"]
        for verify, want in (("missing   c /etc/ood/config/x\n", True), ("??5??????   /opt/ood/x\n", False)):
            self.assertEqual(render(rebuild, {"open_ondemand_preverify": {"stdout": verify}}), want)
        # A noble ondemand beside the jammy release package (captured) is no rebuild.
        self.assertFalse(render(rebuild, {"open_ondemand_preverify": {"stdout": ""}}))

    def test_removal_archives_only_an_installed_portal(self):
        archive = task("roles/open_ondemand/tasks/absent.yml", "Archive the configuration before removing it")
        installed = {"open_ondemand_absent_pkg": self.lines("ii  ondemand\n"), "ansible_check_mode": False}
        self.assertTrue(condition(archive["when"], installed))
        gone = {"open_ondemand_absent_pkg": self.lines("rc  ondemand\n"), "ansible_check_mode": False}
        self.assertFalse(condition(archive["when"], gone))

    def test_chrony_hands_over_only_where_installed(self):
        hand = task("roles/deepops_chrony/tasks/absent.yml", "Hand time sync back to systemd-timesyncd")
        self.assertTrue(condition(hand["when"], {"chrony_installed": self.lines("hi  chrony\n")}))
        self.assertFalse(condition(hand["when"], {"chrony_installed": self.lines("un  chrony\n")}))

    def test_host_baseline_removes_what_is_known_and_marks_what_is_installed(self):
        note = task("roles/host_baseline/tasks/absent.yml", "Note the packages to remove")
        got = render(note["set_fact"]["host_baseline_present"], {
            "host_baseline_query": self.lines("ii  ufw 0.36\nrc  acpid \nun  sudo-rs \n"),
            "ansible_facts": {"os_family": "Debian"}, "host_baseline_absent_packages": [],
        })  # fmt: skip
        self.assertEqual(got, ["ufw", "acpid"])
        unmarked = task(
            "roles/host_baseline/tasks/absent.yml", "Note the needed packages still marked automatic (Debian)"
        )
        got = render(unmarked["set_fact"]["host_baseline_unmarked"], {
            "host_baseline_needed": self.lines(CAPTURED_ARCH + "rc  old 1\n"),
            "host_baseline_auto": {"stdout_lines": ["libc6", "old"]}, "ansible_facts": {"os_family": "Debian"},
        })  # fmt: skip
        self.assertEqual(got, ["libc6"])

    def test_the_driver_and_kernel_readers(self):
        found = task("roles/nvidia_driver/tasks/installed.yml", "Note the driver's packages on the host")
        got = render(found["set_fact"]["nvidia_driver_found"], {
            "nvidia_driver_query": self.lines("ii  nvidia-driver-580-server-open 580\nun  nvidia-common \n"),
            "ansible_facts": {"os_family": "Debian"},
        })  # fmt: skip
        self.assertEqual(got, ["nvidia-driver-580-server-open"])
        note = task(
            "roles/nvidia_driver/tasks/ubuntu.yml",
            "Note the packages that are not the target driver's (Ubuntu)",
        )
        got = render(
            note["vars"]["_installed"],
            {
                "nvidia_driver_existing_packages": self.lines(
                    "ii  libnvidia-compute-580-server:amd64 580\nii  nvidia-container-toolkit 1.17\n"
                    "rc  nvidia-dkms-570 570\nun  nvidia-prime \nii  linux-modules-nvidia-580-server-generic 6.8\nii  bash 5\n"
                )
            },
        )
        self.assertEqual(
            got, ["libnvidia-compute-580-server:amd64", "linux-modules-nvidia-580-server-generic"]
        )
        purge = task("roles/os_updates/tasks/debian.yml", "Purge what the removed kernels left")
        got = render(
            purge["vars"]["host_baseline_absent_packages"],
            {
                "os_updates_dpkg_status": self.lines(
                    "rc  linux-image-6.8.0-1-generic 6.8\nrc  mariadb-server 1\nii  linux-image-6.8.0-2-generic 6.8\n"
                )
            },
        )
        self.assertEqual(got, ["linux-image-6.8.0-1-generic"])


if __name__ == "__main__":
    unittest.main()
