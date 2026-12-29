"""roles/ingress_policy's guards of the way in, its own tasks (tasks/present.yml) run in a
localhost play: the probe of every SSH session into the host, the refusal of a filter
that would leave a session no way back in (Ansible's own on a host that is its own
controller arrives over loopback and proves nothing), and the refusal of a host that
opens only some of sshd's ports. Act, converged and refuse cases."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

GUARDS = (
    "Refuse a host that opens only some of sshd's ports",
    "Find the SSH sessions into this host",
    "Judge each SSH session's way back in",
)


def tasks(names):
    present = yaml.safe_load((ROOT / "roles/ingress_policy/tasks/present.yml").read_text())
    found = {t["name"]: t for t in present if t.get("name") in names}
    return [found[name] for name in names]


class WhoseLinks(unittest.TestCase):
    def test_an_image_takes_the_links_of_its_nodes_not_the_build_servers(self):
        """The rules of a login image followed the interfaces of the server it was built on, and
        its build stopped when that server's network facts were missing once (2026-12-29)."""

        def facts(card, address):
            return {"interfaces": ["lo", card, f"{card}.7"], "lo": {"device": "lo"},
                    card: {"device": card, "pciid": "0000:01:00.0",
                           "ipv4": {"address": address, "netmask": "255.255.255.0"}}}  # fmt: skip

        read = {
            "n1": facts("eno1", "10.0.1.1"),
            "n2": facts("eno1", "10.0.1.2"),
            "other": facts("ens9", "10.0.9.1"),
        }
        image = {"deepops_image_build": True, "deepops_image_nodes": {"n1": {}, "n2": {}}}
        cases = {
            "an image": ({**image, "peer_read_output": read}, ["10.0.1.0/24"], ["eno1"]),
            "one of its nodes down": ({**image, "peer_read_output": {"n2": read["n2"]}}, ["10.0.1.0/24"], ["eno1"]),
            "an image whose nodes none read": (image, ["10.0.5.0/24"], ["build0"]),
            "a host": ({"deepops_image_build": False, "peer_read_output": {**read, "localhost": read["other"]}},
                       ["10.0.9.0/24"], ["ens9"]),
            "a host that read no other": ({"deepops_image_build": False}, ["10.0.5.0/24"], ["build0"]),
        }  # fmt: skip
        shown = "{{ {'links': _ingress_policy_on_link, 'cards': _ingress_policy_interfaces} | to_json }}"
        tasks_ = [{"ansible.builtin.set_fact": {**facts("build0", "10.0.5.1"), "cacheable": True}}]
        for name, (given, _, _) in cases.items():
            tasks_.append({"ansible.builtin.debug": {"msg": f"SAID {name}= {shown}"}, "vars": given})
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks_,
                 "vars_files": [str(ROOT / "roles/ingress_policy/vars/main.yml")]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "play.yml").write_text(yaml.safe_dump(play))
            done = subprocess.run(["ansible-playbook", "-i", "localhost,", str(Path(tmp, "play.yml"))], cwd=ROOT,
                                  capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
                                  env=unrecorded.env(ANSIBLE_STDOUT_CALLBACK="json"))  # fmt: skip
        said = dict(re.findall(r"SAID ([^=]*)= (\{.*?\})\"", done.stdout.replace('\\"', "'")))
        for name, (_, links, cards) in cases.items():
            with self.subTest(name):
                self.assertEqual(json.loads(said[name].replace("'", '"')), {"links": links, "cards": cards})


