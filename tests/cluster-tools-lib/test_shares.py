"""cluster_tools.shares: a path on a file server that is gone is told by the mount table, and
nothing waits for it. On a filesystem that has stopped answering (tests/lib/dead_mount.py),
the tools of this host's own disks leave the share alone and those whose work is on it end at
once, saying which; a backup's other destination still gets its copy."""

import ast
import contextlib
import io
import os
import pwd
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
sys.path[:0] = [str(PACKAGE.parent), str(ROOT / "tests/lib")]
from cluster_tools import (accounts, blockdev, cleanup, container_gc, disk_quota, disk_usage, home_links, move_to_owners, package_mirror, people_renumber,  # noqa: E402
                           path_placement, record_archive, scratch_space, shared_data, shares, slurm_backup, tmpfiles_age)  # fmt: skip
from cluster_tools.exits import CannotRun, NoAnswer  # noqa: E402
import dead_mount  # noqa: E402

SECONDS = 1


def refusal(call):
    """The mount a tool that works on the share names, with the time it took under the bound."""
    began = time.monotonic()
    try:
        with contextlib.redirect_stderr(io.StringIO()) as said:
            call()
    except NoAnswer as e:
        said = io.StringIO(str(e))
    return [said.getvalue(), time.monotonic() - began < SECONDS + 2]


