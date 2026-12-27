#!/usr/bin/env python3
"""Node access (roles/slurm tasks/node-access.yml): the account lines appended to
/etc/pam.d/sshd keep the operators' bypass before pam_slurm_adopt on every path the role
renders, and pam_slurm_adopt refuses on its own failures (pam_slurm_adopt.html: deny "in
production"). An operator kept out of the nodes is the failure that
matters most here: a lockout closed every node once."""

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
from ansible_yaml import load, render, role_variables, same_name  # noqa: E402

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


def in_order():
    """Node access's tasks in the order they run: the operators' list where it is included."""
    out = []
    for task in load("roles/slurm/tasks/node-access.yml"):
        included = task.get("include_tasks")
        out += load(f"roles/slurm/tasks/{included['file']}") if included else [task]
    return out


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


class Sshd(unittest.TestCase):
    """What pam_slurm_adopt.html asks of sshd ("SSH Configuration"), judged by sshd -T."""

    def breaks(self, *lines):
        name = "Refuse sshd settings that break the adoption of logins into jobs"
        task = next(t for t in in_order() if t.get("name") == name)
        return render(task["vars"]["_breaks"], {"slurm_sshd_settings": {"stdout_lines": list(lines)}})

    def test_the_packages_settings_pass(self):
        self.assertEqual(self.breaks("usepam yes", "kbdinteractiveauthentication no", "port 22"), [])

    def test_what_breaks_the_adoption_is_named(self):
        self.assertEqual(self.breaks("usepam no", "passwordauthentication yes"), ["usepam no"])
        self.assertEqual(
            self.breaks("usepam yes", "kbdinteractiveauthentication yes"),
            ["kbdinteractiveauthentication yes"],
        )

    def test_an_sshd_that_says_nothing_is_not_judged(self):
        self.assertEqual(self.breaks(), [])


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
        writes = [t for t in tasks if "blockinfile" in t and t["blockinfile"].get("state") != "absent"]
        self.assertEqual(len(writes), 2)
        for task in writes:
            self.assertEqual(task["blockinfile"]["block"], "{{ slurm_pam_account_block }}")
            self.assertEqual(task["blockinfile"]["insertafter"], "EOF")

    def test_no_operator_listed_is_refused_before_any_file_is_written(self):
        tasks = in_order()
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

    def test_a_login_host_that_is_a_compute_node_lets_people_in(self):
        """A server that is a whole cluster is a login host and a compute node: by default
        pam_slurm_adopt stays off it (people work there outside jobs, and a login adopted
        into a job sees its GPUs alone), and a site turning it on there is refused before
        any file is written. A compute node alone keeps it."""
        groups = {"slurm-login": ["srv"], "slurm-node": ["srv", "gpu01"]}
        defaults = role_variables("slurm")

        def adopt(host, **site):
            return render("{{ slurm_enable_pam_slurm_adopt | bool }}",
                          {**defaults, "groups": groups, "inventory_hostname": host, **site})  # fmt: skip

        self.assertFalse(adopt("srv"))
        self.assertTrue(adopt("gpu01"))
        tasks = in_order()
        names = [t.get("name") for t in tasks]
        refuse = tasks[names.index("Refuse pam_slurm_adopt on a login host")]
        that = "{{ " + refuse["assert"]["that"] + " }}"
        for host, on, held in (("srv", True, False), ("srv", False, True), ("gpu01", True, True)):
            with self.subTest(host=host, on=on):
                v = {"groups": groups, "inventory_hostname": host, "slurm_enable_pam_slurm_adopt": on}
                self.assertEqual(render(that, v), held)
        self.assertLess(
            names.index("Refuse pam_slurm_adopt on a login host"), names.index("Install /etc/localusers")
        )

    def test_the_operators_list_holds_root_and_the_operators(self):
        env = jinja2.Environment()
        text = env.from_string((ROOT / "roles/slurm/templates/etc/localusers").read_text())
        for bot in ([], ["cluster-bot"]):
            with self.subTest(bot=bot):
                listed = text.render(slurm_allow_ssh_user=["op1", "op2"], cluster_bot_access_logins=bot)
                self.assertEqual(listed.split(), ["root", "op1", "op2", *bot])

    def test_the_bots_account_is_listed_wherever_its_way_in_is_used(self):
        """A compute node refused the bot by pam_slurm_adopt although its key was authorized
        there: the list named people alone (2026-12-26)."""
        logins = yaml.safe_load((ROOT / "roles/slack_defaults/vars/main.yml").read_text())[
            "cluster_bot_access_logins"
        ]
        nobody, report = {"name": "r", "hosts": []}, {"name": "r", "hosts": ["mgmt"]}
        for hosts, client, listed in ((["mgmt"], nobody, True), ([], report, True), ([], nobody, False)):
            with self.subTest(hosts=hosts, client=client):
                v = {"cluster_bot_user": "cluster-bot", "cluster_bot_hosts": hosts}
                got = render(logins, {**v, "cluster_bot_access_clients": [client]})
                self.assertEqual(got, ["cluster-bot"] if listed else [])


