"""plugins/action/mount_table.py run by Ansible, and the mounts roles/warewulf gives a node
image's host: what roles/facts sets for a node image is what mount_facts sets for a host,
so every role that asks which filesystem a path is on reads the node's, not the server's."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

PLAYBOOK = Path(sys.executable).with_name("ansible-playbook")
NFS = {"spec": "server:/opt/apps", "file": "/opt/apps", "vfstype": "nfs", "mntops": "defaults,_netdev"}


def run(mounts):
    """The facts a play has after mount_table with MOUNTS: (mount_points, the task's result)."""
    play = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "connection": "local",
            "tasks": [
                {"name": "table", "mount_table": {"mounts": mounts}, "ignore_errors": True},
                {"name": "read", "ansible.builtin.debug": {"var": "ansible_facts.mount_points"}},
            ],
        }
    ]
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "play.yml").write_text(json.dumps(play))
        env = unrecorded.env(
            ANSIBLE_ACTION_PLUGINS=str(ROOT / "plugins" / "action"),
            ANSIBLE_LOAD_CALLBACK_PLUGINS="1",
            ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
            ANSIBLE_LOCALHOST_WARNING="false",
        )
        done = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "play.yml"], cwd=tmp, env=env,
                              capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
    tasks = {t["task"]["name"]: t["hosts"]["localhost"] for t in json.loads(done.stdout)["plays"][0]["tasks"]}
    return tasks["read"].get("ansible_facts.mount_points"), tasks["table"]


def node_mounts(**overrides):
    values = {**role_variables("warewulf"), "warewulf_fstab": [NFS], **overrides}
    return render(values["_warewulf_node_mounts"], values)


class MountTable(unittest.TestCase):
    def test_the_mounts_become_mount_points_as_mount_facts_sets_them(self):
        points, result = run([{"mount": "/", "device": "rootfs", "fstype": "rootfs"},
                              {"mount": "/opt/apps", "device": "server:/opt/apps", "fstype": "nfs",
                               "options": "defaults,_netdev"}])  # fmt: skip
        self.assertFalse(result.get("changed"))
        self.assertEqual(sorted(points), ["/", "/opt/apps"])
        self.assertEqual(points["/"]["fstype"], "rootfs")
        self.assertEqual(points["/"]["options"], "defaults")
        self.assertEqual(points["/opt/apps"]["device"], "server:/opt/apps")
        self.assertNotIn("size_total", points["/"], "a filesystem not made yet has no size")

    def test_the_first_of_a_mount_point_is_kept(self):
        points, _ = run([{"mount": "/", "device": "rootfs", "fstype": "rootfs"},
                         {"mount": "/", "device": "tmpfs", "fstype": "tmpfs"}])  # fmt: skip
        self.assertEqual(points["/"]["fstype"], "rootfs")

    def test_a_mount_without_its_fields_is_refused(self):
        points, result = run([{"mount": "/", "fstype": "rootfs"}])
        self.assertTrue(result.get("failed"))
        self.assertIn("mount_table needs mounts", result["msg"])
        self.assertNotIsInstance(points, dict, "no facts are set")


class NodeMounts(unittest.TestCase):
    def test_a_node_runs_from_memory_with_the_sites_mounts(self):
        """nodes.conf's root: initramfs, the image unpacked into the kernel's rootfs."""
        self.assertEqual(node_mounts(), [
            {"mount": "/", "device": "rootfs", "fstype": "rootfs"},
            {"mount": "/opt/apps", "device": "server:/opt/apps", "fstype": "nfs", "options": "defaults,_netdev"},
        ])  # fmt: skip

    def test_nodes_conf_names_the_same_root(self):
        template = (ROOT / "roles/warewulf/templates/nodes.conf.j2").read_text()
        self.assertIn("'root': _warewulf_node_root,", template)
        self.assertEqual(node_mounts(_warewulf_node_root="tmpfs")[0]["fstype"], "tmpfs")


if __name__ == "__main__":
    unittest.main()