class Dead(unittest.TestCase):
    def on_dead(self, look, **how):
        def call(directory, fds):
            for fd in fds:
                os.close(fd) if not how.get("taken") else None
            os.chdir("/")
            with mock.patch.object(shares, "SECONDS", SECONDS), \
                    mock.patch.object(shares.require, "__kwdefaults__", {"seconds": SECONDS}), \
                    mock.patch.object(shares.answers, "__defaults__", (SECONDS,)):  # fmt: skip
                return look(directory)

        return dead_mount.run(call, seconds=20, **how)

    def test_what_a_path_is_on_is_told_without_it(self):
        def look(directory):
            os.symlink(f"{directory}/home/user1", "/tmp/shares-test-link")
            try:
                there = shares.at("/tmp/shares-test-link/x")
                return [there["place"] == f"{directory}/home/user1/x", there["mount"] == directory, there["network"],
                        shares.own(directory), cleanup.mount_of(f"{directory}/home")[0] == directory,
                        blockdev.whole_disk_of(directory), home_links.local(f"{directory}/home/user1")]  # fmt: skip
            finally:
                os.unlink("/tmp/shares-test-link")

        self.assertEqual(self.on_dead(look), [True, True, True, False, True, None, False])

    def test_it_is_asked_for_a_bounded_time(self):
        for taken in (False, True):  # a child that a signal ends, and one that none does
            with self.subTest(taken=taken):
                said, bounded = self.on_dead(
                    lambda d: refusal(lambda: shares.require("/etc", d)), taken=taken
                )
                self.assertIn("no answer within 1 s", said)
                self.assertTrue(bounded)

    def test_each_tool_on_the_share_ends_at_once(self):
        def look(directory):
            cfg = {"root": f"{directory}/x", "kinds": ["datasets"]}
            quota = {"filesystems": {directory: {}}, "projects": {}, "scan": {}}
            with mock.patch.object(shared_data, "load_config", return_value=cfg), \
                    mock.patch.object(package_mirror, "load_config", return_value=cfg), \
                    mock.patch.object(disk_quota, "load_config", return_value=quota):  # fmt: skip
                return [
                    refusal(lambda: scratch_space.purge(scratch_space.Host(), cfg, 0)),
                    refusal(lambda: shared_data.main(["c", "metrics"])),
                    refusal(lambda: package_mirror.main(["sync"])),
                    refusal(lambda: disk_quota.main(["disk-quota", "c", "metrics"])),
                    refusal(lambda: record_archive.run({"dir": f"{directory}/records", "records": {}})),
                    refusal(
                        lambda: move_to_owners.plan({"source": directory, "home_root": "/tmp", "logins": {}})
                    ),
                    refusal(lambda: people_renumber.places_taken([f"{directory}/run/{{uid}}"], {1000: 2000})),
                    refusal(
                        lambda: slurm_backup.fetch_newest({"path": f"{directory}/b"}, Path("/tmp"), 60, "x")
                    ),
                ]

        got = self.on_dead(look)
        self.assertNotEqual(got, dead_mount.HUNG)
        for said, bounded in got:
            self.assertIn("no answer within 1 s", said)
            self.assertTrue(bounded, said)

    def test_a_link_into_it_is_answered_for_where_it_leads(self):
        def look(directory):
            with tempfile.TemporaryDirectory(dir="/tmp") as here:
                os.symlink(f"{directory}/x", f"{here}/link")
                os.symlink(here, f"{here}/near")
                seen, began = shares.Look(SECONDS), time.monotonic()
                told = [
                    refusal(lambda f=f: f(f"{here}/link/y"))[0]
                    for f in (seen.is_dir, seen.is_file, seen.exists)
                ]
                once = time.monotonic() - began < 2 * SECONDS + 1  # the share is asked once
                there = [
                    seen.is_dir(f"{here}/near"),
                    seen.is_file(f"{here}/near"),
                    seen.exists(f"{here}/none"),
                ]
                return [["no answer" in t for t in told], once, seen.silent(f"{here}/link"), there]

        told, once, silent, there = self.on_dead(look)
        self.assertEqual([told, once, there], [[True] * 3, True, [True, False, False]])
        self.assertTrue(silent)

    def test_what_is_on_a_live_share_is_told_by_a_child(self):
        with tempfile.TemporaryDirectory() as here:
            Path(here, "f").touch()
            table = f"20 1 8:1 / / rw - xfs /dev/a rw\n40 20 0:50 / {here} rw - nfs4 s:/x rw\n"
            seen = shares.Look(text=table)
            self.assertEqual(
                [
                    seen.is_dir(here),
                    seen.is_file(f"{here}/f"),
                    seen.is_dir(f"{here}/f"),
                    seen.exists(f"{here}/no"),
                ],
                [True, True, False, False],
            )

    def test_a_walk_passes_over_it_unasked(self):
        def look(directory):
            top, name = os.path.split(directory)

            class Here(cleanup.Disk):
                """TOP with the share's mount point as its one entry."""

                @staticmethod
                def scandir(path):
                    with cleanup.scandir(path) as entries:
                        return iter([e for e in entries if e.name == name])

            rule = tmpfiles_age.Rule(top, 1, False, "m", "m")
            renumbered = people_renumber.Walk("8:1", top, {}.get, {}.get, 1)
            with mock.patch.object(cleanup, "names", return_value=[name]):
                renumbered.directory(top)
                return [
                    list(cleanup.walk(Here, top, os.lstat(top).st_dev, (), [100])),
                    tmpfiles_age.oldest(rule),
                    renumbered.counts["seen"],
                ]

        self.assertEqual(self.on_dead(look), [[], None, 0])

    def test_the_ages_below_it_name_it(self):
        """A rule of tmpfiles.d whose own path is there, by its name, a link or a pattern."""

        def look(directory):
            link = "/tmp/shares-test-ages"
            os.symlink(f"{directory}/home", link)
            try:
                return [
                    refusal(lambda: tmpfiles_age.oldest(tmpfiles_age.Rule(path, 1, False, "m", "m")))
                    for path in (directory, f"{directory}/*", link, "/tmp/shares-test-age[s]")
                ]
            finally:
                os.unlink(link)

        found = self.on_dead(look)
        self.assertEqual(
            [["no answer within 1 s" in said, bounded] for said, bounded in found], [[True, True]] * 4
        )

    def test_a_scan_passes_over_links_into_it(self):
        def look(directory):
            with tempfile.TemporaryDirectory(dir="/tmp") as here:
                os.mkdir(f"{here}/u-2000")
                os.symlink(directory, f"{here}/u-2001")
                return [
                    [os.path.basename(p) for p in disk_quota.Host().glob(f"{here}/*")],
                    container_gc.stores_found(here, re.compile(r"u-(\d+)"), 3000),
                ]

        self.assertEqual(self.on_dead(look), [["u-2000"], []])

    @staticmethod
    def people_with(home, root, call):
        """CALL with one account whose home is HOME, and homes looked for in ROOT."""
        far = pwd.struct_passwd(("far", "x", 5000, 5000, "", home, "/bin/sh"))
        with mock.patch.object(accounts, "service_uids", return_value=set()), \
                mock.patch.object(accounts.pwd, "getpwall", return_value=[far]), \
                mock.patch.object(accounts, "HOME_ROOT", root):  # fmt: skip
            return call()

    def homes_there(self, directory, call):
        """CALL with a listed home on the share, then with HOME_ROOT itself there."""
        return [
            self.people_with(f"{directory}/home/far", "/nowhere", call),
            self.people_with("/tmp/shares-none/far", directory, call),
        ]

    def test_people_says_which_share_is_silent(self):
        # Never the people it can see: who is not among them would pass for gone.
        def look(directory):
            said = self.homes_there(directory, lambda: refusal(lambda: accounts.people(1000, 60000)))
            return [[f"{directory}: no answer" in words, bounded] for words, bounded in said]

        self.assertEqual(self.on_dead(look), [[True, True]] * 2)

    def test_home_links_ends_naming_it(self):
        def look(directory):
            with tempfile.TemporaryDirectory(dir="/tmp") as root:
                cfg = {"root": root, "entries": [".cache"], "textfile": f"{root}/x.prom"}
                said = []
                for act in (lambda: home_links.plan(cfg), lambda: home_links.run(cfg, lock=f"{root}/lock")):
                    said += self.homes_there(directory, lambda act=act: refusal(act))
            return [[f"{directory}: no answer" in words, bounded] for words, bounded in said]

        self.assertEqual(self.on_dead(look), [[True, True]] * 4)

    def test_a_home_of_this_hosts_disk_below_a_live_share_is_seen(self):
        with tempfile.TemporaryDirectory() as homes:
            os.mkdir(f"{homes}/near")
            near = pwd.struct_passwd(("near", "x", 5001, 5001, "", f"{homes}/near", "/bin/sh"))
            on_share = {"place": homes, "mount": homes, "fstype": "nfs4", "network": True}
            with mock.patch.object(accounts.pwd, "getpwnam", return_value=near), \
                    mock.patch.object(shares, "at", return_value=on_share), \
                    mock.patch.object(path_placement, "silent", return_value=[]):  # fmt: skip
                seen = self.people_with("/nowhere/far", homes, lambda: accounts.people(1000, 60000))
        self.assertEqual([e.pw_name for e in seen], ["far", "near"])

    def test_home_links_with_its_root_there_ends_at_once(self):
        def look(directory):
            out = []
            for act in (home_links.run, home_links.plan):
                try:
                    act({"root": directory, "entries": [".cache"]})
                except CannotRun as e:
                    out.append(str(e).endswith("not a directory on a local filesystem"))
            return out

        self.assertEqual(self.on_dead(look), [True, True])

    def test_a_backup_whose_source_is_gone_says_so(self):
        """Asked after the first lstat of the state directory, it was not asked at all."""
        for source in ("state_dir", "dirs", "munge_key"):

            def look(directory, source=source):
                there = f"{directory}/home/user1"
                with tempfile.TemporaryDirectory() as tmp:
                    (Path(tmp) / "state").mkdir()
                    cfg = {"database": "", "state_dir": f"{tmp}/state"}
                    cfg[source] = [there] if source == "dirs" else there
                    return refusal(lambda: slurm_backup.build(cfg, Path(tmp), 60)) + [directory]

            with self.subTest(source):
                self.assertNotEqual(got := self.on_dead(look), dead_mount.HUNG)
                said, bounded, directory = got
                self.assertIn(f"{directory}: no answer within", said)
                self.assertTrue(bounded, said)

    def test_the_backups_other_destination_gets_its_copy(self):
        def look(directory):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "state").mkdir()
                good = Path(tmp) / "good"
                me = pwd.getpwuid(os.getuid()).pw_name
                cfg = {"destinations": [{"path": f"{directory}/slurm", "owner": me}, {"path": str(good), "owner": me}],
                       "database": "", "state_dir": f"{tmp}/state", "work_dir": f"{tmp}/work", "textfile_dir": tmp, "textfile": "b.prom",
                       "metrics_file": f"{tmp}/kept.prom", "weekly_day": 7, "step_timeout": 60}  # fmt: skip
                fstab = Path(tmp) / "fstab"
                fstab.write_text(f"server:/x {directory} nfs4 defaults 0 0\n")
                with mock.patch.object(slurm_backup.mounted, "__defaults__", (fstab, None)), \
                        mock.patch.object(slurm_backup, "run_as", as_self), \
                        contextlib.redirect_stderr(io.StringIO()) as said:  # fmt: skip
                    status = slurm_backup.backup(cfg)
                return [
                    status,
                    "no answer within" in said.getvalue(),
                    len(list(good.glob("*/daily/*/SHA256SUMS"))),
                ]

        self.assertEqual(self.on_dead(look), [1, True, 1])

    def test_the_other_stores_are_cleaned(self):
        def look(directory):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = {"stores": [{"name": n, "busy": [], "config": "c"} for n in ("dead", "here")], "unused_days": 1,
                       "max_used_percent": 90}  # fmt: skip
                parents = {"dead": directory, "here": tmp}
                with mock.patch.object(container_gc, "store_template", lambda s: parents[s["name"]] + "/user-$(id -u)"), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):  # fmt: skip
                    lines, ok = container_gc.run(cfg)
                return [ok, sorted({"here" in line for line in lines if "clock_known{" in line})]

        self.assertEqual(self.on_dead(look), [False, [True]])

    def test_a_person_is_told(self):
        said = self.on_dead(lambda d: disk_usage.scratch("ann", {"scratch": {"root": d}}, 5, 0).strip())
        self.assertIn("does not answer now", said)


