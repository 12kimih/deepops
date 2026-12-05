"""plugins/filter/capabilities.py: getcap's output, read as what each file holds."""

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("capabilities", ROOT / "plugins" / "filter" / "capabilities.py")
capabilities = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capabilities)
read = capabilities.file_capabilities


class Getcap(unittest.TestCase):
    def test_both_spellings(self):
        new = "/usr/bin/a cap_mknod,cap_sys_admin=ep\n/usr/bin/b cap_sys_admin=ep\n"
        old = "/usr/bin/a = cap_mknod,cap_sys_admin+ep\n/usr/bin/b = cap_sys_admin+ep\n"
        want = {"/usr/bin/a": ["cap_mknod", "cap_sys_admin"], "/usr/bin/b": ["cap_sys_admin"]}
        self.assertEqual(read(new), want)
        self.assertEqual(read(old), want)

    def test_a_file_without_a_line_has_none(self):
        self.assertEqual(read(""), {})
        self.assertEqual(read("/usr/bin/a cap_net_raw=ep\n").get("/usr/bin/b", []), [])

    def test_only_permitted_and_effective_counts(self):
        # Permitted alone needs the program to raise it; inheritable alone gives nothing.
        self.assertEqual(read("/usr/bin/a cap_sys_admin=p\n"), {})
        self.assertEqual(read("/usr/bin/a cap_sys_admin=i\n"), {})
        self.assertEqual(read("/usr/bin/a cap_sys_admin=eip\n"), {"/usr/bin/a": ["cap_sys_admin"]})

    def test_several_clauses(self):
        self.assertEqual(
            read("/usr/bin/a cap_net_raw=ep cap_sys_admin+i cap_mknod+ep\n"),
            {"/usr/bin/a": ["cap_mknod", "cap_net_raw"]},
        )
        self.assertEqual(
            read("/usr/bin/a cap_net_raw,cap_mknod=ep cap_mknod-ep\n"), {"/usr/bin/a": ["cap_net_raw"]}
        )

    def test_what_is_not_getcap_output_is_refused(self):
        with self.assertRaises(ValueError):
            read("/usr/bin/a (No such file or directory)\n")

    def test_the_files_that_differ_from_what_is_wanted(self):
        held = read("/usr/bin/a cap_mknod,cap_sys_admin=ep\n/usr/bin/c cap_net_raw=ep\n")
        differing = capabilities.capabilities_differing
        self.assertEqual(
            differing(held, {"/usr/bin/a": ["cap_sys_admin", "cap_mknod"], "/usr/bin/b": []}), []
        )
        self.assertEqual(
            differing(held, {"/usr/bin/a": ["cap_sys_admin"], "/usr/bin/b": ["cap_mknod"]}),
            ["/usr/bin/a", "/usr/bin/b"],
        )
        # Nothing wanted: a file that still holds one differs.
        self.assertEqual(differing(held, {"/usr/bin/a": [], "/usr/bin/c": []}), ["/usr/bin/a", "/usr/bin/c"])

    def test_this_hosts_getcap(self):
        import shutil
        import subprocess

        if not shutil.which("getcap") or not Path("/usr/bin/ping").exists():
            self.skipTest("no getcap here")
        out = subprocess.run(
            ["getcap", "/usr/bin/ping", "/usr/bin/true"], capture_output=True, text=True
        ).stdout
        self.assertEqual(read(out).get("/usr/bin/true", []), [])


if __name__ == "__main__":
    unittest.main()
