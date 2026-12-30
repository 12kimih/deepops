"""Three sites that do not exist, one for each way a site has its lists in, and what must
stand in which order there. The order of each kind is written out here, once, and never
worked out: what the programs print and what the deploy's filters publish are both held to it.

NODES       pools and GPU types by the nodes' numbers, a node's jobs by QoS
GENERATIONS by the GPUs' generation, the oldest first, a node's jobs by the GPUs they hold
TEAMS       like NODES with teams, whose order is the accounting file's and no alphabet's

The nodes, partitions and QoS are those of the Slurm fixture (tests/cluster-tools)."""

import importlib.util
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/cluster-tools"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))


def _filters(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"plugins/filter/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


slurm_conf, accounts = _filters("slurm_conf"), _filters("accounts")

GPUS = {"gpu1": "a10", "gpu2": "a30", "gpu3": "a10", "gpu4": "a30", "gpu5": "a10", "gpu6": "a30", "gpu7": "a30",
        "gpu8": "a10"}  # fmt: skip
# As slurm.conf lists them, which is no list's order.
PARTITIONS = {"a10-1": "gpu8", "a10-2": "gpu[1,3,5]", "a30-1": "gpu[2,4]", "a30-2": "gpu[6-7]", "debug": "gpu6",
              "cpu": "login1"}  # fmt: skip
PRIORITY = {"normal": 0, "low": 0, "hotfix": 100000, **{f"high_t{n}": 10000 for n in (5, 4, 2, 1, 3)}}


@dataclass
class Site:
    name: str
    pool_order: str
    job_order: str
    hosts: list  # as the site lists its machines
    accounting: dict  # its accounting file: the QoS and the accounts, in its order
    order: dict = field(default_factory=dict)  # {kind: the names, in the order every list has them}

    def published(self):
        """What the deploy publishes, by its own filters: {kind: names}."""
        hostvars = {h: {"slurm_gres": [{"Name": "gpu", "Type": GPUS[h], "Count": 8}] if h in GPUS else []}
                    for h in self.hosts}  # fmt: skip
        partitions = [{"PartitionName": p, "Nodes": nodes} for p, nodes in PARTITIONS.items()]
        return {
            "host": slurm_conf.slurm_hosts_shown(self.hosts, hostvars, [self.hosts], self.pool_order),
            "gpu_type": slurm_conf.slurm_gpu_types(hostvars, self.hosts, self.pool_order),
            "pool": slurm_conf.slurm_partition_names(
                slurm_conf.slurm_partitions_shown(hostvars, self.hosts, partitions, self.pool_order, {})
            ),
            "qos": accounts.qos_by_priority(self.accounting["qos"]),
            "account": list(self.accounting["accounts"]),
        }

    def facts(self):
        """The site facts (cluster.json)."""
        found = self.published()
        return {"hosts": found["host"], "gpu_order": found["gpu_type"], "pools": found["pool"],
                "pool_order": self.pool_order, "job_order": self.job_order,
                "command_defaults": {"sq": {"pool_order": self.pool_order}}}  # fmt: skip

    def rules(self):
        """The usage rules' file, the part of it that has an order."""
        found = self.published()
        return {"qos_order": found["qos"], "account_order": found["account"]}

    def write(self, directory):
        """The two files in DIRECTORY, as the deploy writes them: (facts, rules)."""
        paths = Path(directory) / f"{self.name}.json", Path(directory) / f"{self.name}-rules.json"
        for path, data in zip(paths, (self.facts(), self.rules())):
            path.write_text(json.dumps(data))
        return paths


def _qos(*names):
    return {name: {"priority": PRIORITY[name]} for name in names}


BY_NUMBER = ["login1", *(f"gpu{n}" for n in range(1, 9))]
SITES = [
    Site("nodes", "nodes", "qos", BY_NUMBER,
         {"qos": _qos("hotfix", "low", "normal", "high_t1", "high_t2", "high_t3", "high_t4", "high_t5"),
          "accounts": {"root": {}, "t1": {}, "t2": {}, "t3": {}, "t4": {}, "t5": {}}},
         {"host": BY_NUMBER, "gpu_type": ["a10", "a30"], "pool": ["cpu", "a10-2", "a30-1", "debug", "a10-1", "a30-2"],
          "qos": ["low", "normal", "high_t1", "high_t2", "high_t3", "high_t4", "high_t5", "hotfix"],
          "account": ["root", "t1", "t2", "t3", "t4", "t5"]}),
    # Its machines are numbered against their age.
    Site("generations", "gpus", "gpus", ["login1", *(f"gpu{n}" for n in (2, 1, 4, 3, 6, 5, 7, 8))],
         {"qos": _qos("low", "normal", "high_t1", "high_t2", "high_t3", "high_t4", "high_t5", "hotfix"),
          "accounts": {"root": {}, "t1": {}, "t2": {}, "t3": {}, "t4": {}, "t5": {}}},
         {"host": ["login1", *(f"gpu{n}" for n in (2, 1, 4, 3, 6, 5, 7, 8))], "gpu_type": ["a10", "a30"],
          "pool": ["cpu", "a10-1", "a10-2", "a30-1", "debug", "a30-2"],
          "qos": ["low", "normal", "high_t1", "high_t2", "high_t3", "high_t4", "high_t5", "hotfix"],
          "account": ["root", "t1", "t2", "t3", "t4", "t5"]}),
    Site("teams", "nodes", "qos", BY_NUMBER,
         {"qos": _qos("normal", "low", "high_t4", "high_t2", "high_t5", "high_t1", "high_t3", "hotfix"),
          "accounts": {"root": {}, "t4": {}, "t2": {}, "t5": {}, "t1": {}, "t3": {}}},
         {"host": BY_NUMBER, "gpu_type": ["a10", "a30"], "pool": ["cpu", "a10-2", "a30-1", "debug", "a10-1", "a30-2"],
          "qos": ["normal", "low", "high_t4", "high_t2", "high_t5", "high_t1", "high_t3", "hotfix"],
          "account": ["root", "t4", "t2", "t5", "t1", "t3"]}),
]  # fmt: skip