def as_self(owner, argv, timeout, **kwargs):
    return subprocess.run(argv, check=True, timeout=timeout, **kwargs)


class Alive(unittest.TestCase):
    def test_this_hosts_own_disk_is_asked_nothing(self):
        with mock.patch.object(
            path_placement.subprocess, "Popen", side_effect=AssertionError("it was asked")
        ):
            shares.require("/etc", "/proc/self")
            self.assertTrue(shares.answers("/etc"))
        self.assertTrue(shares.own("/etc"))

    def test_the_device_is_what_a_stat_gives(self):
        for path in ("/", "/proc", "/dev/shm"):
            self.assertEqual(blockdev.device_number(path), os.stat(path).st_dev)
        with self.assertRaises(FileNotFoundError):
            blockdev.device_number("/not/there")


# Each module of the package that resolves a path or asks for its mount itself, and why no
# share can hold it there. Any other goes through shares.
LOOKS = {
    "__init__": "the package's own directory",
    "blockdev": "sysfs",
    "maintenance_window": "a rehearsal's own directory, made for it on this host's disk",
    "power_policy": "sysfs",
    "slurm_backup": "a source that has been asked for its answer (build)",
}


LISTS = {"listdir", "scandir", "iterdir", "walk", "fwalk", "glob", "rglob"}
HOMES = re.compile(r"HOME_ROOT|home_root|pw_dir|['\"]/home\b")
# The settings that hand a program a place a site may mount from another host.
PLACES = {"root", "home_root", "source", "destinations", "dir", "stores", "filesystems", "scan", "records",
          "uid_dirs", "paths", "mounts", "disk_mounts", "io_mounts", "works", "raw_dir"}  # fmt: skip
