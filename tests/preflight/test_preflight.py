"""A deploy's first play names everything known beforehand that would stop it later, on every
host at once and before any of them changes (roles/preflight). A first deploy on bare machines
found them one at a time, each up to an hour in (2026-12-26)."""

import json
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
import plugin_modules  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import load, render, role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

pre = plugin_modules.load("roles/preflight/filter_plugins/preflight.py", "preflight_filter")
look_module = in_tree.load("roles/preflight/library/host_look.py")
listeners = sys.modules["ansible.module_utils.port_listeners"]
SITES = ("playbooks/slurm-cluster.yml", "playbooks/server-cluster.yml", "playbooks/slurm-cluster/slurm.yml",
         "playbooks/slurm-cluster/slurm-upgrade.yml")  # fmt: skip


def holder(unit, uid=0, container=False):
    return {"pid": 7, "uid": uid, "unit": unit, "label": f"held (pid 7, {unit})", "container": container}


def asked(**over):
    look = {"account_uid": 1000, "reserve_too_much": False, "kept_cpus": 4, "cpus": 4, "memory": 8,
            "reserve_memory": 32, "ports": {}, **over.pop("look", {})}  # fmt: skip
    given = {"unset": [], "account": "ops", "people": [1000, 60000], "services": [2000], "ssh_users": None,
             "outside_users": None, "shared_dirs_users": None, "reserve": True, "ports": {}, "masked": []}  # fmt: skip
    return pre.refusals(look, **{**given, **over})


class Refusals(unittest.TestCase):
    def test_a_deploy_that_goes_through_is_told_nothing(self):
        self.assertEqual(asked(), [])
        self.assertEqual(asked(ssh_users=["ops"], outside_users=["ops"], shared_dirs_users=["ops"]), [])

    def test_each_thing_that_would_stop_it_is_named(self):
        for given, words in (
            ({"unset": ["slurm_db_password"]}, "slurm_db_password is not set"),
            ({"ssh_users": ["alice"]}, "not in slurm_allow_ssh_user"),
            ({"outside_users": ["alice"]}, "not in node_user_policy_jobs_only_users"),
            ({"outside_users": []}, "node_user_policy_jobs_only_users is empty"),
            ({"shared_dirs_users": ["alice"]}, "not in login_private_dirs_admins"),
            ({"networks_for": ["egress_policy"]}, "cluster_networks is empty, and egress_policy would"),
            ({"macs": ["n1: cluster_mac '' is not a MAC"]}, "needs every host's cluster_mac, or false to bind none: n1:"),
            ({"look": {"reserve_too_much": True}}, "cluster_tools_system_reserve keeps 4 CPUs"),
            ({"ports": {"prometheus": [9090]}, "look": {"ports": {"9090": [holder("nginx.service")]}}},
             "port 9090, which prometheus serves, is held by held (pid 7, nginx.service)"),
        ):  # fmt: skip
            with self.subTest(words):
                self.assertEqual(len(asked(**given)), 1)
                self.assertIn(words, asked(**given)[0])

    def test_an_account_that_is_no_persons_may_connect(self):
        self.assertEqual(asked(outside_users=["alice"], look={"account_uid": 990}), [])
        self.assertEqual(asked(account="root", ssh_users=["alice"], outside_users=["alice"], look={"account_uid": 0}), [])  # fmt: skip

    def test_root_and_the_services_keep_the_hosts_own_tmp(self):
        self.assertEqual(asked(account="root", shared_dirs_users=["alice"], look={"account_uid": 0}), [])
        self.assertEqual(asked(shared_dirs_users=["alice"], look={"account_uid": 2000}), [])

    def test_a_port_the_deploy_frees_itself_is_no_refusal(self):
        """What it masks (Cockpit's socket held Prometheus's port on Rocky's images), and a
        person's process, which the service stops as it starts."""
        ports = {"prometheus": [9090]}
        for who, masked in ((holder("cockpit.socket"), ["cockpit.socket"]), (holder("x.scope", 1500), []),
                            (holder("docker-ab.scope", container=True), [])):  # fmt: skip
            self.assertEqual(asked(ports=ports, look={"ports": {"9090": [who]}}, masked=masked), [])
        service = holder("other.service", 2000)
        self.assertEqual(len(asked(ports=ports, look={"ports": {"9090": [service]}})), 1, "a service account")

    def test_a_sentence_true_of_several_hosts_is_said_once(self):
        self.assertEqual(pre.said({"n1": ["a", "b"], "n2": ["a"], "n3": []}), ["n1, n2: a", "n1: b"])


