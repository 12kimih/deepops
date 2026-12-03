"""What deepops' own roles write or edit in place is in the component record, so the
hand-change report (roles/host_drift) and stale_files never take it for a hand change.
2026-12-03: thirteen files deepops edits in place (login.defs, pam.d/sshd, motd-news,
...) and 36 files it writes (os_updates' apt settings, sshd's drop-in, journald's units,
the cluster commands, the apt repositories' pins, ...) were in no record; the first went
into a special list in roles/host_drift instead. Now each owner records them: a
component with its items, any other role and the shared writers with a claim
(roles/component_record tasks_from: claim), and a package's or the system's file it
edits in place as an edit: item, never removed."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import tasks, tracked  # noqa: E402

in_tree.register_module_utils()
host_audit = sys.modules["ansible.module_utils.host_audit"]

# (file declaring it, the path or the expression naming it): each file the audit found
# unrecorded on a host deployed at 4bdb6c98, or listed in the old _host_drift_known.
RECORDED = [
    ("roles/cluster_tools/vars/main.yml", "edit:/etc/default/motd-news"),
    ("roles/cluster_tools/vars/main.yml", "edit:/etc/pam.d/cron"),
    ("roles/open_ondemand/vars/main.yml", "edit:/etc/ood/config/ood_portal.sha256sum"),
    ("roles/open_ondemand/vars/main.yml", "edit:/etc/apache2/ports.conf"),
    ("roles/open_ondemand/vars/main.yml", "edit:/etc/ood/config/nginx_stage.yml"),
    ("roles/people/vars/main.yml", "edit:/etc/login.defs"),
    ("roles/slurm/vars/main.yml", "edit:/etc/pam.d/sshd"),
    ("roles/slurm/vars/main.yml", "file:/etc/logrotate.d/slurm"),
    ("roles/slurm/vars/main.yml", "file:/etc/systemd/system/slurmdbd.service.d/10-start-timeout.conf"),
    ("roles/slurm/vars/main.yml", "file:' ~ _slurm_logind_dropin"),
    ("roles/nfs_common/vars/main.yml", "edit:/etc/idmapd.conf"),
    ("roles/lmod/vars/main.yml", "lmod_init_links | map('regex_replace', '^', 'file:')"),
    ("roles/lmod/vars/main.yml", "map('regex_replace', '^', 'edit:')"),
    ("roles/cluster_sudoers/vars/main.yml", "file:/etc/sudoers.d/{{ cluster_sudoers_file }}"),
    ("roles/package_repos/tasks/ubuntu.yml", "edit:/etc/apt/sources.list.d/ubuntu.sources"),
    ("roles/package_repos/tasks/cuda.yml", "edit:{{ package_repos_cuda_source_file }}"),
    ("roles/package_repos/tasks/repo.yml", "'file:/etc/apt/preferences.d/' ~ package_repos_r.name ~ '.pref'"),
    ("roles/package_repos/tasks/repo.yml", "'file:/etc/apt/keyrings/' ~ package_repos_r.name ~ '.asc'"),
    ("roles/cluster_tools_lib/tasks/command.yml", "file:{{ cluster_tools_lib_command.dest }}"),
    ("roles/os_updates/vars/main.yml", "file:/etc/apt/apt.conf.d/51deepops-phased-updates"),
    ("roles/os_updates/vars/main.yml", "file:/etc/apt/apt.conf.d/54deepops-os-updates-metrics"),
    ("roles/os_updates/vars/main.yml", "file:/usr/local/sbin/os-updates-metrics"),
    ("roles/os_updates/vars/main.yml", "'file:' ~ _os_updates_reboot_command"),
    (
        "roles/os_updates/vars/main.yml",
        "map('regex_replace', '^', 'file:/etc/systemd/system/os-updates-metrics.')",
    ),
    ("roles/host_baseline/vars/main.yml", "'file:' ~ _host_baseline_absent_pin"),
    ("roles/login_shells/vars/main.yml", "edit:/etc/zsh/zprofile"),
    ("roles/sshd/vars/main.yml", "file:/etc/ssh/sshd_config.d/10-deepops.conf"),
    ("roles/journald/vars/main.yml", "map('regex_replace', '^', 'file:/etc/systemd/system/')"),
    ("roles/break_glass/vars/main.yml", "'file:' ~ _break_glass_command"),
    ("roles/ara_server/vars/main.yml", "'file:/etc/systemd/system/' ~ ara_server_unit"),
    (
        "roles/docker_socket_group/vars/main.yml",
        "file:/etc/systemd/system/docker.socket.d/10-socket-group.conf",
    ),
    ("roles/nfs/vars/main.yml", "file:/etc/systemd/system/nfs-server-restart.service"),
]


class RecordClaims(unittest.TestCase):
    def test_file_and_edit_are_files_and_dir_a_prefix(self):
        with tempfile.NamedTemporaryFile("w", suffix=".fact") as f:
            json.dump({"items": {"file:/etc/a": ["c"], "edit:/etc/login.defs": ["people"], "dir:/opt/x/": ["c"],
                                 "unit:x.service": ["c"], "package:p": ["c"]}}, f)  # fmt: skip
            f.flush()
            files, dirs = host_audit.record_claims(f.name)
        self.assertEqual(files, {"/etc/a", "/etc/login.defs"})
        self.assertEqual(dirs, ("/opt/x/",))

    def test_no_record_claims_nothing(self):
        self.assertEqual(host_audit.record_claims("/nonexistent/record"), (set(), ()))


class Recorded(unittest.TestCase):
    def test_each_file_once_unrecorded_is_in_its_owners_record(self):
        for path, text in RECORDED:
            with self.subTest(text):
                self.assertIn(text, (ROOT / path).read_text())

    def test_no_special_list_in_the_report(self):
        drift = (ROOT / "roles/host_drift/vars/main.yml").read_text()
        self.assertNotIn("known", yaml.safe_load(drift)["_host_drift_cfg"])
        self.assertNotIn("_host_drift_known", drift)


def claims():
    """Every include of component_record tasks_from claim in a role's tasks: (role, task)."""
    for path in tracked("roles/*/tasks/*.yml"):
        for task in tasks(path):
            inc = task.get("ansible.builtin.include_role") or task.get("include_role") or {}
            if (
                isinstance(inc, dict)
                and inc.get("name") == "component_record"
                and inc.get("tasks_from") == "claim"
            ):
                yield path.relative_to(ROOT).parts[1], task


