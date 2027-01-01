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
import ansible_yaml  # noqa: E402
import in_tree  # noqa: E402
from repo_scan import module, tasks, tracked  # noqa: E402

in_tree.register_module_utils()
host_audit = sys.modules["ansible.module_utils.host_audit"]

# (file declaring it, the path or the expression naming it): each file the audit found
# unrecorded on a host deployed at 4bdb6c98, or listed in the old _host_drift_known.
RECORDED = [
    ("roles/cluster_tools/vars/main.yml", "edit:/etc/default/motd-news"),
    ("roles/cluster_tools/vars/main.yml", "edit:/etc/pam.d/cron"),
    ("roles/people/vars/main.yml", "edit:/etc/login.defs"),
    ("roles/slurm/vars/main.yml", "edit:/etc/pam.d/sshd"),
    ("roles/slurm/vars/main.yml", "file:/etc/logrotate.d/slurm"),
    ("roles/slurm/vars/main.yml", "file:/etc/systemd/system/slurmdbd.service.d/10-start-timeout.conf"),
    ("roles/slurm/vars/main.yml", "file:' ~ _slurm_logind_dropin"),
    ("roles/nfs_common/vars/main.yml", "'file:' ~ nfs_common_idmapd_dropin"),
    ("roles/lmod/vars/main.yml", "lmod_init_links | map('regex_replace', '^', 'file:')"),
    ("roles/login_shells/vars/main.yml", "map('regex_replace', '^', 'edit:')"),
    ("roles/cluster_sudoers/vars/main.yml", "'file:/etc/sudoers.d/' ~ cluster_sudoers_file"),
    ("roles/package_repos/tasks/ubuntu.yml", "edit:/etc/apt/sources.list.d/ubuntu.sources"),
    (
        "roles/package_repos/tasks/cuda_claim.yml",
        "'edit:' ~ package_repos_cuda_files[ansible_facts.os_family]",
    ),
    (
        "roles/package_repos/tasks/claim.yml",
        "'file:/etc/apt/preferences.d/' ~ package_repos_r.name ~ '.pref'",
    ),
    ("roles/package_repos/tasks/claim.yml", "'file:/etc/apt/keyrings/' ~ package_repos_r.name ~ '.asc'"),
    ("roles/cluster_tools_lib/library/cluster_commands.py", "f\"file:{c['dest']}\""),
    ("roles/os_updates/vars/main.yml", "file:/etc/apt/apt.conf.d/51deepops-phased-updates"),
    ("roles/os_updates/vars/main.yml", "file:/etc/apt/apt.conf.d/54deepops-os-updates-metrics"),
    (
        "roles/os_updates/vars/main.yml",
        "file:/etc/dnf/plugins/post-transaction-actions.d/deepops-os-updates-metrics.action",
    ),
    (
        "roles/os_updates/vars/main.yml",
        "file:/etc/dnf/plugins/post-transaction-actions.d/deepops-package-copies.action",
    ),
    ("roles/os_updates/vars/main.yml", "'file:' ~ os_updates_metrics_command"),
    ("roles/os_updates/vars/main.yml", "'file:' ~ _os_updates_reboot_command"),
    (
        "roles/os_updates/vars/main.yml",
        "map('regex_replace', '^', 'file:/etc/systemd/system/os-updates-metrics.')",
    ),
    ("roles/host_baseline/vars/main.yml", "'file:' ~ _host_baseline_absent_pin"),
    ("roles/login_shells/vars/main.yml", "edit:/etc/zsh/zprofile"),
    ("roles/sshd/vars/main.yml", "file:/etc/ssh/sshd_config.d/10-deepops.conf"),
    ("roles/nginx/vars/main.yml", "'edit:' ~ nginx_conf"),
    ("roles/cluster_tools_lib/vars/main.yml", "dir:{{ cluster_tools_lib_dir }}"),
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
                # A shared writer's instance (package_repo:<name>, cluster_command:<dest>).
                if role in ("package_repos", "cluster_tools_lib") and ":" in name:
                    continue
                items = task["vars"]["component_record_items"]
                part, _, _ = name.partition(":")  # an instance of the role's own (ara_server:<user>)
                self.assertTrue(part == role or part.startswith(role + "_"), name)
                if items != []:  # a claim given up names nothing
                    self.assertIn(part + "_items", items)
                self.assertIn("always", task.get("tags", []))
                self.assertIn("always", task["ansible.builtin.include_role"]["apply"]["tags"])

    def test_every_managed_role_that_declares_items_claims_them(self):
        """A role that is no component and declares <role>_items records them with a claim
        (bmc records its boot files as a component would, with begin and present)."""
        managed = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
            "deepops_managed_roles"
        ]
        claimed = {
            task["vars"]["component_record_name"].partition(":")[0]
            for _, task in claims()
            if task["vars"]["component_record_items"] != []
        }
        declaring = [
            role for role in sorted(managed)
            if (ROOT / "roles" / role / "vars/main.yml").exists()
            and re.search(rf"^{re.escape(role)}_items:", (ROOT / "roles" / role / "vars/main.yml").read_text(), re.M)
        ]  # fmt: skip
        self.assertGreater(len(declaring), 5)
        self.assertEqual([r for r in declaring if r not in claimed and r != "bmc"], [])


