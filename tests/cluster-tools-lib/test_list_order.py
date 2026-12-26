"""Every list of hosts, nodes and GPUs people see goes by one key: the site's order of its
hosts (cluster_tools.site.host_key), names by their numbers where the site names none, so
node2 stands before node10 in each of them."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import component_expected  # noqa: E402
import deploy  # noqa: E402
from cluster_bot import bans_blocks  # noqa: E402
from cluster_tools import (  # noqa: E402
    energy_ledger,
    gpu_usage,
    io_report,
    node_recovery,
    person_alerts,
    site,
    slurm,
    status_mail,
)

# The site names its head node first; its nodes are left to their numbers.
HOSTS = ["zhead"]
ORDER = ["zhead", "node2", "node10"]


def setUpModule():
    unittest.enterModuleContext(mock.patch.object(site, "info", lambda path=None: {"hosts": HOSTS}))


class Answers:
    """A Prometheus that answers every query with one sample for each of METRICS."""

    def __init__(self, *metrics):
        self.metrics = metrics

    def query(self, expr, **_):
        return [{"metric": dict(m), "value": [0, "1"]} for m in self.metrics]


ON_EACH = [{"host": h, "node": h} for h in ("node10", "node2", "zhead")]


class Order(unittest.TestCase):
    def test_a_short_host_list_goes_by_number_without_a_key_too(self):
        self.assertEqual(slurm.hostlist(["node10-ib", "node2-ib", "a"]), "a,node[2,10]-ib")
        self.assertEqual(slurm.hostlist(["n10a1", "n2a1"]), "n2a1,n10a1")

    def test_the_status_mail(self):
        api = Answers(*ON_EACH)
        self.assertEqual([r[0] for r in status_mail.machines(api, [], 0)], ORDER)
        self.assertEqual([r[0] for r in status_mail.gpu_nodes(api)], ORDER)
        each = Answers(*({**m, "mountpoint": "/", "device": m["host"]} for m in ON_EACH))
        with mock.patch.object(status_mail, "percent", str):
            rows = [r[0] for r in status_mail.storage(each, ["/"])]
        self.assertEqual([r for r in rows if ":" in r], [f"{h}:/" for h in ORDER])

    def test_the_energy_ledger(self):
        lines = [f"{h}: wall 3 min" for h in ("node10", "node2", "zhead")]
        self.assertEqual([x.partition(":")[0] for x in sorted(lines, key=energy_ledger._of_host)], ORDER)

    def test_a_job_holding_the_disk_and_the_alerts_of_people(self):
        item = {"share": 1.0, "seconds": 3.0, "logins": [], "jobs": [(h, "7", 1.0) for h in reversed(ORDER)]}
        self.assertEqual(io_report.parts(item)[0]["hosts"], ORDER)
        rule = next(iter(person_alerts.TEXTS))
        found = person_alerts.collect(Answers(*({**m, "user": "kim", "user_rule": rule} for m in ON_EACH)))
        self.assertEqual([i["host"] for i in found], ORDER)

    def test_the_nodes_gone_at_once(self):
        said = []
        found = dict.fromkeys(("node10", "node2", "zhead"), "capped")
        kept = {n: {"since": 0, "cycles": [], "total": 0, "last": 0, "status": ""} for n in found}
        nodes = [{"name": n, "state": ["DOWN"], "reason": ""} for n in found]
        cfg = {"mode": "enforce", "max_cycles": 3, "window_seconds": 86400}
        node_recovery.act(
            found, nodes, kept, cfg, 60, log=said.append, down=lambda name, why: said.append(name)
        )
        self.assertEqual([n for n in said if n in found], ORDER)

    def test_the_gpus_of_a_job(self):
        gpus = [{"host": "node2", "device": f"nvidia{i}"} for i in (10, 9)]
        rows = gpu_usage.prometheus_rows(Answers(*gpus), "7", 0, 600)
        self.assertEqual([r["where"] for r in rows], ["node2/nvidia9", "node2/nvidia10"])

    def test_the_hosts_the_bans_could_not_be_read_on(self):
        said = bans_blocks.by_reason(
            {"node10": ValueError("a"), "node2": ValueError("b"), "zhead": ValueError("c")}
        )
        self.assertEqual(said, "zhead: c; node2: b; node10: a")


class Administrators(unittest.TestCase):
    """What a deploy says of the hosts: by their numbers (its checkout has no site facts)."""

    def test_the_deploys_plan(self):
        behind = [{"host": h, "component": "nhc", "playbook": "p/nhc.yml"} for h in ("node10", "node2")]
        self.assertEqual(deploy.plan(behind, [])[0], [("p/nhc.yml", ["node2", "node10"], ["nhc"])])

    def test_what_a_change_moves(self):
        after = {h: {"nhc": "b"} for h in ("node10", "node2")}
        self.assertEqual(list(component_expected.changes({}, after)), ["node2", "node10"])
        self.assertEqual(list(component_expected.moved({}, after)), ["node2", "node10"])


if __name__ == "__main__":
    unittest.main()
