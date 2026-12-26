"""scripts/deepops/cuda_releases.py, and the catalog it writes into the role defaults."""

import importlib.util
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("cuda_releases", ROOT / "scripts/deepops/cuda_releases.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)


class Generator(unittest.TestCase):
    def test_newest_patch_of_each_minor(self):
        index = "redistrib_12.6.2.json redistrib_12.6.3.json redistrib_12.8.0.json redistrib_10.2.89.json"
        self.assertEqual(cr.newest_per_minor(cr.releases_in(index)), [(12, 6, 3), (12, 8, 0)])

    def test_runfile_with_and_without_the_driver_version(self):
        text = (
            "aa  cuda_12.8.2_570.211.01_linux_sbsa.run\n"
            "82a348acc1271169ce3d2126f941f65f cuda_12.8.2_570.211.01_linux.run\n"
            "d79b49d3ab39f5d45d48d91b31275de4 cuda_13.4.3_linux.run\n"
        )
        self.assertEqual(
            cr.runfile_in(text, (12, 8, 2)),
            ("cuda_12.8.2_570.211.01_linux.run", "82a348acc1271169ce3d2126f941f65f"),
        )
        self.assertEqual(
            cr.runfile_in(text, (13, 4, 3)), ("cuda_13.4.3_linux.run", "d79b49d3ab39f5d45d48d91b31275de4")
        )
        with self.assertRaises(LookupError):
            cr.runfile_in(text, (13, 5, 0))

    def test_the_block_round_trips(self):
        block = cr.render([((13, 5, 0), "cuda_13.5.0_linux.run", "6c1f56882ef5804043b15ff09e75d630")])
        text = f"a: 1\n{cr.BEGIN}\ncuda_releases: []\n{cr.END}\nb: 2\n"
        out = cr.replace_block(text, block)
        self.assertEqual(cr.current_block(out), block)
        self.assertEqual(
            yaml.safe_load(out)["cuda_releases"][0]["checksum"], "md5:6c1f56882ef5804043b15ff09e75d630"
        )


class Compat(unittest.TestCase):
    INDEX = (
        "Package: cuda-compat-13-5\nVersion: 620.70.06-1ubuntu1\nFilename: ./cuda-compat-13-5_620.70.06-1ubuntu1_amd64.deb\nSHA256: aa\n\n"
        "Package: cuda-compat-13-5\nVersion: 620.70.10-1ubuntu1\nFilename: ./cuda-compat-13-5_620.70.10-1ubuntu1_amd64.deb\nSHA256: bb\n\n"
        "Package: cuda-compat-13-4\nVersion: 615.71.09-2ubuntu1\nFilename: ./a_615.71.09-2.deb\nSHA256: cc\n\n"
        "Package: cuda-compat-13-4\nVersion: 615.71.10-1ubuntu1\nFilename: ./b_615.71.10-1.deb\nSHA256: dd\n\n"
        "Package: cuda-compat-13-4-dev\nVersion: 999-1\nFilename: ./x.deb\nSHA256: ee\n"
    )

    def test_the_newest_package_of_each_minor(self):
        self.assertEqual(
            cr.compat_in(self.INDEX),
            {
                (13, 5): ("cuda-compat-13-5_620.70.10-1ubuntu1_amd64.deb", "bb", "620.70.10"),
                (13, 4): ("b_615.71.10-1.deb", "dd", "615.71.10"),
            },
        )

    def test_rendered_beside_its_toolkit(self):
        block = cr.render(
            [((13, 5, 0), "cuda_13.5.0_linux.run", "6c"), ((12, 9, 1), "r.run", "13")],
            {
                "ubuntu2404": {(13, 5): ("c.deb", "bb", "620.70.10")},
                "rhel10": {(13, 5): ("c.rpm", "cc", "620.70.10")},
            },
            {"rhel9": {(13, 5, 0), (12, 9, 1)}, "rhel10": {(13, 5, 0)}},
        )
        rows = yaml.safe_load(block.replace(cr.BEGIN, "").replace(cr.END, ""))["cuda_releases"]
        self.assertEqual(
            rows[0]["compat"],
            {
                "ubuntu2404": {"package": "c.deb", "checksum": "sha256:bb", "driver": "620.70.10"},
                "rhel10": {"package": "c.rpm", "checksum": "sha256:cc", "driver": "620.70.10"},
            },
        )
        self.assertEqual(rows[0]["shipped"], ["rhel9", "rhel10"])
        self.assertEqual(rows[1]["shipped"], ["rhel9"])
        self.assertNotIn("compat", rows[1])

    def test_the_role_downloads_from_the_repositories_they_were_read_from(self):
        defaults = yaml.safe_load(cr.DEFAULTS.read_text())
        platforms = yaml.safe_load((ROOT / "roles/cuda_toolkit_defaults/vars/main.yml").read_text())[
            "cuda_toolkit_platforms"
        ]
        self.assertEqual(defaults["cuda_toolkit_repos_url"], cr.REPOS)
        self.assertEqual(platforms["Debian"]["compat_repo"], cr.DEBIAN_REPO)
        self.assertEqual(
            platforms["RedHat"]["compat_repo"], "rhel{{ ansible_facts.distribution_major_version }}"
        )
        self.assertEqual(platforms["RedHat"]["shipped_in"], platforms["RedHat"]["compat_repo"])


class Rhel(unittest.TestCase):
    PRIMARY = """<?xml version="1.0" encoding="UTF-8"?>
<metadata xmlns="http://linux.duke.edu/metadata/common" xmlns:rpm="http://linux.duke.edu/metadata/rpm">
<package type="rpm"><name>cuda-toolkit-13-5</name><version epoch="0" ver="13.5.0" rel="1"/>
  <checksum type="sha256" pkgid="YES">00</checksum><location href="cuda-toolkit-13-5-13.5.0-1.x86_64.rpm"/></package>
<package type="rpm"><name>cuda-toolkit-13-5</name><version epoch="0" ver="13.5.1" rel="1"/>
  <checksum type="sha256" pkgid="YES">01</checksum><location href="cuda-toolkit-13-5-13.5.1-1.x86_64.rpm"/></package>
<package type="rpm"><name>cuda-toolkit-config-common</name><version epoch="0" ver="13.5.1" rel="1"/>
  <checksum type="sha256" pkgid="YES">02</checksum><location href="x.rpm"/></package>
<package type="rpm"><name>cuda-compat-13-5</name><version epoch="0" ver="620.70.6" rel="1.el10"/>
  <checksum type="sha256" pkgid="YES">aa</checksum><location href="cuda-compat-13-5-620.70.6-1.el10.x86_64.rpm"/></package>
<package type="rpm"><name>cuda-compat-13-5</name><version epoch="0" ver="620.70.10" rel="1.el10"/>
  <checksum type="sha256" pkgid="YES">bb</checksum><location href="cuda-compat-13-5-620.70.10-1.el10.x86_64.rpm"/></package>
<package type="rpm"><name>cuda-compat-13-5-dev</name><version epoch="0" ver="999" rel="1"/>
  <checksum type="sha256" pkgid="YES">ee</checksum><location href="d.rpm"/></package>
</metadata>"""
    REPOMD = """<?xml version="1.0" encoding="UTF-8"?>
<repomd xmlns="http://linux.duke.edu/metadata/repo" xmlns:rpm="http://linux.duke.edu/metadata/rpm">
<data type="filelists"><location href="repodata/f-filelists.xml.gz"/></data>
<data type="primary"><location href="repodata/p-primary.xml.gz"/></data>
</repomd>"""

    def test_toolkits_shipped_and_the_newest_compat_package(self):
        toolkits, compat = cr.rhel_in(self.PRIMARY)
        self.assertEqual(toolkits, {(13, 5, 0), (13, 5, 1)})
        self.assertEqual(
            compat, {(13, 5): ("cuda-compat-13-5-620.70.10-1.el10.x86_64.rpm", "bb", "620.70.10")}
        )

    def test_the_primary_index_named_by_repomd(self):
        self.assertEqual(cr.primary_href(self.REPOMD), "repodata/p-primary.xml.gz")

    def test_every_rhel_release_of_the_platforms_table(self):
        table = {
            "ubuntu-24.04": {"facts": {"distribution": "Ubuntu", "distribution_version": "24.04"}},
            "rocky-10": {"facts": {"distribution": "Rocky", "distribution_major_version": "10"}},
            "rocky-9": {"facts": {"distribution": "Rocky", "distribution_major_version": "9"}},
        }
        self.assertEqual(cr.rhel_dirs(table), ["rhel9", "rhel10"])
        self.assertEqual(cr.ubuntu_dirs(table), ["ubuntu2404"])

    def test_the_toolkits_an_ubuntu_repository_ships(self):
        index = (
            "Package: cuda-toolkit-13-5\nArchitecture: amd64\nVersion: 13.5.1-1\n\n"
            "Package: cuda-toolkit-13-5-config-common\nVersion: 13.5.76-1\n\n"
            "Package: cuda-toolkit-13\nVersion: 13.5.1-1\n\n"
            "Package: cuda-toolkit-13-3\nVersion: 13.3.1-1\n"
        )
        self.assertEqual(cr.toolkits_in(index), {(13, 5, 1), (13, 3, 1)})


class Catalog(unittest.TestCase):
    def setUp(self):
        self.defaults = yaml.safe_load(cr.DEFAULTS.read_text())
        self.releases = self.defaults["cuda_releases"]

    def test_one_entry_per_minor_oldest_first(self):
        versions = [tuple(map(int, r["version"].split("."))) for r in self.releases]
        self.assertEqual(versions, sorted(versions))
        self.assertEqual(len({v[:2] for v in versions}), len(versions))

    def test_every_entry_is_pinned_to_its_runfile(self):
        for r in self.releases:
            with self.subTest(version=r["version"]):
                self.assertRegex(r["runfile"], rf"^cuda_{re.escape(r['version'])}(_[0-9.]+)?_linux\.run$")
                self.assertRegex(r["checksum"], r"^md5:[0-9a-f]{32}$")

    def test_rhel_10_ships_from_13_0_and_rhel_9_every_offered_minor(self):
        for r in self.releases:
            version = tuple(map(int, r["version"].split(".")))
            with self.subTest(version=r["version"]):
                self.assertEqual("rhel10" in r["shipped"], version >= (13, 0))
                if version[:2] >= (11, 8):
                    self.assertIn("rhel9", r["shipped"])

    def test_ubuntu_26_04_ships_from_13_3(self):
        for r in self.releases:
            with self.subTest(version=r["version"]):
                version = tuple(map(int, r["version"].split(".")))
                self.assertEqual("ubuntu2604" in r["shipped"], version >= (13, 3))

    def test_the_default_range_starts_inside_the_catalog(self):
        minors = {r["version"].rsplit(".", 1)[0] for r in self.releases}
        self.assertIn(self.defaults["cuda_toolkit_oldest"], minors)


if __name__ == "__main__":
    unittest.main()
