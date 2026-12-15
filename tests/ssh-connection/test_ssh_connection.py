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
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class SshConnection(unittest.TestCase):
    def setUp(self):
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(ROOT / "ansible.cfg")
        self.ssh = cfg["ssh_connection"]

    def test_no_command_gets_a_terminal(self):
        self.assertFalse(self.ssh.getboolean("usetty", fallback=True))

    def test_modules_are_piped_without_one_too(self):
        self.assertTrue(self.ssh.getboolean("pipelining", fallback=False))


if __name__ == "__main__":
    unittest.main()
