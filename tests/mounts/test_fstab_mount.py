"""roles/maintenance fstab_mount: an fstab entry is written and mounted when it is not,
and a live mount whose entry changed is never remounted under its users (a pyxis
tmpfs aside, which asks for it): ansible.posix.mount state: mounted remounted NFS homes
and the job scratch filesystem whenever an option changed."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import repo_scan  # noqa: E402
import role_tasks  # noqa: E402
from ansible_yaml import condition, load, render, same_name  # noqa: E402

TASKS = "roles/maintenance/tasks/fstab_mount.yml"


def named(name):
    return next(t for t in load(TASKS) if same_name(t.get("name"), name))


class NoRemountUnderUsers(unittest.TestCase):
    def test_no_role_or_playbook_mounts_with_state_mounted_but_the_guarded_one(self):
        found = []
        for path in repo_scan.ansible_files():
            for task in repo_scan.tasks(ROOT / path):
                name, args = repo_scan.module(task)
                if name == "mount" and str(args.get("state")) in ("mounted", "remounted"):
                    found.append((Path(path).relative_to(ROOT).as_posix(), task.get("name")))
        self.assertEqual(
            sorted(found),
            sorted(
                [
                    (TASKS, "Mount {{ maintenance_mount.path }}"),
                    (TASKS, "Remount with its changed entry: {{ maintenance_mount.path }}"),
                    ("roles/host_baseline/tasks/mount_options.yml", "Remount the changed filesystems"),
                ]
            ),
        )

    def test_a_mount_is_made_only_where_none_is(self):
        when = named("Mount {{ maintenance_mount.path }}")["when"]
        self.assertTrue(condition(when, {"maintenance_mount_live": {"rc": 1}}))
        self.assertFalse(condition(when, {"maintenance_mount_live": {"rc": 0}}))
        self.assertFalse(
            condition(when, {"maintenance_mount_live": {"rc": 1}, "maintenance_mount_now": False})
        )

    def test_a_live_mount_is_remounted_only_when_the_caller_asks(self):
        when = named("Remount with its changed entry: {{ maintenance_mount.path }}")["when"]
        live = {
            "maintenance_mount_live": {"rc": 0},
            "maintenance_mount_entry": {"changed": True},
            "ansible_check_mode": False,
        }
        self.assertFalse(condition(when, live))
        self.assertTrue(condition(when, {**live, "maintenance_mount_remount": True}))

    def test_a_changed_live_entry_waits_for_a_reboot(self):
        task = named("Note whether its changed entry waits: {{ maintenance_mount.path }}")
        note = task["set_fact"]
        live = {
            **task["vars"],
            "maintenance_mount_was": {"stdout": "nas:/h nfs rw,x-systemd.automount"},
            "maintenance_mount": {"path": "/home", "src": "nas:/h", "fstype": "nfs", "opts": "rw,noatime"},
            "maintenance_mount_live": {"rc": 0},
            "maintenance_mount_entry": {"changed": True},
            "maintenance_mount_remounted": {"skipped": True},
        }
        self.assertTrue(render(note["maintenance_mount_pending"], live))
        self.assertEqual(render(note["maintenance_mount_changed"], live), ["/home"])
        self.assertFalse(
            render(note["maintenance_mount_pending"], {**live, "maintenance_mount_remounted": {}})
        )
        self.assertFalse(
            render(note["maintenance_mount_pending"], {**live, "maintenance_mount_live": {"rc": 1}})
        )
        # An option only a program reads from /etc/fstab changes nothing of the live mount.
        for opts, waits in {"rw": False, "X-fstrim.notrim,rw": False, "ro,X-fstrim.notrim": True}.items():
            asked = {**live["maintenance_mount"], "opts": opts}
            pending = render(note["maintenance_mount_pending"], {**live, "maintenance_mount": asked})
            self.assertEqual(pending, waits, opts)
        moved = {**live["maintenance_mount"], "src": "nas2:/h", "opts": "rw"}
        self.assertTrue(render(note["maintenance_mount_pending"], {**live, "maintenance_mount": moved}))
        ask = named("Ask for a reboot for the changed entry of {{ maintenance_mount.path }}")
        self.assertEqual(ask["include_tasks"], "reboot_request.yml")

    def test_a_live_mount_with_a_new_entry_is_left_mounted(self):
        """Run as Ansible runs it, unprivileged, on the live root filesystem with a
        scratch fstab: the entry is written and nothing tries to remount / (which an
        unprivileged run could not, and would fail on)."""
        names = [
            "Write the fstab entry for {{ maintenance_mount.path }}",
            "Read whether it is mounted: {{ maintenance_mount.path }}",
            "Mount {{ maintenance_mount.path }}",
            "Remount with its changed entry: {{ maintenance_mount.path }}",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            fstab = Path(tmp) / "fstab"
            fstab.write_text("")
            code, out = role_tasks.run(
                TASKS,
                names,
                {"maintenance_mount": {"path": "/", "src": "/dev/test", "fstype": "xfs", "opts": "noatime"}},
                replace={"    state: present\n": f"    fstab: {fstab}\n    state: present\n"},
            )
            self.assertEqual(code, 0, out)
            self.assertIn("/dev/test / xfs noatime 0 0", fstab.read_text())


if __name__ == "__main__":
    unittest.main()
