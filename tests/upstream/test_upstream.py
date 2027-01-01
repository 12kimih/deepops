"""scripts/deepops/upstream.py reads every pin as its tools read it: a Python
requirement as pip does, a tag pattern's optional parts as absent numbers."""

import contextlib
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import repo_scan  # noqa: E402, F401  (puts scripts/deepops on the path)
import plugin_modules  # noqa: E402

upstream = plugin_modules.load("scripts/deepops/upstream.py", "upstream_under_test")


class PythonPins(unittest.TestCase):
    def test_a_pin_with_extras_is_its_package(self):
        """ara[server]==1.8.0 was left out: its pin was never compared with PyPI."""
        text = (
            '[project]\ndependencies = ["ara[server]==1.8.0", "ruamel.yaml==0.19.1", "loose>=1"]\n'
            '[dependency-groups]\ndev = ["molecule-plugins[docker] == 26.11.0", {include-group = "x"}]\n'
        )
        self.assertEqual(
            [(name, version) for name, version, *_ in upstream.python_pins(text)],
            [("ara", "1.8.0"), ("ruamel.yaml", "0.19.1"), ("molecule-plugins", "26.11.0")],
        )

    def test_the_repository_s_pins_are_all_read(self):
        names = {name for name, *_ in upstream.python_pins()}
        self.assertIn("ara", names)
        self.assertIn("ansible-core", names)


class Tags(unittest.TestCase):
    def test_an_optional_group_that_took_nothing_is_no_number(self):
        """v1.3 against v(\\d+)\\.(\\d+)(?:\\.(\\d+))? raised a TypeError on its None."""
        pattern = r"v(\d+)\.(\d+)(?:\.(\d+))?"
        self.assertEqual(upstream.newest_tag(["v1.2", "v1.3", "v1.2.9", "x"], pattern), "1.3")
        self.assertEqual(upstream.newest_tag(["v1.3", "v1.3.1"], pattern), "1.3.1")
        self.assertIsNone(upstream.newest_tag(["x"], pattern))


class Releases(unittest.TestCase):
    def test_a_pre_release_is_not_the_latest(self):
        """Miniforge tags a release and calls it a pre-release for a week: by its tags the pin was
        behind, and the one to move to was one nobody should run yet."""
        asked = []

        def urlopen(request, timeout):
            asked.append(request.full_url)
            return contextlib.nullcontext(mock.Mock(url="https://github.com/a/b/releases/tag/26.11.0-0"))

        with mock.patch.object(upstream.urllib.request, "urlopen", urlopen):
            args = r"https://github.com/a/b (\d+)\.(\d+)\.(\d+)-(\d+)"
            self.assertEqual(upstream.newest("release", args), "26.11.0.0")
        self.assertEqual(asked, ["https://github.com/a/b/releases/latest"])


class Images(unittest.TestCase):
    PINS = [
        ("rockylinux/rockylinux:9", "a", "roles/x/defaults/main.yml:1"),
        ("rockylinux/rockylinux:10", "b", "roles/x/defaults/main.yml:2"),
        ("quay.io/prometheus/prometheus:v3.15.0", "c", "roles/y/defaults/main.yml:1"),
    ]

    def test_an_image_pinned_per_major_is_compared_within_each(self):
        """rockylinux:9, the build image of the rocky-9 platform, was reported behind :10,
        and warewulf-rockylinux:9.9 behind 10.3: a platform's image moves within its major."""
        self.assertEqual(upstream.majors(self.PINS), {"rockylinux/rockylinux": {"9", "10"}})
        tags = ["8", "9", "10", "9.7", "9.9", "10.3"]
        for tag, newest in (("9", "9"), ("9.7", "9.9"), ("10.1", "10.3")):
            shape = upstream.within_major(upstream.image_shape(tag), tag)
            self.assertEqual(max((t for t in tags if shape.fullmatch(t)), key=upstream.numbers), newest)

    def test_an_image_pinned_once_moves_to_any_newer_release(self):
        shape = upstream.image_shape("v3.15.0")
        self.assertTrue(shape.fullmatch("v4.0.0"))