# Given one and asking none of its own, with why.
OWN_PLACES = {
    "home_links": "goes on only where its root and a home are on this host's own disk (local, by the mount table)",
    "ldap_backup": "slurm_backup's deliver and fetch_newest, which ask each destination (mounted)",
    "maintenance_window": "each work's own program asks",
    "private_dirs": "/tmp and /var/tmp, whose instances pam_namespace makes on this host",
    "energy_ledger": "its own state, /var/lib",
    "gpu_diag_idle": "its own state, /var/lib",
    "status_mail": "its own state, /var/lib; the mounts are labels in Prometheus",
    "host_drift": "the host's own component record",
    "usage_report": "labels in Prometheus, no path of this host",
    "fs_usage": "types, by the mount table",
    "login_load": "types, by the mount table",
    "nfsd_usage": "by the mount table",
    "io_usage": "by the mount table (blockdev)",
}

# The looks a program given a place makes by itself, with why none can wait.
BARE = {
    "package_mirror": (
        "below its root, asked first; nobody but root and the mirror's tools writes there",
        ["final.exists()", "where.is_dir()", "p.is_dir()", "tmp.exists()", "os.path.isdir(tree)", "base.is_dir()", "target.stat()",
         "os.path.isfile(os.path.join(dest, METADATA, 'repomd.xml'))"],
    ),
    "people_renumber": ("/etc/passwd and its like", ["os.path.exists(path)", "os.path.exists(src)", "os.stat(path)"]),
    "record_archive": (
        "below the root and the record's path, each asked first; the walk gives regular files alone",
        ["copy.exists()", "copy.stat()", "file.stat()", "meta.exists()", "source.exists()", "source.stat()"],
    ),
    "shared_data": (
        "below its root, asked first; of an entry, no link (islink before)",
        ["os.path.isdir(where)", "os.path.exists(kept)", "os.path.exists(manifest_of(cfg, e['kind'], e['name']))"],
    ),
    "slurm_backup": (
        "its own workspace and textfile; the sources and the munge key are asked for first",
        ["kept.exists()", "left.is_dir()", "(files / name).exists()", "(staging / f).stat()", "Path(d).is_dir()",
         "Path(cfg['munge_key']).exists()"],
    ),
}  # fmt: skip