# What a task writes, by module: the argument naming the file.
WRITERS = {"copy": "dest", "template": "dest", "lineinfile": "path", "blockinfile": "path", "replace": "path",
           "systemd_dropin": "path", "ini_file": "path", "get_url": "dest", "file": "path"}  # fmt: skip
VAR = re.compile(r"\{\{\s*([a-zA-Z_]\w*)\s*\}\}")
NOT_NAMES = {"item", "dict2items", "list", "map", "select", "reject", "default", "if", "else", "true", "false",
             "unique", "sort", "flatten", "selectattr", "rejectattr", "attribute"}  # fmt: skip
# Writes the scan cannot match to a record entry, each with how it is recorded or why it
# is none: (role, the task's destination as written): why.
UNRECORDED_WRITES = {
    (
        "alertmanager",
        "/etc/systemd/system/{{ item }}",
    ): "_alert_acknowledged_units, recorded through alertmanager_items' unit list",
    (
        "cluster_tools",
        "{{ cluster_tools_bin_dir }}/{{ item.dest }}",
    ): "each command claimed by its own name (cluster_tools_lib tasks/command.yml, cluster_command:)",
    (
        "io_fairness",
        "/etc/systemd/system/{{ item.key }}.d/50-deepops-io-weight.conf",
    ): "_io_fairness_dropins, mapped from the same keys into io_fairness_items",
    (
        "move-home-dirs",
        "/etc/sudoers.d/{{ tmp_user }}",
    ): "a one-off migration's own account, removed at its end",
    (
        "nvidia_driver",
        "/etc/modprobe.d/blacklist.conf",
    ): "takes a hand-appended block out of kmod's file, back to what kmod ships: claimed, it would hide the "
    "next hand edit",
    (
        "os_updates",
        "/etc/systemd/system/os-updates-metrics.{{ item.key }}",
    ): "mapped from the same unit names into os_updates_items",
    (
        "power_policy",
        "/etc/systemd/system/{{ item.dest }}",
    ): "_power_policy_units, mapped into power_policy_items",
    ("slurm_backup", "/etc/systemd/system/slurm-backup@.service"): "slurm_backup_items names the unit file",
    (
        "slurm_usage_report",
        "/etc/systemd/system/{{ item.unit }}.service",
    ): "_slurm_usage_report_units, mapped into slurm_usage_report_items",
    (
        "slurm_usage_report",
        "/etc/systemd/system/{{ item.unit }}.timer",
    ): "_slurm_usage_report_units, mapped into slurm_usage_report_items",
}