class TurnedOff(unittest.TestCase):
    """slurm_enable_pam_slurm_adopt off takes the block out again; the run stops when
    pam_slurm_adopt is still named in sshd's stack afterwards."""

    NAMES = [
        "Remove pam_slurm_adopt from /etc/pam.d/sshd",
        "Read /etc/pam.d/sshd after the removal",
        "Refuse a /etc/pam.d/sshd that still runs pam_slurm_adopt",
    ]

    def run_on(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            sshd = Path(tmp) / "sshd"
            sshd.write_text(text)
            code, out = role_tasks.run(
                "roles/slurm/tasks/node-access.yml",
                self.NAMES,
                {"slurm_enable_pam_slurm_adopt": False},
                replace={"/etc/pam.d/sshd": str(sshd)},
            )
            return code, out, sshd.read_text()

    def test_the_block_goes_and_the_stack_is_as_before(self):
        marker = "# {mark} ANSIBLE MANAGED BLOCK (ansible-role-slurm)"
        text = (
            STOCK + marker.format(mark="BEGIN") + "\n" + block(True) + "\n" + marker.format(mark="END") + "\n"
        )
        code, out, after = self.run_on(text)
        self.assertEqual(code, 0, out)
        self.assertEqual(after, STOCK)

    def test_a_line_outside_the_block_stops_the_run(self):
        code, out, _after = self.run_on(STOCK + f"account required {LIB}/pam_slurm_adopt.so\n")
        self.assertNotEqual(code, 0, out)
        self.assertIn("still runs pam_slurm_adopt", out)

    def test_pam_systemd_comes_back_on_both_families(self):
        """One task sets the lines through the host's PAM writer (roles/pam_profile), on
        each family the lines the page names: off with pam_slurm_adopt, on without it."""
        task = next(
            t
            for t in load("roles/slurm/tasks/node-access.yml")
            if same_name(t.get("name"), "Set the PAM lines pam_slurm_adopt conflicts with")
        )
        self.assertEqual(task["include_role"]["name"], "pam_profile")
        env = jinja2.Environment()
        var = task["loop_control"]["loop_var"]

        def lines(family):
            items = ast.literal_eval(
                env.from_string(task["loop"]).render(ansible_facts={"os_family": family})
            )
            return {
                (env.from_string(task["vars"]["pam_profile_stack"]).render({var: i}),
                 env.from_string(task["vars"]["pam_profile_module"]).render({var: i}))
                for i in items
            }  # fmt: skip

        self.assertEqual(lines("Debian"), {("session", "pam_systemd.so")})
        self.assertEqual(lines("RedHat"), {("session", "pam_systemd.so"), ("account", "pam_localuser.so")})
        for adopt in (True, False):
            enabled = env.from_string(task["vars"]["pam_profile_enabled"]).render(
                slurm_enable_pam_slurm_adopt=adopt
            )
            self.assertEqual(enabled, str(not adopt))


if __name__ == "__main__":
    unittest.main()