class Claimers(unittest.TestCase):
    def test_a_role_claims_its_own_items_whatever_the_tags(self):
        """A role's claim names the role (or the role's part) and runs under any --tags:
        a run of one tag must not leave the record behind what the role writes."""
        found = list(claims())
        self.assertGreater(len(found), 10)
        for role, task in found:
            name = task["vars"]["component_record_name"]
            with self.subTest(role=role, name=name):
                if ":" in name:  # a shared writer's instance (package_repo:<name>, cluster_command:<dest>)
                    self.assertIn(role, ("package_repos", "cluster_tools_lib"))
                    continue
                self.assertTrue(name == role or name.startswith(role + "_"), name)
                self.assertIn(name + "_items", task["vars"]["component_record_items"])
                self.assertIn("always", task.get("tags", []))
                self.assertIn("always", task["ansible.builtin.include_role"]["apply"]["tags"])

    def test_every_managed_role_that_declares_items_claims_them(self):
        """A role that is no component and declares <role>_items records them with a claim
        (bmc records its boot files as a component would, with begin and present)."""
        managed = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
            "deepops_managed_roles"
        ]
        claimed = {task["vars"]["component_record_name"] for _, task in claims()}
        declaring = [
            role for role in sorted(managed)
            if (ROOT / "roles" / role / "vars/main.yml").exists()
            and re.search(rf"^{re.escape(role)}_items:", (ROOT / "roles" / role / "vars/main.yml").read_text(), re.M)
        ]  # fmt: skip
        self.assertGreater(len(declaring), 5)
        self.assertEqual([r for r in declaring if r not in claimed and r != "bmc"], [])


if __name__ == "__main__":
    unittest.main()
