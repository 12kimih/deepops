#!/usr/bin/env python3
"""Render the actual MIG apply command without running GPU operations.

Run using the project's Ansible Python environment:
  python tests/mig-hooks/test_hooks.py
"""

import os
from pathlib import Path
import unittest

import yaml

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import canonical, condition, render, same_name  # noqa: E402
from repo_scan import module  # noqa: E402

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
PLAYS = canonical(yaml.safe_load((ROOT / "playbooks/nvidia-software/nvidia-mig.yml").read_text()))
PLAY = PLAYS[0]
APPLY_PLAY = next(p for p in PLAYS if p["hosts"] == "mig_pending")
CHANGE = next(t for t in APPLY_PLAY["tasks"] if "block" in t)
APPLY = next(task for task in CHANGE["block"] if same_name(task.get("name"), "Apply MIG configuration"))
NOTE = next(
    task
    for task in PLAY["tasks"]
    if same_name(task.get("name"), "Note whether a MIG layout is to be applied")
)
DEFAULTS = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())


class Hooks(unittest.TestCase):
    """The apply runs as the package's service.sh does: configuration, hooks and profile in
    the environment, so the package's apply-start hook persists them for the boot-time
    reapply (mig-parted deployments/systemd)."""

    def render(self, values):
        variables = {**DEFAULTS, "inventory_dir": "/cfg", **values}
        for name, value in PLAY["vars"].items():  # the play's, in order, as Ansible would
            variables[name] = render(value, variables)
        # The first play notes the configuration file; the second applies it.
        variables["mig_selected_config"] = render(NOTE["set_fact"]["mig_selected_config"], variables)
        return [render(arg, variables) for arg in module(APPLY)[1]["argv"]]

    def test_the_packaged_hooks_and_the_selected_profile_reach_the_environment(self):
        args = self.render({"mig_manager_profile": "all-1g.10gb"})
        self.assertEqual(args[:5], ["systemd-run", "--wait", "--pipe", "--collect", "--quiet"])
        self.assertIn("--setenv=MIG_PARTED_HOOKS_FILE=/etc/nvidia-mig-manager/hooks.yaml", args)
        self.assertIn("--setenv=MIG_PARTED_CONFIG_FILE=/etc/nvidia-mig-manager/config.yaml", args)
        self.assertIn("--setenv=MIG_PARTED_SELECTED_CONFIG=all-1g.10gb", args)
        self.assertEqual(args[args.index("--") + 1 :], ["nvidia-mig-parted", "apply"])

    def test_the_package_configuration_unless_the_site_names_its_own(self):
        # The package generates config.yaml from the GPUs at every boot (service.sh); a
        # site's own lands at mig_manager_config.
        args = self.render({"mig_manager_config_src": "/cfg/mig.yml"})
        self.assertIn("--setenv=MIG_PARTED_CONFIG_FILE=/etc/nvidia-mig-manager/config.yml", args)

    def test_a_site_hooks_file_with_spaces_stays_one_argument(self):
        args = self.render({"mig_manager_hooks": "/etc/mig/custom hooks.yaml"})
        self.assertIn("--setenv=MIG_PARTED_HOOKS_FILE=/etc/mig/custom hooks.yaml", args)


class Drained(unittest.TestCase):
    """A layout change destroys the GPU instances jobs run in: only the nodes with one
    pending go on, a batch at a time, each drained and empty first."""

    def test_the_apply_runs_serially_on_pending_nodes_after_the_drain_check(self):
        self.assertEqual(APPLY_PLAY["hosts"], "mig_pending")
        self.assertEqual(APPLY_PLAY["serial"], "{{ maintenance_serial | default(1) }}")
        self.assertEqual(APPLY_PLAY["max_fail_percentage"], 0)
        names = [t.get("name") for t in APPLY_PLAY["tasks"]]
        drained = APPLY_PLAY["tasks"][0]
        self.assertEqual(drained["include_role"], {"name": "maintenance", "tasks_from": "require_drained"})
        self.assertLess(0, names.index(CHANGE["name"]))
        self.assertNotIn("serial", PLAY, "the probe and the install stay parallel")

    def test_a_node_joins_the_apply_only_with_a_change_pending(self):
        group = next(t for t in PLAY["tasks"] if "group_by" in t)
        self.assertEqual(group["group_by"]["key"], "mig_pending")
        self.assertEqual(group["when"], "mig_change_pending | bool")
        pending = NOTE["set_fact"]["mig_change_pending"]
        base = {
            "has_mig": {"rc": 0},
            "mig_in_place": {"rc": 0},
            "mig_config_file": "/etc/nvidia-mig-manager/config.yaml",
            "mig_manager_hooks": "/etc/nvidia-mig-manager/hooks.yaml",
            "mig_manager_profile": "all-1g.10gb",
        }
        env = " ".join(render(e, base) for e in NOTE["vars"]["mig_environment"])
        done = {**base, **NOTE["vars"], "mig_persisted": {"stdout": env}}
        self.assertFalse(render(pending, done))
        self.assertTrue(render(pending, {**done, "mig_in_place": {"rc": 1}}))
        self.assertTrue(render(pending, {**done, "mig_persisted": {"stdout": ""}}))
        self.assertFalse(render(pending, {**done, "has_mig": {"rc": 1}}))


