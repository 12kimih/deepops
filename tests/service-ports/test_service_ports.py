"""roles/service_ports_defaults names the ports deepops' services listen on, by their own
variables, and which a host reserves: a member's own server on the loopback port of the
monitoring's Grafana answered in its place. roles/node_user_policy keeps people's sockets
from answering there and the ports out of the automatic assignments."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
from ansible_yaml import render, role_variables  # noqa: E402
from repo_files import tracked  # noqa: E402
import in_tree  # noqa: E402

sysctl = in_tree.load("plugins/filter/sysctl.py")

# Every *_port default (the ports table of docs/misc/network-ports.md) that is no port a
# deepops service listens on here, with why.
NOT_SERVED = {
    "grafana_ldap_port": "the directory Grafana connects to",
    "rsyslog_client_tcp_port": "the log server a client sends to",
    "warewulf_wwclient_port": "the privileged source port a node's wwclient connects from",
    "serial_console_port": "a serial line (ttyS1), no network port",
    "container_registry_node_port": "a Kubernetes NodePort, kube-proxy's",
    "sshd_door_port": "in sshd_listen_ports",
    "node_recovery_ssh_port": "the nodes' SSH port node recovery connects to",
    "cluster_mail_smtp_port": "the mail server the cluster's mail is sent through",
}


def port_defaults():
    """{name: role} of every *_port default."""
    found = {}
    for path in tracked("roles/*/defaults/main.yml"):
        for name in yaml.safe_load(path.read_text()) or {}:
            if name.endswith("_port"):
                found[name] = path.parts[-3]
    return found


class Names(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "roles/service_ports_defaults/defaults/main.yml").read_text()
        self.defaults = yaml.safe_load(self.text)

    def test_every_service_port_is_reserved_by_its_variable(self):
        named = set(re.findall(r"\b([a-z_]+_port)\b", self.text))
        missing = sorted(set(port_defaults()) - named - set(NOT_SERVED))
        self.assertEqual(missing, [], "reserve it in service_ports, or say in NOT_SERVED why not")
        self.assertEqual(
            sorted(set(NOT_SERVED) - set(port_defaults())), [], "gone: take it out of NOT_SERVED"
        )

    def test_a_port_a_container_publishes_is_a_service_s(self):
        """roles/ingress_policy filters published ports; what may be asked of one is said by the
        component it is of: a role that publishes names its port in service_ports."""
        registry = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
            "deepops_component_registry"
        ]
        of_role = {}
        for name, component in registry.items():
            of_role.setdefault((component or {}).get("role", name), []).append(name)
        publish = re.compile(r"(?:--publish|\s-p)[ =]")
        found = {}
        for path in tracked(
            "roles/*/tasks/*.yml", "roles/*/vars/*.yml", "roles/*/defaults/*.yml", "roles/*/templates/*"
        ):
            text = path.read_text()
            if re.search(r"container_service:|docker[ ,]+run|_options:", text) and publish.search(text):
                found[path.parts[-3]] = text
        self.assertIn("nginx-docker-registry-cache", found, "the scan finds who publishes")
        known = self.defaults["service_ports"]
        for role, text in found.items():
            ports = {p.strip("{} ") for c in of_role.get(role, []) for p in known.get(c, [])}
            self.assertTrue(
                any(port in text for port in ports), f"{role} publishes a port service_ports does not name"
            )

    def test_no_number_is_written_here(self):
        ports = yaml.safe_load(self.text)["service_ports"]
        self.assertTrue(all(re.fullmatch(r"\{\{ [a-z_]+ \}\}", p) for v in ports.values() for p in v), ports)

    def test_each_key_is_a_component(self):
        registry = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
            "deepops_component_registry"
        ]
        self.assertEqual(sorted(set(self.defaults["service_ports"]) - set(registry)), [])


class Reserved(unittest.TestCase):
    def reserved(self, components, host="server1", groups=None):
        variables = {
            **role_variables("node_user_policy"),
            "deepops_components": components,
            "inventory_hostname": host,
            "groups": groups or {"all": [host]},
        }
        return render("{{ service_ports_reserved }}", variables), variables

    def test_the_ports_of_the_components_the_host_has(self):
        got, v = self.reserved({"grafana": "present", "prometheus": "absent", "web_gateway": "kept",
                                "node_exporter": "present", "rsyslog_server": "absent"})  # fmt: skip
        want = sorted(int(v[n]) for n in ("grafana_port", "web_gateway_port", "node_exporter_port"))
        self.assertEqual(got, sorted(set(want + [int(p) for p in v["sshd_ports"]])))

    def test_slurm_s_daemons_on_the_slurm_hosts(self):
        got, v = self.reserved({}, "node1", {"all": ["node1"], "slurm-cluster": ["node1"]})
        for name in ("slurm_slurmctld_port", "slurm_slurmd_port", "slurm_slurmdbd_port"):
            self.assertIn(int(v[name]), got)
        self.assertNotIn(int(v["slurm_slurmd_port"]), self.reserved({})[0])

    def test_a_port_turned_off_is_none(self):
        got, v = self.reserved({"rsyslog_server": "present"}, groups={"all": ["server1"]})
        v = {**v, "rsyslog_server_tcp_port": 0}
        self.assertNotIn(0, render("{{ service_ports_reserved }}", v))

    def test_the_table_and_the_sysctl(self):
        _, v = self.reserved({"grafana": "present"})
        v = {**v, "service_ports_reserved": [22, 3000]}
        table = render((ROOT / "roles/node_user_policy/templates/reserved-ports.nft.j2").read_text(), v)
        self.assertIn("elements = { 22, 3000 };", table)
        self.assertIn(f"meta skuid {v['people_uid_min']}-{v['people_uid_max']}", table)
        empty = render((ROOT / "roles/node_user_policy/templates/reserved-ports.nft.j2").read_text(),
                       {**v, "service_ports_reserved": []})  # fmt: skip
        self.assertIn("set reserved_tcp { type inet_service; }", empty)

    def test_a_service_account_in_a_person_s_range_answers_from_its_port(self):
        """2026-12-15: slurm (22078) is in a person's range; the table dropped what
        slurmctld sent from 6817, and no client reached the controller."""
        _, v = self.reserved({}, "node1", {"all": ["node1"], "slurm-cluster": ["node1"]})
        table = render((ROOT / "roles/node_user_policy/templates/reserved-ports.nft.j2").read_text(), v)
        uids = [int(a["uid"]) for a in render("{{ system_accounts }}", v).values()]
        inside = [u for u in uids if int(v["people_uid_min"]) <= u <= int(v["people_uid_max"])]
        self.assertTrue(inside)  # the case this guards: slurm's own number
        listed = re.search(r"set service_uids \{[^}]*elements = \{ ([^}]*) \}", table)
        self.assertEqual(sorted(int(u) for u in listed.group(1).split(",")), sorted(set(uids)))
        rules = [
            line.strip()
            for line in table.splitlines()
            if "skuid" in line and not line.strip().startswith(("#", "set"))
        ]
        self.assertEqual(rules[0], "meta skuid @service_uids accept")  # before the drop


class PortList(unittest.TestCase):
    def test_as_the_kernel_prints_it(self):
        # /proc/sys prints a port bitmap with runs as ranges: anything else changes each run.
        self.assertEqual(
            sysctl.sysctl_port_list([9100, "22", 6818, 6817, 6819, 443, 22]), "22,443,6817-6819,9100"
        )
        self.assertEqual(sysctl.sysctl_port_list([]), "")


if __name__ == "__main__":
    unittest.main()
