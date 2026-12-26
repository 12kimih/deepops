"""No program sorts hosts, GPU types, partitions, QoS or accounts by a key of its own: a plain
sorted() puts node10 before node2 and the teams in the alphabet's order, whatever the site
says, and one such list among many was how the orders came to differ. The shared keys are
cluster_tools.order's; a sort whose order nobody sees says so in ALLOWED."""

import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
from repo_scan import tracked  # noqa: E402

CODE = ("roles/cluster_tools_lib/files/cluster_tools/*.py", "roles/cluster_bot/files/cluster_bot/*.py",
        "scripts/deepops/*.py", "scripts/docs/*.py", "scripts/docs/site/*.py", "scripts/dashboards/*.py",
        "scripts/validation/*.py", "plugins/filter/fleet.py")  # fmt: skip
KINDS = {"host", "node", "partition", "pool", "qos", "account", "team", "server", "gpu_type"}
# What makes a key the shared one: its name anywhere in the sort's key, or the names of a list
# already in the site's order.
SHARED = {"host", "gpu_type", "account", "qos", "record", "first_pool", "host_key", "gpu_order", "gpu_rank",
          "qos_order", "order_key", "place_key", "in_order", "_of_host", "index", "shown", "waiting", "purge_key"}  # fmt: skip
TEXTFILE = "a metrics file: Prometheus keeps no order"
RECORD = "a record compared or kept, not a list anybody reads"
ALLOWED = {
    (
        "blocks.py",
        "sorted((q for q in data.get('qos') or [] if q['by_time']), key=lambda q: "
        "(q['by_time']['max_seconds'] is None, q['by_time']['max_seconds'] or 0))",
    ): "a sentence of time limits, the shortest first",
    ("deploy.py", "sorted(state.states.get(host, {}).items())"): "components, by name",
    (
        "sq.py",
        """sorted(((f"{r['partition']}\\x00{r['user']}", r) for r in codes[code]), key=weight)""",
    ): "a ranking by what waits",
    ("component_expected.py", "sorted(config.hosts)"): TEXTFILE,
    ("component_expected.py", "sorted(hosts if hosts is not None else config.hosts)"): TEXTFILE,
    ("component_source.py", "sorted(hosts if hosts is not None else self.config.hosts)"): TEXTFILE,
    ("component_source.py", "sorted(self.config.hosts)"): RECORD,
    ("component_source.py", "sorted({c for n in nodes for c in data.get(n, {})})"): "components, by name",
    ("config_lint.py", "sorted(config.hosts)"): RECORD,
    ("conformance.py", "sorted(config.hosts)"): RECORD,
    ("fs_usage.py", "sorted(tally.node_totals().items())"): TEXTFILE,
    ("gpu_diag_idle.py", "sorted(kept['nodes'].items())"): TEXTFILE,
    ("io_load.py", "sorted(hosts)"): "the names a query is asked for",
    ("io_report.py", "sorted(got['nodes'], key=lambda g: -g[1])"): "a ranking by disk time",
    ("login_leftovers.py", "sorted(servers, key=lambda p: p.pid)"): "processes, by number",
    ("metrics.py", "sorted(slurm.node_gpus(node.get('gres')).items())"): TEXTFILE,
    ("people.py", "sorted(v['accounts'], key=by(listed))"): "by the site's accounting file (in_order)",
    ("scratch_space.py", "sorted((e.name for e in host.scandir(cfg['projects'])))"): "directories, by name",
    (
        "scratch_space.py",
        "sorted(host.scandir(cfg['projects']), key=lambda e: e.name)",
    ): "directories, by name",
    ("slurm_snapshot.py", "sorted(accounts)"): "a default where Slurm names none",
    (
        "slurm_snapshot.py",
        "sorted(db.accounts.items())",
    ): "a draft of the accounting file, for its owner to order",
    ("slurm_snapshot.py", "sorted(hosts.items())"): "a file for each host",
    ("status_mail.py", "sorted(nodes.items())"): "counts by state",
    (
        "sq.py",
        "j['partitions'].sort(key=lambda p: rank.get(p, len(rank)))",
    ): "by the pools as --pool-order has them",
    (
        "validate_k8s.py",
        "nodes.sort(key=lambda node: node['name'])",
    ): "a Kubernetes cluster: no site facts there",
    ("validate_user_paths.py", "sorted(hosts - set(realms))"): "registries, by name",
    ("validate_user_paths.py", "sorted(hosts)"): "registries, by name",
    ("validate_user_paths.py", "sorted(set().union(*by_partition))"): "numbers of GPUs",
}


def words(name):
    parts = name.lower().strip("_").split("_")
    singular = {p.removesuffix("s") if p != "qos" else p for p in parts}
    return singular | {f"{a}_{b.removesuffix('s')}" for a, b in zip(parts, parts[1:])}


def names(node):
    """The names NODE is made of, those of a comprehension's own variables too."""
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            yield n.id
        elif isinstance(n, ast.Attribute):
            yield n.attr
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r"[a-z_]+", n.value):
            yield n.value


def listed(node):
    """What a sort of NODE lists: of a comprehension its elements and what they come from,
    never what chooses among them."""
    if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
        return [node.elt, *(part for g in node.generators for part in (g.target, g.iter))]
    return [node]


def private_sorts(source):
    """The text of every sort in SOURCE of one of KINDS by a key that is not SHARED."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "sorted" and node.args:
            sorted_ = node.args[0]
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "sort":
            sorted_ = node.func.value
        else:
            continue
        key = next((k.value for k in node.keywords if k.arg == "key"), None)
        if key is not None and SHARED & set(names(key)):
            continue
        if any(KINDS & words(n) for part in listed(sorted_) for n in names(part)):
            yield " ".join(ast.unparse(node).split())


class PrivateSorts(unittest.TestCase):
    def test_every_list_goes_by_the_shared_keys(self):
        found = {}
        for path in tracked(*CODE):
            for text in private_sorts(path.read_text()):
                found.setdefault((path.name, text), path.relative_to(ROOT).as_posix())
        new = [
            f"{where}: {text}" for (name, text), where in sorted(found.items()) if (name, text) not in ALLOWED
        ]
        self.assertEqual(
            new, [], "sort by a key of cluster_tools.order, or say in ALLOWED why nobody sees it"
        )
        self.assertEqual(sorted(set(ALLOWED) - set(found)), [], "gone: take it out of ALLOWED")

    def test_the_scan_sees_one(self):
        self.assertEqual(
            len(list(private_sorts("sorted(hosts)\nsorted(x for x in node_names)\nqos.sort()"))), 3
        )
        self.assertEqual(
            list(private_sorts("sorted(hosts, key=order.host)\nsorted(people)\nsorted(hostile)")), []
        )


if __name__ == "__main__":
    unittest.main()
