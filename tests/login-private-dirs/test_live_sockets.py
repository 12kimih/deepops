"""roles/login_private_dirs' cleanup of the instances (templates/tmpfiles.conf.j2) leaves a
person's sockets: systemd-tmpfiles knows a live one by the path it was made under, /tmp in
the login, and finds it under /tmp-inst, so it removed the socket of a tmux that runs
(2026-12-26). The rule as rendered, run by the host's own systemd-tmpfiles on a scratch
instance with an age of a second."""

import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render  # noqa: E402

ROLE = ROOT / "roles/login_private_dirs"
TMPFILES = shutil.which("systemd-tmpfiles")


def rule(path, cat_config):
    return render(
        (ROLE / "templates/tmpfiles.conf.j2").read_text(),
        {
            "ansible_managed": "test",
            "login_private_dirs_paths": [str(path)],
            "login_private_dirs_cat_config": {"stdout": cat_config},
            "_login_private_dirs_sockets": load("roles/login_private_dirs/vars/main.yml")["_login_private_dirs_sockets"],
        },
    )  # fmt: skip


class Sockets(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="lps."))
        self.addCleanup(shutil.rmtree, self.dir)

    @unittest.skipUnless(TMPFILES, "systemd-tmpfiles is not installed")
    def test_a_socket_made_in_a_login_outlives_the_age(self):
        shared, instance = self.dir / "tmp", self.dir / "tmp-inst"
        mine = shared / "alice"  # where the login sees its instance
        names = (
            "tmux-1001/default",
            "ssh-XXXXabcd/agent.7",
            ".X11-unix/X1",
            "vscode-ipc-1.sock",
            "job/run.sock",
        )
        listening = []
        for name in names:
            (mine / name).parent.mkdir(parents=True, exist_ok=True)
            listening.append(socket.socket(socket.AF_UNIX))
            self.addCleanup(listening[-1].close)
            listening[-1].bind(str(mine / name))
            listening[-1].listen(1)
        (mine / "old").write_text("unused\n")
        (mine / "tmux-1002").mkdir()
        shared.rename(instance)
        conf = self.dir / "rule.conf"
        conf.write_text(rule(shared, f"d {shared} 1777 root root 1s\n"))
        time.sleep(2.5)
        done = subprocess.run([TMPFILES, "--clean", conf], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        for name in names:
            self.assertTrue((instance / "alice" / name).is_socket(), name)
        self.assertFalse((instance / "alice/old").exists(), "the rest goes by its age")
        self.assertFalse((instance / "alice/tmux-1002").exists(), "and a directory left empty")

    def test_a_directory_never_cleaned_names_none(self):
        self.assertNotIn("\nx ", rule("/var/tmp", ""))


if __name__ == "__main__":
    unittest.main()
