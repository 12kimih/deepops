"""roles/nfs_cache: the check it mends in cachefilesd, and the mounts that ask for the cache."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render  # noqa: E402

MEND = yaml.safe_load((ROOT / "roles/nfs_cache/vars/main.yml").read_text())["nfs_cache_mend"]
CHECK = "\t\tif (((long)cullready[loop] & 0xf0000000) == 0x60000000)"  # cachefilesd.c 0.10.10, line 1570
PROGRAM = """#include <stdio.h>
static int bad(void **cullready, int loop) {
%s
		return 1;
	return 0;
}
int main(void) {
	void *t[] = {(void *)(0x6b000000 | 1394), (void *)0x6e6e6e6e6e6e6e6eUL, (void *)0x555f6b4b22a0UL, (void *)0x7f1a6e000010UL};
	for (int i = 0; i < 4; i++) printf("%%d", bad(t, i));
	return 0;
}
"""


class NfsCache(unittest.TestCase):
    def test_the_mended_check_knows_a_used_entry_from_a_sound_address(self):
        """Two marks of used entries, two addresses of a 64-bit heap that share four of their bits."""

        def told(check):
            subprocess.run(["gcc", "-x", "c", "-o", "check", "-"], input=PROGRAM % check, text=True, check=True, cwd=self.dir)  # fmt: skip
            return subprocess.run([f"{self.dir}/check"], capture_output=True, text=True, check=True).stdout

        with tempfile.TemporaryDirectory() as self.dir:
            mended = subprocess.run(
                ["sed", MEND], input=CHECK, capture_output=True, text=True, check=True
            ).stdout
            self.assertNotEqual(mended, CHECK)
            self.assertEqual((told(CHECK), told(mended)), ("1111", "1100"))

    def test_only_the_mounts_named_ask_for_the_cache(self):
        tasks = yaml.safe_load((ROOT / "roles/nfs_client/tasks/client.yml").read_text())
        options = next(t for t in tasks if "nfs_client_opts" in t.get("vars", {}))["vars"]["nfs_client_opts"]

        def of(mount, **site):
            return render(options, {"nfs_mount_options": "rw,hard", "nfs_client_mount": mount, **site})

        home, sw = {"mountpoint": "/home"}, {"mountpoint": "/sw", "options": "ro"}
        self.assertEqual([of(m, nfs_cache_mounts=["/home"]) for m in (home, sw)], ["rw,hard,fsc", "ro"])
        self.assertEqual(of(sw, nfs_cache_mounts=["/sw"]), "ro,fsc")
        self.assertEqual(of(home), "rw,hard")


if __name__ == "__main__":
    unittest.main()
