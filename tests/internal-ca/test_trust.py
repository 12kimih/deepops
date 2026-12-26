"""internal_ca's trust: the CA is written where a caller asks, its directory made first
on a host where no package makes it (/etc/ldap on Rocky Linux; the node images failed
there while the LDAP server, which makes it for itself, passed)."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

TRUST = "roles/internal_ca/tasks/trust.yml"
NAMES = [
    "Look for the directory the CA is trusted in",
    "Make the directory the CA is trusted in",
    "Trust the CA",
]
# Run as the test's own account: the ownership is root's on a host.
AS_ME = {"    owner: root\n": "", "    group: root\n": ""}


class Trust(unittest.TestCase):
    def test_a_missing_directory_is_made_and_the_ca_written(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "etc" / "ldap" / "deepops-ca.crt"
            code, out = role_tasks.run(TRUST, NAMES, {"internal_ca_trust_path": str(path),
                                                      "internal_ca_certificate": "CERT\n"}, replace=AS_ME)  # fmt: skip
            self.assertEqual(code, 0, out[-3000:])
            self.assertEqual(path.read_text(), "CERT\n")
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o755)

    def test_a_directory_that_is_there_keeps_its_mode(self):
        """A service's own TLS directory, closed for its private key, was opened by every deploy."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "tls" / "ca.crt"
            path.parent.mkdir(mode=0o750)
            path.parent.chmod(0o750)
            code, out = role_tasks.run(TRUST, NAMES, {"internal_ca_trust_path": str(path),
                                                      "internal_ca_certificate": "CERT\n"}, replace=AS_ME)  # fmt: skip
            self.assertEqual(code, 0, out[-3000:])
            self.assertEqual(path.read_text(), "CERT\n")
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o750)

    def test_no_certificate_makes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "etc" / "ldap" / "deepops-ca.crt"
            code, out = role_tasks.run(TRUST, NAMES, {"internal_ca_trust_path": str(path),
                                                      "internal_ca_certificate": ""}, replace=AS_ME)  # fmt: skip
            self.assertEqual(code, 0, out[-3000:])
            self.assertFalse(path.parent.exists())


class Delegate(unittest.TestCase):
    """The CA's delegations from a node image's run go to localhost where the CA host is
    the image's Warewulf server (by its inventory, SSH as root to itself, refused where
    root logs in from nowhere but its storage peers), and only they: a later delegation to
    the server takes its inventory connection. Decided by groups: deepops_image_build is
    read from the connection, here as in roles/deepops_paths, so a connection set from it
    would loop. The server's connection here is an ssh that always fails, so no case
    reaches the network."""

    def run_play(self, delegating_group):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "inventory").write_text(
                "[warewulf-server]\nsrv ansible_host=203.0.113.1 ansible_connection=ssh ansible_ssh_executable=/bin/false\n"
                f"[{delegating_group}]\nimg ansible_connection=local\n"
            )
            ca = {
                "ansible.builtin.command": "true",
                "delegate_to": "{{ _internal_ca_delegate }}",
                "changed_when": False,
            }
            later = {"ansible.builtin.command": "true", "delegate_to": "srv", "changed_when": False,
                     "ignore_unreachable": True, "ignore_errors": True, "register": "later"}  # fmt: skip
            said = {"ansible.builtin.debug": {"msg": "later {{ 'by its inventory' if later.unreachable | default(false) or later.failed | default(false) else 'local' }}"}}  # fmt: skip
            play = [{"hosts": "img", "gather_facts": False,
                     "vars_files": [str(ROOT / "roles/internal_ca/vars/main.yml")],
                     "vars": {"internal_ca_host": "srv",
                              "deepops_image_build": "{{ (ansible_connection | default('')) is search('chroot') }}"},
                     "tasks": [ca, later, said]}]  # fmt: skip
            (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", str(Path(d) / "inventory"), str(Path(d) / "play.yml")],
                cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    def test_an_image_run_reaches_its_server_on_localhost_for_the_ca_alone(self):
        code, out = self.run_play("warewulf-image")
        self.assertEqual(code, 0, out[-3000:])
        self.assertIn("img -> localhost", out)
        self.assertIn("later by its inventory", out)

    def test_elsewhere_the_ca_host_takes_its_inventory_connection(self):
        code, out = self.run_play("login")
        self.assertNotEqual(code, 0, "the case proves nothing if the inventory connection works")
        self.assertIn("img -> srv", out)


if __name__ == "__main__":
    unittest.main()
