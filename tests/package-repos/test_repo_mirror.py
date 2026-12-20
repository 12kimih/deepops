"""roles/package_repos library/dnf_repo_mirror: the .repo files a release package ships
read the site's mirror in each section the site names, every other line kept, and read
their own source again."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

mirror = in_tree.load("roles/package_repos/library/dnf_repo_mirror.py")

EPEL = """[epel]
name=Extra Packages for Enterprise Linux $releasever - $basearch
#baseurl=https://download.example/pub/epel/$releasever/Everything/$basearch/
metalink=https://mirrors.fedoraproject.org/metalink?repo=epel-$releasever&arch=$basearch
enabled=1
gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-EPEL-$releasever
gpgcheck=1

[epel-debuginfo]
metalink=https://mirrors.fedoraproject.org/metalink?repo=epel-debug-$releasever&arch=$basearch
enabled=0
"""
URL = "file:///sw/repos/latest/epel-9/"


class RepoMirror(unittest.TestCase):
    def test_a_section_reads_the_mirror_and_back(self):
        there = mirror.apply(EPEL, {"epel": URL})
        section = there.split("[epel-debuginfo]")[0]
        self.assertIn(f"baseurl={URL}\nskip_if_unavailable=1\n", section)
        self.assertIn(
            "#deepops-mirror: metalink=https://mirrors.fedoraproject.org/metalink?repo=epel-$releasever",
            section,
        )
        self.assertNotIn("\nmetalink=", section)
        self.assertIn("gpgcheck=1", section)
        # Only the sections named: the next keeps its own source.
        self.assertIn("[epel-debuginfo]\nmetalink=", there)
        self.assertEqual(mirror.apply(there, {"epel": URL}), there, "a rerun changes nothing")
        moved = mirror.apply(there, {"epel": "file:///sw/repos/snapshots/2026-12-21/epel-9/"})
        self.assertEqual(moved.count("baseurl=file://"), 1)
        self.assertEqual(mirror.apply(there, {}), EPEL, "back to the file's own source")
        self.assertEqual(mirror.apply(EPEL, {}), EPEL, "a section never changed stays")

    def test_every_section_of_the_file_is_judged(self):
        both = EPEL + "\n[epel-cisco-openh264]\nmetalink=https://mirrors.example/openh264\n"
        there = mirror.apply(both, {"epel": URL, "epel-cisco-openh264": "file:///sw/repos/latest/openh264/"})
        self.assertEqual(there.count("#deepops-mirror: metalink="), 2)
        self.assertEqual(
            mirror.apply(there, {"epel": URL}).count("#deepops-mirror: "), 1, "one leaves, one stays"
        )

    def test_a_baseurl_of_its_own_is_kept_and_put_back(self):
        ohpc = (
            "[OpenHPC]\nbaseurl=http://repos.example/OpenHPC/3/EL_9\nskip_if_unavailable=0\nexclude=slurm*\n"
        )
        there = mirror.apply(ohpc, {"OpenHPC": URL})
        self.assertEqual(
            there,
            "[OpenHPC]\n#deepops-mirror: baseurl=http://repos.example/OpenHPC/3/EL_9\n"
            f"#deepops-mirror: skip_if_unavailable=0\nbaseurl={URL}\nskip_if_unavailable=1\nexclude=slurm*\n",
        )
        self.assertEqual(mirror.apply(there, {}), ohpc)


if __name__ == "__main__":
    unittest.main()
