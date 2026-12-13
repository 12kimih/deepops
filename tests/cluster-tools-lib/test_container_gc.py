"""cluster_tools.container_gc against temporary stores and a fake /proc.

Each store's path comes from the tool's own configuration; a store is removed when its
user left, when it went unused, or oldest-first while the disk is too full, and never
while its user runs one of the store's programs.
"""

import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import jinja2
import yaml
from ansible.plugins.filter.core import FilterModule as CoreFilters

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
from cluster_tools import container_gc as gc  # noqa: E402
from cluster_tools import prom  # noqa: E402

_spec = importlib.util.spec_from_file_location("people_filter", ROOT / "plugins/filter/people.py")
people_filter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(people_filter)
VARS = ROOT / "roles/container_storage_gc/vars/main.yml"

ME = os.getuid()
DAY = 86400


class Paths(unittest.TestCase):
    def test_enroots_first_setting_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp, "enroot.conf")
            conf.write_text("#ENROOT_CACHE_PATH ${XDG_CACHE_HOME}/enroot\n")
            Path(tmp, "enroot.conf.d").mkdir()
            Path(tmp, "enroot.conf.d", "10-a.conf").write_text("ENROOT_CACHE_PATH /a/user-$(id -u)\n")
            Path(tmp, "enroot.conf.d", "90-b.conf").write_text("ENROOT_CACHE_PATH /b/user-$(id -u)\n")
            self.assertEqual(gc.enroot_value(conf, "ENROOT_CACHE_PATH"), "/a/user-$(id -u)")
            # Hand-set in enroot.conf itself: read first. An empty value sets nothing.
            conf.write_text("ENROOT_CACHE_PATH\nENROOT_CACHE_PATH = /c \nENROOT_CACHE_PATH /d\n")
            self.assertEqual(gc.enroot_value(conf, "ENROOT_CACHE_PATH"), "/c")

    def test_the_reader_is_enroots(self):
        """The same files through enroot 4.2.1's own loop (config::load, config::export)."""
        loop = (
            'for f in "$1" "$1".d/*.conf; do while IFS=$\' \\t=\' read -r key value; do'
            ' if [[ "$key" =~ ^ENROOT_[[:upper:]_]+$ ]]; then export "$key=${!key:-$(eval echo "$value")}"; fi;'
            ' done < "$f"; done; echo "${ENROOT_CACHE_PATH-}"'
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("ENROOT_")}
        for first, second in (
            ("ENROOT_CACHE_PATH /a\n", "ENROOT_CACHE_PATH /b\n"), ("", "ENROOT_CACHE_PATH=/b\n"),
            ("ENROOT_CACHE_PATH\n", "\t ENROOT_CACHE_PATH\t=\t/b \n"), ("ENROOT_CACHE_PATH /a", "ENROOT_CACHE_PATH /b\n"),
            ("#ENROOT_CACHE_PATH /a\n", "# ENROOT_CACHE_PATH /c\nENROOT_CACHE_PATH /b\nENROOT_CACHE_PATH /d\n"),
        ):  # fmt: skip
            with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as tmp:
                conf = Path(tmp, "enroot.conf")
                conf.write_text(first)
                Path(tmp, "enroot.conf.d").mkdir()
                Path(tmp, "enroot.conf.d", "90-a.conf").write_text(second)
                own = subprocess.run(["bash", "-c", loop, "_", str(conf)], env=env, capture_output=True, text=True,
                                     check=True, timeout=bounds.CHILD)  # fmt: skip
                self.assertEqual(gc.enroot_value(conf, "ENROOT_CACHE_PATH"), own.stdout.strip())

    def test_podman_reads_the_storage_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp, "storage.conf")
            conf.write_text('[storage]\ndriver = "overlay"\nrootless_storage_path = "/s/$UID"  # x\n')
            self.assertEqual(gc.podman_value(conf), "/s/$UID")

    def test_pattern_takes_only_a_uid_in_the_last_component(self):
        parent, regex = gc.pattern("/var/lib/enroot-cache/user-$(id -u)")
        self.assertEqual(parent, "/var/lib/enroot-cache")
        self.assertEqual(regex.match("user-1001").group(1), "1001")
        self.assertIsNone(regex.match("user-1001x"))
        self.assertIsNone(gc.pattern("/home/$USER/cache/$UID"))
        self.assertIsNone(gc.pattern("${HOME}/.cache/enroot"))
        self.assertIsNone(gc.pattern("/var/lib/$UID/storage"))
        self.assertIsNone(gc.pattern(None))


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # A month on: a file's change time (when the test made it) counts as a use too
        # (cluster_tools.cleanup), so the stores are aged from then.
        self.now = time.time() + 30 * DAY
        self.root = Path(self.tmp.name)
        self.stores = self.root / "stores"
        self.stores.mkdir()
        conf = self.root / "storage.conf"
        conf.write_text(f'[storage]\nrootless_storage_path = "{self.stores}/$UID"\n')
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.cfg = {
            "unused_days": 14,
            "max_used_percent": 100,
            "uid_min": 0,
            "stores": [{"name": "podman", "kind": "podman", "config": str(conf),
                        "busy": ["podman", "conmon"]}],
        }  # fmt: skip

    def tearDown(self):
        self.tmp.cleanup()

    def store(self, age_days):
        path = self.stores / str(ME)
        (path / "overlay").mkdir(parents=True)
        (path / "storage.lock").write_text("")
        old = self.now - age_days * DAY
        for p in (path / "overlay", path / "storage.lock", path):
            os.utime(p, (old, old))
        return path

    def running(self, name, argv=None, pid="4242"):
        d = self.proc / pid
        d.mkdir()
        (d / "status").write_text(f"Name:\t{name}\nUid:\t{ME}\t{ME}\t{ME}\t{ME}\n")
        if argv is not None:
            (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))

    def metrics(self, lines):
        return prom.parse("".join(line + "\n" for line in lines))

    def test_a_recent_store_stays(self):
        path = self.store(2)
        lines, ok = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue(ok and path.exists() and (path / "storage.lock").exists())
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_removed", store="podman", reason="unused")],
            "0",
        )

    def test_an_unused_store_is_emptied_and_its_directory_never_goes(self):
        """A config from before enroot's parent was closed said not to make the directory
        again: the cleanup took it, and Pyxis's epilog drained four nodes. No setting
        decides it now, and the directory is the same one throughout."""
        self.cfg["stores"][0]["recreate"] = False  # what such a config still says
        path = self.store(20)
        path.chmod(0o700)
        before = path.stat()
        lines, ok = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue(ok)
        self.assertEqual(list(path.iterdir()), [])
        after = path.stat()
        self.assertEqual((after.st_ino, after.st_uid, after.st_mode), (before.st_ino, ME, before.st_mode))
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_removed", store="podman", reason="unused")],
            "1",
        )
        self.assertEqual([p.name for p in self.stores.iterdir()], [str(ME)])  # no trash left

    def test_an_empty_directory_is_no_store_to_remove(self):
        path = self.stores / str(ME)
        path.mkdir()
        os.utime(path, (1, 1))
        self.cfg["max_used_percent"] = 0
        lines, ok = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue(ok and path.exists())
        got = self.metrics(lines)
        for reason in ("unused", "full"):
            self.assertEqual(
                got[prom.key("container_storage_gc_removed", store="podman", reason=reason)], "0"
            )

    def test_a_link_put_in_a_stores_place_is_not_followed(self):
        other, trash = self.root / "other", self.root / "trash"
        other.mkdir()
        trash.mkdir()
        (other / "keep").write_text("")
        os.symlink(other, self.stores / str(ME))
        with self.assertRaises(OSError):
            gc.empty(str(self.stores / str(ME)), ME, str(trash))
        with self.assertRaises(OSError):
            gc.empty(str(other), ME + 1, str(trash))
        self.assertTrue((other / "keep").exists())

    def test_a_store_only_read_is_in_use(self):
        # enroot imports again from its cached layers without writing them.
        path = self.store(20)
        os.utime(path / "storage.lock", (self.now, self.now - 20 * DAY))
        gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue((path / "storage.lock").exists())

    def test_where_reads_are_not_recorded_no_store_goes_as_unused_and_the_run_says_so(self):
        """Unused is judged by reads too (cleanup's access clock). On a noatime mount a
        store only ever read looked unused and was removed; now the filesystem's record
        is read first (cleanup.clock_known) and, where it keeps no reads, nothing goes as
        unused and the metric says so (its alert reads it). A user who left still loses it."""
        path = self.store(20)
        noatime = lambda path, clock: (False, f"{path} is mounted noatime: reads are not recorded")  # noqa: E731
        lines, ok = gc.run(self.cfg, now=self.now, proc_root=self.proc, clock_known=noatime)
        self.assertTrue(ok, "the rest of the run went: the clock has its own alert, not staleness")
        self.assertTrue((path / "storage.lock").exists())
        got = self.metrics(lines)
        self.assertEqual(got[prom.key("container_storage_gc_removed", store="podman", reason="unused")], "0")
        self.assertEqual(got[prom.key("container_storage_gc_clock_known", store="podman")], "0")
        self.cfg["left_uids"] = [ME]
        gc.run(self.cfg, now=self.now, proc_root=self.proc, clock_known=noatime)
        self.assertFalse(path.exists(), "a user who left: no clock needed")
        lines, _ = gc.run(dict(self.cfg, left_uids=[]), now=self.now, proc_root=self.proc,
                          clock_known=lambda path, clock: (True, "relatime"))  # fmt: skip
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_clock_known", store="podman")], "1"
        )

    def test_on_report_it_works_out_what_would_go_and_removes_nothing(self):
        """The one switch of every rule that takes something (cluster_tools.enforcement):
        report removes nothing, says what it would remove, and remove() itself refuses."""
        path = self.store(20)
        lines, ok = gc.run(dict(self.cfg, mode="report"), now=self.now, proc_root=self.proc)
        self.assertTrue(ok and (path / "storage.lock").exists())
        got = self.metrics(lines)
        self.assertEqual(got[prom.key("container_storage_gc_due", store="podman", reason="unused")], "1")
        self.assertNotIn(prom.key("container_storage_gc_removed", store="podman", reason="unused"), got)
        self.assertEqual(got[prom.key("container_storage_gc_enforced")], "0")
        with self.assertRaises(gc.enforcement.NotEnforced):
            gc.remove(str(path), ME, False, False, "report")
        self.assertTrue((path / "storage.lock").exists())
        lines, _ = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertEqual(self.metrics(lines)[prom.key("container_storage_gc_enforced")], "1")
        self.assertEqual(list(path.iterdir()), [], "enforce, the default: removed")

    def test_a_users_trash_lookalike_neither_blocks_nor_is_taken(self):
        # The parent is writable by users (1777): a name they can guess could block the
        # rename, and a .gc-* directory of theirs was deleted as a leftover.
        path = self.store(20)
        theirs = self.stores / ".gc-mine"
        theirs.mkdir(mode=0o755)
        (theirs / "keep").write_text("")
        lines, ok = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue(ok)
        self.assertEqual(list(path.iterdir()), [])
        self.assertTrue((theirs / "keep").exists())
        self.assertEqual(sorted(p.name for p in self.stores.iterdir()), [".gc-mine", str(ME)])

    def test_one_store_that_cannot_move_does_not_stop_the_run(self):
        path = self.store(20)
        with mock.patch.object(gc.os, "rename", side_effect=PermissionError("EPERM")):
            lines, ok = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertFalse(ok)
        self.assertTrue((path / "storage.lock").exists())
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_removed", store="podman", reason="unused")],
            "0",
        )

    def test_a_store_in_use_is_never_removed(self):
        path = self.store(20)
        self.running("conmon")
        lines, _ = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue((path / "storage.lock").exists())
        self.assertEqual(self.metrics(lines)[prom.key("container_storage_gc_busy", store="podman")], "1")

    def test_a_script_is_busy_by_its_name_though_its_interpreter_runs(self):
        """enroot is a bash script (`#! /usr/bin/env bash`): while it downloads and
        extracts layers only bash, curl, tar and the like run, all named by the kernel
        after themselves, so a store was removed mid-import when the disk was full."""
        self.cfg["stores"][0]["busy"] = ["enroot"]
        path = self.store(20)
        self.running("bash", ["bash", "/usr/bin/enroot", "import", "docker://ubuntu"])
        lines, _ = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue((path / "storage.lock").exists())
        self.assertEqual(self.metrics(lines)[prom.key("container_storage_gc_busy", store="podman")], "1")

    def test_a_shell_that_runs_no_such_script_is_not_busy(self):
        self.cfg["stores"][0]["busy"] = ["enroot"]
        path = self.store(20)
        self.running("bash", ["-bash"])
        self.running("bash", ["bash", "-c", "make"], pid="4243")
        self.running("vim", ["vim", "notes.txt"], pid="4244")
        gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertFalse((path / "storage.lock").exists())

    def test_program_names(self):
        self.assertEqual(gc.program_names("bash", ["bash", "/usr/bin/enroot", "load"]), {"bash", "enroot"})
        self.assertEqual(gc.program_names("enroot-nsenter", ["enroot-nsenter", "--user"]), {"enroot-nsenter"})
        self.assertEqual(gc.program_names("kworker/0:1", []), {"kworker/0:1"})

    def test_a_user_who_left_loses_the_store_for_good(self):
        path = self.store(1)
        self.cfg["left_uids"] = [ME]
        lines, _ = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertFalse(path.exists())
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_removed", store="podman", reason="left")], "1"
        )

    def test_a_user_who_left_keeps_the_store_while_their_last_job_runs(self):
        path = self.store(20)
        self.cfg["left_uids"] = [ME]
        self.running("python", ["python", "train.py"])
        lines, _ = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue((path / "storage.lock").exists())
        self.assertEqual(self.metrics(lines)[prom.key("container_storage_gc_busy", store="podman")], "1")

    def test_a_uid_the_roster_does_not_have_never_counts_as_left(self):
        """active_uids, the roster's active people, made every other UID from uid_min one
        who left: a local administrator's or a service account's store went every day.
        A config written before still has it; nothing reads it."""
        path = self.store(1)
        lines, _ = gc.run(dict(self.cfg, active_uids=[ME + 1], left_uids=[ME + 2]), now=self.now,
                          proc_root=self.proc)  # fmt: skip
        self.assertTrue((path / "storage.lock").exists())
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_removed", store="podman", reason="left")], "0"
        )

    def test_the_roles_config_names_the_people_the_roster_records_as_left(self):
        env = jinja2.Environment()
        env.filters.update(CoreFilters().filters())
        env.filters.update(people_filter.FilterModule().filters())
        rendered = env.from_string(yaml.safe_load(VARS.read_text())["_container_storage_gc_cfg"]["left_uids"])
        roster = {"alice": {"uid": 1001}, "bob": {"uid": 1002, "status": "left"},
                  "carol": {"uid": 1003, "status": "active"}}  # fmt: skip
        self.assertEqual(
            ast.literal_eval(rendered.render(container_storage_gc_people=roster).strip()), [1002]
        )
        self.assertEqual(ast.literal_eval(rendered.render(container_storage_gc_people={}).strip()), [])

    def test_config_takes_left_uids_and_an_older_configs_active_uids(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            base = {"textfile": "/x", "unused_days": 14, "max_used_percent": 80, "stores": []}
            path.write_text(json.dumps({**base, "active_uids": [1001]}))
            self.assertNotIn(
                "active_uids", gc.load_config(path), "a config from before: accepted, never read"
            )
            path.write_text(json.dumps({**base, "left_uids": [1002]}))
            self.assertEqual(gc.load_config(path)["left_uids"], [1002])
            path.write_text(json.dumps({**base, "left_uids": ["bob"]}))
            with self.assertRaises(gc.config.ConfigError):
                gc.load_config(path)

    def test_on_report_a_full_disk_counts_what_enforce_would_remove(self):
        """Report removed nothing, so the fill never fell and it stopped before the first
        idle store: it counted no full removal however full the disk. Each store it would
        remove is now counted off the fill by the space it holds."""
        path = self.store(1)
        (path / "overlay" / "layer").write_bytes(b"x" * 65536)
        self.cfg["max_used_percent"] = 50
        ratio = lambda parent, freed=0: 0.4 if freed >= 65536 else 0.9  # noqa: E731
        for cfg, dry_run in ((dict(self.cfg, mode="report"), False), (self.cfg, True)):
            with self.subTest(dry_run=dry_run), mock.patch.object(gc, "used_ratio", side_effect=ratio):
                lines, _ = gc.run(cfg, dry_run=dry_run, now=self.now, proc_root=self.proc)
            got = self.metrics(lines)
            name = "container_storage_gc_removed" if dry_run else "container_storage_gc_due"
            self.assertEqual(got[prom.key(name, store="podman", reason="full")], "1")
            self.assertTrue((path / "overlay" / "layer").exists())
        self.assertGreaterEqual(gc.held(str(path)), 65536)

    def test_a_full_disk_removes_idle_stores_oldest_first(self):
        path = self.store(1)
        self.cfg["max_used_percent"] = 50
        with mock.patch.object(gc, "used_ratio", side_effect=[0.9, 0.4]):
            lines, _ = gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertEqual(list(path.iterdir()), [])
        self.assertEqual(
            self.metrics(lines)[prom.key("container_storage_gc_removed", store="podman", reason="full")], "1"
        )

    def test_a_store_owned_by_someone_else_or_a_symlink_is_left(self):
        other = self.root / "elsewhere"
        other.mkdir()
        (other / "keep").write_text("")
        os.symlink(other, self.stores / str(ME))
        gc.run(self.cfg, now=self.now, proc_root=self.proc)
        self.assertTrue((other / "keep").exists())

    def test_dry_run_changes_nothing(self):
        path = self.store(20)
        gc.run(self.cfg, now=self.now, dry_run=True, proc_root=self.proc)
        self.assertTrue((path / "storage.lock").exists())

    def test_main_writes_the_textfile(self):
        self.store(20)
        out, kept = self.root / "gc.prom", self.root / "keep" / "gc.prom"
        self.cfg.update(textfile=str(out), textfile_kept=str(kept))
        cfg = self.root / "gc.json"
        cfg.write_text(json.dumps(self.cfg))
        with mock.patch.object(gc, "processes", return_value={}):
            self.assertEqual(gc.main(["container-storage-gc", str(cfg)]), 0)
        values = prom.parse(out.read_text())
        self.assertIn(prom.key("container_storage_gc_last_success_timestamp_seconds"), values)
        self.assertEqual(kept.read_text(), out.read_text(), "the copy roles/textfile_keep restores at boot")

    def test_a_failed_run_after_a_reboot_keeps_the_last_success_from_the_kept_copy(self):
        # The textfile directory is a tmpfs: after a boot only the kept copy holds the last
        # success, and a failed run must carry it over, or the staleness alert never fires.
        out, kept = self.root / "gc.prom", self.root / "keep" / "gc.prom"
        kept.parent.mkdir()
        kept.write_text("container_storage_gc_last_success_timestamp_seconds 1700000000\n")
        self.cfg.update(textfile=str(out), textfile_kept=str(kept))
        cfg = self.root / "gc.json"
        cfg.write_text(json.dumps(self.cfg))
        with mock.patch.object(gc, "run", return_value=(["container_storage_gc_failures 1"], False)):
            self.assertEqual(gc.main(["container-storage-gc", str(cfg)]), 1)
        self.assertIn("container_storage_gc_last_success_timestamp_seconds 1700000000", out.read_text())


class FakeDockerd:
    """A unix socket that answers GET /containers/json?all=1 with CONTAINERS, as dockerd."""

    def __init__(self, path, containers, status=200):
        import socketserver
        import threading
        from http.server import BaseHTTPRequestHandler

        body = json.dumps(containers).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.server.paths.append(self.path)
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        class Server(socketserver.UnixStreamServer):
            def get_request(self):
                request, _ = super().get_request()
                return request, ("local", 0)

        self.server = Server(str(path), Handler)
        self.server.paths = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class UnmanagedContainers(unittest.TestCase):
    """Containers deepops did not start are counted; where the rule is on enforce, a
    person's past its time is stopped, and nothing else is."""

    LABEL = "deepops.unit"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = time.time()
        self.containers = [
            {"State": "running", "Created": self.now - 30 * DAY, "Labels": {self.LABEL: "docker.node-exporter.service"}},
            {"State": "running", "Created": self.now - 30 * DAY, "Labels": {"maintainer": "x"}},
            {"State": "running", "Created": self.now - DAY, "Labels": None},
            {"State": "exited", "Created": self.now - 120 * DAY, "Labels": {}},
        ]  # fmt: skip

    def counts(self, lines):
        values = prom.parse("".join(line + "\n" for line in lines))
        return {k: int(v) for k, v in values.items()}

    def test_the_label_marks_deepops_and_age_marks_stale(self):
        got = self.counts(gc.unmanaged(self.containers, self.LABEL, self.now - 14 * DAY))
        self.assertEqual(got[prom.key("container_storage_gc_docker_unmanaged", state="running", user="")], 2)
        self.assertEqual(
            got[prom.key("container_storage_gc_docker_unmanaged_stale", state="running", user="")], 1
        )
        self.assertEqual(got[prom.key("container_storage_gc_docker_unmanaged", state="stopped", user="")], 1)
        self.assertEqual(
            got[prom.key("container_storage_gc_docker_unmanaged_stale", state="stopped", user="")], 1
        )

    def test_the_owner_is_the_one_person_whose_home_holds_the_bind_mounts(self):
        """Docker records no creator: the person told is the one whose home the container
        was given (owner 2026-12-04: the one who can stop it is told, not the
        administrators). Nobody's home, or two people's, names no one."""
        homes = {"/home/user1": "user1", "/home/user2": "user2"}

        def mounts(*sources, kind="bind"):
            return {"Mounts": [{"Type": kind, "Source": s} for s in sources]}

        self.assertEqual(gc.owner(mounts("/home/user1/data", "/home/user1"), homes), "user1")
        self.assertEqual(gc.owner(mounts("/home/user1/a", "/etc/localtime"), homes), "user1")
        self.assertEqual(gc.owner(mounts("/home/user1/a", "/home/user2/b"), homes), "")
        self.assertEqual(gc.owner(mounts("/home/user10/a"), homes), "", "a prefix of a name is no home")
        self.assertEqual(gc.owner(mounts("/home/user1/a", kind="volume"), homes), "")
        self.assertEqual(gc.owner({}, homes), "")

    def test_each_owners_containers_are_counted_and_the_unowned_keep_their_zero(self):
        mine = {"State": "running", "Created": self.now - 30 * DAY, "Labels": {},
                "Mounts": [{"Type": "bind", "Source": "/home/user1/work"}]}  # fmt: skip
        got = self.counts(gc.unmanaged([mine], self.LABEL, self.now - 14 * DAY, {"/home/user1": "user1"}))
        self.assertEqual(
            got[prom.key("container_storage_gc_docker_unmanaged_stale", state="running", user="user1")], 1
        )
        self.assertEqual(
            got[prom.key("container_storage_gc_docker_unmanaged_stale", state="running", user="")], 0
        )

    def test_the_engine_api_is_read_over_dockerds_socket(self):
        sock = Path(self.tmp.name, "docker.sock")
        dockerd = FakeDockerd(sock, self.containers)
        self.addCleanup(dockerd.close)
        self.assertEqual(gc.docker_containers(str(sock)), self.containers)
        self.assertEqual(dockerd.server.paths, ["/containers/json?all=1"])

    def test_a_persons_container_past_its_time_is_stopped_and_no_other(self):
        old, home = self.now - 30 * DAY, [{"Type": "bind", "Source": "/home/user1/work"}]
        boss = [{"Type": "bind", "Source": "/home/boss/x"}]
        rows = [{"Id": "a1", "Names": ["/web"], "State": "running", "Created": old, "Mounts": home},
                {"Id": "a2", "Names": ["/new"], "State": "running", "Created": self.now - DAY, "Mounts": home},
                {"Id": "a3", "Names": ["/ours"], "State": "running", "Created": old, "Mounts": home,
                 "Labels": {self.LABEL: "x"}},
                {"Id": "a4", "Names": ["/whose"], "State": "running", "Created": old, "Mounts": []},
                {"Id": "a5", "Names": ["/off"], "State": "exited", "Created": old, "Mounts": home},
                {"Id": "a6", "Names": ["/admins"], "State": "running", "Created": old, "Mounts": boss}]  # fmt: skip
        sock = Path(self.tmp.name, "docker.sock")
        dockerd = FakeDockerd(sock, rows)
        self.addCleanup(dockerd.close)
        homes = {"/home/user1": "user1", "/home/boss": "boss"}
        docker = {"socket": str(sock), "label": self.LABEL}
        for mode, stopped in (("report", []), ("enforce", [{"user": "user1", "process": "web"}])):
            with self.subTest(mode=mode):
                dockerd.server.paths.clear()
                said = []
                after, got = gc.stop_stale(dict(docker, mode=mode), rows, self.now - 14 * DAY, homes, {"boss"}, said.append)  # fmt: skip
                self.assertEqual(got, stopped)
                self.assertEqual(dockerd.server.paths, ["/containers/a1/stop?t=10"] * len(stopped))
                self.assertEqual([c["State"] for c in after][0], "exited" if stopped else "running")
                self.assertEqual(
                    said, ["container-outside-slurm: container web of user1: ended"] * len(stopped)
                )

    def test_no_dockerd_means_no_count_and_the_run_still_succeeds(self):
        cfg = {"unused_days": 14, "max_used_percent": 100, "stores": [],
               "docker": {"socket": str(Path(self.tmp.name, "missing.sock")), "label": self.LABEL}}  # fmt: skip
        lines, ok = gc.run(cfg, now=self.now)
        self.assertTrue(ok)
        self.assertEqual([line for line in lines if "docker" in line], [])

    def test_an_api_error_is_logged_not_fatal(self):
        sock = Path(self.tmp.name, "docker.sock")
        dockerd = FakeDockerd(sock, {"message": "no"}, status=500)
        self.addCleanup(dockerd.close)
        cfg = {"unused_days": 14, "max_used_percent": 100, "stores": [],
               "docker": {"socket": str(sock), "label": self.LABEL}}  # fmt: skip
        lines, ok = gc.run(cfg, now=self.now)
        self.assertTrue(ok)
        self.assertEqual([line for line in lines if "docker" in line], [])

    def test_a_config_from_before_the_kept_copy_still_runs(self):
        # textfile_kept came later (8a9387b5): an older config lacks it and writes no kept
        # copy, as it did; requiring it refused every host's config (ARA 262).
        out = Path(self.tmp.name, "gc.prom")
        old = {
            "textfile": str(out),
            "unused_days": 14,
            "max_used_percent": 80,
            "stores": [],
        }
        path = Path(self.tmp.name, "gc.json")
        path.write_text(json.dumps(old))
        self.assertEqual(gc.main(["container-storage-gc", str(path)]), 0)
        self.assertIn("container_storage_gc_last_success", out.read_text())

    def test_the_config_takes_exactly_socket_and_label(self):
        base = {
            "textfile": "",
            "textfile_kept": "",
            "unused_days": 14,
            "max_used_percent": 80,
            "stores": [],
        }
        for docker, good in (({"socket": "/run/docker.sock", "label": "deepops.unit"}, True),
                             ({"socket": "/s", "label": "x", "mode": "enforce", "exempt_uids": [1]}, True),
                             ({"socket": "/s", "label": "x", "mode": "maybe"}, False),
                             ({"socket": "/run/docker.sock"}, False), ({"socket": "", "label": "x"}, False),
                             ({"socket": "/s", "label": "x", "extra": 1}, False)):  # fmt: skip
            path = Path(self.tmp.name, "gc.json")
            path.write_text(json.dumps({**base, "docker": docker}))
            with self.subTest(docker=docker):
                if good:
                    self.assertEqual(gc.load_config(path)["docker"], {"mode": "report", **docker})
                else:
                    with self.assertRaises(ValueError):
                        gc.load_config(path)


if __name__ == "__main__":
    unittest.main()
