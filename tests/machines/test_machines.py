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


# A use of Ansible's groups in a template or a setting: groups[NAME], groups.get(NAME),
# or every group's hosts (map('extract', groups), groups.values()).
GROUPS_USE = re.compile(r"""\bgroups(\[|\.get\(|\.values\(\))|extract', *groups\b""")
# A membership test: `x in groups[...]`, `x not in groups[...]`, never a for loop's `in`.
MEMBERSHIP = re.compile(r"(?<![\w.])(?:not )?in \(?$")
FOR_IN = re.compile(r"\bfor [\w, ]+ in \(?$")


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
                for m in GROUPS_USE.finditer(line):
                    before = line[: m.start()]
                    if MEMBERSHIP.search(before) and not FOR_IN.search(before):
                        continue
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
            hits = [
                m
                for m in GROUPS_USE.finditer(line)
                if not (MEMBERSHIP.search(line[: m.start()]) and not FOR_IN.search(line[: m.start()]))
            ]
            self.assertEqual(bool(hits), flagged, line)


if __name__ == "__main__":
    unittest.main()
