"""The files roles/nhc writes say they are its own."""

from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render, role_defaults  # noqa: E402

stale_files = in_tree.load("roles/stale_files/library/stale_files.py")
marks = sys.modules["ansible.module_utils.deepops_marks"]
ROLE = ROOT / "roles" / "nhc"


class Marks(unittest.TestCase):
    def test_what_the_role_writes_names_it(self):
        variables = {
            "inventory_hostname": "n1",
            **role_defaults("nhc"),
            **role_defaults("slurm_paths"),
            "ansible_managed": "Ansible managed",
            "slurm_install_prefix": "/usr",
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "nhc")
            text = render((ROLE / "templates" / "sysconfig_nhc.j2").read_text(), variables)
            path.write_text(text)
            self.assertTrue(marks.made_by(str(path), "nhc"))
        self.assertIn("PATH=/sbin:/usr/sbin:/bin:/usr/bin\n", text)
        other = render(
            (ROLE / "templates" / "sysconfig_nhc.j2").read_text(),
            {**variables, "slurm_install_prefix": "/opt/slurm"},
        )
        self.assertIn("PATH=/sbin:/usr/sbin:/bin:/usr/bin:/opt/slurm/bin\n", other)
        self.assertTrue(
            (ROLE / "templates" / "nhc.conf.j2").read_text().startswith("# Managed by roles/nhc ")
        )


if __name__ == "__main__":
    unittest.main()
