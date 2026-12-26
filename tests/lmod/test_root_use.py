"""Root gets no Lmod (roles/lmod lmod_configure_args): configure's --with-allowRootUse
defaults to yes, and a root login then loaded the standard set, whose compilers and
libraries went first in root's PATH and LD_LIBRARY_PATH (2026-12-15). The build turns it
off, and the standard set's file stays quiet in a shell without `module`: an unguarded one
printed "module: command not found" at every root login."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import host_guard  # noqa: E402

TASKS = yaml.safe_load((ROOT / "roles/lmod/tasks/present.yml").read_text())
VARS = yaml.safe_load((ROOT / "roles/lmod/vars/main.yml").read_text())


def task(name):
    return next(t for t in TASKS if t.get("name") == name)


def standard_set(modules):
    """z01_StdEnv.sh as the role writes it for MODULES."""
    env = Environment(undefined=StrictUndefined, keep_trailing_newline=True)  # noqa: S701 (shell, not HTML)
    env.filters["quote"] = lambda s: "'" + s.replace("'", "'\\''") + "'"
    text = task("Load the standard set of modules in every session")["ansible.builtin.copy"]["content"]
    return env.from_string(text).render(
        lmod_default_modules=modules, _lmod_no_trees_file=VARS["_lmod_no_trees_file"]
    )


def bash(script, **env):
    out = subprocess.run(
        ["bash", "--norc", "--noprofile", "-c", script],
        env={"PATH": host_guard.path("/usr/bin:/bin"), **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout, out.stderr


class Build(unittest.TestCase):
    def test_lmod_is_built_without_root_use(self):
        self.assertIn("--with-allowRootUse=no", VARS["lmod_configure_args"])
        build = task("Describe the Lmod build")["ansible.builtin.set_fact"]["lmod_source_build"]
        self.assertIn("lmod_configure_args", build["steps"][0])
        # The build record's key names the options, so a host built with others rebuilds.
        self.assertIn("lmod_configure_args", build["key"])


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class StandardSet(unittest.TestCase):
    def setUp(self):
        self.file = standard_set(["StdEnv"])

    def test_a_shell_without_module_says_nothing(self):
        self.assertEqual(bash(self.file + 'printf %s "${__Init_Default_Modules:-unset}"'), ("unset", ""))

    def test_the_first_shell_restores_the_set_and_a_later_one_refreshes(self):
        fake = 'module() { echo "module $*"; }\n'
        first = bash(fake + self.file + 'printf "%s\\n" "$LMOD_SYSTEM_DEFAULT_MODULES"')
        self.assertEqual(first, ("module --initial_load --no_redirect restore\nStdEnv\n", ""))
        later = bash(fake + self.file, __Init_Default_Modules="1")
        self.assertEqual(later, ("module refresh\n", ""))


if __name__ == "__main__":
    unittest.main()
