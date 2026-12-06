"""cluster_tools.host_drift, the daily drift check (roles/host_drift), run from the
package as roles/cluster_tools_lib ships it: its own modules and the module_utils it
shares with the stale_files module (vars/main.yml _cluster_tools_lib_shared_modules),
host_audit among them, in one directory."""

import importlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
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
hd = importlib.import_module("cluster_tools.host_drift")
sys.path.remove(str(PACKAGE))


def tearDownModule():
    shutil.rmtree(PACKAGE)


class Shipped(unittest.TestCase):
    def test_the_shared_modules_are_the_package_s_own_imports(self):
        # unit_guard is shared too, for units_kept and host_evidence (tests/cluster-tools-lib);
        # dpkg_status for host_audit.
        self.assertEqual(sorted(Path(p).name for p in SHARED),
                         ["deepops_marks.py", "dpkg_status.py", "host_audit.py", "package_files.py", "unit_guard.py"])  # fmt: skip
        shipped = importlib.import_module("cluster_tools.units_kept")
        self.assertTrue(
            shipped.unit_guard.__name__.startswith("cluster_tools."), "the shipped copy, not Ansible's"
        )
        self.assertTrue(
            hd.host_audit.__name__.startswith("cluster_tools."), "the shipped copy, not Ansible's"
        )
        self.assertIs(hd.host_audit.package_files, hd.package_files)


class Config(unittest.TestCase):
    CFG = {"textfile": "t", "state": "s", "config_dirs": [], "records": "r", "manifests": "m",
           "apt_history": "a", "apt_days": 30, "apt_tools": [], "allowed": [], "full_hours": 24,
           "info_limit": 10}  # fmt: skip

    def load(self, **change):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({**self.CFG, **change}, f)
        self.addCleanup(Path(f.name).unlink)
        return hd.load_config(f.name)

    def test_an_allowance_needs_a_pattern_and_a_reason(self):
        self.assertEqual(
            self.load(allowed=[{"item": "/etc/x", "reason": "why"}])["allowed"][0]["item"], "/etc/x"
        )
        for bad in ({"item": "/etc/x"}, {"reason": "why"}, {"item": "/etc/x", "reason": ""},
                    {"item": "/etc/x", "reason": "why", "kind": "nothing"},
                    {"item": "/etc/x", "reason": "why", "host": "m"}):  # fmt: skip
            with self.subTest(bad), self.assertRaises(hd.config.ConfigError):
                self.load(allowed=[bad])


class Sift(unittest.TestCase):
    def test_the_allow_list_accepts_by_pattern_and_kind_and_names_what_matched_nothing(self):
        found = {
            "prompt_copies": ["/etc/fstab.bak", "/etc/ssh/sshd_config.bak"],
            "hand_apt": ["2026-11-20 a: apt install x"],
        }
        allowed = [{"item": "/etc/fstab.bak", "reason": "kept"},
                   {"item": "* apt install x", "reason": "a tool", "kind": "hand_apt"},
                   {"item": "/etc/ssh/*", "reason": "wrong kind", "kind": "unowned_config"},
                   {"item": "/gone", "reason": "stale"}]  # fmt: skip
        left, accepted, unused = hd.sift(found, allowed)
        self.assertEqual(left, {"prompt_copies": ["/etc/ssh/sshd_config.bak"]})
        self.assertEqual(
            accepted, {"prompt_copies": ["/etc/fstab.bak"], "hand_apt": ["2026-11-20 a: apt install x"]}
        )
        self.assertEqual([e["item"] for e in unused], ["/etc/ssh/*", "/gone"])


