"""roles/cluster_sudoers tells sudo to send no mail where the site says its hosts keep
no mail program (cluster_sudoers_mail false). The distribution's sudoers mails the
administrator about a failed attempt; once the hosts' mail programs were let go
(2026-12-05), each attempt could only log that the mailer could not be run. The line is
sudoers(5)'s own switch, read by visudo where it is installed."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402

TASKS = {t["name"]: t for t in load("roles/cluster_sudoers/tasks/main.yml") if "name" in t}
VARS = yaml.safe_load((ROOT / "roles/cluster_sudoers/vars/main.yml").read_text())
VISUDO = shutil.which("visudo", path="/usr/sbin:/sbin:/usr/bin")


class Mail(unittest.TestCase):
    def test_off_is_one_line_of_sudoers_in_a_file_sudo_reads(self):
        write = TASKS["Tell sudo to send no mail"]
        lines = [x for x in write["copy"]["content"].splitlines() if not x.startswith("#")]
        self.assertEqual(lines, ["Defaults !mailerpath"])
        self.assertEqual(write["copy"]["validate"], "visudo -cf %s")
        self.assertEqual(write["when"], "not cluster_sudoers_mail | bool")
        name = Path(VARS["_cluster_sudoers_mail_file"]).name
        self.assertNotIn(".", name, "sudo skips a name with a dot")
        self.assertFalse(name.endswith("~"))

    def test_on_takes_the_file_away_and_the_default_leaves_sudo_alone(self):
        gone = TASKS["Leave sudo's mail as the distribution sets it"]
        self.assertEqual(gone["file"]["state"], "absent")
        self.assertEqual(gone["when"], "cluster_sudoers_mail | bool")
        defaults = yaml.safe_load((ROOT / "roles/cluster_sudoers/defaults/main.yml").read_text())
        self.assertIs(defaults["cluster_sudoers_mail"], True)

    def test_the_file_is_the_roles_own_when_drop_ins_are_pruned(self):
        classify = TASKS["Classify the sudoers drop-ins"]["vars"]["cluster_sudoers_unmanaged_names"]
        self.assertIn("_cluster_sudoers_mail_file | basename", classify)
        self.assertIn("_cluster_sudoers_mail_items", VARS["cluster_sudoers_items"])
        self.assertIn("'file:' ~ _cluster_sudoers_mail_file", VARS["_cluster_sudoers_mail_items"])

    @unittest.skipUnless(VISUDO, "visudo is not installed here")
    def test_visudo_reads_it(self):
        content = TASKS["Tell sudo to send no mail"]["copy"]["content"]
        with tempfile.NamedTemporaryFile("w", suffix="-sudoers") as f:
            f.write(content)
            f.flush()
            read = subprocess.run([VISUDO, "-cf", f.name], capture_output=True, text=True, check=False)
        self.assertEqual(read.returncode, 0, read.stdout + read.stderr)


if __name__ == "__main__":
    unittest.main()
