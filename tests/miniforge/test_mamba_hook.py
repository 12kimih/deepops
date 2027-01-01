"""roles/miniforge, tasks/settings.yml: the module reads what the release's mamba prints
for a shell from a file, so the file is what the installed release prints, and a release
that prints something else is saved again."""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import host_guard  # noqa: E402
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

PLAY = f"""
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files: [{ROOT}/roles/miniforge/defaults/main.yml, {ROOT}/roles/miniforge/vars/main.yml]
  tasks:
    - ansible.builtin.include_tasks: {ROOT}/roles/miniforge/tasks/settings.yml
      vars: {{miniforge_settings_tree: "{{{{ miniforge_prefix }}}}", miniforge_settings_run: []}}
"""
# As the release's: a function, and an export, with quotes and a blank line of its own.
HOOK = """__mamba_exe() (
    "$MAMBA_EXE" "${@}"
)

mamba() { printf 'mamba of %s' "RELEASE"; }
export MAMBA_EXE='/x/bin/mamba'"""


class MambaHook(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("mamba-hook")
        self.addCleanup(local_scratch.remove, self.base)
        self.prefix = self.base / "software"
        for d in ("bin", "etc/profile.d"):
            (self.prefix / d).mkdir(parents=True)
        (self.base / "play.yml").write_text(PLAY)
        self.saved = self.prefix / "etc/profile.d/mamba-hook.sh"

    def release(self, name):
        """A mamba that prints its hook for `shell hook --shell posix` alone."""
        text = HOOK.replace("RELEASE", name)
        (self.prefix / "hook").write_text(text + "\n")
        mamba = self.prefix / "bin/mamba"
        mamba.write_text(
            f'#!/bin/sh\n[ "$*" = "shell hook --shell posix" ] || exit 1\ncat {self.prefix}/hook\n'
        )
        mamba.chmod(0o755)
        return subprocess.run(
            [mamba, "shell", "hook", "--shell", "posix"], capture_output=True, text=True
        ).stdout

    def play(self, *args):
        env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json")
        run = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", str(self.base / "play.yml"),
             "-e", json.dumps({"miniforge_prefix": str(self.prefix)}), *args],
            env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads(run.stdout)["stats"]["localhost"]["changed"]

    def test_the_file_is_what_the_installed_release_prints(self):
        printed = self.release("one")
        self.assertEqual(self.play("--check"), 2, "it, and .condarc")
        self.assertFalse(self.saved.exists())
        self.assertEqual(self.play(), 2)
        self.assertEqual(self.saved.read_text(), printed)
        self.assertEqual(self.play(), 0)
        printed = self.release("two")
        self.assertEqual(self.play(), 1)
        self.assertEqual(self.saved.read_text(), printed)

    def test_the_module_has_the_shell_read_it(self):
        self.release("one")
        self.play()
        (self.prefix / "etc/profile.d/conda.sh").write_text("")
        module = (ROOT / "roles/miniforge/templates/miniforge.lua.j2").read_text()
        load = re.search(
            r"(?s)execute\{cmd = table\.concat\(\{(.*?)\}, \"; \"\), modeA = \{\"load\"", module
        )[1]
        # The strings of the Lua list, joined with prefix, as Lmod hands them to the shell.
        parts = [
            re.sub(
                r"' \.\. prefix \.\. '",
                str(self.prefix),
                line.strip().split(" -- ")[0].rstrip(",").strip("'"),
            )
            for line in load.strip().splitlines()
        ]
        self.assertIn("mamba-hook.sh", "; ".join(parts))
        for shell in filter(os.path.exists, ("/bin/bash", "/bin/zsh")):
            done = subprocess.run([shell, "-c", "; ".join(parts) + "; mamba"], capture_output=True, text=True,
                                  env={"PATH": host_guard.path("/usr/bin:/bin")})  # fmt: skip
            self.assertEqual((done.stdout, done.stderr), ("mamba of one", ""), shell)


if __name__ == "__main__":
    unittest.main()
