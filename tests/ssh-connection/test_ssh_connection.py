"""A command a task reads runs without a terminal, so its stdout is its own.

Ansible's ssh connection adds -tt to a command it sends without input (the script and
raw modules) unless usetty is off. Under a terminal the command's stderr joins its
stdout, and with it whatever the remote shell's startup files print: an Lmod default
module that failed to load printed a colored, wrapped error into the output of every
script task, which a task read as units to stop, another as JSON and another as a CPU
count. Pipelining already sends every module without a terminal, become included, so
no host needs one.
"""

import configparser
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import host_guard  # noqa: E402

SSHD = ROOT / "roles/sshd/templates/10-deepops.conf.j2"


class SshConnection(unittest.TestCase):
    def setUp(self):
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(ROOT / "ansible.cfg")
        self.ssh = cfg["ssh_connection"]

    def test_no_command_gets_a_terminal(self):
        self.assertFalse(self.ssh.getboolean("usetty", fallback=True))

    def test_modules_are_piped_without_one_too(self):
        self.assertTrue(self.ssh.getboolean("pipelining", fallback=False))

    def test_a_command_reads_no_startup_file(self):
        """Each module's session read ~/.bashrc and all of /etc/profile.d: 0.35 s of the
        0.55 s it took (2026-12-26). SHLVL reaches bash through sshd's AcceptEnv."""
        self.assertIn("-o SetEnv=SHLVL=1", self.ssh["ssh_args"])
        accepted = re.findall(r"(?m)^AcceptEnv (.+)$", SSHD.read_text())
        self.assertIn("SHLVL", " ".join(accepted).split())
        with tempfile.TemporaryDirectory() as home:
            Path(home, ".bashrc").write_text("echo read\n")
            for sent, read in (({}, True), ({"SHLVL": "1"}, False)):
                env = {
                    "HOME": home,
                    "PATH": host_guard.path("/usr/bin:/bin"),
                    "SSH_CLIENT": "192.0.2.1 50000 22",
                    **sent,
                }
                got = subprocess.run(["bash", "-c", "echo ran"], env=env, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, check=True).stdout  # fmt: skip
                self.assertEqual(got, "read\nran\n" if read else "ran\n", sent)


if __name__ == "__main__":
    unittest.main()
