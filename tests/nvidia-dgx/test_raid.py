"""roles/nvidia-dgx configure-raid.yml: NVIDIA's configure_raid_array.py -c -f formats the
data disks. It ran on every run with dgx_configure_raid_array on, wiping /raid each
time; it now runs once, where nothing is mounted at the mount point and fstab names
nothing there, on a drained node, and cachefilesd comes back on every OS."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_defaults  # noqa: E402

RAID = "roles/nvidia-dgx/tasks/configure-raid.yml"
TASKS = load(RAID)


def task(name):
    return next(t for t in TASKS if t["name"] == name)


def action(mounted="", fstab=""):
    """What the role decides for findmnt's answers (SOURCE, or "" for nothing)."""
    t = task("Decide whether the RAID array is to be created")
    values = {**t["vars"], "dgx_raid_mounted": {"stdout": mounted}, "dgx_raid_fstab": {"stdout": fstab}}
    return render(t["set_fact"]["dgx_raid_action"], values).strip()


class Decision(unittest.TestCase):
    def test_a_node_never_set_up_gets_the_array(self):
        self.assertEqual(action(), "create")

    def test_a_rerun_finds_the_array_and_leaves_it(self):
        self.assertEqual(action("/dev/md1\n", "UUID=0b1c"), "done")
        self.assertEqual(action("/dev/md127"), "done")

    def test_what_is_not_the_array_is_never_formatted(self):
        # Mounted from a plain disk, or named in fstab but not assembled: both hold data.
        self.assertEqual(action("/dev/nvme2n1"), "refuse")
        self.assertEqual(action("", "UUID=0b1c"), "refuse")

    def test_findmnt_nothing_mounted_is_not_a_failure(self):
        for name in (
            "Read what is mounted at the RAID mount point",
            "Read what fstab mounts at the RAID mount point",
        ):
            t = task(name)
            reg = t["register"]
            self.assertFalse(condition(t["failed_when"], {reg: {"rc": 1}}), name)
            self.assertTrue(condition(t["failed_when"], {reg: {"rc": 2}}), name)


class Creation(unittest.TestCase):
    BLOCK = task("Create the RAID array on a node out of service")

    def test_the_script_runs_only_when_the_decision_is_create(self):
        for decided, runs in (("create", True), ("done", False), ("refuse", False)):
            self.assertEqual(condition(self.BLOCK["when"], {"dgx_raid_action": decided}), runs, decided)
        self.assertTrue(
            condition(
                task("Refuse to re-create the RAID array over what is there")["when"],
                {"dgx_raid_action": "refuse"},
            )
        )

    def test_the_node_is_drained_before_the_script(self):
        names = [t["name"] for t in self.BLOCK["block"]]
        drained = next(
            t for t in self.BLOCK["block"] if t.get("include_role", {}).get("tasks_from") == "require_drained"
        )
        self.assertEqual(drained["include_role"]["name"], "maintenance")
        self.assertLess(names.index(drained["name"]), names.index("Configure RAID array"))

    def test_cachefilesd_comes_back_on_every_os(self):
        (start,) = self.BLOCK["always"]
        self.assertEqual((start["service"]["name"], start["service"]["state"]), ("cachefilesd", "started"))
        self.assertNotIn("os_family", str(start.get("when")))
        self.assertTrue(condition(start["when"], {"dgx_raid_cachefilesd": True}))
        self.assertFalse(condition(start["when"], {}), "a host without cachefilesd is left without it")

    def test_no_dead_cachefilesd_settings_remain(self):
        self.assertFalse((ROOT / "roles/nvidia-dgx/templates/cachefilesd.conf.j2").exists())
        self.assertFalse([k for k in role_defaults("nvidia-dgx") if k.startswith("cachefilesd_")])
        handlers = load("roles/nvidia-dgx/handlers/main.yml")
        self.assertNotIn("Restart cachefilesd", [h["name"] for h in handlers])


if __name__ == "__main__":
    unittest.main()