class Guards(unittest.TestCase):
    def run_tasks(self, names, sessions=None, **settings):
        """NAMES from present.yml on localhost; SESSIONS stands in for the probe's lines."""
        run = tasks(names)
        if sessions is not None:
            run = [
                {"ansible.builtin.set_fact": {"ingress_policy_sessions": {"stdout_lines": sessions}}}
            ] + run
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                 "roles": ["network_defaults"],
                 "vars_files": [str(ROOT / "roles/ingress_policy/defaults/main.yml")],
                 "vars": {"_ingress_policy_tcp_open": "{{ ingress_policy_tcp_ports }}",
                          "_ingress_policy_lockout_check": "{{ ingress_policy_lockout_check }}",
                          # The role's binding (vars/main.yml, from facts): none on this host's links.
                          "_ingress_policy_bound": {},
                          "cluster_networks": ["10.0.0.0/16"]},
                 "tasks": run + [{"ansible.builtin.debug": {"msg": "PASSED"}}]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "play.yml").write_text(yaml.safe_dump(play))
            return subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(Path(tmp, "play.yml")), "-e", json.dumps(settings)],
                cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
                env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"), USER="op", SUDO_USER=""),
            )  # fmt: skip

    def test_the_probe_lists_sessions_in_its_own_format(self):
        done = self.run_tasks(GUARDS[1:2], sshd_listen_ports=[22])
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        self.assertIn("PASSED", done.stdout)

    def test_act_and_converged_pass_when_every_session_keeps_its_way_in(self):
        sessions = [
            "ansible - 10.0.1.1 22 lo -",
            "session op 192.0.2.7 2222 eth0 -",
            "session kim 10.0.2.1 22 eth0 -",
        ]
        for _ in range(2):
            done = self.run_tasks(GUARDS[0:1] + GUARDS[2:], sessions, sshd_ports=[22, 2222],
                                  ingress_policy_tcp_ports=[22, 2222])  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:])
            self.assertIn("PASSED", done.stdout)
            self.assertNotIn("lets no new SSH connection in", done.stdout + done.stderr)

    def test_refuses_a_filter_that_cuts_the_operators_outside_session(self):
        # Ansible's own connection arrives over loopback (a host that is its own
        # controller); the operator's login from outside is on a port the filter closes,
        # beside another person's from the same address (a shared NAT).
        sessions = ["ansible - 10.0.1.1 22 lo -", "session kim,op 192.0.2.7 22 eth0 -"]
        done = self.run_tasks(GUARDS[2:], sessions, ingress_policy_tcp_ports=[])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("op's SSH sessions", done.stdout)
        self.assertIn("session kim,op 192.0.2.7 22 eth0 -", done.stdout)

    def test_another_persons_session_warns_and_never_blocks(self):
        # A compute node closed to the outside where somebody is still logged in by its
        # public address: the policy loads all the same.
        sessions = ["ansible - 10.0.1.1 22 eth0 -", "session kim 192.0.2.9 22 eth0 -"]
        done = self.run_tasks(GUARDS[2:], sessions, ingress_policy_tcp_ports=[])
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        self.assertIn("PASSED", done.stdout)
        self.assertIn("session kim 192.0.2.9 22 eth0 -", done.stdout + done.stderr)

    def test_refuses_a_host_that_opens_only_some_of_sshds_ports(self):
        done = self.run_tasks(GUARDS[0:1], [], sshd_ports=[22, 2222], ingress_policy_tcp_ports=[2222])
        self.assertNotEqual(done.returncode, 0)
        self.assertRegex(" ".join(done.stdout.split()), r"opens 2222 to everyone but not 22")

    def test_a_port_declared_the_clusters_own_may_stay_closed(self):
        """A login host: 22 for the cluster, 2222 for the campus."""
        done = self.run_tasks(GUARDS[0:1], [], sshd_ports=[22, 2222], ingress_policy_tcp_ports=[2222],
                              ingress_policy_cluster_ssh_ports=[22])  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        # Declared but opened to everyone, or not a port sshd listens on: refused.
        for declared in ([2222], [23]):
            done = self.run_tasks(GUARDS[0:1], [], sshd_ports=[22, 2222], ingress_policy_tcp_ports=[2222],
                                  ingress_policy_cluster_ssh_ports=declared)  # fmt: skip
            self.assertNotEqual(done.returncode, 0, declared)


if __name__ == "__main__":
    unittest.main()