class Look(unittest.TestCase):
    def test_systemds_own_port_is_named_by_its_socket(self):
        text = "Listen=/run/x (Stream)\nId=x.socket\n\nListen=[::]:9090 (Stream)\nId=cockpit.socket\n\nListen=127.0.0.1:90 (Stream)\nId=y.socket\n"
        self.assertEqual(listeners.socket_unit(text, 9090), "cockpit.socket")
        self.assertEqual(listeners.socket_unit(text, 90), "y.socket")
        self.assertEqual(listeners.socket_unit(text, 909), "")
        held = [{"pid": 1, "uid": 0, "unit": "init.scope", "command": "systemd"}]
        named = listeners.name_socket_units(held, 9090, lambda argv: (0, text, ""))
        self.assertEqual(named[0]["label"], "systemd (pid 1, uid 0, cockpit.socket)")

    def test_a_listener_is_found(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            found = look_module.holders(lambda argv: (1, "", ""), server.getsockname()[1])
        self.assertEqual([h["container"] for h in found], [False])


class FirstPlay(unittest.TestCase):
    def test_every_site_deploy_starts_with_it(self):
        for path in SITES:
            imports = [e["import_playbook"] for e in load(path) if "import_playbook" in e]
            self.assertTrue(imports[0].endswith("generic/preflight.yml"), path)

    def test_the_ports_asked_of_are_those_of_the_services_in_containers(self):
        """A component whose role starts its service through container_service refuses a port
        another holds; the list names each that has one (service_ports)."""
        registry = load("roles/deploy_defaults/vars/main.yml")["deepops_component_registry"]
        starts = {str(p.relative_to(ROOT)).split("/")[1] for p in tracked("roles/*/tasks/*.yml")
                  if re.search(r"name: container_service$", p.read_text(), re.M)}  # fmt: skip
        with_port = {c for c in role_defaults("service_ports_defaults")["service_ports"]
                     if (registry[c] or {}).get("role", c) in starts}  # fmt: skip
        self.assertEqual(set(load("roles/preflight/vars/main.yml")["_preflight_port_components"]), with_port)

    def test_a_port_is_asked_of_no_component_the_host_has(self):
        """The record was read from the facts, whose copy names no component: every service of
        the host was new to it, and Docker's own process on the registry cache's published
        port a stranger's (2026-12-28)."""
        settings = load("roles/preflight/vars/main.yml")
        values = {
            **settings,
            "deepops_components": {"grafana": "present", "log_search": "present", "thanos": "absent"},
        }
        for record, new in (({"components": {"grafana": {"state": "present"}}}, ["log_search"]),
                            ({}, ["grafana", "log_search"])):  # fmt: skip
            self.assertEqual(render("{{ _preflight_new }}", {**values, "component_record_read": record}), new)
        names = [t["name"] for t in load("roles/preflight/tasks/main.yml")]
        self.assertLess(
            names.index("Read which components this host has"),
            names.index("Look at what the deploy meets on this host"),
        )

    def test_a_role_its_own_default_switches_on_is_known(self):
        """playbooks/nvidia-software/nvidia-ecc.yml runs its role by nvidia_ecc_mode, a default of
        that role: the first play did not know it, and the deploy stopped there (2026-12-27)."""
        play = [{"hosts": "n1", "gather_facts": False, "roles": ["deploy_defaults"], "tasks": [
            {"site_roles": {"playbook": str(ROOT / "playbooks/nvidia-software/nvidia-ecc.yml"),
                            "roles": ["nvidia_ecc"]}, "register": "found"},
            {"debug": {"msg": "found {{ found.names | join(',') }}."}}]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            Path(d, "inventory").write_text("[slurm-node]\nn1\n[slurm-cluster:children]\nslurm-node\n")
            Path(d, "play.yml").write_text(json.dumps(play))
            for extra, wanted in (({}, "nvidia_ecc"), ({"nvidia_ecc_mode": ""}, "")):
                done = subprocess.run(
                    ["ansible-playbook", "-c", "local", "-i", str(Path(d, "inventory")), "-e", json.dumps(extra),
                     str(Path(d, "play.yml"))],
                    cwd=ROOT, env=unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default"), capture_output=True,
                    text=True, errors="replace", timeout=unrecorded.TIMEOUT,
                )  # fmt: skip
                self.assertIn(f"found {wanted}.", done.stdout, done.stdout[-2000:] + done.stderr[-500:])

    def test_a_bare_site_is_told_everything_at_once_and_nothing_is_made(self):
        with tempfile.TemporaryDirectory() as config:
            inventory = Path(config) / "inventory"
            inventory.write_text(
                "[slurm-master]\nc1\n[slurm-metric]\nc1\n[slurm-login]\nl1\n[slurm-node]\nn1\n"
                "[slurm-cluster:children]\nslurm-master\nslurm-login\nslurm-node\n"
            )
            extra = {"ansible_become": False, "slurm_allow_ssh_user": ["alice"],
                     "cluster_tools_system_reserve": {"cpus": 0, "memory": "900T"}}  # fmt: skip
            done = subprocess.run(
                ["ansible-playbook", "-c", "local", "-i", str(inventory), "-e", json.dumps(extra),
                 str(ROOT / "playbooks/slurm-cluster/slurm.yml")],
                cwd=ROOT, env=unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default"), capture_output=True,
                text=True, errors="replace", timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            said = " ".join(done.stdout.split())
            self.assertNotEqual(done.returncode, 0, said)
            for words in ("c1: grafana_cfg_pass is not set", "c1: slurm_db_password is not set",
                          "l1: cluster_tools_system_reserve keeps", "which is not in slurm_allow_ssh_user"):  # fmt: skip
                self.assertIn(words, said)
            self.assertNotIn("PLAY [Create the missing site secrets]", said)
            self.assertEqual(
                sorted(p.name for p in Path(config).iterdir()), ["inventory"], "nothing was made"
            )


if __name__ == "__main__":
    unittest.main()
