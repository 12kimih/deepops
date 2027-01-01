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
        # dpkg_status for host_audit; logins (plugins/filter) for shared_data's requester;
        # storage_scale for disk_quota on a Storage Scale file system; sizes for every size
        # the tools read; host_reserve for login_reserve and a deploy's first play;
        # path_placement for where a path is (shares).
        self.assertEqual(sorted(Path(p).name for p in SHARED),
                         ["deepops_marks.py", "dpkg_status.py", "fstypes.py", "host_audit.py", "host_reserve.py",
                          "logins.py", "package_files.py", "path_placement.py", "sizes.py", "storage_scale.py",
                          "unit_guard.py"])  # fmt: skip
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
           "apt_history": "a", "history_days": 30, "apt_tools": [], "allowed": [], "full_hours": 24,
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
                    {"item": "/etc/x", "reason": "why", "host": "m"},
                    {"item": "/etc/x", "reason": "why", "until": "end of the year"}):  # fmt: skip
            with self.subTest(bad), self.assertRaises(hd.config.ConfigError):
                self.load(allowed=[bad])

    def test_the_optional_keys_are_checked(self):
        self.assertNotIn("new_hours", self.load())
        self.assertEqual(self.load(new_hours=6, data_conffiles=["/etc/x.db"])["new_hours"], 6)
        with self.assertRaises(hd.config.ConfigError):
            self.load(new_hours="6")
        with self.assertRaises(hd.config.ConfigError):
            self.load(package_mark=["DeepOps::Run"])

    def test_a_config_the_release_before_wrote_still_loads(self):
        """apt_days was history_days' name, and the dnf keys came later: the tool reads
        such a config as it did, until the playbook rewrites it."""
        before = {k: v for k, v in self.CFG.items() if k != "history_days"}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({**before, "apt_days": 14}, f)
        self.addCleanup(Path(f.name).unlink)
        cfg = hd.load_config(f.name)
        self.assertEqual(cfg["history_days"], 14)
        self.assertTrue({"dnf_history", "dnf_tools", "package_mark"}.isdisjoint(cfg))
        with open(f.name, "w") as g:
            json.dump(before, g)
        with self.assertRaisesRegex(hd.config.ConfigError, "history_days"):
            hd.load_config(f.name)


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
        left, accepted, unused, expired = hd.sift(found, allowed)
        self.assertEqual(expired, [])
        self.assertEqual(left, {"prompt_copies": ["/etc/ssh/sshd_config.bak"]})
        self.assertEqual(
            accepted, {"prompt_copies": ["/etc/fstab.bak"], "hand_apt": ["2026-11-20 a: apt install x"]}
        )
        self.assertEqual([e["item"] for e in unused], ["/etc/ssh/*", "/gone"])

    def test_an_allowance_holds_through_its_until_day_and_its_items_report_again_after(self):
        found = {"unowned_config": ["/etc/systemd/logind.conf.d/hold.conf"]}
        allowed = [{"item": "/etc/systemd/logind.conf.d/*", "reason": "until the scheduler deploy",
                    "until": "2026-12-09"}]  # fmt: skip
        for today in ("2026-12-01", "2026-12-09"):
            with self.subTest(today):
                left, accepted, unused, expired = hd.sift(found, allowed, today)
                self.assertEqual((left, expired), ({}, []))
                self.assertEqual(accepted, found)
        left, accepted, unused, expired = hd.sift(found, allowed, "2026-12-10")
        self.assertEqual((left, accepted, unused), (found, {}, []), "expired: neither accepting nor unused")
        self.assertEqual(expired, allowed)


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
        self.assertEqual(values[k("host_drift_allowances_expired")], "0")
        expired = hd.prom.parse(hd.metrics({}, {}, [], 100, 200, 3, expired=[{"item": "z"}]))
        self.assertEqual(expired[k("host_drift_allowances_expired")], "1")
        self.assertEqual(values[k("host_drift_last_full_timestamp_seconds")], "100")
        self.assertEqual(values[k("host_drift_last_success_timestamp_seconds")], "200")
        kinds = {dict(v[1])["kind"] for v in values if v[0] == "host_drift_items"}
        self.assertEqual(kinds, set(hd.HAND + hd.INFO))
        self.assertEqual(values[k("host_drift_new_items", kind="prompt_copies", **{"class": "hand"})], "0")

    def test_new_items_are_counted_and_listed_first_with_their_time(self):
        left = {"prompt_copies": [f"/etc/{n}.bak" for n in range(5)]}
        values = hd.prom.parse(hd.metrics(left, {}, [], 100, 200, 2, {"prompt_copies": {"/etc/4.bak": 150}}))
        k = hd.prom.key
        self.assertEqual(values[k("host_drift_new_items", kind="prompt_copies", **{"class": "hand"})], "1")
        listed = sorted(dict(v[1])["item"] for v in values if v[0] == "host_drift_item_info")
        self.assertEqual(listed, ["/etc/0.bak", "/etc/4.bak"], "the new one is never past the limit")
        self.assertEqual(values[k("host_drift_new_item_timestamp_seconds", kind="prompt_copies", item="/etc/4.bak")],
                         "150")  # fmt: skip


