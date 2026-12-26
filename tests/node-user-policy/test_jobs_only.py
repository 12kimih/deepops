"""roles/node_user_policy: a jobs-only host (on compute nodes no way to
run a process outside a job). One switch closes each door at its own place for everyone
but node_user_policy_jobs_only_users (crontabs, at jobs, user managers) and writes the
rule cluster_tools.host_evidence judges; the rule's text is evaluated by Ansible itself
here and read back by the collector, and the role's own check passes and refuses."""

import json
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/node_user_policy"
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import unrecorded  # noqa: E402
from cluster_tools import host_evidence  # noqa: E402

TASKS = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
# The role's defaults with the range of a person's UIDs it reads (roles/people_defaults)
# and which nodes people reach only through jobs (roles/deploy_defaults).
DEPLOY = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())
DEFAULTS = {
    **{
        k: DEPLOY[k]
        for k in (
            "slurm_login_on_compute",
            "slurm_node_takes_logins",
            "slurm_node_jobs_only",
        )
    },
    **yaml.safe_load((ROOT / "roles/people_defaults/defaults/main.yml").read_text()),
    **yaml.safe_load((ROOT / "roles/node_access_defaults/defaults/main.yml").read_text()),
    **yaml.safe_load((ROLE / "defaults/main.yml").read_text()),
}


def task(name, tasks=TASKS):
    for t in tasks:
        if t.get("name") == name:
            return t
        found = task(name, t.get("block") or [])
        if found:
            return found
    return None


def play(tasks, extra):
    """Run TASKS on localhost with the role's defaults and EXTRA: (rc, output)."""
    with tempfile.TemporaryDirectory() as d:
        book = [{"hosts": "localhost", "gather_facts": False, "vars": DEFAULTS, "tasks": tasks}]
        (Path(d) / "play.yml").write_text(yaml.safe_dump(book))
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
             "-e", json.dumps(extra), str(Path(d) / "play.yml")],
            cwd=ROOT, env=unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"),
            capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
    return done.returncode, done.stdout + done.stderr


class Rule(unittest.TestCase):
    def test_the_rule_ansible_writes_is_the_one_the_collector_reads(self):
        content = task("Write who may run outside a job here")["ansible.builtin.copy"]["content"]
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "jobs-only.json"
            tasks = [{"ansible.builtin.copy": {"dest": str(out), "content": content, "mode": "0644"}}]
            rc, text = play(
                tasks,
                {
                    "node_user_policy_jobs_only": True,
                    "node_user_policy_jobs_only_users": ["bob", "alice", "bob"],
                },
            )
            self.assertEqual(rc, 0, text)
            rule = host_evidence.jobs_only_rule(str(out))
        self.assertEqual(rule, {"managed_by": "roles/node_user_policy", "uid_min": 1000, "uid_max": 60000,
                                "exempt": ["alice", "bob"]})  # fmt: skip

    def test_the_check_passes_and_refuses(self):
        check = [task("Check the jobs-only settings")]
        self.assertEqual(play(check, {"node_user_policy_jobs_only_users": ["alice"]})[0], 0)
        for bad in ({"node_user_policy_jobs_only_users": "alice"},
                    {"people_uid_min": 70000}):  # fmt: skip
            rc, text = play(check, bad)
            self.assertNotEqual(rc, 0, bad)
            self.assertIn("node_user_policy_jobs_only_users is a list", text)


class Connects(unittest.TestCase):
    def test_a_deploy_whose_own_account_the_rule_would_end_is_refused(self):
        """sshd's process of the account Ansible connected as was ended as one outside every job:
        both nodes were unreachable in the middle of a first deploy."""
        check = [task("Keep the deploy's own connection on a jobs-only host")]
        me = pwd.getpwuid(os.getuid())
        base = {"node_user_policy_jobs_only": True, "deepops_image_build": False, "ansible_user": me.pw_name,
                "people_uid_min": me.pw_uid, "people_uid_max": me.pw_uid, "ansible_become": False}  # fmt: skip
        rc, text = play(check, {**base, "node_user_policy_jobs_only_users": ["alice"]})
        self.assertNotEqual(rc, 0, text)
        self.assertIn(f"Ansible connects as {me.pw_name}", " ".join(text.split()))
        self.assertEqual(play(check, {**base, "node_user_policy_jobs_only_users": [me.pw_name]})[0], 0)
        system = {**base, "people_uid_min": me.pw_uid + 1, "people_uid_max": me.pw_uid + 2}
        self.assertEqual(
            play(check, {**system, "node_user_policy_jobs_only_users": ["alice"]})[0], 0, "no person's"
        )
        elsewhere = {**base, "node_user_policy_jobs_only": False, "node_user_policy_jobs_only_users": []}
        self.assertEqual(play(check, elsewhere)[0], 0)


class Doors(unittest.TestCase):
    """One switch: the defaults that follow it, as Ansible evaluates them."""

    def doors(self, **extra):
        names = ["node_user_policy_cron_users", "node_user_policy_at_users", "node_user_policy_user_manager_users",
                 "node_user_policy_cron_remove_unlisted", "node_user_policy_manage_linger",
                 "node_user_policy_linger_users"]  # fmt: skip
        extra = {"people": {"adm": {"uid": 2001, "roles": ["admin"]}}, **extra}
        content = "{{ " + "{" + ", ".join(f"'{n}': {n}" for n in names) + "} | to_json }}"
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "doors.json"
            rc, text = play(
                [{"ansible.builtin.copy": {"dest": str(out), "content": content, "mode": "0644"}}], extra
            )
            self.assertEqual(rc, 0, text)
            return json.loads(out.read_text())

    def test_jobs_only_closes_each_door_to_all_but_the_deployers(self):
        """The ladder user < admin < deployer. An administrator may run
        outside a job there (node_user_policy_jobs_only_users); only a deployer may leave
        work that outlives the session (crontab, at, user manager, lingering), and
        lingering is managed there, so an administrator's is not left half on."""
        got = self.doors(node_user_policy_jobs_only=True, node_user_policy_jobs_only_users=["admin1"],
                         node_user_policy_jobs_only_keepers=["dep1"])  # fmt: skip
        self.assertEqual(got, {"node_user_policy_cron_users": ["dep1"], "node_user_policy_at_users": ["dep1"],
                               "node_user_policy_user_manager_users": ["dep1"],
                               "node_user_policy_cron_remove_unlisted": True,
                               "node_user_policy_manage_linger": True, "node_user_policy_linger_users": ["dep1"]})  # fmt: skip

    def test_elsewhere_every_door_is_as_before(self):
        got = self.doors()
        self.assertEqual(got, {"node_user_policy_cron_users": None, "node_user_policy_at_users": None,
                               "node_user_policy_user_manager_users": None,
                               "node_user_policy_cron_remove_unlisted": False,
                               "node_user_policy_manage_linger": True, "node_user_policy_linger_users": ["adm"]})  # fmt: skip


if __name__ == "__main__":
    unittest.main()
