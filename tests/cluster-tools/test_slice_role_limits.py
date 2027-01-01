"""roles/cluster_tools: login limits by role, the role's own refusal, drop-ins and record
items evaluated by Ansible on localhost (writing under /etc and reloading systemd need root)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

ROLE = ROOT / "roles" / "cluster_tools"
PEOPLE = {
    "boss": {"uid": 1001, "roles": ["admin"]},
    "kim": {"uid": 1002},
}


def task(name):
    return next(t for t in yaml.safe_load((ROLE / "tasks/publish.yml").read_text()) if t["name"] == name)


def play(**settings):
    """(exit code, output, {files, items, usage}) of the role's tasks with SETTINGS."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "out.json"
        show = task("Publish the limits of the people whose role has its own")
        args = show.pop("systemd_dropin")
        show["ansible.builtin.set_fact"] = {
            "files": "{{ files | default({}) | combine({args.path: args.content}) }}"
        }
        show["vars"]["args"] = args
        args["content"] = args["content"].replace("user-slice-limits", f"{ROLE}/templates/user-slice-limits")
        result = {"files": "{{ files | default({}) }}", "items": "{{ cluster_tools_items }}",
                  "usage": "{{ _cluster_tools_usage_cfg.login_people }}"}  # fmt: skip
        tasks = [task("Refuse a block-layer write cap on the user slices"), show,
                 {"ansible.builtin.copy": {"dest": str(out), "content": "{{ result | to_json }}", "mode": "0600"},
                  "vars": {"result": result}}]  # fmt: skip
        defaults = {
            k: v
            for k, v in yaml.safe_load((ROLE / "defaults/main.yml").read_text()).items()
            if k.startswith("cluster_tools_user_slice") or k == "cluster_tools_shared_dirs"
        }
        # The other parts of these maps read other roles' settings.
        active = {"_cluster_tools_usage_active": {"login-limits": True}}
        fixed = {
            "_cluster_tools_fixed_items": ["file:/fixed"],
            "is_login_node": False,  # roles/slurm_paths
            "cluster_tools_accounts": {"ansible_facts": {"getent_passwd": {}}},
        }
        role_vars = yaml.safe_load((ROLE / "vars/main.yml").read_text())
        usage = {
            "_cluster_tools_usage_cfg": {
                "login_people": role_vars["_cluster_tools_usage_cfg"]["login_people"]
            }
        }
        (Path(d) / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks,
            "vars": {**defaults, "ansible_managed": "managed", **role_vars, **active, **fixed, **usage,
                     "people": PEOPLE, **settings}}]))  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", f"{d}/play.yml"],
            cwd=ROOT, env=unrecorded.env(), capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return (
            done.returncode,
            done.stdout + done.stderr,
            json.loads(out.read_text()) if out.exists() else None,
        )


EVERYONE = {"CPUQuota": "800%", "IOReadIOPSMax": "/home 400"}


class SliceRoleLimits(unittest.TestCase):
    def test_a_roles_holder_gets_a_drop_in_recorded_and_shown(self):
        rc, output, got = play(
            cluster_tools_user_slice_limits=EVERYONE,
            cluster_tools_user_slice_role_limits={
                "admin": {"CPUQuota": "1600%", "IOReadIOPSMax": "/home 800"}
            },
        )
        self.assertEqual(rc, 0, output)
        path = "/etc/systemd/system/user-1001.slice.d/60-role-limits.conf"
        self.assertEqual(list(got["files"]), [path])
        self.assertTrue(
            got["files"][path].endswith("[Slice]\nCPUQuota=1600%\nIOReadIOPSMax=\nIOReadIOPSMax=/home 800\n"),
            got,
        )
        self.assertEqual(
            got["items"], ["file:/fixed", f"file:{path}", "dir:/etc/systemd/system/user-1001.slice.d"]
        )
        self.assertEqual(got["usage"], {"boss": {"CPUQuota": "1600%", "IOReadIOPSMax": "/home 800"}})

    def test_no_role_limits_or_no_limits_at_all_leaves_no_one_with_their_own(self):
        admin = {"admin": {"CPUQuota": "1600%"}}
        for settings in (
            {"cluster_tools_user_slice_limits": EVERYONE},
            {"cluster_tools_user_slice_role_limits": admin},
        ):
            rc, output, got = play(**settings)
            self.assertEqual((rc, got), (0, {"files": {}, "items": ["file:/fixed"], "usage": {}}), output)

    def test_a_directory_published_for_the_site_is_recorded(self):
        """Unrecorded, it was an install no one claims (roles/host_drift)."""
        rc, output, got = play(cluster_tools_shared_dirs=[{"src": "a", "dest": "/apps/examples/"}])
        self.assertEqual((rc, got["items"]), (0, ["file:/fixed", "dir:/apps/examples"]), output)

    def test_a_roles_write_cap_is_refused(self):
        rc, output, got = play(
            cluster_tools_user_slice_limits=EVERYONE,
            cluster_tools_user_slice_role_limits={"admin": {"IOWriteIOPSMax": "/home 9"}},
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("admin sets IOWriteIOPSMax: a write cap", " ".join(output.split()))
        self.assertIsNone(got)


if __name__ == "__main__":
    unittest.main()
