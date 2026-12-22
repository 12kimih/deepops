"""The machines of inventory groups (plugins/module_utils/deepops_machines.py): their hosts
without the node images the image play adds to them, and the rule that every list of
hosts made from a group goes through it.

2026-12-12: the image play's deploy rendered slurm.conf with the node image as a node of
slurm-node (it is a host of its nodes' groups), and refused it for having no CPUs."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
import repo_scan  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import config_lint  # noqa: E402

components = in_tree.load("plugins/filter/components.py")
machines = in_tree.load("plugins/filter/machines.py")
deepops_machines = in_tree.load("plugins/module_utils/deepops_machines.py")

IMAGE = "image-rocky"
GROUPS = {
    "all": ["head", "n1", "n2", IMAGE],
    "slurm-master": ["head"],
    "slurm-node": ["n1", "n2", IMAGE],
    "warewulf-node": ["n1", "n2", IMAGE],
    deepops_machines.IMAGES: [IMAGE],
    "ungrouped": [],
}


class Machines(unittest.TestCase):
    def test_a_group_s_machines_leave_out_the_image(self):
        self.assertEqual(deepops_machines.machines(GROUPS, "slurm-node"), ["n1", "n2"])
        self.assertEqual(deepops_machines.machines(GROUPS), ["head", "n1", "n2"])

    def test_several_groups_in_order_each_host_once(self):
        self.assertEqual(
            deepops_machines.machines(GROUPS, "slurm-node", "slurm-master", "all"), ["n1", "n2", "head"]
        )

    def test_a_group_the_inventory_lacks_has_none(self):
        self.assertEqual(deepops_machines.machines(GROUPS, "slurm-nfs"), [])
        self.assertEqual(deepops_machines.machines({"all": ["a"]}), ["a"])

    def test_the_filter_is_the_function(self):
        self.assertEqual(machines.FilterModule().filters()["machines"](GROUPS, "slurm-node"), ["n1", "n2"])


class ComponentMap(unittest.TestCase):
    """The image gets what its nodes get, but is no host a component is listed on, and
    never a group's first machine."""

    REG = {
        "exporter": {"rules": [{"switch": True, "group": "slurm-node"}]},
        "first_node": {"rules": [{"switch": True, "group": "warewulf-node", "first": True}]},
    }

    def test_the_image_is_a_member_but_no_listed_host(self):
        self.assertEqual(components.component_hosts(self.REG, GROUPS, "exporter"), ["n1", "n2"])
        self.assertEqual(components.components_desired(self.REG, GROUPS, IMAGE)["exporter"], "present")

    def test_a_first_rule_takes_the_first_machine(self):
        groups = {**GROUPS, "warewulf-node": [IMAGE, "n1"]}
        self.assertEqual(components.component_hosts(self.REG, groups, "first_node"), ["n1"])
        self.assertEqual(components.components_desired(self.REG, groups, IMAGE)["first_node"], "absent")


