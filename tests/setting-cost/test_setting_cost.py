"""What one mention of a setting costs, for every setting a role of the Slurm deploy gives.

Ansible works a variable out again at each mention, on the controller, for each host: one
whose expression walks the whole component map for every host (alertmanager_hosts, 0.3 s)
was named some fifty times by a task that installs Alertmanager's service, and each such
task took 14 s whatever it did, six minutes of a deploy (2026-12-26). Nothing in a role
shows it: the expression is one short filter.

Counted, not timed: how many values of settings, containers' entries included, are read
to work the variable out once, over an inventory of thirty hosts. A count is the same on
a busy host.
"""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
os.environ["ANSIBLE_CONFIG"] = str(ROOT / "ansible.cfg")  # the roles' paths, read at import
from ansible._internal._templating import _lazy_containers  # noqa: E402
from ansible.errors import AnsibleError  # noqa: E402
from ansible.inventory.manager import InventoryManager  # noqa: E402
from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.playbook import Playbook  # noqa: E402
from ansible.plugins.loader import init_plugin_loader  # noqa: E402
from ansible.template import Templar, trust_as_template  # noqa: E402
from ansible.vars.hostvars import HostVars  # noqa: E402
from ansible.vars.manager import VariableManager  # noqa: E402
import local_scratch  # noqa: E402
import settled_tree  # noqa: E402

NODES = 28
INVENTORY = "\n".join(
    ["[slurm-master]", "master1", "[slurm-login]", "login1", "[slurm-node]"]
    + [f"node{n:02d}" for n in range(1, NODES + 1)]
    + ["[slurm-cluster:children]", "slurm-master", "slurm-login", "slurm-node"]
    + ["[slurm-metric:children]", "slurm-master", "[slurm-nfs:children]", "slurm-master", ""]
)
# The reads one mention may take. The component map, which every role's state reads, takes
# 5,000 and the dearest setting 31,000 (the measures of every rule); the whole map of each
# host, which is what this is for, took 114,000.
LIMIT = 40000


class Reads:
    """While entered, counts the values read from Ansible's lazy containers."""

    def __enter__(self):
        self.count, owner = 0, _lazy_containers._AnsibleLazyTemplateMixin
        self.owner, self.own = owner, owner._proxy_or_render_lazy_value

        def counted(container, key, value):
            self.count += 1
            return self.own(container, key, value)

        owner._proxy_or_render_lazy_value = counted
        return self

    def __exit__(self, *_):
        self.owner._proxy_or_render_lazy_value = self.own


# The settings are dealt into SHARDS runs, a step of the check each (test_units.py): together
# they were one of its longest, a minute and a half (2026-12-26).
SHARDS = 6


def costs(shard):
    """{role.setting: reads} on the master, each role as the first play that applies it has
    it: every SHARDS-th setting of each, from the SHARD-th, so a role of many dear ones is
    no shard's alone."""
    init_plugin_loader()
    settled_tree.start()
    base = local_scratch.directory("setting-cost")
    try:
        (base / "inventory").write_text(INVENTORY)
        loader = DataLoader()
        inventory = InventoryManager(loader=loader, sources=[str(base / "inventory")])
        manager = VariableManager(loader=loader, inventory=inventory)
        HostVars(inventory=inventory, variable_manager=manager, loader=loader)
        facts = {"distribution": "Ubuntu", "distribution_version": "24.04", "distribution_major_version": "24",
                 "os_family": "Debian", "architecture": "x86_64", "processor_vcpus": 8, "memtotal_mb": 64000,
                 "ansible_local": {}}  # fmt: skip
        for host in inventory.get_hosts():
            manager.set_host_facts(host.name, {**facts, "hostname": host.name})
        plays = Playbook.load(
            str(ROOT / "playbooks/slurm-cluster.yml"), variable_manager=manager, loader=loader
        ).get_plays()
        out, seen = {}, set()
        for play in plays:
            for role in play.get_roles():
                name = role._role_name
                if name in seen:
                    continue
                seen.add(name)
                given = manager.get_vars(play=play, host=inventory.get_host("master1"))
                given = {**given, **role.get_default_vars(), **role.get_vars()}
                for setting in list({**role._default_vars, **role._role_vars})[shard::SHARDS]:
                    with Reads() as reads:
                        try:
                            Templar(loader=loader, variables=given).template(
                                trust_as_template("{{ %s }}" % setting)
                            )
                        except AnsibleError:
                            pass  # needs what a run alone gives: counted as far as it goes
                    out[f"{name}.{setting}"] = reads.count
        return out
    finally:
        local_scratch.remove(base)


def shard(n):
    return lambda self: self.check(n)


class SettingCost(unittest.TestCase):
    def check(self, n):
        found = costs(n)
        self.assertGreater(len(found), 1500 // SHARDS)
        self.assertGreater(max(found.values()), 100, "the reads are counted")
        dear = sorted(((n, s) for s, n in found.items() if n > LIMIT), reverse=True)
        if os.environ.get("SETTING_COST_SAY"):  # the forty dearest, to look at
            print(
                *(f"{n:8d} {s}" for n, s in sorted(((n, s) for s, n in found.items()), reverse=True)[:40]),
                sep="\n",
            )
        self.assertEqual(
            dear,
            [],
            "each mention of these works all that out again: have the filter do it in one pass "
            "(plugins/filter/components.py component_hosts), or a task settle it once (set_fact)",
        )

    test_no_setting_is_dear_to_mention_0 = shard(0)
    test_no_setting_is_dear_to_mention_1 = shard(1)
    test_no_setting_is_dear_to_mention_2 = shard(2)
    test_no_setting_is_dear_to_mention_3 = shard(3)
    test_no_setting_is_dear_to_mention_4 = shard(4)
    test_no_setting_is_dear_to_mention_5 = shard(5)

    def test_every_shard_is_a_test(self):
        named = [name for name in dir(self) if name.startswith("test_no_setting_is_dear_to_mention_")]
        self.assertEqual(len(named), SHARDS)


if __name__ == "__main__":
    unittest.main()