class DrmModule(unittest.TestCase):
    """mig-parted cannot reset a GPU while nvidia_drm is loaded (its README, Known Issues):
    the module goes before the apply where the MIG mode changes, and comes back always."""

    def test_it_goes_before_the_apply_and_comes_back_whatever_happened(self):
        unload, apply = CHANGE["block"]
        (load,) = CHANGE["always"]
        self.assertEqual(module(unload)[1]["argv"], ["modprobe", "--remove", "nvidia_drm"])
        self.assertIs(apply, APPLY)
        self.assertEqual(module(load)[1]["argv"], ["modprobe", "nvidia_drm"])
        self.assertEqual(unload["when"], load["when"])

    def test_only_a_loaded_module_and_a_changed_mode_ask_for_it(self):
        for changes, loaded, wanted in ((1, True, True), (0, True, False), (1, False, False)):
            with self.subTest(changes=changes, loaded=loaded):
                seen = {"mig_mode_in_place": {"rc": changes}, "mig_nvidia_drm": {"stat": {"exists": loaded}}}
                self.assertEqual(render(CHANGE["vars"]["mig_drm_in_the_way"], seen), wanted)


class Layout(unittest.TestCase):
    """What counts is the layout as nvidia-mig-parted reads it, never the file's bytes: a comment
    changed in the site's file asked for a drained node (2026-12-27)."""

    ASKED = next(t for t in PLAY["tasks"] if "is in place" in str(t.get("name")))
    SAID = next(t for t in PLAY["tasks"] if "Say why" in str(t.get("name")))

    def test_the_new_file_is_asked_about_before_it_is_written(self):
        args = module(self.ASKED)[1]
        self.assertEqual(args["argv"][-5:-1], ["assert", "-f", "-", "-c"])
        self.assertEqual(self.ASKED["check_mode"], False)
        generated = {"mig_manager_config_src": "", "mig_generated": {"stdout": "version: v1"}}
        self.assertEqual(render(args["stdin"], generated), "version: v1")
        self.assertIn("lookup('ansible.builtin.file', mig_manager_config_src)", args["stdin"])

    def test_a_written_file_alone_is_no_pending_change(self):
        self.assertNotIn("is changed", NOTE["set_fact"]["mig_change_pending"])

    def test_the_reason_is_mig_parteds_own(self):
        said = "Error parsing config file: unmarshal error"
        refused = {"mig_in_place": {"rc": 1, "stderr_lines": [said]}}
        self.assertEqual(render(self.SAID["debug"]["msg"], refused), said)
        self.assertIn("boot-time reapply", render(self.SAID["debug"]["msg"], {"mig_in_place": {"rc": 0}}))


class Specification(unittest.TestCase):
    """The CDI specification lists the MIG devices and follows no change by itself. A run that
    stopped after the change left the old one, on a node with nothing pending any more."""

    def test_the_change_is_noted_before_it_is_made(self):
        names = [t.get("name") for t in APPLY_PLAY["tasks"]]
        note = APPLY_PLAY["tasks"][names.index("Note that the layout changes")]
        self.assertEqual(note["copy"]["dest"], "{{ mig_changed_at }}")
        self.assertLess(names.index("Note that the layout changes"), names.index(CHANGE["name"]))
        self.assertTrue(DEFAULTS["mig_changed_at"].startswith("/run/"), "a boot makes the specification")

    def test_a_node_with_nothing_pending_makes_up_for_it(self):
        task = next(t for t in PLAY["tasks"] if "CDI specification older" in str(t.get("name")))
        self.assertEqual(module(task)[1]["state"], "current")
        self.assertEqual(module(task)[1]["reads"], "{{ mig_changed_at }}")
        for exists, pending, runs in ((True, False, True), (True, True, False), (False, False, False)):
            values = {"mig_changed": {"stat": {"exists": exists}}, "mig_change_pending": pending}
            self.assertEqual(condition(task["when"], values), runs)


if __name__ == "__main__":
    unittest.main()