class FirstSeen(unittest.TestCase):
    def test_a_first_run_has_no_new_item_and_a_later_one_is_new_for_new_hours(self):
        found = {"unowned_config": ["/etc/a"], "hand_apt": []}
        first = hd.first_seen(found, {}, 1000)
        self.assertEqual(first, {"unowned_config": {"/etc/a": 0}, "hand_apt": {}})
        self.assertEqual(hd.new_items(found, first, 1000, 24), {})
        later = {"unowned_config": ["/etc/a", "/etc/b"], "hand_apt": ["x"]}
        first = hd.first_seen(later, {"first": first}, 5000)
        self.assertEqual(first["unowned_config"], {"/etc/a": 0, "/etc/b": 5000})
        self.assertEqual(hd.new_items(later, first, 5000 + 3600, 24),
                         {"unowned_config": {"/etc/b": 5000}, "hand_apt": {"x": 5000}})  # fmt: skip
        self.assertEqual(hd.new_items(later, first, 5000 + 24 * 3600, 24), {}, "then it joins the list")
        gone = hd.first_seen({"unowned_config": ["/etc/a"]}, {"first": first}, 9000)
        self.assertEqual(gone, {"unowned_config": {"/etc/a": 0}}, "an item that left is forgotten")

    def test_a_kind_added_since_the_last_run_has_no_new_item(self):
        """A release that adds a kind found its standing list at once: every item read as
        new, and each host alerted on all of them for new_hours."""
        before = {"first": {"unowned_config": {"/etc/a": 0}}}
        found = {"unowned_config": ["/etc/a", "/etc/b"], "apt_insecure": ["sources.list: trusted=yes"]}
        first = hd.first_seen(found, before, 5000)
        self.assertEqual(first["apt_insecure"], {"sources.list: trusted=yes": 0})
        self.assertEqual(first["unowned_config"], {"/etc/a": 0, "/etc/b": 5000})
        self.assertEqual(hd.new_items(found, first, 5000, 24), {"unowned_config": {"/etc/b": 5000}})
        later = hd.first_seen(
            {**found, "apt_insecure": [*found["apt_insecure"], "x"]}, {"first": first}, 6000
        )
        self.assertEqual(later["apt_insecure"]["x"], 6000, "the next run's new item is new")


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        records = self.tmp / "records.fact"
        records.write_text(json.dumps({"items": {"file:/etc/recorded.conf": {}, "edit:/etc/edited.conf": {},
                                                 "dir:/opt/deepops": {}}}))  # fmt: skip
        self.cfg = {**Config.CFG, "textfile": str(self.tmp / "out.prom"), "state": str(self.tmp / "state.json"),
                    "records": str(records), "manifests": str(self.tmp / "none"), "apt_history": str(self.tmp)}  # fmt: skip
        self.calls, self.put_back, self.hand = [], set(), []
        ha = hd.host_audit
        patches = {
            "unowned_config": lambda dirs, owned, claimed: (
                ["/etc/cron.d/hand", "/etc/cron.d/ours (deepops)", *self.hand]
                + (["/etc/recorded.conf"] if "/etc/recorded.conf" not in owned else [])
            ),
            "unit_overrides": lambda owned: [],
            "prompt_copies": lambda: ["/etc/fstab.bak"],
            "changed_conffiles": lambda: (
                self.calls.append("dpkg") or ["/etc/bash.bashrc", "/etc/recorded.conf", "/etc/edited.conf"]
            ),
            "still_changed": lambda paths: [p for p in paths if p not in self.put_back],
            "removed_packages": lambda: ["old"],
            "orphan_modules": lambda owned: [],
            "pam_drift": lambda recorded=None: [],
            "authselect_drift": lambda: [],
            "apt_insecure": lambda: [],
            "dnf_insecure": lambda: [],
            "unclaimed_software": lambda top, claimed: [],
            "hand_dnf": lambda path, since, tools, mark: [],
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

    def test_the_first_run_on_a_host_makes_the_state_directory(self):
        state = self.tmp / "deepops" / "host-drift.json"
        hd.run({**self.cfg, "state": str(state)}, now=1000)
        self.assertTrue(state.is_file())

    def test_one_host_looks_at_the_software_tree_and_the_others_count_none(self):
        """Zero on a host that never looked read as if somebody had."""
        asked = []
        with mock.patch.object(
            hd.host_audit,
            "unclaimed_software",
            lambda top, claimed: asked.append((top, claimed)) or ["/apps/x"],
        ):
            key = hd.prom.key("host_drift_items", kind="unclaimed_software", **{"class": "hand"})
            for more, count in (
                ({}, None), ({"software_dir": ""}, None),
                ({"software_dir": "/apps", "software_claims": ["/apps/mirror"]}, "1"),
            ):  # fmt: skip
                hd.run({**self.cfg, **more}, now=1000)
                values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
                self.assertEqual(values.get(key), count, more)
        (top, claimed), = asked  # fmt: skip
        self.assertEqual((top, "/apps/mirror/" in claimed), ("/apps", True))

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

    def test_a_record_written_between_full_runs_counts_at_the_next_run(self):
        hd.run(self.cfg, now=1000)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(
            state["left"]["changed_conffiles"] if "changed_conffiles" in state["left"] else [], []
        )
        records = Path(self.cfg["records"])
        items = json.loads(records.read_text())["items"]
        del items["edit:/etc/edited.conf"]
        records.write_text(json.dumps({"items": items}))
        hd.run(self.cfg, now=1000 + 3600)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(state["left"]["changed_conffiles"], ["/etc/edited.conf"], "the claim left: reported")
        self.assertEqual(
            state["first"]["changed_conffiles"], {"/etc/edited.conf": 0}, "and not new: only its claim went"
        )
        items["edit:/etc/edited.conf"] = {}
        records.write_text(json.dumps({"items": items}))
        hd.run(self.cfg, now=1000 + 7200)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertNotIn(
            "changed_conffiles", state["left"], "claimed again: cleared before the next full run"
        )
        self.assertEqual(self.calls, ["dpkg"])

    def test_a_file_put_back_as_its_claim_goes_is_no_item_and_a_hand_edit_still_is(self):
        """A role took its block out of a package's file and dropped its claim
        between two slow reads; the kept list called it a new hand change on every host."""
        hd.run(self.cfg, now=1000)
        self.put_back = {"/etc/edited.conf"}
        Path(self.cfg["records"]).write_text(json.dumps({"items": {"file:/etc/recorded.conf": {}}}))
        hd.run(self.cfg, now=1000 + 3600)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertNotIn("changed_conffiles", state["left"])
        self.assertNotIn("/etc/edited.conf", state["slow"]["changed_conffiles"])
        # the next slow read finds it edited by hand: new
        later = 1000 + 25 * 3600
        hd.run(self.cfg, now=later)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(state["first"]["changed_conffiles"], {"/etc/edited.conf": later})
        values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(
            values[hd.prom.key("host_drift_new_items", kind="changed_conffiles", **{"class": "hand"})], "1"
        )

    def test_the_state_of_the_release_before_keeps_its_list_and_is_read_again(self):
        """What a deploy finds on a host: the old state, the item already called new."""
        old = {"at": 900, "full": 900, "slow": {"changed_conffiles": ["/etc/edited.conf"], "removed_packages": [], "orphan_modules": []},
               "first": {"changed_conffiles": {"/etc/edited.conf": 800}}}  # fmt: skip
        Path(self.cfg["state"]).write_text(json.dumps(old))
        Path(self.cfg["records"]).write_text(json.dumps({"items": {}}))
        self.put_back = {"/etc/edited.conf"}
        hd.run(self.cfg, now=1000)
        self.assertEqual(self.calls, [], "no slow read needed")
        values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(
            values[hd.prom.key("host_drift_new_items", kind="changed_conffiles", **{"class": "hand"})], "0"
        )

    def test_a_service_s_own_data_conffile_is_no_item(self):
        hd.run({**self.cfg, "data_conffiles": ["/etc/edited.conf"]}, now=1000)
        records = Path(self.cfg["records"])
        records.write_text(json.dumps({"items": {}}))
        hd.run({**self.cfg, "data_conffiles": ["/etc/edited.conf"]}, now=2000)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(state["left"]["changed_conffiles"], ["/etc/recorded.conf"])

    def test_items_found_after_the_first_run_are_new(self):
        hd.run(self.cfg, now=1000)
        values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertFalse(
            [v for v in values if v[0] == "host_drift_new_item_timestamp_seconds"], "a first run"
        )
        self.hand = ["/etc/cron.d/later"]
        hd.run(self.cfg, now=2000)
        values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
        k = hd.prom.key
        self.assertEqual(values[k("host_drift_new_items", kind="unowned_config", **{"class": "hand"})], "1")
        self.assertEqual(
            values[
                k("host_drift_new_item_timestamp_seconds", kind="unowned_config", item="/etc/cron.d/later")
            ],
            "2000",
        )
        self.assertEqual(values[k("host_drift_new_items", kind="prompt_copies", **{"class": "hand"})], "0")

    def test_show_lists_the_whole_last_run(self):
        hd.run({**self.cfg, "allowed": [{"item": "/nothing", "reason": "stale"}]}, now=1000)
        out = __import__("io").StringIO()
        hd.show({**self.cfg}, out)
        lines = out.getvalue().splitlines()
        self.assertIn("unowned_config\t/etc/cron.d/hand", lines)
        hd.run({**self.cfg, "allowed": []}, now=1000 + 3600)
        self.hand = ["/etc/cron.d/later"]
        hd.run({**self.cfg, "allowed": []}, now=1000 + 7200)
        out = __import__("io").StringIO()
        hd.show({**self.cfg}, out)
        since = __import__("time").strftime("%Y-%m-%d %H:%M", __import__("time").localtime(1000 + 7200))
        self.assertIn(f"unowned_config\t/etc/cron.d/later\tsince {since}", out.getvalue().splitlines())
        self.assertIn("removed_packages\told", lines)
        self.assertIn("allowance_unused\t/nothing (stale)", lines)

    def test_an_expired_allowance_reports_its_items_again_and_show_names_it(self):
        allow = [{"item": "/etc/cron.d/hand", "reason": "for a while", "until": "1970-01-02"}]
        hd.run({**self.cfg, "allowed": allow}, now=3600)
        self.assertNotIn("unowned_config", json.loads(Path(self.cfg["state"]).read_text())["left"])
        hd.run({**self.cfg, "allowed": allow}, now=3 * 86400)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(state["left"]["unowned_config"], ["/etc/cron.d/hand"])
        values = hd.prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[hd.prom.key("host_drift_allowances_expired")], "1")
        out = __import__("io").StringIO()
        hd.show(self.cfg, out)
        self.assertIn(
            "allowance_expired\t/etc/cron.d/hand (until 1970-01-02, for a while)", out.getvalue().splitlines()
        )

    def test_show_without_a_run_says_how_to_start_one(self):
        with self.assertRaises(hd.CannotRun):
            hd.show(self.cfg)


if __name__ == "__main__":
    unittest.main()
