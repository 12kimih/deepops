"""cluster_tools.home_links (roles/home_links), run from the package as roles/cluster_tools_lib
ships it. The moves run SCRIPT as the test's own user: setpriv needs root to set groups."""

import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import sandbox_path  # noqa: E402
import site_facts  # noqa: E402

LIB = ROOT / "roles/cluster_tools_lib"
SHARED = [p.replace("{{ role_path }}/../../", "") for p in
          yaml.safe_load((LIB / "vars/main.yml").read_text())["_cluster_tools_lib_shared_modules"]]  # fmt: skip

PACKAGE = Path(tempfile.mkdtemp())
(PACKAGE / "cluster_tools").mkdir()
for source in sorted((LIB / "files/cluster_tools").glob("*.py")) + [ROOT / p for p in SHARED]:
    shutil.copy(source, PACKAGE / "cluster_tools" / source.name)
for name in [m for m in sys.modules if m == "cluster_tools" or m.startswith("cluster_tools.")]:
    del sys.modules[name]
sys.path.insert(0, str(PACKAGE))
hl = importlib.import_module("cluster_tools.home_links")
sys.path.remove(str(PACKAGE))

UID, GID = os.getuid(), os.getgid()


def tearDownModule():
    shutil.rmtree(PACKAGE)


def as_self(uid, gid, action, src, dst):
    subprocess.run(
        ["/bin/sh", "-c", hl.SCRIPT, "home-links", src, dst, action], check=True, capture_output=True
    )


def setUpModule():
    site_facts.given(service_uids=[])


