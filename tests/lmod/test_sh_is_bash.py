"""An sh script has `module` only where sh is bash: bash as sh takes the function Lmod's
bash init exports, dash (Debian's and Ubuntu's sh) takes none. 2026-12-15: the Lmod
shell check and the user-path suite asked it everywhere, and every Ubuntu host's deploy
stopped at "sh: 1: module: not found"."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
import in_tree  # noqa: E402
import validate_user_paths as vup  # noqa: E402

check = in_tree.load("roles/lmod/files/lmod-shell-check.py")


class ShIsBash(unittest.TestCase):
    def path_with_sh(self, target):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        os.symlink(target, os.path.join(directory, "sh"))
        return f"{directory}:/usr/bin:/bin"

    def test_bash_as_sh_is_bash(self):
        self.assertTrue(check.sh_is_bash(self.path_with_sh(shutil.which("bash"))))

    @unittest.skipUnless(shutil.which("dash"), "dash is not installed")
    def test_dash_is_not(self):
        self.assertFalse(check.sh_is_bash(self.path_with_sh(shutil.which("dash"))))

    def test_the_suite_asks_an_sh_script_only_where_sh_is_bash(self):
        said = "batch_bash=1\nstep_bash=1\nstep_no_lmod=1\nbatch_sh=0\n"
        os.environ["BASH_FUNC_module%%"] = "() { :; }"
        self.addCleanup(os.environ.pop, "BASH_FUNC_module%%")
        self.assertNotIn("batch_sh", vup.judge_module_shells(None, "sh_kind=\n" + said, 0))
        with self.assertRaisesRegex(vup.Fail, "batch_sh"):
            vup.judge_module_shells(None, "sh_kind=bash\n" + said, 0)


if __name__ == "__main__":
    unittest.main()