class Distro(unittest.TestCase):
    """A distribution package beside its project's newest release (--distro)."""

    DEB = (
        "Package: unbound\nArchitecture: amd64\nVersion: 1.19.2-1ubuntu3\n\n"
        "Package: unbound\nArchitecture: amd64\nVersion: 1.19.2-1ubuntu3.4\n\n"
        "Package: openssh-server\nVersion: 1:9.6p1-3ubuntu13.5\n\n"
    )
    REPOMD = (
        '<repomd xmlns="http://linux.duke.edu/metadata/repo"><data type="primary">'
        '<location href="repodata/x-primary.xml.gz"/></data></repomd>'
    )
    PRIMARY = (
        '<metadata xmlns="http://linux.duke.edu/metadata/common">'
        '<package type="rpm"><name>unbound</name><version epoch="0" ver="1.16.2" rel="8.el9"/></package>'
        '<package type="rpm"><name>unbound</name><version epoch="0" ver="1.20.0" rel="1.el9"/></package>'
        "</metadata>"
    )

    def setUp(self):
        upstream.index.cache_clear()
        self.addCleanup(upstream.index.cache_clear)

    def fetch(self, url):
        if url.endswith("Packages.gz"):
            return self.DEB.encode() if "noble-updates/main" in url else b""
        return (self.REPOMD if url.endswith("repomd.xml") else self.PRIMARY).encode()

    def test_the_projects_version_within_a_distributions(self):
        self.assertEqual(upstream.upstream_version("1:9.6p1-3ubuntu13.5"), "9.6p1")
        self.assertEqual(upstream.upstream_version("1.19.2-1ubuntu3.4"), "1.19.2")
        self.assertEqual(upstream.upstream_version("262"), "262")

    def test_the_newest_over_every_pocket_and_repository(self):
        with mock.patch.object(upstream, "fetch", side_effect=self.fetch):
            self.assertEqual(upstream.distro_version("ubuntu-24.04", "unbound"), "1.19.2-1ubuntu3.4")
            self.assertEqual(upstream.distro_version("ubuntu-24.04", "openssh-server"), "1:9.6p1-3ubuntu13.5")
            self.assertEqual(upstream.distro_version("rocky-9", "unbound"), "0:1.20.0-1.el9")
            self.assertIsNone(upstream.distro_version("rocky-9", "nothing"))

    def test_a_lag_is_reported_never_failed(self):
        records = [("unbound", "conformance/dns_resolver.yml", {"ubuntu-24.04": "unbound", "rocky-9": "unbound"},
                    "git", "https://example.org/unbound release-(\\d+)")]  # fmt: skip
        with (
            mock.patch.object(upstream, "fetch", side_effect=self.fetch),
            mock.patch.object(upstream, "distro_records", return_value=records),
            mock.patch.object(upstream, "newest", return_value="1.20.0"),
        ):
            rows = {r["pin"]: r for r in upstream.distro_report()}
        self.assertEqual(rows["unbound (ubuntu-24.04)"]["status"], "lags")
        self.assertEqual(rows["unbound (rocky-9)"]["status"], "distro")
        self.assertEqual(rows["unbound (ubuntu-24.04)"]["latest"], "1.20.0")

    def test_every_platform_has_its_archives(self):
        # A record may name any platform of the table, a role still pending on it or not.
        self.assertEqual(set(upstream.ARCHIVES), set(upstream.platforms.table()))
        self.assertIn(
            "http://archive.ubuntu.com/ubuntu/dists/resolute-updates/main/binary-amd64/Packages.gz",
            upstream.ARCHIVES["ubuntu-26.04"],
        )

    def test_the_records_name_platforms_the_archives_know(self):
        for _name, where, packages, kind, _args in upstream.distro_records():
            self.assertLessEqual(set(packages), set(upstream.ARCHIVES), where)
            self.assertIn(kind, ("git", "pypi"), where)


if __name__ == "__main__":
    unittest.main()