class Metrics(unittest.TestCase):
    def test_counts_for_every_kind_and_at_most_the_limit_of_items(self):
        left = {"prompt_copies": [f"/etc/{n}.bak" for n in range(5)], "removed_packages": ["x"]}
        values = hd.prom.parse(hd.metrics(left, {"pam": ["p"]}, [{"item": "y"}], 100, 200, 3))
        k = hd.prom.key
        self.assertEqual(values[k("host_drift_items", kind="prompt_copies", **{"class": "hand"})], "5")
        self.assertEqual(values[k("host_drift_items", kind="removed_packages", **{"class": "info"})], "1")
        self.assertEqual(values[k("host_drift_items", kind="pam", **{"class": "hand"})], "0")
        self.assertEqual(values[k("host_drift_allowed_items", kind="pam")], "1")
        self.assertEqual(len([v for v in values if v[0] == "host_drift_item_info"]), 4)
        self.assertEqual(values[k("host_drift_allowances_unused")], "1")
        self.assertEqual(values[k("host_drift_last_full_timestamp_seconds")], "100")
        self.assertEqual(values[k("host_drift_last_success_timestamp_seconds")], "200")
        kinds = {dict(v[1])["kind"] for v in values if v[0] == "host_drift_items"}
        self.assertEqual(kinds, set(hd.HAND + hd.INFO))


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        records = self.tmp / "records.fact"
        records.write_text(json.dumps({"items": {"file:/etc/recorded.conf": {}, "edit:/etc/edited.conf": {},
                                                 "dir:/opt/deepops": {}}}))  # fmt: skip
        self.cfg = {**Config.CFG, "textfile": str(self.tmp / "out.prom"), "state": str(self.tmp / "state.json"),
                    "records": str(records), "manifests": str(self.tmp / "none"), "apt_history": str(self.tmp)}  # fmt: skip
        self.calls = []
        ha = hd.host_audit
        patches = {
            "unowned_config": lambda dirs, owned, claimed: (
                ["/etc/cron.d/hand", "/etc/cron.d/ours (deepops)"]
                + (["/etc/recorded.conf"] if "/etc/recorded.conf" not in owned else [])
            ),
            "unit_overrides": lambda owned: [],
            "prompt_copies": lambda: ["/etc/fstab.bak"],
            "changed_conffiles": lambda: (
                self.calls.append("dpkg") or ["/etc/bash.bashrc", "/etc/recorded.conf", "/etc/edited.conf"]
            ),
            "removed_packages": lambda: ["old"],
            "orphan_modules": lambda owned: [],
            "pam_drift": lambda recorded=None: [],
            "labelled": lambda p: f"{p} (deepops)" if p == "/etc/bash.bashrc" else p,
        }
        for name, fake in patches.items():
            p = mock.patch.object(ha, name, fake)
            p.start()
            self.addCleanup(p.stop)
        for name, fake in {"owned_paths": set, "staged_paths": lambda m: set()}.items():
            p = mock.patch.object(hd.package_files, name, fake)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(hd, "debconf_profiles", lambda: None)
        p.start()
        self.addCleanup(p.stop)

    def test_what_deepops_wrote_or_records_is_no_hand_change_and_the_slow_kinds_wait(self):
        hd.run(self.cfg, now=1000)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(state["left"]["unowned_config"], ["/etc/cron.d/hand"])
        self.assertNotIn(
            "changed_conffiles", state["left"], "recorded (an edit: item too), or written by deepops"
        )
        self.assertEqual(state["left"]["deepops_unrecorded"], ["/etc/bash.bashrc", "/etc/cron.d/ours"])
        self.assertEqual(state["left"]["prompt_copies"], ["/etc/fstab.bak"])
        self.assertEqual(oct(Path(self.cfg["state"]).stat().st_mode & 0o777), "0o600")
        hd.run(self.cfg, now=1000 + 3600)
        self.assertEqual(self.calls, ["dpkg"], "dpkg --verify once a full_hours")
        values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[hd.prom.key("host_drift_last_full_timestamp_seconds")], "1000")
        hd.run(self.cfg, now=1000 + 24 * 3600)
        self.assertEqual(self.calls, ["dpkg", "dpkg"])

    def test_show_lists_the_whole_last_run(self):
        hd.run({**self.cfg, "allowed": [{"item": "/nothing", "reason": "stale"}]}, now=1000)
        out = __import__("io").StringIO()
        hd.show({**self.cfg}, out)
        lines = out.getvalue().splitlines()
        self.assertIn("unowned_config\t/etc/cron.d/hand", lines)
        self.assertIn("removed_packages\told", lines)
        self.assertIn("allowance_unused\t/nothing (stale)", lines)

    def test_show_without_a_run_says_how_to_start_one(self):
        with self.assertRaises(hd.CannotRun):
            hd.show(self.cfg)


if __name__ == "__main__":
    unittest.main()
