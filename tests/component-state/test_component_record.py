"""roles/component_record: owner sets, orphans, and a real run on scratch paths."""

import base64
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import controller_platform  # noqa: E402
import in_tree  # noqa: E402

mod = in_tree.load("roles/component_record/library/component_record.py")
marks = sys.modules["ansible.module_utils.deepops_marks"]


def run(data, name, action, items=(), version=""):
    return mod.apply(data, name, action, list(items), version)


EMPTY = {"components": {}, "items": {}}


class OwnerSets(unittest.TestCase):
    def test_a_shared_item_goes_with_its_last_owner(self):
        rec, orphans, _ = run(EMPTY, "server", "present", ["package:rsyslog", "file:/etc/a"])
        rec, orphans, _ = run(rec, "client", "present", ["package:rsyslog", "file:/etc/b"])
        rec, orphans, before = run(rec, "server", "absent")
        self.assertEqual(before, {"state": "present", "version": ""})
        self.assertEqual(orphans["file"], ["/etc/a"])
        self.assertEqual(orphans["package"], [], "the client still needs rsyslog")
        rec, orphans, _ = run(rec, "client", "absent")
        self.assertEqual((orphans["package"], orphans["file"]), (["rsyslog"], ["/etc/b"]))
        self.assertEqual(rec, EMPTY)

    def test_a_new_version_drops_only_the_old_versions_items(self):
        rec, _, _ = run(EMPTY, "sdk", "present", ["dir:/sw/sdk/1", "file:/etc/profile.d/sdk.sh"], "1")
        rec, orphans, _ = run(rec, "sdk", "begin", ["dir:/sw/sdk/2"], "2")
        self.assertEqual(orphans["dir"], [], "begin only adds")
        self.assertEqual(rec["components"]["sdk"]["state"], "installing")
        rec, orphans, _ = run(rec, "sdk", "present", ["dir:/sw/sdk/2", "file:/etc/profile.d/sdk.sh"], "2")
        self.assertEqual(orphans["dir"], ["/sw/sdk/1"])
        self.assertEqual(rec["components"]["sdk"], {"state": "present", "version": "2"})

    def test_a_converged_rerun_leaves_the_record_as_it_is(self):
        items = ["package:x", "file:/etc/x"]
        rec, _, _ = run(EMPTY, "c", "begin", items, "1")
        rec, _, _ = run(rec, "c", "present", items, "1")
        again, _, _ = run(rec, "c", "begin", items, "1")
        self.assertEqual(again, rec)
        self.assertEqual(run(again, "c", "present", items, "1")[0], rec)
        # A role that names the version only at present (begin without one) converges too.
        again, _, _ = run(rec, "c", "begin", items, "")
        self.assertEqual(again, rec)
        for other in ((items + ["file:/etc/y"], "1"), (items, "2")):
            with self.subTest(change=other):
                self.assertEqual(run(rec, "c", "begin", *other)[0]["components"]["c"]["state"], "installing")

    def test_absent_adopts_what_an_unrecorded_host_has(self):
        marked = {("file", "/etc/yp.conf")}
        rec, orphans, before = mod.apply(
            EMPTY, "old", "absent", ["package:ypserv", "file:/etc/yp.conf"], "", {"ypserv"},
            lambda kind, ident: (kind, ident) in marked,
        )  # fmt: skip
        self.assertEqual(
            (before, orphans["package"], orphans["file"], rec), ({}, ["ypserv"], ["/etc/yp.conf"], EMPTY)
        )

    def test_an_earlier_versions_unmarked_file_is_adopted_by_its_whole_shape(self):
        shape = [r'action\(type="omfwd" Target="[^"]+" Port="\d+" Protocol="(tcp|udp)"\)\n?']
        self.assertTrue(
            mod.legacy_match('action(type="omfwd" Target="m" Port="514" Protocol="tcp")\n', shape)
        )
        edited = 'action(type="omfwd" Target="m" Port="514" Protocol="tcp")\n*.* @@backup:514\n'
        self.assertFalse(mod.legacy_match(edited, shape), "one line more is a site's edit")
        self.assertFalse(mod.legacy_match("# my own forwarding\n", shape))
        self.assertFalse(mod.legacy_match("anything", []), "no shape, no adoption")

    def test_without_evidence_a_sites_own_file_or_service_is_never_adopted(self):
        # Docker's documented proxy drop-in name, a site's own: no mark, so it stays.
        items = ["file:/etc/systemd/system/docker.service.d/http-proxy.conf", "unit:unbound"]
        _, orphans, _ = mod.apply(EMPTY, "cache_client", "absent", items, "")
        self.assertEqual((orphans["file"], orphans["unit"]), ([], []))

    def test_containers_and_directories_follow_their_evidence(self):
        items = [
            "unit:docker.prometheus.service", "container:docker.prometheus.service",
            "container:registry", "container:deepops-registry",
            "file:/etc/prometheus/prometheus.yml", "dir:/etc/prometheus", "dir:/etc/site", "dir:/etc/deepops/ca",
        ]  # fmt: skip
        marked = {("unit", "docker.prometheus.service"), ("file", "/etc/prometheus/prometheus.yml")}
        got = mod.adoptable(
            items, set(), (), lambda kind, ident: (kind, ident) in marked or "deepops" in ident
        )
        self.assertEqual(
            sorted(got),
            sorted([
                "unit:docker.prometheus.service", "container:docker.prometheus.service",
                "container:deepops-registry", "file:/etc/prometheus/prometheus.yml",
                "dir:/etc/prometheus", "dir:/etc/deepops/ca",
            ]),
        )  # fmt: skip

    def test_a_recorded_item_needs_no_evidence(self):
        rec, _, _ = run(EMPTY, "client", "present", ["file:/etc/generic.conf"])
        _, orphans, _ = run(rec, "client", "absent", ["file:/etc/generic.conf"])
        self.assertEqual(orphans["file"], ["/etc/generic.conf"])

    def test_a_mount_goes_with_its_last_owner_and_is_adopted(self):
        rec, orphans, _ = run(EMPTY, "client", "present", ["mount:/home", "mount:/sw"])
        rec, orphans, _ = run(rec, "client", "present", ["mount:/home"])
        self.assertEqual(orphans["mount"], ["/sw"], "a mount no longer listed goes")
        _, orphans, _ = run(EMPTY, "client", "absent", ["mount:/scratch"])
        self.assertEqual(orphans["mount"], ["/scratch"], "mounts adopt like files")

    def test_absent_adopts_no_package_it_was_not_told_is_its_own(self):
        # python3-docker, unrecorded on this host, may serve a role that records nothing.
        _, orphans, _ = run(EMPTY, "old", "absent", ["package:python3-docker"])
        self.assertEqual(orphans["package"], [])
        rec, _, _ = run(EMPTY, "old", "present", ["package:python3-docker"])
        self.assertEqual(run(rec, "old", "absent")[1]["package"], ["python3-docker"], "recorded: freed")

    def test_adoption_never_takes_an_item_another_component_needs(self):
        rec, _, _ = run(EMPTY, "web", "present", ["package:nginx"])
        _, orphans, _ = run(rec, "old", "absent", ["package:nginx"])
        self.assertEqual(orphans["package"], [])


PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: component_record
      vars:
        component_record_path: "{{ record }}"
        component_record_name: demo
        component_record_action: "{{ 'begin' if action == 'present' else action }}"
        component_record_items: "{{ items }}"
        component_record_legacy: "{{ legacy | default({}) }}"
    - ansible.builtin.include_role:
        name: component_record
      vars:
        component_record_path: "{{ record }}"
        component_record_name: demo
        component_record_action: present
        component_record_items: "{{ items }}"
      when: action == 'present'
    - ansible.builtin.debug:
        msg: "REMOVED={{ component_record_removed | to_json | b64encode }}"
"""


class Sources(unittest.TestCase):
    """The source digest present records (component_source.py), and when it is kept."""

    def test_present_records_it_and_begin_and_a_bare_present_keep_it(self):
        first, _, _ = mod.apply(EMPTY, "c", "present", [], "1", source="aaaa", record_source="rrrr")
        self.assertEqual(first["components"]["c"], {"state": "present", "version": "1", "source": "aaaa"})
        self.assertEqual(first["record_source"], "rrrr")
        begun, _, _ = mod.apply(first, "c", "begin", ["file:/x"], "2")
        self.assertEqual(begun["components"]["c"]["source"], "aaaa", "an unfinished run keeps the old one")
        again, _, _ = mod.apply(begun, "c", "present", ["file:/x"], "2")
        self.assertEqual(again["components"]["c"]["source"], "aaaa", "a partial run records no new one")
        self.assertEqual(again["record_source"], "rrrr")
        newer, _, _ = mod.apply(again, "c", "present", ["file:/x"], "2", source="bbbb")
        self.assertEqual(newer["components"]["c"]["source"], "bbbb")

    def test_a_new_digest_alone_is_no_change(self):
        first, _, _ = mod.apply(EMPTY, "c", "present", [], "1", source="aaaa")
        newer, _, _ = mod.apply(first, "c", "present", [], "1", source="bbbb", record_source="r")
        self.assertNotEqual(newer, first)
        self.assertEqual(mod.bookkeeping(newer), mod.bookkeeping(first))

    def test_a_plays_end_records_present_components_and_managed_roles(self):
        """action sources (tasks_from: sources): what a whole play deployed."""
        base, _, _ = mod.apply(EMPTY, "c", "present", ["file:/x"], "1")
        base, _, _ = mod.apply(base, "d", "begin", ["file:/y"], "1")
        got, orphans, _ = mod.apply(base, "", "play", [], "", source={"c": "aaaa", "d": "dddd", "gone": "g"},
                                    record_source="rrrr", managed={"sshd": "ssss"})  # fmt: skip
        self.assertEqual(got["components"]["c"]["source"], "aaaa")
        self.assertNotIn("source", got["components"]["d"], "installing: not deployed yet")
        self.assertNotIn("gone", got["components"], "an absent component is never brought back")
        self.assertEqual((got["managed"], got["record_source"]), ({"sshd": "ssss"}, "rrrr"))
        self.assertEqual(got["items"], base["items"])
        self.assertFalse(any(orphans.values()))
        self.assertEqual(mod.bookkeeping(got), mod.bookkeeping(base), "bookkeeping, never a change")
        kept, _, _ = mod.apply(got, "c", "present", ["file:/x"], "1")
        self.assertEqual((kept["managed"], kept["components"]["c"]["source"]), ({"sshd": "ssss"}, "aaaa"))


class Looked(unittest.TestCase):
    """A whole deploy that finds a host without the hardware a component needs: neither never
    deployed there, nor asked for the version its image brought (CPU nodes that boot
    the GPU nodes' image, 2026-12-27)."""

    FACT = {"kind": "gpus", "fact": {"count": 0}}

    def play(self, data, without, digest="aaaa"):
        return mod.apply(data, "", "play", [], "", source={"toolkit": digest}, without=without)[0]

    def test_a_component_the_host_has_no_hardware_for_is_noted_and_never_brought_back(self):
        got = self.play(EMPTY, {"toolkit": self.FACT})
        self.assertEqual(got["looked"], {"toolkit": {"source": "aaaa", **self.FACT}})
        self.assertEqual(got["components"], {})
        again = self.play(got, {"toolkit": self.FACT})
        self.assertEqual(again, got)
        self.assertEqual(mod.bookkeeping(got), mod.bookkeeping(EMPTY), "bookkeeping, never a change")

    def test_what_the_image_brought_stays_recorded_with_its_packages(self):
        image, _, _ = mod.apply(EMPTY, "toolkit", "present", ["package:toolkit"], "1.20.2-1")
        got = self.play(image, {"toolkit": self.FACT})
        self.assertEqual(got["items"], image["items"], "nobody else's to purge")
        self.assertEqual(got["components"]["toolkit"]["version"], "1.20.2-1")
        self.assertIn("toolkit", got["looked"])

    def test_the_note_goes_with_a_play_that_finds_the_hardware_and_stays_with_any_other_call(self):
        got = self.play(EMPTY, {"toolkit": self.FACT})
        for action in ("begin", "present", "claim", "absent"):
            other, _, _ = mod.apply(got, "other", action, ["file:/x"], "1")
            self.assertEqual(other["looked"], got["looked"], action)
        there, _, _ = mod.apply(got, "toolkit", "present", ["package:toolkit"], "1.20.3-1")
        self.assertNotIn("looked", self.play(there, {}))
        self.assertEqual(self.play(got, {}, digest="")["looked"], got["looked"], "no digest: nothing known")


class Named(unittest.TestCase):
    """The packages a play's installs named (action named, tasks_from: sources), by the
    role that asked: what host_baseline never takes for a hand install."""

    def test_names_add_up_and_a_whole_role_names_exactly_what_it_named_now(self):
        first, orphans, _ = mod.apply(EMPTY, "", "play", [], "", named={"slurm": ["munge", "slurmd"]})
        self.assertEqual(first["named"], {"slurm": ["munge", "slurmd"]})
        self.assertFalse(any(orphans.values()), "naming removes nothing")
        self.assertEqual(mod.bookkeeping(first), mod.bookkeeping(EMPTY), "bookkeeping, never a change")
        part, _, _ = mod.apply(first, "", "play", [], "", named={"slurm": ["hwloc"], "nfs": ["nfs-common"]})
        self.assertEqual(part["named"], {"nfs": ["nfs-common"], "slurm": ["hwloc", "munge", "slurmd"]},
                         "a run of a part (--tags, a tasks_from) only adds")  # fmt: skip
        whole, _, _ = mod.apply(
            part, "", "play", [], "", named={"slurm": ["slurmd"]}, whole=["slurm", "sshd"]
        )
        self.assertEqual(whole["named"], {"nfs": ["nfs-common"], "slurm": ["slurmd"]},
                         "a whole run: what the role no longer installs leaves, another role's stays")  # fmt: skip
        none, _, _ = mod.apply(whole, "", "play", [], "", named={}, whole=["slurm", "nfs"])
        self.assertNotIn("named", none, "a role that installs nothing any more names nothing")
        self.assertEqual(mod.apply(whole, "", "play", [], "", named={"slurm": ["slurmd"]})[0], whole,
                         "a converged rerun writes nothing")  # fmt: skip

    def test_the_names_outlive_every_other_action_and_go_with_their_component(self):
        base, _, _ = mod.apply(EMPTY, "", "play", [], "", named={"c": ["a"], "other": ["b"]})
        for action in ("begin", "present"):
            base, _, _ = mod.apply(base, "c", action, ["file:/x"], "1")
            self.assertEqual(base["named"], {"c": ["a"], "other": ["b"]}, action)
        base, _, _ = mod.apply(base, "claimer", "claim", ["file:/y"], "")
        base, _, _ = mod.apply(base, "", "play", [], "", source={"c": "aaaa"})
        self.assertEqual(base["named"], {"c": ["a"], "other": ["b"]})
        gone, _, _ = mod.apply(base, "c", "absent", [], "")
        self.assertEqual(gone["named"], {"other": ["b"]}, "a component that leaves names nothing")


class Claims(unittest.TestCase):
    """What deepops writes besides its components (action claim, tasks_from: claim), and
    the files it edits in place (edit: items): recorded for the hand-change report and
    stale_files, never removed (2026-12-03: thirteen such files were a special list in
    roles/host_drift instead of in their roles' records)."""

    def test_a_claim_is_the_owners_whole_set_and_removes_nothing(self):
        rec, orphans, _ = run(EMPTY, "sshd", "claim", ["file:/etc/a", "edit:/etc/b"])
        self.assertEqual(rec["items"], {"edit:/etc/b": ["sshd"], "file:/etc/a": ["sshd"]})
        self.assertEqual(rec["components"], {}, "a claim is no component")
        rec, orphans, _ = run(rec, "sshd", "claim", ["file:/etc/c"])
        self.assertEqual(rec["items"], {"file:/etc/c": ["sshd"]})
        self.assertFalse(any(orphans.values()), "a claim lets go of /etc/a without removing it")

    def test_a_repository_goes_with_the_last_role_that_names_its_files(self):
        # docker names its repository's files; the repository claims one more (a .gpg key):
        # both stayed on a host after the role went (the web portal's, 2026-12-13).
        files = ["file:/etc/apt/x.sources", "file:/etc/apt/x.asc"]
        rec, _, _ = run(EMPTY, "c", "present", files)
        rec, _, _ = run(rec, "package_repo:x", "claim", [*files, "file:/etc/apt/x.gpg"])
        gone, orphans, _ = run(rec, "c", "absent")
        self.assertEqual(orphans["file"], ["/etc/apt/x.asc", "/etc/apt/x.gpg", "/etc/apt/x.sources"])
        self.assertEqual(gone["items"], {})
        # Another one that names one of its files keeps the whole repository.
        both, _, _ = run(rec, "d", "present", files[:1])
        kept, orphans, _ = run(both, "c", "absent")
        self.assertEqual(orphans["file"], [])
        self.assertEqual(sorted(kept["items"]), sorted([*files, "file:/etc/apt/x.gpg"]))
        # One several roles add and none names (cuda, EPEL) stays when one of them goes.
        shared, _, _ = run(EMPTY, "package_repo:y", "claim", ["file:/etc/apt/y.sources"])
        shared, _, _ = run(shared, "c", "present", ["package:p"])
        left, orphans, _ = run(shared, "c", "absent")
        self.assertEqual(
            (orphans["file"], left["items"]), ([], {"file:/etc/apt/y.sources": ["package_repo:y"]})
        )

    def test_a_managed_roles_claim_holds_a_file(self):
        rec, _, _ = run(EMPTY, "c", "present", ["file:/etc/x"])
        rec, _, _ = run(rec, "sshd", "claim", ["file:/etc/x"])
        rec, orphans, _ = run(rec, "c", "absent")
        self.assertEqual((orphans["file"], rec["items"]), ([], {"file:/etc/x": ["sshd"]}))

    def test_a_writers_own_claim_goes_with_the_last_component(self):
        # cluster_tools_lib claims each command it installs by the command's own name; a
        # role that installed one and goes left it behind (ssh_rate, 2026-12-12).
        cmd = "cluster_command:/usr/local/libexec/x"
        rec, _, _ = run(EMPTY, "c", "present", ["file:/usr/local/libexec/x", "file:/etc/c"])
        rec, _, _ = run(rec, cmd, "claim", ["file:/usr/local/libexec/x"])
        gone, orphans, _ = run(rec, "c", "absent")
        self.assertEqual(orphans["file"], ["/etc/c", "/usr/local/libexec/x"])
        self.assertEqual(gone["items"], {})
        dropped, orphans, _ = run(rec, "c", "present", ["file:/etc/c"])
        self.assertEqual(orphans["file"], ["/usr/local/libexec/x"], "a version that no longer installs it")
        # Two components share it: the claim stays with the one left.
        both, _, _ = run(rec, "d", "present", ["file:/usr/local/libexec/x"])
        one, orphans, _ = run(both, "c", "absent")
        self.assertEqual(orphans["file"], ["/etc/c"])
        self.assertEqual(one["items"], {"file:/usr/local/libexec/x": [cmd, "d"]})
        # A command only a claim installs (a role that is no component) is never removed.
        alone, orphans, _ = run(EMPTY, cmd, "claim", ["file:/usr/local/libexec/x"])
        self.assertFalse(any(orphans.values()))

    def test_an_edited_file_is_never_an_orphan_to_remove(self):
        rec, _, _ = run(EMPTY, "c", "present", ["edit:/etc/login.defs", "file:/etc/own"])
        rec, orphans, _ = run(rec, "c", "present", [])
        self.assertEqual((orphans["edit"], orphans["file"]), ([], ["/etc/own"]))
        self.assertNotIn("edit:/etc/login.defs", rec["items"])
        rec, _, _ = run(EMPTY, "c", "present", ["edit:/etc/login.defs"])
        rec, orphans, _ = run(rec, "c", "absent", ["edit:/etc/login.defs"])
        self.assertEqual(orphans["edit"], [])


class Malformed(unittest.TestCase):
    """An item is one of its kinds with an absolute, normalised path or its kind's name: a
    task result's text in the items once left the real file out of the record, and the
    file was removed as an orphan."""

    def test_the_shape_of_each_kind(self):
        good = ["file:/var/run/cdi/nvidia.yaml", "dir:/etc/x", "edit:/etc/login.defs", "mount:/scratch",
                "package:libc6:i386", "package:datacenter-gpu-manager*", "unit:slapd", "unit:a@b.service",
                "container:docker.grafana.service"]  # fmt: skip
        bad = ["file:{'changed': False, 'stat': {'exists': False}}", "file:{{ deepops_cache_dir }}/k",
               "file:relative", "file:/a/../b", "file:/a/", "dir:/", "file://x", "file:", "file:/a\nb",
               "socket:/x", "nokind", "unit:a b", "package:a;b", "container:/x"]  # fmt: skip
        self.assertEqual([i for i in good if mod.malformed(i)], [])
        self.assertEqual([i for i in bad if not mod.malformed(i)], [])

    def test_a_malformed_item_the_record_held_leaves_it_and_is_never_removed(self):
        garbage = "file:{'changed': False, 'stat': {'exists': False}}"
        held = {"components": {"c": {"state": "present", "version": ""}}, "items": {garbage: ["c"]}}
        rec, orphans, _ = run(held, "c", "present", ["file:/run/cdi/x.yaml"])
        self.assertEqual(orphans["malformed"], [garbage])
        self.assertEqual(orphans["file"], [], "nothing to remove for it")
        self.assertEqual(rec["items"], {"file:/run/cdi/x.yaml": ["c"]})


class Trees(unittest.TestCase):
    """A tree: item, a directory its component owns whole, goes with its contents, and only
    from the host whose record holds the component."""

    def test_the_old_file_item_of_a_tree_leaves_the_record_and_the_tree_stays(self):
        held = {"components": {"c": {"state": "present", "version": ""}}, "items": {"file:/sw/c": ["c"]}}
        begun, orphans, _ = run(held, "c", "begin", ["tree:/sw/c"])
        self.assertFalse(any(orphans.values()))
        rec, orphans, _ = run(begun, "c", "present", ["tree:/sw/c"])
        self.assertFalse(any(orphans.values()), "nothing of the tree is removed")
        self.assertEqual(rec["items"], {"tree:/sw/c": ["c"]})
        # Absent on a record from before tree: items.
        self.assertEqual(run(held, "c", "absent", ["tree:/sw/c"])[1]["tree"], ["/sw/c"])

    def test_a_host_that_did_not_install_it_never_takes_it(self):
        self.assertEqual(run(EMPTY, "c", "absent", ["tree:/sw/c"])[1]["tree"], [])

    def test_it_stays_while_the_record_names_a_path_in_it_or_a_tree_around_it(self):
        for other in ("file:/sw/c/x", "mount:/sw/c/m", "edit:/sw/c", "tree:/sw/c/y", "dir:/sw/c"):
            with self.subTest(other=other):
                rec, _, _ = run(EMPTY, "c", "present", ["tree:/sw/c"])
                rec, _, _ = run(rec, "d", "present", [other])
                self.assertEqual(run(rec, "c", "absent")[1]["tree"], [])
        rec, _, _ = run(EMPTY, "c", "present", ["tree:/sw/c/1"])
        rec, _, _ = run(rec, "d", "present", ["tree:/sw/c"])
        self.assertEqual(run(rec, "c", "absent")[1]["tree"], [])

    def test_a_tree_directly_below_the_root_is_malformed(self):
        self.assertTrue(mod.malformed("tree:/sw"))
        self.assertFalse(mod.malformed("tree:/sw/cuda"))


class UnitOrder(unittest.TestCase):
    def test_what_starts_a_service_stops_before_it(self):
        _, orphans, _ = run(
            {"components": {"c": {"state": "present", "version": ""}},
             "items": {"unit:x.service": ["c"], "unit:x.timer": ["c"], "unit:y.socket": ["c"], "unit:a.service": ["c"]}},
            "c", "absent",
        )  # fmt: skip
        self.assertEqual(orphans["unit"], ["x.timer", "y.socket", "a.service", "x.service"])


class Run(unittest.TestCase):
    """The role itself, on files and directories in a scratch directory."""

    def play(self, action, items, check=False, legacy=None, fails=False, image=False):
        argv = ["ansible-playbook", "-i", "localhost,", str(self.playbook), "-e", json.dumps(
            {"record": str(self.record), "action": action, "items": items, "legacy": legacy or {},
             "deepops_image_build": image})]  # fmt: skip
        env = unrecorded.env(ANSIBLE_CALLBACK_RESULT_FORMAT="json")
        env["PATH"] = f"{self.base}/bin:{env['PATH']}"
        done = subprocess.run(argv + (["--check"] if check else []), cwd=ROOT, capture_output=True, text=True,
                              env=env, timeout=unrecorded.TIMEOUT)  # fmt: skip
        if fails:
            self.assertNotEqual(done.returncode, 0, done.stdout[-3000:])
            self.output = done.stdout + done.stderr
            return None
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        self.output = done.stdout
        # What the file removal was given (no such task: nothing).
        self.removal_log = "".join(
            re.findall(
                r"TASK \[component_record : Remove files\][^\n]*\n(.*?)(?=\nTASK |\Z)", done.stdout, re.S
            )
        )
        encoded = re.search(r"REMOVED=([A-Za-z0-9+/=]+)", done.stdout).group(1)
        self.removed = json.loads(base64.b64decode(encoded))
        return int(done.stdout.rsplit("changed=", 1)[1].split()[0])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.playbook = self.base / "play.yml"
        self.playbook.write_text(PLAY)
        self.record = self.base / "record.fact"
        (self.base / "conf").mkdir()
        for name in ("a", "b"):
            (self.base / "conf" / name).write_text(name)
        (self.base / "data").mkdir()
        (self.base / "data" / "keep").write_text("data")

    def test_a_failed_unit_s_failure_goes_with_its_file(self):
        """systemd keeps a failed unit listed after its file went: an alert nobody could mend."""
        units = self.base / "etc/systemd/system"
        units.mkdir(parents=True)
        for name in ("failed.service", "fine.service", "fine.timer"):
            (units / name).write_text("[Unit]\n")
        said = self.base / "systemctl.log"
        (self.base / "bin").mkdir(exist_ok=True)
        (self.base / "bin/systemctl").write_text(
            f'#!/bin/sh\n[ "$1" = is-failed ] && {{ [ "$4" = failed.service ]; exit; }}\n'
            f'[ "$1" = reset-failed ] && echo "$3" >> {said}\nexit 0\n'
        )
        (self.base / "bin/systemctl").chmod(0o755)
        self.play("present", [f"file:{units}/{n}" for n in ("failed.service", "fine.service", "fine.timer")])
        self.play("absent", [], check=True)
        self.assertFalse(said.exists(), "--check forgets nothing")
        self.play("absent", [])
        self.assertEqual(said.read_text().split(), ["failed.service"])

    def test_present_rerun_shrink_absent(self):
        conf = self.base / "conf"
        items = [f"file:{conf}/a", f"file:{conf}/b", f"dir:{conf}", f"dir:{self.base}/data"]
        self.assertGreater(self.play("present", items), 0)
        self.assertEqual(self.play("present", items), 0, "a converged rerun changes nothing")
        self.play("present", items[1:], check=True)
        self.assertTrue((conf / "a").exists(), "--check removes nothing")
        self.play("present", items[1:])
        self.assertFalse((conf / "a").exists(), "what the new set no longer needs goes")
        self.play("absent", [])
        self.assertEqual(self.removed["file"], [f"{conf}/b"])
        self.assertEqual(self.removed["dir"], [str(conf)], "only what was there")
        self.assertFalse(conf.exists(), "an emptied directory goes")
        self.assertTrue((self.base / "data" / "keep").exists(), "a directory with anything in it stays")
        self.assertEqual(json.loads(self.record.read_text()), EMPTY)
        self.assertEqual(self.play("absent", []), 0)
        # Adopted on a host that never had them: orphans, but nothing removed.
        self.assertEqual(self.play("absent", [f"file:{conf}/never"]), 0)
        self.assertEqual(self.removed["file"], [], "an adopted orphan that was never there")
        # A directory named deepops a host never had is no evidence: a preview of the
        # removal on such a host (grafana's dashboards on a node without Grafana) is clean.
        self.assertEqual(self.play("absent", [f"dir:{self.base}/dashboards/deepops"], check=True), 0)

    def test_a_silent_docker_stops_a_host_and_no_node_image(self):
        # No daemon runs in an image: the container a component let go there was asked for,
        # and the build of every image stopped at it (2026-12-27).
        docker = self.base / "bin" / "docker"
        docker.parent.mkdir()
        docker.write_text("#!/bin/sh\necho 'failed to connect to the docker API' >&2\nexit 1\n")
        docker.chmod(0o755)
        self.play("present", ["container:c"])
        self.play("absent", [], fails=True)
        self.assertIn("Docker does not answer", self.output)
        self.assertIn("container:c", json.loads(self.record.read_text())["items"], "kept for the next run")
        self.play("absent", [], image=True)
        self.assertEqual(self.removed["container"], [])
        self.assertEqual(json.loads(self.record.read_text()), EMPTY)

    def test_a_record_that_cannot_be_read_is_named_and_left(self):
        # "Expecting value: line 1 column 1 (char 0); nothing done" named no file.
        for text in ("", "[]"):
            with self.subTest(text=text):
                self.record.write_text(text)
                self.play("present", [], fails=True)
                self.assertIn(self.record.name, self.output)
                self.assertIn("nothing done", self.output)
                self.assertEqual(self.record.read_text(), text)

    def test_malformed_items_are_refused_before_anything_is_removed(self):
        conf = self.base / "conf"
        items = [f"file:{conf}/a", f"file:{conf}/b"]
        self.play("present", items)
        before = self.record.read_text()
        self.play(
            "present", ["file:{'changed': False, 'stat': {'exists': False}}", f"file:{conf}/b"], fails=True
        )
        self.assertTrue((conf / "a").exists(), "the item it stood for is not removed")
        self.assertEqual(self.record.read_text(), before)

    def test_a_record_with_a_malformed_item_is_repaired_by_the_next_good_run(self):
        """The state a run that recorded a stat result left: its garbage item, the real
        file's item gone. The next run with the right items drops the garbage without a
        removal, records the file again and keeps it."""
        conf = self.base / "conf"
        garbage = "file:{'changed': False, 'stat': {'exists': False}}"
        self.record.write_text(json.dumps({
            "components": {"demo": {"state": "present", "version": ""}},
            "items": {garbage: ["demo"], f"file:{conf}/b": ["demo"]},
        }))  # fmt: skip
        self.play("present", [f"file:{conf}/a", f"file:{conf}/b"])
        self.assertNotIn("'changed': False, 'stat'", self.removal_log, "no removal is tried for it")
        self.assertIn("dropped without a removal", self.output)
        self.assertEqual(self.removed["file"], [])
        self.assertTrue((conf / "a").exists() and (conf / "b").exists())
        self.assertEqual(
            json.loads(self.record.read_text())["items"],
            {f"file:{conf}/a": ["demo"], f"file:{conf}/b": ["demo"]},
        )
        self.assertEqual(self.play("present", [f"file:{conf}/a", f"file:{conf}/b"]), 0, "then nothing to do")

    def test_a_file_item_naming_a_directory_is_refused_before_anything_is_removed(self):
        """A name part rendered empty makes a file item the directory itself (the
        textfile directory, every other role's files in it)."""
        conf = self.base / "conf"
        self.play("present", [f"file:{conf}/a", f"file:{conf}/b"])
        before = self.record.read_text()
        self.play("present", [f"file:{conf}", f"file:{conf}/b"], fails=True)
        self.assertTrue((conf / "a").exists() and (conf / "b").exists())
        self.assertEqual(self.record.read_text(), before)

    def test_a_record_holding_a_directory_or_a_relative_item_removes_nothing(self):
        conf = self.base / "conf"
        self.record.write_text(json.dumps({
            "components": {"demo": {"state": "present", "version": ""}},
            "items": {f"file:{conf}": ["demo"], "file:conf/a": ["demo"], f"file:{conf}/b": ["demo"]},
        }))  # fmt: skip
        self.play("present", [f"file:{conf}/a"])
        self.assertEqual(
            self.removed["file"], [f"{conf}/b"], "only the file the record holds and no longer needs"
        )
        self.assertTrue((conf / "a").exists() and conf.is_dir())
        self.assertIn("a directory on this host", self.output)
        self.assertEqual(json.loads(self.record.read_text())["items"], {f"file:{conf}/a": ["demo"]})
        self.assertEqual(self.play("present", [f"file:{conf}/a"]), 0, "then nothing to do")

    def test_a_tree_recorded_as_a_file_is_kept_by_present_and_removed_by_absent(self):
        tree, outside = self.base / "data", self.base / "conf"
        (tree / "sub").mkdir()
        (tree / "link").symlink_to(outside)
        item = [f"tree:{tree}"]
        self.assertEqual(self.play("absent", item), 0, "no record here: another host's tree")
        self.record.write_text(json.dumps({
            "components": {"demo": {"state": "present", "version": ""}}, "items": {f"file:{tree}": ["demo"]},
        }))  # fmt: skip
        self.play("present", item)
        self.assertTrue((tree / "keep").exists() and (tree / "sub").is_dir())
        self.assertEqual(json.loads(self.record.read_text())["items"], {item[0]: ["demo"]})
        self.assertEqual(self.play("present", item), 0)
        self.play("absent", item, check=True)
        self.assertTrue((tree / "keep").exists(), "--check removes nothing")
        self.play("absent", item)
        self.assertEqual(self.removed["tree"], [str(tree)])
        self.assertFalse(tree.exists())
        self.assertTrue((outside / "a").exists(), "a link in it is not followed")

    def test_a_tree_that_is_a_packages_a_link_or_holds_a_mount_is_refused(self):
        self.play("present", ["tree:/usr/share"], fails=True)
        link = self.base / "link"
        link.symlink_to(self.base / "data")
        self.play("present", [f"tree:{link}"], fails=True)
        self.assertFalse(self.record.exists())
        # /sys/fs holds mounts on every host.
        if Path("/sys/fs/cgroup").is_mount():
            held = {
                "components": {"demo": {"state": "present", "version": ""}},
                "items": {"tree:/sys/fs": ["demo"]},
            }
            self.record.write_text(json.dumps(held))
            self.play("absent", [], check=True, fails=True)
            self.assertEqual(json.loads(self.record.read_text()), held)

    def test_a_removal_that_fails_keeps_the_record_for_the_next_run(self):
        """The record is written after the orphans are gone: written first, a failed
        removal lost them from it, and no later run would remove them."""
        conf = self.base / "conf"
        items = [f"file:{conf}/a", f"file:{conf}/b"]
        self.play("present", items)
        recorded = json.loads(self.record.read_text())
        conf.chmod(0o500)  # the files cannot go
        try:
            self.play("absent", [], fails=True)
            self.assertEqual(json.loads(self.record.read_text()), recorded, "the record as it was")
        finally:
            conf.chmod(0o755)
        self.play("absent", [])
        self.assertEqual(sorted(self.removed["file"]), sorted(i.split(":", 1)[1] for i in items))
        self.assertEqual(json.loads(self.record.read_text()), EMPTY)

    def test_absent_removes_an_earlier_versions_unmarked_file_only_in_its_shape(self):
        conf = self.base / "conf"
        old, edited = conf / "old.conf", conf / "edited.conf"
        old.write_text('action(type="omfwd" Target="m" Port="514" Protocol="tcp")\n')
        edited.write_text('action(type="omfwd" Target="m" Port="514" Protocol="tcp")\n*.* @@b:514\n')
        shape = [r'action\(type="omfwd" Target="[^"]+" Port="\d+" Protocol="(tcp|udp)"\)\n?']
        items = [f"file:{old}", f"file:{edited}"]
        legacy = {str(old): shape, str(edited): shape}
        self.play("absent", items, check=True, legacy=legacy)
        self.assertTrue(old.exists(), "--check removes nothing")
        self.play("absent", items, legacy=legacy)
        self.assertEqual(self.removed["file"], [str(old)])
        self.assertTrue(edited.exists(), "a file edited by hand is the site's")
        # present writes and records as before; the shape matters only to absent.
        self.assertGreater(self.play("present", [f"file:{edited}"], legacy={str(edited): shape}), 0)


SOURCE_PLAY = """
- hosts: all
  connection: local
  gather_facts: false
  vars:
    component_record_path: "{{ record }}-{{ inventory_hostname }}"
    component_record_become: false  # the test's own record, written as the operator
  tasks:
    - name: Fail a host first, when asked
      ansible.builtin.fail:
      when: inventory_hostname in (fail_hosts | default([]))
    - ansible.builtin.include_role:
        name: component_record
      vars:
        component_record_name: chrony
        component_record_action: present
      tags: [always]
    - name: Notify the restart
      ansible.builtin.debug:
      changed_when: true
      notify: Restart
    # An install as a role's task makes it: asked of the package manager only (check_mode),
    # named all the same.
    - name: Install a package (it is there on every host)
      repo_package: {use: "{{ pkg_mgr }}", name: "{{ install | default('bash') }}", state: present}
      check_mode: true
      when: install | default('bash') | length > 0
  handlers:
    - name: Restart
      ansible.builtin.fail:
      when: inventory_hostname in (handler_fails | default([]))
  post_tasks:
    # The play applies deepops_chrony (a component) and sshd (a managed role) whole, as
    # far as the record is concerned: named, never run, so the test changes no host.
    - ansible.builtin.include_role:
        name: component_record
        tasks_from: sources
      vars:
        component_record_sources_also: [deepops_chrony, sshd]
"""


class RunSources(unittest.TestCase):
    """A play's end (tasks_from: sources) records the digests component_source.py gives
    for each host still in the play; --tags or --check keep the ones recorded before, and
    a host that failed, in a task or a handler, or was left out by --limit records none."""

    def variables(self):
        """What every run of the plays is given: the record, and this host's package manager."""
        return json.dumps({"record": str(self.record), "pkg_mgr": controller_platform.pkg_mgr()})

    def play(self, *extra, ok=True):
        argv = ["ansible-playbook", "-i", str(self.config / "inventory"), str(self.playbook),
                "-e", self.variables(), *extra]  # fmt: skip
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(),
                              timeout=unrecorded.TIMEOUT)  # fmt: skip
        if ok:
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        return done

    def recorded(self, host="a", name="chrony"):
        path = Path(f"{self.record}-{host}")
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        if name in data["components"]:
            return data["components"][name].get("source")
        return (data.get("managed") or {}).get(name)

    def expected(self, host="a", name="chrony"):
        import component_source

        return component_source.sources(self.config, hosts=[host], names=[name])[host][name]

    def setUp(self):
        import local_scratch

        self.base = local_scratch.directory("record-sources")
        self.addCleanup(local_scratch.remove, self.base)
        self.config = self.base / "config"
        (self.config / "group_vars").mkdir(parents=True)
        (self.config / "inventory").write_text("a\nb\n")
        self.playbook = self.base / "play.yml"
        self.playbook.write_text(SOURCE_PLAY)
        self.record = self.base / "record"

    def set_upstream(self, value):
        (self.config / "group_vars" / "all.yml").write_text(f"chrony_upstream: [{value}]\n")

    def test_only_a_whole_run_records_a_new_digest(self):
        self.set_upstream("ntp.example.invalid")
        self.play()
        first = self.recorded()
        self.assertEqual(first, self.expected())
        self.assertEqual(self.recorded(name="sshd"), self.expected(name="sshd"), "a managed role too")
        self.set_upstream("other.example.invalid")
        self.assertNotEqual(self.expected(), first, "the config value is part of it")
        self.play("--tags", "never-a-tag")
        self.assertEqual(self.recorded(), first, "--tags")
        self.play("--check")
        self.assertEqual(self.recorded(), first, "--check")

    def test_a_host_left_out_by_limit_keeps_its_digest_until_a_whole_run(self):
        self.set_upstream("ntp.example.invalid")
        self.play()
        first = self.recorded()
        self.set_upstream("other.example.invalid")
        self.play("--limit", "b")
        self.assertEqual(self.recorded(), first, "--limit: a did not run")
        self.assertEqual(self.recorded("b"), self.expected("b"), "--limit: b did")
        self.play()
        self.assertEqual(self.recorded(), self.expected())

    def test_a_host_with_nothing_to_install_records_the_component(self):
        self.set_upstream("ntp.example.invalid")
        old = """        name: component_record
      vars:
        component_record_name: chrony
        component_record_action: present
"""
        self.assertIn(old, SOURCE_PLAY)
        new = """        name: component_record
        tasks_from: nothing
      vars:
        component_record_name: chrony
"""
        self.playbook.write_text(SOURCE_PLAY.replace(old, new))
        # b holds it already, installed while it had what the component needs.
        held = {"components": {"chrony": {"state": "present", "version": "1"}},
                "items": {"file:/nonexistent/chrony.conf": ["chrony"]}}  # fmt: skip
        Path(f"{self.record}-b").write_text(json.dumps(held))
        self.play()
        self.assertEqual(self.recorded(), self.expected())
        data = json.loads(Path(f"{self.record}-b").read_text())
        self.assertEqual(data["items"], held["items"], "what the host runs on stays")
        self.assertEqual(data["components"]["chrony"]["version"], "1")
        before = Path(f"{self.record}-a").read_bytes()
        self.play()
        self.assertEqual(Path(f"{self.record}-a").read_bytes(), before, "a rerun writes nothing")

    def named(self, host="a"):
        return json.loads(Path(f"{self.record}-{host}").read_text()).get("named", {})

    def test_what_the_plays_installs_named_is_recorded(self):
        self.set_upstream("ntp.example.invalid")
        self.play()
        own = str(self.playbook)  # a play's own task counts under its file
        self.assertEqual(self.named(), {own: ["bash"]})
        self.play("-e", "install=tar")
        self.assertEqual(self.named(), {own: ["bash", "tar"]}, "no role of the play: its names only add up")

    def test_a_role_applied_whole_names_what_it_named_this_run(self):
        self.set_upstream("ntp.example.invalid")
        self.play()
        own = str(self.playbook)
        path = Path(f"{self.record}-a")
        data = json.loads(path.read_text())
        data["named"].update({"sshd": ["openssh-server", "gone"], "nfs": ["nfs-common"]})
        path.write_text(json.dumps(data))
        self.play("--check")
        self.assertEqual(self.named()["sshd"], ["openssh-server", "gone"], "--check writes nothing")
        self.play()
        self.assertEqual(self.named(), {own: ["bash"], "nfs": ["nfs-common"]},
                         "sshd, applied whole, named nothing this run; nfs is not this play's")  # fmt: skip

    def test_a_host_whose_handler_fails_records_nothing(self):
        self.set_upstream("ntp.example.invalid")
        self.play()
        first = self.recorded("b")
        self.set_upstream("other.example.invalid")
        self.play("-e", json.dumps({"handler_fails": ["b"]}), ok=False)
        self.assertEqual(self.recorded("b"), first, "its restart failed: not deployed")
        self.assertEqual(self.recorded("a"), self.expected("a"), "the other host ran it all")

    def test_a_host_that_fails_a_task_records_nothing(self):
        self.set_upstream("ntp.example.invalid")
        self.play()
        first = self.recorded("a")
        self.set_upstream("other.example.invalid")
        self.play("-e", json.dumps({"fail_hosts": ["a"]}), ok=False)
        self.assertEqual(self.recorded("a"), first, "a task failed: not deployed")
        self.assertEqual(self.recorded("b"), self.expected("b"))

    def test_the_implicit_localhost_records_nothing_and_stops_nothing(self):
        # 2026-11-29: ara-server.yml (hosts: localhost, not in the inventory) failed here,
        # its host having no inventory_dir
        local = self.base / "local.yml"
        local.write_text(SOURCE_PLAY.replace("- hosts: all", "- hosts: localhost", 1))
        argv = ["ansible-playbook", "-i", str(self.config / "inventory"), str(local),
                "-e", self.variables()]  # fmt: skip
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(),
                              timeout=unrecorded.TIMEOUT)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        self.assertIsNone(self.recorded("localhost"), "no source digests for a host outside the inventory")

    def readers(self, *units, ok=True):
        """A run whose record is the host's own (deepops_component_record), with UNITS as
        what exports it."""
        extra = {"deepops_component_record": "{{ record }}-{{ inventory_hostname }}",
                 "deepops_component_record_readers": list(units)}  # fmt: skip
        return self.play("-e", json.dumps(extra), ok=ok)

    def test_a_written_record_runs_what_exports_it_and_a_converged_rerun_does_not(self):
        # 2026-11-26: the new digests showed a day late, at the daily measurement
        self.set_upstream("ntp.example.invalid")
        absent = {"name": "deepops-test-not-installed.service", "textfile": "x.prom",
                  "playbook": "playbooks/x.yml", "on": True}  # fmt: skip

        def ran():
            done = self.readers(absent)
            return "deepops-test-not-installed.service is not on a yet" in done.stdout + done.stderr

        self.assertTrue(ran(), "written: run")
        self.assertFalse(ran(), "unchanged: left")
        self.set_upstream("other.example.invalid")  # a new digest alone: written, no change
        self.assertTrue(ran())

    def test_a_reader_on_but_not_installed_warns_with_its_playbook_and_off_is_left(self):
        # 2026-11-27: the record's new reader was on no host yet, and the refresh said nothing
        self.set_upstream("ntp.example.invalid")
        reader = {"name": "deepops-test-not-installed.service", "textfile": "x.prom",
                  "playbook": "playbooks/x.yml", "on": True}  # fmt: skip
        done = self.readers(reader)
        out = done.stdout + done.stderr  # a warning goes to stderr
        self.assertIn("deepops-test-not-installed.service is not on a yet", out)
        self.assertIn("run playbooks/x.yml", out)
        self.set_upstream("other.example.invalid")
        done = self.readers({**reader, "on": False})
        self.assertNotIn("is not on a yet", done.stdout + done.stderr, "its role is off here: left")

    def test_a_producer_its_own_role_installs_must_be_there(self):
        self.set_upstream("ntp.example.invalid")
        done = self.readers({"name": "deepops-test-not-installed.service", "textfile": "x.prom"}, ok=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("though the role that runs this installs it", done.stdout)

    def test_a_reader_that_is_not_a_oneshot_fails_the_run(self):
        self.set_upstream("ntp.example.invalid")
        done = self.readers({"name": "systemd-journald.service", "textfile": "x.prom"}, ok=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("systemd-journald.service is not a oneshot that ends", done.stdout)


class RecordOwner(unittest.TestCase):
    """2026-12-02: directory-secrets.yml's play makes the directory's secrets on the
    controller as the operator (become: false); its play-end record took that and failed
    writing /etc/ansible/facts.d (Permission denied). Writing the record never takes the
    play's become: the host's own record is written as root, a test's at its own path not."""

    def test_the_record_is_written_as_its_owner_whatever_the_play(self):
        from ansible_yaml import load, role_defaults

        tasks = load("roles/component_record/tasks/sources.yml")
        writes = [t for t in tasks if "component_record" in t]
        self.assertEqual([t["become"] for t in writes], ["{{ component_record_become }}"])
        self.assertIs(role_defaults("component_record")["component_record_become"], True)

    def test_the_plays_that_run_as_the_operator_still_record(self):
        """The plays this guards: each makes site secrets on the controller as the operator
        (site-secrets.yml: one per kind that has them)."""
        found = []
        from repo_scan import tracked

        for path in tracked("playbooks/**/*.yml"):
            text = path.read_text()
            for play in re.split(r"(?m)^- ", text)[1:]:
                if re.search(r"(?m)^  become: false$", play) and "tasks_from: sources" in play:
                    found.append(str(path.relative_to(ROOT)))
        self.assertEqual(
            found,
            [
                "playbooks/generic/directory-secrets.yml",
                "playbooks/slurm-cluster/site-secrets.yml",
                "playbooks/slurm-cluster/site-secrets.yml",
            ],
        )


if __name__ == "__main__":
    unittest.main()
