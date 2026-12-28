"""roles/project_disks: a collaboration folder that is a disk of its own is made only where
its disk is exported and mounted, and is found beside the others on every host."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402

PROJECTS = {
    "vision": {"gid": 50001, "read_gid": 50002, "owners": ["alice"], "place": "disk"},
    "speech": {"gid": 50003, "read_gid": 50004, "owners": ["alice"], "place": "scratch"},
    "text": {"gid": 50005, "read_gid": 50006, "owners": ["alice"]},
}


def disks(*exports, **more):
    values = {**role_variables("shared_space_defaults"), **role_variables("project_disks"),
              "shared_projects": PROJECTS, "nfs_exports": [{"path": p} for p in exports], **more}  # fmt: skip
    for name in ("_project_disks_declared", "_project_disks_exported", "_project_disks_here"):
        values[name] = render(values[name], values)
    return values


def task(role, name):
    return next(t for t in load(f"roles/{role}/tasks/present.yml") if t["name"].startswith(name))


class Disks(unittest.TestCase):
    def test_only_what_this_host_exports(self):
        self.assertEqual(list(disks("/projects/vision", "/scratch")["_project_disks_here"]), ["vision"])
        self.assertEqual(disks("/scratch")["_project_disks_here"], {})
        self.assertEqual(
            disks("/projects/vision/part")["_project_disks_here"], {}, "the disk, no folder in it"
        )

    def test_an_export_that_is_no_project_stops_the_run(self):
        ask = task("project_disks", "Check each disk exported")["assert"]["that"]
        self.assertTrue(condition(ask, disks("/projects/vision")))
        self.assertFalse(condition(ask, disks("/projects/gone")))

    def test_a_disk_that_is_not_mounted_stops_the_run(self):
        step = task("project_disks", "Check each project's disk is mounted")
        for points, missing in (({"/": {}, "/projects/vision": {}}, []), ({"/": {}}, ["/projects/vision"])):
            values = disks("/projects/vision", ansible_facts={"mount_points": points})
            self.assertEqual(render(step["vars"]["_missing"], values), missing)

    def test_every_folder_is_found_beside_the_others(self):
        values = {**role_variables("scratch_space_defaults"), **role_variables("shared_space_defaults"),
                  "shared_projects": PROJECTS}  # fmt: skip
        got = render(role_variables("shared_space")["_shared_space_elsewhere"], values)
        self.assertEqual(got, {"speech": "/scratch/projects", "vision": "/projects"})

    def test_a_disk_nobody_mounts_stops_the_run(self):
        step = task("shared_space", "Check every host mounts")
        for mounts, missing in (([{"mountpoint": "/projects/vision"}], []), ([], ["/projects/vision"])):
            values = {"shared_projects": PROJECTS, "project_disks_root": "/projects", "nfs_mounts": mounts}
            self.assertEqual(render(step["vars"]["_missing"], values), missing)


if __name__ == "__main__":
    unittest.main()