class FailoverOrder(unittest.TestCase):
    """The hosts that take a one-host service, in the inventory's failover group's order.

    2026-12-21: a standalone cluster's accounting database, bot and status messages sat
    on the inventory's first server, never chosen; moving them meant reordering the
    inventory."""

    GROUPS = {"all": ["a", "b", "c", "d"], "slurm-master": ["a", "b", "c", "d"], "ungrouped": []}

    def test_the_failover_group_orders_the_hosts_and_the_rest_follow(self):
        groups = {**self.GROUPS, deepops_machines.FAILOVER: ["c", "a"]}
        self.assertEqual(deepops_machines.failover_order(["a", "b", "c", "d"], groups), ["c", "a", "b", "d"])
        self.assertEqual(deepops_machines.primary(groups, "slurm-master"), "c")

    def test_without_the_group_the_inventory_s_order(self):
        self.assertEqual(deepops_machines.primary(self.GROUPS, "slurm-master"), "a")
        self.assertEqual(deepops_machines.primary(self.GROUPS, "slurm-nfs"), "")

    def test_a_first_rule_takes_the_primary(self):
        reg = {"bot": {"rules": [{"switch": True, "group": "slurm-master", "first": True}]}}
        groups = {**self.GROUPS, deepops_machines.FAILOVER: ["b", "a"]}
        self.assertEqual(components.component_hosts(reg, groups, "bot"), ["b"])
        self.assertEqual(components.components_desired(reg, groups, "a")["bot"], "absent")

    def test_the_hosts_that_take_over_are_those_listed(self):
        groups = {**self.GROUPS, deepops_machines.FAILOVER: ["c", "a", "x"]}
        self.assertEqual(deepops_machines.failover_hosts(groups, "slurm-master"), ["c", "a"])
        self.assertEqual(deepops_machines.failover_hosts(self.GROUPS, "slurm-master"), ["a"])
        self.assertEqual(deepops_machines.failover_hosts(self.GROUPS, "slurm-nfs"), [])

    def test_a_host_is_watched_by_its_own_or_the_cluster_s_prometheus(self):
        self.assertEqual(deepops_machines.monitoring_host("b", ["a", "b"], "host"), "b")
        self.assertEqual(deepops_machines.monitoring_host("c", ["a", "b"], "host"), "a", "none of its own")
        self.assertEqual(deepops_machines.monitoring_host("b", ["a", "b"], "cluster"), "a")
        self.assertEqual(deepops_machines.monitoring_host("b", [], "cluster"), "")

    def test_the_filters_are_the_functions(self):
        filters = machines.FilterModule().filters()
        groups = {**self.GROUPS, deepops_machines.FAILOVER: ["d"]}
        self.assertEqual(filters["primary"](groups, "slurm-master"), "d")
        self.assertEqual(filters["failover_order"](["a", "d"], groups), ["d", "a"])
        self.assertEqual(filters["failover_hosts"](groups, "slurm-master"), ["d"])
        self.assertEqual(filters["monitoring_host"]("d", ["a", "d"], "host"), "d")

    # Its first by either spelling: `| first`, or [0] after the list or what is added to it.
    PICK = re.compile(r"machines\([^)]*\)[^}]*(?:\|\s*first\b|\)\s*\[0\])")

    def test_the_rule_on_picks_sees_each_form(self):
        """2026-12-22: the directory's server, written with [0], stood on the inventory's
        first server after every other one-host service had moved to the primary."""
        for line, seen in {
            "{{ groups | machines('slurm-master') | first }}": True,
            "{{ (groups | machines('ldap-server') + [''])[0] }}": True,
            "{{ (groups | machines('slurm-master', 'all'))[0] }}": True,
            "{{ groups | primary('slurm-master') }}": False,
            "{{ groups | machines('slurm-master') | select('in', x) }}": False,
        }.items():
            self.assertEqual(bool(self.PICK.search(line)), seen, line)

    def test_no_one_host_is_a_group_s_first_by_inventory(self):
        """A host picked as a group's first goes through primary or failover_order."""
        found = []
        for path in repo_scan.tracked("roles", "playbooks", "config.example"):
            rel = path.relative_to(ROOT).as_posix()
            if "/molecule/" in rel or rel.startswith("roles/galaxy/") or path.suffix not in (".yml", ".j2"):
                continue
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if self.PICK.search(line) and not re.search(r"failover_order|kube_|k8s", line):
                    found.append(f"{rel}:{number}: {line.strip()[:120]}")
        self.assertEqual(found, [], "take it with groups | primary(...)")


class EveryListGoesThroughMachines(unittest.TestCase):
    """A template, setting or playbook makes no list of hosts from groups but through
    machines: a membership test reads groups itself, as the image is a member."""

    def test_no_list_of_hosts_is_made_from_groups_directly(self):
        scan = repo_scan.Scan(minimum=500)
        found = []
        for path in repo_scan.tracked("roles", "playbooks", "config.example", "virtual"):
            rel = path.relative_to(ROOT).as_posix()
            if (
                "/molecule/" in rel
                or rel.startswith("roles/galaxy/")
                or re.match(r"roles/[^/]+/files/", rel)
                or path.suffix in (".md", ".py", ".sh", ".png", ".svg")
            ):
                continue
            try:
                text = scan.seen(path).read_text()
            except (UnicodeDecodeError, OSError):
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if config_lint.lists_a_group(line):
                    found.append(f"{rel}:{number}: {line.strip()[:120]}")
        scan.check(self)
        self.assertEqual(found, [], "make the list with groups | machines(...)")

    def test_the_rule_sees_each_form(self):
        lines = {
            "{% for n in groups['slurm-node'] %}": True,
            "x: \"{{ groups['all'] | default([]) }}\"": True,
            "{{ names | map('extract', groups) | flatten }}": True,
            "when: inventory_hostname in groups['slurm-node']": False,
            "when: inventory_hostname not in (groups['slurm-nfs'])": False,
            "{{ groups | machines('slurm-node') }}": False,
        }
        for line, flagged in lines.items():
            self.assertEqual(config_lint.lists_a_group(line), flagged, line)


if __name__ == "__main__":
    unittest.main()
