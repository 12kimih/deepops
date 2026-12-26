"""roles/lmod: a session does not wait for a software tree whose file server is gone. Lmod's
init tests every tree of the module path and the standard set is read from one, so each
login hung there, a last-resort account's with a home of the host's own too. The file the
role writes first in /etc/profile.d, on a filesystem that has stopped answering
(tests/lib/dead_mount.py)."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import dead_mount  # noqa: E402
import host_guard  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

TASK = next(
    t for t in load("roles/lmod/tasks/present.yml") if t.get("name", "").startswith("Ask the software tree")
)
AFTER = 'echo "init=${LMOD_MODULEPATH_INIT-unset}"'


# Each without this host's own startup files.
SHELLS = {"bash": ["bash", "--noprofile", "--norc"], "zsh": ["zsh", "-f"], "sh": ["sh"]}


def session(prefix, shell="bash", uid=1000, seconds=1, run="/not/there", **env):
    """(what a session has after the file, what it was told) with the software tree at PREFIX
    and the account's /run/user at RUN."""
    variables = {**role_variables("lmod"), "sm_prefix": prefix, "lmod_tree_answer_seconds": seconds}
    text = render(TASK["copy"]["content"], variables).replace("$(/usr/bin/id -u)", str(uid))
    text = text.replace("/run/user/$__deepops_uid", run)
    done = subprocess.run([*SHELLS[shell], "-c", f"{text}\n{AFTER}"], capture_output=True, text=True, check=True, timeout=bounds.CHILD,
                          cwd="/", env={"PATH": host_guard.path("/usr/bin:/bin"), "SHLVL": "1", "HOME": "/", **env})  # fmt: skip
    return [done.stdout.strip(), done.stderr.strip()]


def on_dead(taken=False, **how):
    def call(directory, fds):
        os.chdir("/")
        for fd in fds:
            os.close(fd)
        return session(directory, **how)

    return dead_mount.run(call, taken=taken, seconds=15)


class Tree(unittest.TestCase):
    GOES_ON, NO_MODULES = "init=unset", "init=/etc/lmod/.no-modulespath"

    def test_one_that_answers_or_is_not_there_changes_nothing(self):
        for prefix in ("/usr", "/not/there"):
            self.assertEqual(session(prefix), [self.GOES_ON, ""])

    def test_one_that_is_gone_leaves_the_session_without_modules(self):
        for shell in SHELLS:
            if not shutil.which(shell):
                continue
            with self.subTest(shell=shell):
                has, told = on_dead(shell=shell)
                self.assertEqual(has, self.NO_MODULES)
                self.assertRegex(
                    told, "^/[^ ]+ does not answer: this session has no modules. Log in again[^\n]+$"
                )

    def test_a_question_no_signal_ends_is_left_behind(self):
        self.assertEqual(on_dead(taken=True)[0], self.NO_MODULES)

    def test_a_login_started_from_such_a_session_asks_again(self):
        text = render(TASK["copy"]["content"], {**role_variables("lmod"), "sm_prefix": "/usr"}).replace(
            "$(/usr/bin/id -u)", "1000"
        )
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", f"{text}\n{AFTER}; echo root=${{MODULEPATH_ROOT-unset}}"],
            env={"PATH": host_guard.path("/usr/bin:/bin"), "LMOD_MODULEPATH_INIT": "/etc/lmod/.no-modulespath", "MODULEPATH_ROOT": "/x"}, capture_output=True, text=True, check=True, timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertEqual(done.stdout.split("\n")[:2], [self.GOES_ON, "root=unset"])

    def test_a_session_started_from_such_a_one_waits_less(self):
        began = time.monotonic()
        has, _ = on_dead(seconds=60, LMOD_MODULEPATH_INIT="/etc/lmod/.no-modulespath")
        self.assertEqual(has, self.NO_MODULES)
        self.assertLess(time.monotonic() - began, 14)

    def test_the_silence_is_remembered_for_the_account(self):
        # Ansible opens a shell of the deploying account for each task.
        with tempfile.TemporaryDirectory() as run:
            silent = Path(run, "cluster-software-silent")
            self.assertEqual(on_dead(run=run)[0], self.NO_MODULES)
            began = time.monotonic()
            self.assertEqual(on_dead(run=run, seconds=60)[0], self.NO_MODULES)
            self.assertLess(time.monotonic() - began, 10, "nothing asks for a minute")
            self.assertTrue(silent.exists())
            os.utime(silent, (time.time() - 120,) * 2)
            self.assertEqual(session("/usr", run=run), [self.GOES_ON, ""])
            self.assertFalse(silent.exists(), "the tree answers again")

    def test_the_standard_set_is_left_alone_then(self):
        task = next(
            t
            for t in load("roles/lmod/tasks/present.yml")
            if t.get("name", "").startswith("Load the standard set")
        )
        text = render(task["copy"]["content"], {**role_variables("lmod"), "lmod_default_modules": ["StdEnv"]})
        for loaded in ({}, {"__Init_Default_Modules": "1"}):
            for init, said in (("/etc/lmod/.no-modulespath", ""), ("/etc/lmod/.modulespath", "module")):
                done = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-c", f"module() {{ echo module; }}\n{text}"],
                    env={"PATH": host_guard.path("/usr/bin:/bin"), "LMOD_MODULEPATH_INIT": init, **loaded},
                    capture_output=True, text=True, check=True, timeout=bounds.CHILD,
                )  # fmt: skip
                self.assertEqual(done.stdout.strip(), said, (loaded, init))

    def test_root_reads_no_tree_and_asks_none(self):
        self.assertEqual(on_dead(uid=0), [self.GOES_ON, ""])

    def test_it_is_read_first(self):
        files = role_variables("user_environment_defaults")["user_environment_files"]
        self.assertEqual(sorted(files.values())[0], files["lmod_tree"])
        self.assertLess(files["lmod_tree"], "00-lmod-module-path.sh")


if __name__ == "__main__":
    unittest.main()
