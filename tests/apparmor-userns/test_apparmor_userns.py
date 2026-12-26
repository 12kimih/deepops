"""roles/apparmor_userns: the one way a role lets a program create user namespaces under
the kernel's AppArmor restriction, played by Ansible on localhost against a directory of
its own: a fake apparmor_parser keeps the kernel's list of loaded profiles in a file.

A package's profile must be there and is loaded only when the kernel does not list it;
a profile the role writes is the apparmor package's form (unconfined, userns) for its
program; absent unloads and removes only what the role wrote; without the kernel's
switch nothing is written or loaded."""

import getpass
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import platform_images  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

PARSER = r"""#!/usr/bin/env python3
import re, sys
state, flag, path = sys.argv[0] + ".loaded", sys.argv[1], sys.argv[-1]
with open(sys.argv[0] + ".calls", "a") as f:
    f.write(flag + " " + path + "\n")
text = open(path).read()
names = re.findall(r"(?m)^\s*profile\s+(\S+)", text) or re.findall(r"(?m)^\s*(/\S+)\s+flags=", text)
loaded = open(state).read().splitlines()
if flag == "--names":
    print("\n".join(names))
elif flag == "--replace":
    loaded = [l for l in loaded if l.split(" ")[0] not in names] + [n + " (unconfined)" for n in names]
elif flag == "--remove":
    loaded = [l for l in loaded if l.split(" ")[0] not in names]
open(state, "w").write("".join(l + "\n" for l in loaded))
"""

PLAY = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: apparmor_userns
      vars:
        _apparmor_userns_dir: "{{ d }}/apparmor.d"
        _apparmor_userns_knob: "{{ d }}/knob"
        _apparmor_userns_loaded: "{{ d }}/parser.loaded"
        _apparmor_userns_parser: "{{ d }}/parser"
        _apparmor_userns_owner: "{{ me }}"
