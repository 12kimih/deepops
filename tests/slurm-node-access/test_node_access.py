#!/usr/bin/env python3
"""Node access (roles/slurm tasks/node-access.yml): the account lines appended to
/etc/pam.d/sshd keep the operators' bypass before pam_slurm_adopt on every path the role
renders, and pam_slurm_adopt refuses on its own failures (pam_slurm_adopt.html: deny "in
production"; owner 2026-12-06). An operator kept out of the nodes is the failure that
matters most here: a lockout closed every node once."""

import os
import sys
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, same_name  # noqa: E402

VARS = yaml.safe_load((ROOT / "roles/slurm/vars/main.yml").read_text())
LIB = "/usr/lib/x86_64-linux-gnu/security"
# Ubuntu 24.04's /etc/pam.d/sshd account section, the stack the block is appended to.
STOCK = """@include common-auth
account    required     pam_nologin.so
@include common-account
session [success=ok ignore=ignore module_unknown=ignore default=bad] pam_selinux.so close
@include common-session
@include common-password
"""


def block(restrict):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = bool
    return env.from_string(VARS["slurm_pam_account_block"]).render(
        slurm_restrict_node_access=restrict,
        slurm_pam_lib_dir=LIB,
        slurm_pam_adopt_options=VARS["slurm_pam_adopt_options"],
    )


def account_stack(text):
    """The account lines of a PAM file in order, as (control, module, args)."""
    out = []
    for line in text.splitlines():
        words = line.split()
        if words and words[0].lstrip("-") == "account":
            out.append((words[1], words[2].rsplit("/", 1)[-1], words[3:]))
        elif words[:2] == ["@include", "common-account"]:
            out.append(("include", "common-account", []))
    return out


class Stack(unittest.TestCase):
    def test_the_bypass_comes_before_pam_slurm_adopt_on_every_path(self):
        for restrict in (True, False):
            stack = account_stack(STOCK + block(restrict) + "\n")
            modules = [m for _c, m, _a in stack]
            self.assertEqual(modules[-2:], ["pam_listfile.so", "pam_slurm_adopt.so"], restrict)
            control, _m, args = stack[-2]
            self.assertEqual(control, "sufficient")
            self.assertIn("file=/etc/localusers", args)
            self.assertIn("sense=allow", args)
            self.assertIn("onerr=fail", args)
            self.assertLess(
                modules.index("common-account"), modules.index("pam_slurm_adopt.so"), "includes first"
            )

    def test_pam_slurm_adopt_refuses_on_its_own_failures(self):
        _c, _m, args = account_stack(block(True))[-1]
        self.assertEqual(_c, "required")
        self.assertIn("action_adopt_failure=deny", args)
        self.assertIn("action_generic_failure=deny", args)
        self.assertNotIn("action_no_jobs=ignore", args, "restricted: no job, no login")
        _c, _m, args = account_stack(block(False))[-1]
        self.assertEqual(_c, "sufficient")
        self.assertIn("action_no_jobs=ignore", args)

    def test_both_variants_write_the_one_block(self):
        tasks = load("roles/slurm/tasks/node-access.yml")
        writes = [t for t in tasks if "blockinfile" in t]
        self.assertEqual(len(writes), 2)
        for task in writes:
            self.assertEqual(task["blockinfile"]["block"], "{{ slurm_pam_account_block }}")
            self.assertEqual(task["blockinfile"]["insertafter"], "EOF")

    def test_no_operator_listed_is_refused_before_any_file_is_written(self):
        tasks = load("roles/slurm/tasks/node-access.yml")
        names = [t.get("name") for t in tasks]
        refuse = next(
            i
            for i, t in enumerate(tasks)
            if same_name(t.get("name"), "Refuse node access that would keep out every operator")
        )
        self.assertEqual(tasks[refuse]["assert"]["that"], "slurm_allow_ssh_user | length > 0")
        for write in (
            "Install /etc/localusers",
            "Configure /etc/pam.d/sshd to restrict node access without jobs",
        ):
            self.assertLess(refuse, names.index(write), write)

    def test_the_operators_list_holds_root_and_the_operators(self):
        env = jinja2.Environment()
        text = env.from_string((ROOT / "roles/slurm/templates/etc/localusers").read_text())
        self.assertEqual(text.render(slurm_allow_ssh_user=["op1", "op2"]).split(), ["root", "op1", "op2"])


if __name__ == "__main__":
    unittest.main()