def role_values():
    """{name: value} of every role default and var, and the plain string ones apart."""
    values, strings = {}, {}
    for path in tracked("roles/*/defaults/main.yml", "roles/*/vars/main.yml"):
        data = yaml.safe_load(path.read_text()) or {}
        for key, value in data.items() if isinstance(data, dict) else ():
            values.setdefault(key, value)
            if isinstance(value, str):
                strings.setdefault(key, value)
    return values, strings


class WrittenIsRecorded(unittest.TestCase):
    """Every file a deployed role writes where the hand-change report looks (the audited
    directories and /etc/systemd/system) is in the role's record declaration: its
    <role>_items or a component_record_items it passes, by the variable or the path it
    writes, or under a dir: it claims. The first deploy of the report found
    node_user_policy's kept textfile and nfs's start-failure check in no record."""

    def setUp(self):
        self.values, self.strings = role_values()
        deploy = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())
        registry = (
            deploy.get("deepops_component_registry")
            or yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())[
                "deepops_component_registry"
            ]
        )
        self.roles = set(deploy["deepops_managed_roles"]) | {
            (entry.get("role", name) if isinstance(entry, dict) else name) for name, entry in registry.items()
        }
        dirs = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())[
            "host_audit_config_dirs"
        ]
        self.audited = tuple(self.resolve(d).rstrip("/") + "/" for d in dirs) + ("/etc/systemd/system/",)
        self.var_files = set(tracked("roles/*/vars/main.yml"))
        self.task_files = {}
        for path in sorted(tracked("roles/*/tasks/*.yml")):
            self.task_files.setdefault(path.relative_to(ROOT).parts[1], []).append(path)

    def resolve(self, text, depth=0):
        new = VAR.sub(lambda m: self.strings.get(m.group(1), m.group(0)), text)
        return new if new == text or depth > 6 else self.resolve(new, depth + 1)

    def declared(self, role):
        """The text of ROLE's record declaration: its vars named *_items, every
        component_record_items its tasks pass, and the *_items those name."""
        parts = []
        own = ROOT / "roles" / role / "vars/main.yml"
        if own in self.var_files:
            parts += [
                str(v) for k, v in (yaml.safe_load(own.read_text()) or {}).items() if k.endswith("_items")
            ]
        for path in self.task_files.get(role, []):
            parts += [str(t["vars"]["component_record_items"]) for t in tasks(path)
                      if "component_record_items" in (t.get("vars") or {})]  # fmt: skip
        text = " ".join(parts)
        for _ in range(3):
            for ref in sorted(set(re.findall(r"\b(\w+_items)\b", text))):
                if ref in self.values and str(self.values[ref]) not in text:
                    text += " " + str(self.values[ref])
        return text

    def writes(self, role):
        """(task file, destination as written, resolved, its lead names) of each write of
        ROLE where the report looks; a textfile_keep include as its restore file."""
        for path in self.task_files.get(role, []):
            for task in tasks(path):
                name, args = module(task)
                short = (name or "").rsplit(".", 1)[-1]
                if short == "include_role" and args.get("name") == "textfile_keep":
                    if args.get("tasks_from", "main") in ("main", "restore"):
                        kept = str((task.get("vars") or {}).get("textfile_keep_name", ""))
                        dest = f"/etc/tmpfiles.d/deepops-textfile-{kept}.conf"
                        yield path.name, dest, self.resolve(dest), VAR.findall(kept)
                    continue
                dest = args.get(WRITERS.get(short, ""))
                state = args.get("state")
                if not isinstance(dest, str) or state == "absent":
                    continue
                if short == "file" and state not in ("touch", "link", "hard"):
                    continue
                if short == "systemd_dropin" and state == "masked":
                    continue  # a link to /dev/null: the report passes links by
                resolved = self.resolve(dest)
                if not resolved.startswith(self.audited):
                    continue
                loop = str(task.get("loop") or task.get("with_items") or task.get("with_dict") or "")
                names = [n for n in VAR.findall(dest) if n != "item"][:1]
                if "item" in dest:
                    names += [n for n in re.findall(r"[a-zA-Z_]\w*", loop) if n not in NOT_NAMES][:1]
                yield path.name, dest, resolved, names

    def test_each_write_where_the_report_looks_is_declared(self):
        scanned, missing, used = 0, [], set()
        for role in sorted(r for r in self.roles if r in self.task_files):
            text = self.declared(role)
            resolved_text = self.resolve(text)
            dirs = [d.rstrip("/") + "/" for d in re.findall(r"dir:([^\s'\"}]+)", resolved_text)]
            for file, dest, resolved, names in self.writes(role):
                scanned += 1
                if (role, dest) in UNRECORDED_WRITES:
                    used.add((role, dest))
                    continue
                covered = (
                    resolved in resolved_text
                    or any(re.search(rf"\b{re.escape(n)}\b", text) for n in names)
                    or any(resolved.startswith(d) for d in dirs)
                )
                if not covered:
                    missing.append(f"{role} tasks/{file}: {dest}")
        self.assertGreater(scanned, 50)
        self.assertEqual(missing, [], "add each to the role's <role>_items (or say why in UNRECORDED_WRITES)")
        self.assertEqual(sorted(set(UNRECORDED_WRITES) - used), [], "an exception that matches no write")


