"""roles/stale_files on a host whose software tree's file server is gone: a link into it, a
library directory and an interpreter there are looked at in every deploy, and each look held
the run for as long as the server was. What is not seen there is not gone."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import dead_mount  # noqa: E402
import in_tree  # noqa: E402

sf = in_tree.load("roles/stale_files/library/stale_files.py")


class Dead(unittest.TestCase):
    def test_what_leads_there_is_left(self):
        def look(directory, fds):
            for fd in fds:
                os.close(fd)
            os.chdir("/")
            sf._look.cache_clear()
            with (
                tempfile.TemporaryDirectory(dir="/tmp") as here,
                mock.patch.object(sf.path_placement.Look, "__init__", _quick),
            ):
                etc = Path(here, "etc")
                (etc / "x.wants").mkdir(parents=True)
                for name in ("into.conf", "x.wants/a.service"):
                    (etc / name).symlink_to(f"{directory}/lib/{Path(name).name}")
                (etc / "nowhere.conf").symlink_to(f"{here}/none")
                (etc / "tree").symlink_to(here)  # a link to a directory of this host's
                (etc / "lib.conf").write_text(f"{directory}/lib\n")
                (etc / "old.conf").write_text(f"{here}/gone/lib\n")
                table = Path(here, "fstab")
                table.write_text(f"s:/x {directory} nfs hard 0 0\n")
                names = lambda found: sorted(os.path.basename(p) for p in found)  # noqa: E731
                return [
                    names(sf.files_in([str(etc)])),
                    names(sf.match_rule({"type": "ld_conf", "dirs": [str(etc)], "fstab": "/dev/null"})),
                    sf.unmounted(f"{directory}/lib", str(table)),
                    sf.interpreter_present(f"{directory}/bin/python3.8*"),
                    sf.interpreter_present(f"{here}/bin/python3.8*"),
                ]

        self.assertEqual(
            dead_mount.run(look, seconds=30),
            [["lib.conf", "nowhere.conf", "old.conf"], ["old.conf"], False, True, False],
        )


_real = sf.path_placement.Look.__init__


def _quick(self, network, seconds=1, text=None):
    _real(self, network, 1, text)


if __name__ == "__main__":
    unittest.main()