class OneWay(unittest.TestCase):
    def test_homes_are_listed_in_one_place(self):
        """accounts.people() asks the share homes are on, and says so where it is silent."""
        found = []
        for path, node in self.calls(PACKAGE, ROOT / "roles/cluster_bot/files/cluster_bot"):
            said = ast.unparse(node)
            if node.func.attr == "getpwall" or (node.func.attr in LISTS and HOMES.search(said)):
                found.append(f"{path.stem}: {said}")
        self.assertEqual(found, ["accounts: pwd.getpwall()"], "accounts.people()")

    def test_a_program_given_a_place_asks_before_it_looks(self):
        given, unasked = set(), []
        for path in sorted(PACKAGE.glob("*.py")):
            text, keys = path.read_text(), self.keys(path)
            if not keys & PLACES:
                continue
            given.add(path.stem)
            if not re.search(r"\bshares\.(require|answers|own)\(", text):
                unasked.append(path.stem)
        self.assertGreater(len(given), 10, "the scan has lost its way")
        self.assertEqual(
            sorted(set(unasked) ^ set(OWN_PLACES)), [], "shares.require(place) first, or why in OWN_PLACES"
        )

    def test_a_given_place_is_looked_at_through_the_question(self):
        """isdir, isfile, exists and stat follow a link, also one into a share that is gone;
        shares.is_dir, exists and Look answer for where it leads."""
        found = {}
        for path in sorted(PACKAGE.glob("*.py")):
            if path.stem in OWN_PLACES or not self.keys(path) & PLACES:
                continue
            for _, node in self.calls_in(path):
                said = ast.unparse(node)
                if (
                    node.func.attr
                    in ("isdir", "isfile", "exists", "is_dir", "is_file", "stat", "getsize", "getmtime")
                    and "follow_symlinks=False" not in said
                    and not re.match(r"(shares|look|host|self|at|staged)\.", said)
                ):
                    found.setdefault(path.stem, set()).add(said)
        new = {m: sorted(said - set(BARE.get(m, ("", []))[1])) for m, said in found.items()}
        self.assertEqual({m: said for m, said in new.items() if said}, {}, "shares.is_dir, or why in BARE")

    @staticmethod
    def keys(path):
        """The settings the program PATH declares (CONFIG_KEYS, CONFIG_OPTIONAL)."""
        out = set()
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                if "CONFIG_" in ast.unparse(node.targets[0]):
                    out |= {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
        return out

    @staticmethod
    def calls_in(path):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                yield path, node

    def calls(self, *directories):
        for path in sorted(p for d in directories for p in d.rglob("*.py")):
            yield from self.calls_in(path)

    def test_no_module_resolves_a_path_by_looking_at_it(self):
        found = {}
        for path in sorted(PACKAGE.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute) and node.attr in (
                    "realpath",
                    "ismount",
                    "resolve",
                    "samefile",
                ):
                    if (
                        node.attr != "resolve"
                        or not isinstance(node.value, ast.Name)
                        or node.value.id != "self"
                    ):
                        found.setdefault(path.stem, []).append(node.lineno)
        self.assertEqual({m: n for m, n in found.items() if m not in LOOKS}, {}, "shares.lands or shares.at")
        self.assertEqual(set(LOOKS) - set(found), set(), "no longer needed")


if __name__ == "__main__":
    unittest.main()