class RecordOnly(unittest.TestCase):
    """A role's tasks/claim.yml runs alone, record-only (playbooks/utilities/record-claims.yml),
    while the site holds the role back: it holds claims only, and the playbook runs it."""

    RECORDERS = {("component_record", "claim"), ("package_repos", "claim")}

    def test_each_claim_file_records_only_and_has_its_play(self):
        playbook = (ROOT / "playbooks/utilities/record-claims.yml").read_text()
        files = sorted(tracked("roles/*/tasks/claim.yml"))
        self.assertIn(ROOT / "roles/slurm/tasks/claim.yml", files)
        for path in files:
            role = path.relative_to(ROOT).parts[1]
            if role in ("component_record", "package_repos"):
                continue  # the recorders themselves
            with self.subTest(role):
                for task in tasks(path):
                    inc = task.get("ansible.builtin.include_role") or {}
                    self.assertIn((inc.get("name"), inc.get("tasks_from")), self.RECORDERS, task.get("name"))
                self.assertRegex(playbook, rf"name: {role}\n\s+tasks_from: claim\n")  # its own play

    def test_the_repository_claim_reads_the_request_only(self):
        steps = [module(t)[0] for t in tasks(ROOT / "roles/package_repos/tasks/claim.yml")]
        self.assertEqual(steps, ["set_fact", "include_role"])


class SoftwareTree(unittest.TestCase):
    """Every host of a cluster sees one software tree; the host with the claims on it looks."""

    def cfg(self, host, **more):
        v = yaml.safe_load((ROOT / "roles/host_drift/vars/main.yml").read_text())
        given = {
            "inventory_hostname": host, "sm_prefix": "/apps", "hpcsdk_install_dir": "/apps/hpc-sdk",
            "package_mirror_root": "", "slurm_install_hpcsdk": False, "is_cluster_primary": host == "ctl1",
            "groups": {"slurm-cluster": ["ctl1", "ctl2", "node1"], "server-cluster": ["alone"]},
        }  # fmt: skip
        given["_host_drift_judges_software"] = v["_host_drift_judges_software"]
        return [
            ansible_yaml.render(v["_host_drift_cfg"][k], {**given, **more})
            for k in ("software_dir", "software_claims")
        ]

    def test_who_looks(self):
        looks = {"ctl1": "/apps", "ctl2": "", "node1": "", "alone": "/apps", "other": ""}
        self.assertEqual({h: self.cfg(h)[0] for h in looks}, looks)

    def test_an_install_deepops_does_not_keep_is_not_claimed(self):
        """A left-over SDK at the role's own path would have gone unseen."""
        self.assertEqual(self.cfg("ctl1")[1], [])
        more = {"slurm_install_hpcsdk": True, "package_mirror_root": "/apps/repos"}
        self.assertEqual(self.cfg("ctl1", **more)[1], ["/apps/repos", "/apps/hpc-sdk"])


if __name__ == "__main__":
    unittest.main()