"""


class Role(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        (self.dir / "apparmor.d").mkdir()
        (self.dir / "knob").write_text("1\n")
        (self.dir / "parser").write_text(PARSER)
        (self.dir / "parser").chmod(0o755)
        (self.dir / "parser.loaded").write_text("docker-default (enforce)\n")
        (self.dir / "apparmor.d/podman").write_text(
            "abi <abi/4.0>,\nprofile podman /usr/bin/podman flags=(unconfined) {\n  userns,\n}\n"
        )
        (self.dir / "apparmor.d/enroot").write_text(
            "/usr/bin/enroot-nsenter flags=(unconfined) {\n  allow userns create,\n}\n"
        )
        (self.dir / "play.yml").write_text(PLAY)

    def play(self, profiles, check=False, **extra):
        # The kernel's own setting is host_baseline's to write: as in a container, none here,
        # but where a test asks for it (test_the_restriction_stays_on, under --check).
        values = {"d": str(self.dir), "me": getpass.getuser(), "apparmor_userns_profiles": profiles,
                  "deepops_containerized": True, **extra}  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
             *(["--check", "--diff"] if check else []), "-e", json.dumps(values), str(self.dir / "play.yml")],
            cwd=ROOT, env=unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"),
            capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return done

    def calls(self):
        path = self.dir / "parser.calls"
        return [line.split()[0] for line in path.read_text().splitlines()] if path.exists() else []

    def loaded(self):
        return (self.dir / "parser.loaded").read_text()

    def test_a_packages_profiles_load_once(self):
        done = self.play([{"file": "podman"}, {"file": "enroot"}])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("podman (unconfined)", self.loaded())
        self.assertIn("/usr/bin/enroot-nsenter (unconfined)", self.loaded())
        self.assertEqual(self.calls().count("--replace"), 2)
        again = self.play([{"file": "podman"}, {"file": "enroot"}])
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(self.calls().count("--replace"), 2, "loaded profiles are not loaded again")
        self.assertIn("changed=0", again.stdout)

    def test_reload_loads_a_listed_one_again(self):
        self.play([{"file": "podman"}])
        done = self.play([{"file": "podman"}], apparmor_userns_reload=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.calls().count("--replace"), 2)

    def test_a_missing_package_profile_fails_unless_its_package_is_pending(self):
        done = self.play([{"file": "crun"}])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("crun is missing", done.stdout)
        pending = self.play([{"file": "crun"}], apparmor_userns_package_pending=True)
        self.assertEqual(pending.returncode, 0, pending.stdout + pending.stderr)

    def test_a_written_profile_is_the_packages_form_and_goes_when_absent(self):
        bwrap = [{"file": "bwrap", "program": "/usr/bin/bwrap"}]
        done = self.play(bwrap)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = (self.dir / "apparmor.d/bwrap").read_text()
        self.assertIn("profile bwrap /usr/bin/bwrap flags=(unconfined) {", text)
        self.assertIn("  userns,\n", text)
        self.assertIn("roles/apparmor_userns", text)
        self.assertIn("bwrap (unconfined)", self.loaded())
        gone = self.play(bwrap, apparmor_userns_state="absent")
        self.assertEqual(gone.returncode, 0, gone.stdout + gone.stderr)
        self.assertFalse((self.dir / "apparmor.d/bwrap").exists())
        self.assertNotIn("bwrap", self.loaded())
        self.assertTrue((self.dir / "apparmor.d/podman").exists(), "a package's profile stays")

    def test_a_site_file_of_the_same_name_is_kept_on_absent(self):
        (self.dir / "apparmor.d/bwrap").write_text("profile bwrap /usr/bin/bwrap {\n}\n")
        done = self.play([{"file": "bwrap", "program": "/usr/bin/bwrap"}], apparmor_userns_state="absent")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.dir / "apparmor.d/bwrap").exists())

    def test_the_restriction_stays_on_in_the_role_s_own_file_unless_lifted(self):
        """A hand 60-*.conf set it to 0 for every program (2026-12-14); the role's file,
        which boot applies last, keeps it at 1 wherever a role lets a program in."""
        prefix = str(self.dir / "zz-deepops-")
        for restrict, value in ((True, "1"), (False, "0")):
            done = self.play([{"file": "podman"}], check=True, deepops_containerized=False,
                             deepops_sysctl_prefix=prefix, apparmor_userns_restrict=restrict)  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:])
            wrote = done.stdout.split("Write and apply the kernel settings", 1)[1].split("TASK", 1)[0]
            self.assertIn("kernel.apparmor_restrict_unprivileged_userns", wrote)
            self.assertIn(f"'value': '{value}'", wrote)
            self.assertIn("Check the file of the kernel settings", done.stdout)  # the role's own name

    def test_without_the_kernels_switch_nothing_is_written_or_loaded(self):
        (self.dir / "knob").unlink()
        done = self.play([{"file": "bwrap", "program": "/usr/bin/bwrap"}, {"file": "crun"}])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((self.dir / "apparmor.d/bwrap").exists())
        self.assertEqual(self.calls(), [])

    def test_a_bad_request_is_refused(self):
        for profiles in (
            [{"program": "/usr/bin/bwrap"}],
            [{"file": "../x"}],
            [{"file": "x", "program": "bwrap"}],
        ):
            done = self.play(profiles)
            self.assertNotEqual(done.returncode, 0, profiles)


class Bubblewrap(unittest.TestCase):
    def test_one_profile_named_bwrap_on_each_platform(self):
        """roles/bubblewrap: Ubuntu 26.04's apparmor package ships a profile bwrap for
        /usr/bin/bwrap, in a file of another name; the role writes its own only where none
        does, and records only what it wrote."""
        own = [{"file": "bwrap", "program": "/usr/bin/bwrap"}]
        expected = {"ubuntu-24.04": (own, True), "ubuntu-26.04": ([{"file": "bwrap-userns-restrict"}], False)}
        for platform, (profiles, recorded) in expected.items():
            facts = platform_images.PLATFORMS[platform]["facts"]
            variables = {**role_variables("bubblewrap"), "ansible_facts": {**facts, "os_family": "Debian"}}
            with self.subTest(platform=platform):
                self.assertEqual(render("{{ _bubblewrap_profiles }}", variables), profiles)
                items = render("{{ bubblewrap_items }}", variables)
                self.assertEqual("file:/etc/apparmor.d/bwrap" in items, recorded)


APPARMOR_PARSER = shutil.which("apparmor_parser", path="/usr/sbin:/sbin:/usr/bin")


class Profile(unittest.TestCase):
    @unittest.skipUnless(APPARMOR_PARSER, "apparmor_parser is not installed here")
    def test_apparmor_reads_the_written_profile(self):
        """The real parser compiles the template, without loading it (--skip-kernel-load)."""
        import jinja2

        text = (ROOT / "roles/apparmor_userns/templates/profile.j2").read_text()
        rendered = jinja2.Template(text, keep_trailing_newline=True).render(
            item={"file": "bwrap", "program": "/usr/bin/bwrap"}
        )
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bwrap"
            path.write_text(rendered)
            names = subprocess.run([APPARMOR_PARSER, "--names", str(path)], capture_output=True, text=True)
            self.assertEqual((names.returncode, names.stdout.split()), (0, ["bwrap"]), names.stderr)
            done = subprocess.run(
                [APPARMOR_PARSER, "--skip-kernel-load", "--skip-cache", "-I", "/etc/apparmor.d", str(path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
