"""cluster_tools.package_mirror: a fake reposync fills each repository, and the snapshots,
latest, the pruning and the refusal to publish after a failure are read back."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import config, prom  # noqa: E402
from cluster_tools import package_mirror as pm  # noqa: E402

REPO = {
    "name": "epel",
    "url": "https://mirror.example/epel/9/x86_64/",
    "gpgkey": "https://mirror.example/KEY",
}


class Mirror(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "shared").mkdir()
        self.cfg = {
            "root": str(self.dir / "shared/repos"),
            "repos": [REPO, dict(REPO, name="ohpc", newest_only=False)],
            "throttle": "10M",
            "arches": ["x86_64", "noarch"],
            "keep": 2,
            "pinned": [],
            "textfile": str(self.dir / "mirror.prom"),
            "kept": str(self.dir / "kept.prom"),
        }
        self.version = "1.0"
        self.failing = set()
        self.fail_createrepo = set()
        self.no_key = set()
        self.calls = []

    def reposync(self, argv, **_kw):
        """What dnf reposync leaves: one package of the current version, the metadata;
        createrepo_c rewrites the metadata of what came."""
        self.calls.append(argv)
        if argv[0] == "rpmkeys":
            self.assertEqual(os.listdir(argv[2]), [], "a keyring of this repository's alone")
            return subprocess.CompletedProcess(argv, int(argv[-1] in self.no_key))
        if argv[0] == "createrepo_c":
            if argv[-1] in self.fail_createrepo:
                return subprocess.CompletedProcess(argv, 1)
            names = sorted(p.name for p in Path(argv[-1]).glob("*.rpm"))
            (Path(argv[-1]) / "repodata/repomd.xml").write_text(" ".join(names))
            return subprocess.CompletedProcess(argv, 0)
        name = next(a.split("=", 1)[1] for a in argv if a.startswith("--repo="))
        dest = Path(next(a.split("=", 1)[1] for a in argv if a.startswith("--download-path=")))
        if name in self.failing:
            return subprocess.CompletedProcess(argv, 1)
        for old in dest.glob("*.rpm"):
            old.unlink()
        (dest / f"tool-{self.version}.rpm").write_text(self.version)
        (dest / "repodata").mkdir(exist_ok=True)
        (dest / "repodata/repomd.xml").write_text(self.version)
        return subprocess.CompletedProcess(argv, 0)

    def sync(self, day):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return pm.sync(self.cfg, run=self.reposync, today=day)

    def snapshot(self, day, name="epel"):
        return Path(self.cfg["root"]) / "snapshots" / day / name

    def test_a_snapshot_keeps_its_versions_while_upstream_moves(self):
        self.assertEqual(self.sync("2026-12-01"), 0)
        self.version = "2.0"
        self.assertEqual(self.sync("2026-12-02"), 0)
        self.assertEqual(sorted(p.name for p in self.snapshot("2026-12-01").glob("*.rpm")), ["tool-1.0.rpm"])
        self.assertEqual(sorted(p.name for p in self.snapshot("2026-12-02").glob("*.rpm")), ["tool-2.0.rpm"])
        self.assertEqual((self.snapshot("2026-12-01") / "repodata/repomd.xml").read_text(), "tool-1.0.rpm")
        self.assertEqual(pm.latest(self.cfg["root"]), "2026-12-02")
        # A package is a link to the fetched file: no second copy.
        sync_file = Path(self.cfg["root"]) / ".sync/epel/tool-2.0.rpm"
        self.assertEqual(
            os.stat(sync_file).st_ino, os.stat(self.snapshot("2026-12-02") / "tool-2.0.rpm").st_ino
        )
        # The metadata is copied: reposync writing it again leaves the snapshot's.
        self.assertNotEqual(
            os.stat(Path(self.cfg["root"]) / ".sync/epel/repodata/repomd.xml").st_ino,
            os.stat(self.snapshot("2026-12-02") / "repodata/repomd.xml").st_ino,
        )

    def test_a_link_to_a_directory_is_in_the_snapshot_too(self):
        fetched = Path(self.cfg["root"]) / ".sync/epel"
        (fetched / "Packages/a").mkdir(parents=True)
        (fetched / "Packages/a/tool.rpm").write_text("tool")
        (fetched / "Packages/latest").symlink_to("a")
        self.assertEqual(self.sync("2026-12-01"), 0)
        made = self.snapshot("2026-12-01") / "Packages/latest"
        self.assertTrue(made.is_symlink())
        self.assertEqual((os.readlink(made), (made / "tool.rpm").read_text()), ("a", "tool"))

    def test_a_directory_that_cannot_be_read_publishes_nothing(self):
        self.sync("2026-12-01")
        unread = Path(self.cfg["root"]) / ".sync/epel/Packages"
        unread.mkdir()
        real = os.scandir

        def scandir(path):
            if str(path) == str(unread) and "link_tree" in {f.name for f in traceback.extract_stack()}:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)

        with mock.patch.object(pm.os, "scandir", scandir), self.assertRaises(PermissionError):
            self.sync("2026-12-02")
        self.assertEqual(pm.latest(self.cfg["root"]), "2026-12-01")
        self.assertEqual(pm.snapshots(self.cfg["root"]), ["2026-12-01"])

    def test_a_failed_repository_publishes_nothing(self):
        self.sync("2026-12-01")
        self.failing = {"ohpc"}
        self.version = "2.0"
        self.assertEqual(self.sync("2026-12-02"), 1)
        self.assertEqual(pm.snapshots(self.cfg["root"]), ["2026-12-01"])
        self.assertEqual(pm.latest(self.cfg["root"]), "2026-12-01")
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("package_mirror_repo_synced", repo="ohpc")], "0")
        self.assertEqual(values[prom.key("package_mirror_repo_synced", repo="epel")], "1")
        self.assertEqual(Path(self.cfg["kept"]).read_text(), Path(self.cfg["textfile"]).read_text())

    def test_the_metadata_lists_what_was_fetched(self):
        dest = str(Path(self.cfg["root"]) / ".sync/epel")
        stale = Path(dest) / "repodata/old-primary.xml.gz"
        stale.parent.mkdir(parents=True)
        stale.write_text("an earlier run's")
        self.sync("2026-12-01")
        steps = [a for a in self.calls if a[0] == "createrepo_c"]
        self.assertEqual(steps[0], ["createrepo_c", "-q", "--update", "--retain-old-md", "0", dest])
        self.assertLess(self.calls.index(steps[0]), len(self.calls))
        self.assertIn("reposync", self.calls[self.calls.index(steps[0]) - 1])
        self.assertEqual((self.snapshot("2026-12-01") / "repodata/repomd.xml").read_text(), "tool-1.0.rpm")
        self.assertFalse(stale.exists(), "each run's metadata is its own")

    def test_a_failed_createrepo_publishes_nothing(self):
        self.fail_createrepo = {str(Path(self.cfg["root"]) / ".sync/ohpc")}
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(pm.sync(self.cfg, run=self.reposync, today="2026-12-01"), 1)
        self.assertEqual(pm.snapshots(self.cfg["root"]), [])
        self.assertIn("ohpc: createrepo_c failed (1)", err.getvalue())

    def test_a_package_is_checked_against_its_repositorys_key_alone(self):
        """reposync reads no gpgkey: it asked the host's own keyring, so a package any key
        the host trusts had signed was kept, and a repository whose key it did not hold lost
        every package (2026-12-26). Each fetch has a keyring of its own."""
        self.sync("2026-12-01")
        imports = [a for a in self.calls if a[0] == "rpmkeys"]
        fetches = [a for a in self.calls if "reposync" in a]
        self.assertEqual([a[3:] for a in imports], [["--import", REPO["gpgkey"]]] * 2)
        roots = [a[2] for a in imports]
        self.assertEqual([f"--installroot={r}" for r in roots], [a[3] for a in fetches])
        self.assertEqual(len(set(roots)), 2)
        self.assertFalse([r for r in roots if os.path.exists(r)], "gone with the run")

    def test_a_key_that_cannot_be_read_fetches_nothing(self):
        self.no_key = {REPO["gpgkey"]}
        self.assertEqual(self.sync("2026-12-01"), 1)
        self.assertFalse([a for a in self.calls if "reposync" in a])
        self.assertEqual(pm.snapshots(self.cfg["root"]), [])

    def test_a_day_run_twice_replaces_its_snapshot(self):
        self.sync("2026-12-01")
        self.version = "1.1"
        self.sync("2026-12-01")
        self.assertEqual(pm.snapshots(self.cfg["root"]), ["2026-12-01"])
        self.assertEqual(sorted(p.name for p in self.snapshot("2026-12-01").glob("*.rpm")), ["tool-1.1.rpm"])
        self.assertEqual([p.name for p in (Path(self.cfg["root"]) / "snapshots").iterdir()], ["2026-12-01"])

    def test_a_run_stopped_while_it_publishes_is_made_good_by_the_next(self):
        """A second run of a day moves its snapshot aside first: stopped there, latest named
        nothing, and with the next sync failing too every host's mirror stayed empty."""
        root = Path(self.cfg["root"])
        self.sync("2026-11-01")
        snap = root / "snapshots"
        (snap / "2026-11-01").rename(snap / ".old-2026-11-01")
        (snap / ".new-2026-10-01" / "epel").mkdir(parents=True)
        self.failing = {"epel"}
        self.sync("2026-11-02")
        self.assertTrue((root / "latest" / "epel" / "repodata").is_dir(), "latest names a snapshot again")
        self.assertEqual(sorted(p.name for p in snap.iterdir()), ["2026-11-01"])
        (snap / ".old-2026-11-01").mkdir()
        pm.recover(root)
        self.assertEqual(
            sorted(p.name for p in snap.iterdir()), ["2026-11-01"], "its place is taken: it goes"
        )

    def test_pruning_keeps_the_newest_the_pinned_and_latest(self):
        self.cfg["pinned"] = ["2026-12-01"]
        for day in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
            self.sync(day)
        self.assertEqual(pm.snapshots(self.cfg["root"]), ["2026-12-01", "2026-12-03", "2026-12-04"])

    def test_reposync_reads_the_url_alone_checks_and_throttles(self):
        argv = pm.reposync_argv(REPO, "/m/.sync/epel", "/k", "10M")
        for part in ("--repofrompath=epel,https://mirror.example/epel/9/x86_64/", "--repo=epel",
                     "--setopt=epel.gpgcheck=1", "--installroot=/k", "--gpgcheck",
                     "--disableexcludes=all", "--download-metadata", "--delete", "--newest-only",
                     "--setopt=throttle=10M", "--download-path=/m/.sync/epel", "--norepopath"):  # fmt: skip
            self.assertIn(part, argv)
        self.assertFalse([a for a in argv if a.startswith("--arch")], "no list: every architecture")
        every = pm.reposync_argv(dict(REPO, newest_only=False), "/d", "/k", "", ["x86_64", "noarch"])
        self.assertNotIn("--newest-only", every)
        self.assertEqual([a for a in every if a.startswith("--arch")], ["--arch=x86_64", "--arch=noarch"])
        self.assertFalse([a for a in every if a.startswith("--setopt=throttle")])

    def test_a_name_or_a_date_with_a_line_end_is_refused(self):
        """A pattern's $ takes one before the end: a pin so written matched no snapshot, and
        the snapshot it named was removed."""
        path = self.dir / "config.json"
        for over in ({"pinned": ["2026-12-01\n"]}, {"arches": ["x86_64\n"]}, {"repos": [dict(REPO, name="epel\n")]}):  # fmt: skip
            path.write_text(json.dumps({**self.cfg, **over}))
            with self.subTest(over=over), self.assertRaises(config.ConfigError):
                pm.load_config(str(path))

    def test_a_missing_storage_is_refused(self):
        self.cfg["root"] = str(self.dir / "unmounted/repos")
        with self.assertRaises(pm.CannotRun):
            self.sync("2026-12-01")
        self.assertFalse((self.dir / "unmounted").exists())

    def test_the_config_is_checked(self):
        path = self.dir / "c.json"
        for broken in ({"repos": [dict(REPO, gpgkey="")]}, {"repos": [REPO, REPO]}, {"root": "/"},
                       {"pinned": ["yesterday"]}, {"repos": [dict(REPO, url="ftp://x/")]}, {"keep": 0}):  # fmt: skip
            path.write_text(json.dumps(dict(self.cfg, **broken)))
            with self.assertRaises(config.ConfigError, msg=broken):
                pm.load_config(str(path))
        path.write_text(json.dumps(self.cfg))
        self.assertEqual(pm.load_config(str(path))["keep"], 2)


if __name__ == "__main__":
    unittest.main()
