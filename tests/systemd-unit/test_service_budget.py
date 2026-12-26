"""Every service and timer of deepops' own runs in one slice, deepops_services_slice, and
shares its one budget: the CPUs the host keeps for its system and at most the memory it
keeps (docs/deepops/service-budget.md). None has a CPU or memory limit of its own.

A unit deepops writes names the slice, or says why it stays outside: the host's own setup
(its firewall, mounts, GPUs at boot), which the budget must not hold back, and the units
that set the budget. A cap of a service's own throttled its normal work and protected
nothing the budget does not: the node exporter at --cpus=0.5 was throttled in 58% of its
CPU periods on the head node and 51% on a login node (2026-12-15, cpu.stat nr_throttled
over nr_periods), its scrapes held back with no runaway anywhere.

Nice= is refused too. Under cgroup v2 with the cpu controller on (every host here:
system.slice's cgroup.subtree_control lists cpu, 2026-12-15) each unit is a group of its
own and "the available CPU time is split up among all units within one slice relative to
their CPU time weight" (systemd.resource-control(5), CPUWeight=); a nice value orders
only the processes inside one unit, so Nice=10 on a lone service held nothing back from
people or jobs. What keeps the services off people's and jobs' CPUs is the budget's
AllowedCPUs.

MemoryHigh= stays where it has a purpose of its own that the budget does not serve: a walk
of every file is charged the kernel's cache of the inodes it looked up (107 GiB on a home
server, 2026-11), which it bounds so the cache NFS serves from is not crowded out."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

IN_BUDGET = "Slice={{ deepops_services_slice }}"
OUTSIDE = re.compile(r"^\s*# Outside the services' budget \(docs/deepops/service-budget\.md\): \S", re.M)
LIMIT = re.compile(
    r"^\s*(Nice|CPUQuota|CPUWeight|StartupCPUWeight|CPUShares|AllowedCPUs|MemoryMax|MemoryHigh|MemoryLimit"
    r"|MemorySwapMax|TasksMax|CPUSchedulingPolicy|CPUAffinity)=",
    re.M,
)
# A limit with a purpose the budget does not serve: unit -> its directives.
KEEPS = {
    "roles/disk_quota/templates/disk-quota-scan.service.j2": {"MemoryHigh"},
    "roles/scratch_space/templates/scratch-space-purge.service.j2": {"MemoryHigh"},
    # Never a service's normal work: it gives way to all of them, and its copies in memory end it
    # and none of them (docs/deepops/service-budget.md).
    "roles/cluster_tools_lib/templates/cluster-tools-shadow.service.j2": {"CPUWeight", "MemoryMax"},
}


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def units():
    """(where, text) of every whole service unit deepops writes: its templates, and the
    units a role writes from YAML (a [Unit] section and an ExecStart; a drop-in has no
    ExecStart of its own)."""
    for path in tracked("roles/*/templates/*.service.j2"):
        yield str(path.relative_to(ROOT)), path.read_text()
    for path in tracked(
        "roles/*/tasks/*.yml", "roles/*/vars/*.yml", "roles/*/defaults/*.yml", "playbooks/**/*.yml"
    ):
        source = path.read_text()
        if "/molecule/" in str(path) or "[Service]" not in source:
            continue
        for n, text in enumerate(strings(yaml.safe_load(source))):
            if "[Unit]" in text and re.search(r"^\s*ExecStart=.", text, re.M):
                yield f"{path.relative_to(ROOT)}#{n}", text


class ServiceBudget(unittest.TestCase):
    def test_every_unit_is_in_the_budget_or_says_why_not(self):
        found, wrong = [], []
        for where, text in units():
            found.append(where)
            inside, outside = IN_BUDGET in text, bool(OUTSIDE.search(text))
            if inside == outside:
                wrong.append(where)
        self.assertGreater(len(found), 50, "the units were scanned")
        self.assertEqual(wrong, [], f"name {IN_BUDGET} in [Service], or say why it stays outside")

    def test_no_unit_has_a_limit_of_its_own(self):
        found, used = [], set()
        for where, text in units():
            for directive in LIMIT.findall(text):
                if directive in KEEPS.get(where, ()):
                    used.add((where, directive))
                else:
                    found.append(f"{where}: {directive}=")
        self.assertEqual(found, [], "a service shares the budget: no limit of its own")
        kept = {(where, directive) for where, directives in KEEPS.items() for directive in directives}
        self.assertEqual(used, kept, "an exception no unit needs any more")

    def test_the_units_found_are_the_ones_meant(self):
        texts = dict(units())
        self.assertIn(IN_BUDGET, texts["roles/nfsd_usage/templates/nfsd-usage.service.j2"])
        self.assertIn(IN_BUDGET, texts["roles/container_service/templates/container.service.j2"])
        self.assertTrue(OUTSIDE.search(texts["roles/cluster_tools/templates/service-budget.service.j2"]))
        inline = [t for w, t in texts.items() if w.startswith("roles/os_updates/tasks/metrics.yml#")]
        self.assertEqual(len(inline), 3)
        self.assertTrue(all(IN_BUDGET in t for t in inline))

    def test_the_limits_found_are_the_ones_meant(self):
        self.assertEqual(
            LIMIT.findall("[Service]\nNice=10\nCPUQuota=50%\nMemoryMax=1G\n"),
            ["Nice", "CPUQuota", "MemoryMax"],
        )
        self.assertEqual(LIMIT.findall("# Nice=10 here\nIOReadIOPSMax=/home 400\n"), [])


if __name__ == "__main__":
    unittest.main()
