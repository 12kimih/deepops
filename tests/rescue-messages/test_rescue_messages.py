"""A rescue's message names the step that failed, as that step said it. The portal's
module rescue once said "Apache's configuration does not load" when a2dismod had
refused (roles/open_ondemand); sshd, netplan and slurmctld's rescues said the same kind
of thing ("sshd refused", "netplan refused") whichever task of their block failed, and
slurmctld's named no step. Each role's own report task runs here, unchanged, in the rescue
of a block whose named step fails: the checking step (its refusal quoted) and another
step (named, and not called a refusal)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402


def find(tasks, name):
    for task in tasks or []:
        if task.get("name") == name:
            return task
        for key in ("block", "rescue", "always"):
            found = find(task.get(key), name)
            if found:
                return found
    return None


def report_task(path, name):
    task = find(yaml_load.load((ROOT / path).read_text(encoding="utf-8")), name)
    assert task, f"{path}: no task {name!r}"
    return task


def run(step, report, extra_vars):
    """A play whose block runs STEP (it fails) and whose rescue runs REPORT; its output."""
    play = [{"hosts": "localhost", "gather_facts": False, "vars": extra_vars,
             "tasks": [{"block": [step], "rescue": [report]}]}]  # fmt: skip
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "play.yml").write_text(json.dumps(play))
        env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_LOCALHOST_WARNING="false",
                             ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"))  # fmt: skip
        done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c",
                               "local", str(Path(d) / "play.yml")], env=env, capture_output=True, text=True,
                              timeout=unrecorded.TIMEOUT, cwd=ROOT)  # fmt: skip
    return done.returncode, done.stdout + done.stderr


def refusing(name, register, said):
    return {"name": name, "ansible.builtin.command": {"argv": ["sh", "-c", f"echo '{said}' >&2; exit 255"]},
            "register": register, "changed_when": False}  # fmt: skip


def other_step(name):
    return {"name": name, "ansible.builtin.fail": {"msg": "Destination directory /nowhere does not exist"}}


class Rescues(unittest.TestCase):
    def check(self, path, report_name, check_name, register, said, other_name, extra_vars=None):
        report = report_task(path, report_name)
        rc, out = run(refusing(check_name, register, said), report, extra_vars or {})
        self.assertNotEqual(rc, 0, out)
        self.assertIn(said, out)
        refused_text = out
        rc, out = run(other_step(other_name), report, extra_vars or {})
        self.assertNotEqual(rc, 0, out)
        self.assertIn(other_name, out.split("TASK [", 2)[-1])  # named in the report's message
        self.assertIn("/nowhere does not exist", out)
        return refused_text, out

    def test_sshd(self):
        refused, other = self.check(
            "roles/sshd/tasks/main.yml", "Report the refused configuration", "Let sshd check the whole configuration",
            "sshd_check", "/etc/ssh/sshd_config.d/10-deepops.conf line 3: Bad configuration option: NotAKeyword",
            "Write the site's settings",
        )  # fmt: skip
        self.assertIn("sshd -t refused the new configuration", refused)
        self.assertNotIn("refused the", other)

    def test_netplan(self):
        # netplan's own check runs on the staged copy before anything is armed or written
        # (tests/netplan); the write's rescue names the step that failed.
        report = report_task("roles/netplan/tasks/apply.yml", "Report that the change was not written")
        rc, out = run(
            other_step("Write /etc/netplan/60-x.yaml"),
            report,
            {"netplan_apply_file": "/etc/netplan/60-x.yaml"},
        )
        self.assertNotEqual(rc, 0, out)
        self.assertIn(
            "Write /etc/netplan/60-x.yaml failed: Destination directory /nowhere does not exist", out
        )
        self.assertNotIn("refused", out.split("TASK [", 2)[-1])

    def test_slurmctld(self):
        restored = {"changed": True, "results": [{"changed": True, "item": {"item": "slurm.conf"}}]}
        nothing = {"changed": False, "results": []}
        refused, other = self.check(
            "roles/slurm/tasks/controller_restart.yml", "Report the refused configuration",
            "Tell the nodes to fetch the configuration", "slurm_nodes_told",
            "slurm_reconfigure error: Unable to contact slurm controller", "Check slurmctld answers",
            {"slurm_conf_restored": restored, "slurm_conf_unadded": nothing, "slurm_ctld_journal": {"stdout": ""}},
        )  # fmt: skip
        self.assertIn("not kept (Tell the nodes to fetch the configuration)", refused)
        self.assertIn("may or may not have fetched", refused)
        self.assertIn("not kept (Check slurmctld answers)", other)
        self.assertIn("the nodes were not reconfigured", other)


if __name__ == "__main__":
    unittest.main()
