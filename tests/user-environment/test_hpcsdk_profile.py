"""The HPC SDK's profile script (roles/nvidia_hpc_sdk) adds its manual pages to the ones a
shell has. Where MANPATH was unset (no Lmod, whose start-up sets it) it set it to its own
directory alone, and `man ls` found nothing on that host (2026-12-26): manpath(1) adds the
system's pages only where MANPATH starts or ends with a colon, or holds an empty entry."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
from ansible_yaml import render, role_defaults  # noqa: E402

TEMPLATE = ROOT / "roles/nvidia_hpc_sdk/templates/z95_nvhpc.sh"


class HpcSdkProfile(unittest.TestCase):
    def manpath(self, **env):
        text = render(TEMPLATE.read_text(), {**role_defaults("nvidia_hpc_sdk"), "ansible_managed": "Ansible"})
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as script:
            script.write(text)
            script.flush()
            done = subprocess.run(["bash", "-uc", f'. {script.name}; echo "$MANPATH"'], text=True, check=True,
                                  env={"PATH": host_guard.path("/usr/bin:/bin"), **env}, capture_output=True, timeout=bounds.CHILD)  # fmt: skip
        return done.stdout.strip().split(":")

    def test_the_systems_pages_stay_where_no_manpath_was_set(self):
        first, own = self.manpath()
        self.assertEqual(first, "", "a leading colon: the system's too")
        self.assertTrue(own.endswith("/compilers/man"), own)

    def test_a_manpath_there_is_stays_first(self):
        self.assertEqual(self.manpath(MANPATH="/a:/b:")[:3], ["/a", "/b", ""])
        self.assertEqual(self.manpath(MANPATH="/a")[0], "/a")


if __name__ == "__main__":
    unittest.main()