class HomeLinks(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home/alice"
        self.home.mkdir(parents=True)
        self.root = self.tmp / "data"
        self.root.mkdir()
        self.cfg = {
            "root": str(self.root),
            "entries": [".cache", ".local"],
            "textfile": str(self.tmp / "t.prom"),
        }
        self.accounts = [("alice", UID, GID, str(self.home))]
        self.real = hl.as_person
        hl.as_person = as_self
        self.addCleanup(setattr, hl, "as_person", self.real)
        self.addCleanup(shutil.rmtree, self.tmp)

    def put(self, rel, text="x"):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def apply(self, plan_only=False, proc_root=None):
        out = io.StringIO()
        proc_root = proc_root or self.tmp / "proc"
        proc_root.mkdir(exist_ok=True)
        counts = hl.apply(self.cfg, plan_only, self.accounts, str(proc_root), out)
        return counts, out.getvalue()

    def link(self, entry):
        return os.readlink(self.home / entry)

    def test_a_missing_entry_is_made_and_a_directory_moved(self):
        self.put("home/alice/.local/bin/tool", "#!/bin/sh\n")
        (self.home / ".local/bin/tool").chmod(0o755)
        counts, out = self.apply()
        self.assertEqual((counts["made"], counts["moved"]), (1, 1), out)
        for entry in (".cache", ".local"):
            self.assertEqual(self.link(entry), str(self.root / "alice" / entry))
        moved = self.root / "alice/.local/bin/tool"
        self.assertEqual((moved.read_text(), moved.stat().st_mode & 0o777), ("#!/bin/sh\n", 0o755))
        self.assertEqual(oct((self.root / "alice").stat().st_mode & 0o777), "0o700")
        self.assertFalse(list(self.home.glob("*" + hl.OLD)) + list(self.root.glob("alice/*" + hl.NEW)))
        # converged: a second run finds every entry linked and says nothing
        self.assertEqual(self.apply(), (dict.fromkeys(hl.STATES, 0) | {"linked": 2}, ""))

    def test_a_link_reaching_the_place_another_way_is_linked(self):
        (self.root / "alice/.cache").mkdir(parents=True)
        (self.tmp / "alias").symlink_to(self.root / "alice")
        (self.home / ".cache").symlink_to(self.tmp / "alias/.cache/")
        (self.root / "alice/.local").mkdir()
        (self.home / ".local").symlink_to(self.root / "alice/.local")
        self.assertEqual(self.apply()[0]["linked"], 2)

    def test_a_link_to_the_place_whose_directory_is_gone_gets_it_back(self):
        (self.home / ".cache").symlink_to(self.root / "alice/.cache")
        self.cfg["entries"] = [".cache"]
        self.assertEqual(self.apply()[0]["made"], 1)
        self.assertTrue((self.root / "alice/.cache").is_dir())

    def test_a_directory_in_use_waits(self):
        held = self.put("home/alice/.local/share/db.sqlite")
        proc = self.tmp / "proc"
        (proc / "4242/fd").mkdir(parents=True)
        (proc / "4242/fd/3").symlink_to(held)
        self.cfg["entries"] = [".local"]
        counts, out = self.apply(proc_root=proc)
        self.assertEqual(counts["waiting"], 1)
        self.assertIn("used by [4242]", out)
        self.assertTrue((self.home / ".local").is_dir() and not (self.home / ".local").is_symlink())

    def test_open_paths_reads_directories_open_files_and_maps(self):
        proc = self.tmp / "proc"
        (proc / "7/fd").mkdir(parents=True)
        (proc / "7/cwd").symlink_to("/home/alice/.local/x")
        (proc / "7/fd/0").symlink_to("/dev/null")
        (proc / "7/maps").write_text(
            "7f00-7f01 r-xp 00000000 103:02 11 /home/alice/.local/lib/a.so (deleted)\n"
            "7f01-7f02 rw-p 00000000 00:00 0 \n"
            "7f02-7f03 rw-p 00000000 00:00 0 [heap]\n"
        )
        (proc / "self").mkdir()
        holds = hl.open_paths(str(proc))
        self.assertIn((7, "/home/alice/.local/lib/a.so"), holds)
        self.assertEqual(hl.users("/home/alice/.local", holds), [7])
        self.assertEqual(hl.users("/home/alice/.loc", holds), [])

    def container(self, *binds):
        """A /proc of this host (a home on its own disk) and of process 9, a container's:
        BINDS are its own mounts, (directory of the home's disk, where it is bound)."""
        proc = self.tmp / "proc"
        for pid, space, table in (
            ("self", 1, [("/", "/"), ("/", "/home")]),
            ("9", 2, [("/", "/"), *binds]),
        ):
            (proc / pid / "ns").mkdir(parents=True)
            (proc / pid / "ns/mnt").symlink_to(f"mnt:[{space}]")
            device = {"/": "0:77" if pid == "9" else "259:2"}
            (proc / pid / "mountinfo").write_text("".join(
                f"{n} 1 {device.get(point, '259:3')} {root} {point} rw - ext4 /dev/x rw\n"
                for n, (root, point) in enumerate(table)))  # fmt: skip
        (proc / "9/fd").mkdir()
        return proc

    def test_a_containers_use_is_seen_by_the_names_it_has_here(self):
        # A home bound to another place: its open file is /work/... to the container and to
        # /proc, so the directory was moved under it and what it wrote after that removed.
        proc = self.container(("/alice", "/work"))
        (proc / "9/cwd").symlink_to("/work")
        self.assertEqual(hl.users("/home/alice/.cache", hl.open_paths(str(proc))), [])
        (proc / "9/fd/3").symlink_to("/work/.cache/hub/model.incomplete")
        holds = hl.open_paths(str(proc))
        self.assertEqual(hl.users("/home/alice/.cache", holds), [9])
        self.assertEqual(hl.users("/home/alice/.local", holds), [])

    def test_a_directory_bound_into_a_container_is_in_use(self):
        proc = self.container(("/alice/.cache", "/root/.cache"))
        (proc / "9/cwd").symlink_to("/")
        self.assertEqual(hl.users("/home/alice/.cache", hl.open_paths(str(proc))), [9])

    def test_a_containers_own_file_of_the_same_name_is_not_the_homes(self):
        proc = self.container()
        (proc / "9/fd/3").symlink_to("/home/alice/.cache/x")
        self.assertEqual(hl.users("/home/alice/.cache", hl.open_paths(str(proc))), [])

    def test_what_a_person_must_judge_is_left(self):
        (self.tmp / "elsewhere").mkdir()
        (self.home / ".local").symlink_to(self.tmp / "elsewhere")
        self.put("home/alice/.cache", "a file")
        counts, out = self.apply()
        self.assertEqual(counts["conflict"], 2, out)
        self.assertIn(f"a link to {self.tmp / 'elsewhere'}", out)
        self.assertIn("not a directory", out)

    def test_a_directory_moved_onto_an_earlier_copy_keeps_the_newer_of_each(self):
        old = self.put("data/alice/.cache/both", "earlier copy")
        os.utime(old, (1000, 1000))
        self.put("data/alice/.cache/only-there", "kept")
        self.put("home/alice/.cache/both", "in use now")
        self.put("home/alice/.cache/only-here", "moved")
        self.cfg["entries"] = [".cache"]
        counts, out = self.apply()
        self.assertEqual(counts["moved"], 1, out)
        dst = self.root / "alice/.cache"
        self.assertEqual(
            {p.name: p.read_text() for p in dst.iterdir()},
            {"both": "in use now", "only-there": "kept", "only-here": "moved"},
        )

    def test_a_personal_directory_not_the_person_s_is_a_conflict(self):
        (self.root / "alice").mkdir()
        self.accounts = [("alice", UID + 1, GID, str(self.home))]
        counts, out = self.apply()
        self.assertEqual(counts["conflict"], 2)
        self.assertIn("is not alice's own directory", out)

    def test_no_room_keeps_the_reserve(self):
        self.put("home/alice/.local/x")
        self.cfg.update(entries=[".local"], reserve=1.0)
        self.assertEqual(self.apply()[0]["no_room"], 1)

    def test_a_move_cut_short_is_finished(self):
        # copied and renamed into place, the entry renamed aside, then stopped
        self.put("data/alice/.local/a", "copied")
        self.put("home/alice/.local" + hl.OLD + "/a", "copied")
        self.put("home/alice/.local" + hl.OLD + "/b", "written meanwhile")
        (self.root / "alice").chmod(0o700)
        self.cfg["entries"] = [".local"]
        counts, out = self.apply()
        self.assertEqual(counts["moved"], 1, out)
        self.assertEqual(self.link(".local"), str(self.root / "alice/.local"))
        self.assertEqual((self.root / "alice/.local/b").read_text(), "written meanwhile")
        self.assertFalse((self.home / (".local" + hl.OLD)).exists())

    def test_a_move_killed_at_any_step_loses_nothing(self):
        # Each command of the script in turn is the one it dies in, a removal half done.
        shims = self.tmp / "shims"
        shims.mkdir()
        for tool in ("cp", "mv", "rm", "ln"):
            real = sandbox_path.system(tool)
            half = f'for last; do :; done; {real} -f -- "$last/a" "$last/only-there"' if tool == "rm" else ":"
            (shims / tool).write_text(f"""#!/bin/sh
n=$(($(cat "$COUNT") + 1))
echo $n > "$COUNT"
if [ $n -eq "$AT" ]; then
  {half}
  kill -KILL $PPID
  exit 1
fi
exec {real} "$@"
""")
            (shims / tool).chmod(0o755)
        want = {"a": "here", "only-there": "kept", "only-here": "moved", "z": "kept too"}
        killed = steps = 0
        for at in range(1, 20):
            base = self.tmp / f"n{at}"
            src, dst, count = base / "home/.cache", base / "data/.cache", base / "count"
            src.mkdir(parents=True)
            dst.mkdir(parents=True)
            for name, text in (("a", "there"), ("only-there", "kept"), ("z", "kept too")):
                (dst / name).write_text(text)
                os.utime(dst / name, (1000, 1000))
            (src / "a").write_text("here")
            (src / "only-here").write_text("moved")
            count.write_text("0")
            env = {"PATH": f"{shims}:{os.environ['PATH']}", "COUNT": str(count), "AT": str(at)}
            argv = ["/bin/sh", "-c", hl.SCRIPT, "home-links", str(src), str(dst), "move"]
            killed = subprocess.run(argv, env=env, capture_output=True).returncode != 0
            steps += killed
            if killed:
                subprocess.run(argv, check=True, capture_output=True)
            with self.subTest(at=at):
                self.assertEqual({p.name: p.read_text() for p in dst.iterdir()}, want)
                left = [p.name for p in (*src.parent.iterdir(), *dst.parent.iterdir())]
                self.assertEqual(left, [".cache", ".cache"])
        self.assertFalse(killed, "the last round ran to its end: every step was tried")
        self.assertGreater(steps, 7)

    def test_a_plan_changes_nothing(self):
        self.put("home/alice/.local/x")
        counts, out = self.apply(plan_only=True)
        self.assertEqual((counts["made"], counts["moved"]), (1, 1))
        self.assertFalse((self.home / ".cache").exists() or (self.root / "alice").exists())
        self.assertTrue((self.home / ".local").is_dir() and not (self.home / ".local").is_symlink())

    def test_a_failed_move_is_reported_and_the_entry_kept(self):
        def fail(uid, gid, action, src, dst):
            raise hl.proc.CalledProcessError(1, ["sh"], "", "cp: cannot open 'x': Permission denied")

        hl.as_person = fail
        self.put("home/alice/.local/x")
        self.cfg["entries"] = [".local"]
        counts, out = self.apply()
        self.assertEqual(counts["conflict"], 1)
        self.assertIn("Permission denied", out)
        self.assertTrue((self.home / ".local/x").exists())

    def test_a_home_on_a_network_filesystem_is_not_this_host_s(self):
        mounts = (
            "22 1 259:2 / / rw,relatime - ext4 /dev/nvme0n1p2 rw\n"
            "90 22 0:51 / /home rw,relatime - nfs4 server:/home rw\n"
        )
        self.assertFalse(hl.local("/home/alice", mounts))
        self.assertTrue(hl.local("/media/ssd/alice", mounts))

    def test_the_metrics_name_every_state(self):
        text = hl.metrics(dict.fromkeys(hl.STATES, 0) | {"moved": 2}, 100)
        self.assertIn('home_links_entries{state="moved"} 2', text)
        self.assertEqual(text.count("home_links_entries{"), len(hl.STATES))

    def test_the_config_takes_names_in_a_home_only(self):
        for entries in ([".cache", ".cache"], ["a/b"], [".."], [""]):
            path = self.put("cfg.json", json.dumps(self.cfg | {"entries": entries}))
            with self.assertRaises(hl.config.ConfigError):
                hl.load_config(str(path))
        path = self.put("cfg.json", json.dumps(self.cfg | {"root": "data"}))
        with self.assertRaises(hl.config.ConfigError):
            hl.load_config(str(path))
        self.assertEqual(
            hl.load_config(str(self.put("cfg.json", json.dumps(self.cfg))))["entries"], [".cache", ".local"]
        )

    def test_people_are_the_accounts_in_the_uid_range_with_a_home(self):
        found = hl.people(UID, UID)
        self.assertTrue(all(uid == UID for _, uid, _, _ in found))


if __name__ == "__main__":
    unittest.main()
