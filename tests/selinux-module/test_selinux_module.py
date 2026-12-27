"""roles/selinux_module: a policy module of ours is loaded where it is missing or another
version, and taken out where it is there; and what pam_slurm_adopt needs of it."""

import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402

POLICY = "(allow a_t b_t (file (read)))\n"
OURS = "400 deepops_x  cil  sha256:" + hashlib.sha256(POLICY.encode()).hexdigest()


class Module(unittest.TestCase):
    def runs(self, state, *loaded):
        values = {**role_variables("selinux_module"), "selinux_module_name": "deepops_x",
                  "selinux_module_policy": POLICY, "selinux_module_state": state,
                  "selinux_module_list": {"stdout_lines": ["100 mysql  pp  sha256:" + "1" * 64, *loaded]}}  # fmt: skip
        steps = load("roles/selinux_module/tasks/main.yml")[0]["block"]
        return [
            t["change_command"]["argv"][1]
            for t in steps
            if "change_command" in t and condition(t["when"], values)
        ]

    def test_loaded_once_and_taken_out_once(self):
        earlier = OURS[:-64] + "0" * 64  # another version, or a run that stopped before the load
        self.assertEqual(self.runs("present"), ["-i"])
        self.assertEqual(self.runs("present", OURS), [])
        self.assertEqual(self.runs("present", earlier), ["-i"])
        self.assertEqual(self.runs("absent", OURS), ["-r"])
        self.assertEqual(self.runs("absent"), [])

    def test_nothing_is_asked_where_selinux_is_off(self):
        self.assertIn("deepops_selinux", load("roles/selinux_module/tasks/main.yml")[0]["when"])


class SlurmAdopt(unittest.TestCase):
    """An enforcing node refused a user with a job there (Rocky Linux 9.9, 2026-12-28)."""

    def test_each_domain_that_runs_sshds_pam(self):
        policy = render(role_variables("slurm")["_slurm_sshd_policy"], {})
        self.assertEqual(policy.count("("), policy.count(")"))
        for domain in ("sshd_t", "sshd_session_t"):  # one of them unknown leaves the other's block
            self.assertIn(f"(optional deepops_{domain}\n", policy)
            self.assertIn(f"(allow {domain} unconfined_service_t (unix_stream_socket (connectto)))", policy)

    def test_the_policy_is_there_while_the_pam_lines_are(self):
        names = [t["name"] for t in load("roles/slurm/tasks/node-access.yml")]
        there, gone = (
            names.index("Let sshd reach the jobs' steps past SELinux"),
            names.index("Take back what let sshd reach them"),
        )
        self.assertLess(there, names.index("Configure /etc/pam.d/sshd to restrict node access without jobs"))
        self.assertGreater(gone, names.index("Remove pam_slurm_adopt from /etc/pam.d/sshd"))


if __name__ == "__main__":
    unittest.main()
