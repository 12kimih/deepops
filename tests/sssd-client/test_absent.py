"""roles/sssd_client taken off a host: PAM and nsswitch.conf stop naming SSSD before it
goes. SSSD was stopped first, and the RHEL family's account stack then refused every account
but root's: the run lost its own sudo there and left the host closed. The role's own
tasks, the roles it includes replaced by one line each in a log."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

LOG = "- ansible.builtin.lineinfile: {path: '{{ log }}', create: true, mode: '0600', line: '%s'}\n"


def steps(family, recorded, removed=()):
    """What the removal does on a host of FAMILY, in order; RECORDED: deepops' record names
    the client; REMOVED: what the record's removal finds to remove."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "log").touch()
        roles = tmp / "roles"
        note = {"component_record_read": {"components": {"sssd_client": {}} if recorded else {}}}
        record = {"component_record_removed": {"package": list(removed)},
                  "component_record_result": {"before": {"sssd_client": {}} if recorded else {}}}  # fmt: skip
        for path, text in {
            "component_record/tasks/read.yml": f"- ansible.builtin.set_fact: {json.dumps(note)}\n",
            "component_record/tasks/main.yml": LOG % "removed" + f"- ansible.builtin.set_fact: {json.dumps(record)}\n",
            "pam_profile/tasks/main.yml": LOG % "pam {{ pam_profile_name }} {{ pam_profile_enabled }}",
            "nsswitch/tasks/main.yml": LOG % "nsswitch {{ nsswitch_source }} {{ nsswitch_state }}",
        }.items():  # fmt: skip
            (roles / path).parent.mkdir(parents=True, exist_ok=True)
            (roles / path).write_text(text)
        play = {"hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {"log": str(tmp / "log"), "ansible_facts": {"os_family": family}, "sssd_client_items": [],
                         "sssd_client_packages": []},
                "tasks": [{"ansible.builtin.include_tasks": str(ROOT / "roles/sssd_client/tasks/absent.yml")}]}  # fmt: skip
        (tmp / "play.yml").write_text(yaml.safe_dump([play]))
        env = unrecorded.env(ANSIBLE_ROLES_PATH=str(roles), ANSIBLE_LOCALHOST_WARNING="false",
                             ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
        done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,",
                               "-e", json.dumps(play["vars"]), str(tmp / "play.yml")],
                              cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT)  # fmt: skip
        if done.returncode:
            raise AssertionError(done.stdout + done.stderr)
        return (tmp / "log").read_text().splitlines()


class Order(unittest.TestCase):
    def test_nothing_asks_sssd_when_it_goes(self):
        self.assertEqual(steps("RedHat", True, ["sssd-ldap"]), ["pam sss False", "removed"])
        self.assertEqual(steps("Debian", True, ["sssd-ldap"]), ["nsswitch sss absent", "removed"])

    def test_a_client_from_before_the_records(self):
        self.assertEqual(steps("RedHat", False, ["sssd-ldap"]), ["removed", "pam sss False"])

    def test_the_sites_own_sssd_is_left_alone(self):
        self.assertEqual(steps("RedHat", False), ["removed"])


if __name__ == "__main__":
    unittest.main()
