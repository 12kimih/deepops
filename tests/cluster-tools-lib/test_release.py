"""roles/cluster_tools_lib/files/release.py: the package as one release. The archive is
the same bytes for the same modules (its hash names the release), an unpack is whole or
absent, and a switch replaces the live path in one step and keeps one earlier release.
stale names the services that import the package and run since before its last switch,
and every long-running service of a role that pulls the package in says whether it does.
Temporary directories only."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import tracked  # noqa: E402

release = in_tree.load("roles/cluster_tools_lib/files/release.py")


class Release(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.d = Path(self.dir.name)
        self.src = self.d / "src"
        self.src.mkdir()
        for name, text in (("b.py", "B = 2\n"), ("a.py", "A = 1\n"), ("__init__.py", "")):
            (self.src / name).write_text(text)

    def modules(self):
        return [str(p) for p in self.src.iterdir()]

    def test_the_same_modules_give_the_same_bytes_whatever_their_order_or_times(self):
        first, digest = release.archive(self.modules())
        os.utime(self.src / "a.py", (1, 1))
        again, same = release.archive(list(reversed(self.modules())))
        self.assertEqual((first, digest), (again, same))
        (self.src / "a.py").write_text("A = 3\n")
        self.assertNotEqual(release.archive(self.modules())[1], digest)

    def test_unpack_then_switch_from_a_real_directory_then_between_releases(self):
        lib = self.d / "lib"
        (lib / "cluster_tools").mkdir(parents=True)
        (lib / "cluster_tools" / "old.py").write_text("")
        releases = lib / "releases"
        releases.mkdir()

        def publish():
            data, digest = release.archive(self.modules())
            archive = releases / f"cluster_tools-{digest}.tar.gz"
            archive.write_bytes(data)
            release.unpack(str(archive), str(releases / digest))
            live = lib / "cluster_tools"
            keep = os.path.basename(os.path.dirname(os.readlink(live))) if live.is_symlink() else ""
            release.switch(str(live), str(releases / digest), keep)
            return digest

        first = publish()
        self.assertEqual(os.readlink(lib / "cluster_tools"), str(releases / first / "cluster_tools"))
        self.assertEqual(sorted(p.name for p in (lib / "cluster_tools").iterdir() if p.suffix == ".py"),
                         ["__init__.py", "a.py", "b.py"])  # fmt: skip
        self.assertFalse((lib / "cluster_tools.switching").exists(), "the earlier directory is gone")
        (self.src / "a.py").write_text("A = 4\n")
        second = publish()
        (self.src / "a.py").write_text("A = 5\n")
        third = publish()
        self.assertEqual({p.name for p in releases.iterdir() if p.is_dir()}, {second, third},
                         "the new release and the one before it")  # fmt: skip

    def test_an_archive_with_more_than_the_package_is_refused(self):
        import io
        import tarfile

        bad = self.d / "bad.tar.gz"
        with tarfile.open(bad, "w:gz") as tar:
            info = tarfile.TarInfo("etc/passwd")
            tar.addfile(info, io.BytesIO(b""))
        with self.assertRaises(SystemExit):
            release.unpack(str(bad), str(self.d / "r"))
        self.assertFalse((self.d / "r").exists())


class Stale(unittest.TestCase):
    """A package switched by one play leaves a service that imports it on the old modules
    until something restarts it (the bot, 2026-11-29): every run of the release does."""

    SHOW = (
        "Id=bot.service\nActiveState=active\nActiveEnterTimestamp=@999\n\n"
        "Id=fresh.service\nActiveState=active\nActiveEnterTimestamp=@1001\n\n"
        "Id=down.service\nActiveState=inactive\nActiveEnterTimestamp=\n\n"
        "Id=failed.service\nActiveState=failed\nActiveEnterTimestamp=@10\n"
    )

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.units = d / "units"
        self.units.mkdir()
        for name, extra in (("bot.service", release.CONSUMER + "\n"), ("other.service", ""),
                            ("x.timer", release.CONSUMER + "\n")):  # fmt: skip
            (self.units / name).write_text(f"[Unit]\nDescription=t\n{extra}[Service]\nExecStart=/bin/true\n")
        self.live = d / "live"
        os.symlink(d, self.live)
        os.utime(self.live, (1000, 1000), follow_symlinks=False)

    def test_consumers_are_the_services_that_declare_it(self):
        self.assertEqual(release.consumers([str(self.units), str(self.units / "missing")]), ["bot.service"])

    def test_only_an_active_one_started_before_the_switch_is_stale(self):
        states = release.show_states(self.SHOW)
        self.assertEqual(states["down.service"], ("inactive", None))
        self.assertEqual(release.stale(str(self.live), states), ["bot.service"])
        self.assertEqual(release.stale(str(self.live) + ".none", states), [], "never published: nothing")

    def test_every_long_running_service_of_a_package_role_says_whether_it_imports_it(self):
        """A role that pulls the package in (meta dependency) and runs a service that is no
        oneshot: that service is a consumer and declares it, or it would keep the old package.
        One a restart would harm (the lease on the one-host services) says it keeps it."""
        undeclared = []
        for meta in tracked("roles/*/meta/main.yml"):
            role = meta.parent.parent
            if role.name == "cluster_tools_lib" or "cluster_tools_lib" not in meta.read_text():
                continue
            for unit in tracked(
                f"roles/{role.name}/templates/*.service*", f"roles/{role.name}/files/*.service"
            ):
                text = unit.read_text()
                said = release.CONSUMER in text or "It keeps the module it started with" in text
                if "Type=oneshot" not in text and not said:
                    undeclared.append(str(unit.relative_to(ROOT)))
        self.assertEqual(undeclared, [], f"add {release.CONSUMER} under [Unit]")


if __name__ == "__main__":
    unittest.main()
