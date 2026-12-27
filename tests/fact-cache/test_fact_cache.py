"""plugins/cache/inventory_facts.py: every run reads its own hosts' facts, and nothing that
changes by itself is taken from facts an earlier run gathered.

Over a 24 hour fact cache "now" was 14 hours old on a real controller and the component
record from before an incident: a backup named by the cached clock replaced the one made
before it, and a removal's list of packages to protect missed those recorded that day.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
from repo_scan import tracked  # noqa: E402

BIN = Path(sys.executable).parent
PLUGIN = ROOT / "plugins" / "cache" / "inventory_facts.py"
spec = importlib.util.spec_from_file_location("inventory_facts", PLUGIN)
inventory_facts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory_facts)

# Read from gathered facts, these are as old as the gathering: the time is now() (the
# controller's) or a date command (the host's), the record roles/component_record's
# tasks_from: read.
STALE = re.compile(
    r"ansible_facts(\.|\[.)date_time|ansible_date_time|ansible_local[^\n]{0,30}(\.|\[.)deepops_components"
    r"|ansible_facts\S*(\.|\[.)features\b"  # a network card's: never kept (inventory_facts.slim)
)


class Readers(unittest.TestCase):
    def test_no_role_reads_the_time_or_the_component_record_from_facts(self):
        files = [p for p in tracked("roles/*", "playbooks/*", "plugins/filter/*", "config.example/*")
                 if "/molecule/" not in str(p) and "/galaxy/" not in str(p) and p.suffix != ".md"]  # fmt: skip
        self.assertGreater(len(files), 1000)
        offenders = []
        for path in files:
            for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if STALE.search(line.partition("# ")[0]):
                    offenders.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(offenders, [], "now(), a date command, or component_record tasks_from: read")


class Lists(unittest.TestCase):
    def test_no_play_gathers_every_package_or_unit_as_facts(self):
        """plugins/action/installed.py answers for what is asked, as a result."""
        offenders = [
            str(path.relative_to(ROOT))
            for path in tracked("roles/*", "playbooks/*")
            if path.suffix in (".yml", ".yaml") and "/molecule/" not in str(path)
            and re.search(r"(?m)^\s*(?:- )?(?:ansible\.builtin\.)?(?:package|service)_facts:", path.read_text())
        ]  # fmt: skip
        self.assertEqual(offenders, [], "installed: {packages: [...]} or {services: [...]}, registered")


class Kept(unittest.TestCase):
    def test_only_what_changes_with_the_host_itself(self):
        facts = {
            "_ansible_facts_gathered": True, "module_setup": True, "discovered_interpreter_python": "/x",
            "ansible_date_time": {"epoch": "1"}, "ansible_hostname": "n1", "ansible_distribution_version": "24.04",
            "ansible_interfaces": ["lo", "br-1a"], "getent_passwd": {"a": []}, "packages": {}, "ansible_mounts": [],
            "ansible_br_1a": {"macaddress": "02:00:00:00:00:01", "ipv4": {"address": "192.0.2.1"}, "mtu": 1500},
            "ansible_default_ipv4": {"address": "192.0.2.1", "macaddress": "02:00:00:00:00:01"},
            "ansible_local": {"gpus": {"count": 8}, "deepops_components": {"components": {}}},
        }  # fmt: skip
        self.assertEqual(inventory_facts.kept(facts), {
            "ansible_hostname": "n1", "ansible_distribution_version": "24.04", "ansible_interfaces": ["lo", "br-1a"],
            "ansible_br_1a": {"ipv4": {"address": "192.0.2.1"}}, "ansible_default_ipv4": {"address": "192.0.2.1"},
            "ansible_local": {"gpus": {"count": 8}},
        })  # fmt: skip


class InMemory(unittest.TestCase):
    def test_what_no_task_reads_is_left_out(self):
        """Every install asks who owns a held package; the rest of the record is 60 KB that
        Ansible copied for each task of each host (2026-12-26)."""
        record = {"components": {"x": {"state": "present"}}, "named": {"r": ["p"]},
                  "items": {"package:p": ["x"], "file:/etc/x": ["x"]}}  # fmt: skip
        cache = inventory_facts.CacheModule.__new__(inventory_facts.CacheModule)
        cache._cache, cache._on_disk = {}, False
        given = {
            "ansible_hostname": "h",
            "ansible_local": {"gpus": {"count": 8}, "deepops_components": record},
            "ansible_eth0": {"mtu": 1500, "features": {"tx_checksumming": "on"}},
        }
        cache.set("h", given)
        slim = {
            "ansible_hostname": "h",
            "ansible_local": {"gpus": {"count": 8}, "deepops_components": {"items": {"package:p": ["x"]}}},
            "ansible_eth0": {"mtu": 1500},
        }
        self.assertEqual(cache.get("h"), slim)
        self.assertEqual(
            (len(record["items"]), len(given["ansible_eth0"])), (2, 2), "what was handed in stays"
        )
        for odd in ("error loading fact", {}, {"items": None}, None):  # a file setup could not read, none
            cache.set("h", {"ansible_local": {"deepops_components": odd}})
            self.assertEqual(cache.get("h"), {"ansible_local": {"deepops_components": odd}})


PLAY = """
- hosts: all
  fact_path: /nonexistent
  tasks:
    - ansible.builtin.debug:
        msg: "now=<{{ ansible_facts.date_time.epoch }}>"
"""
PEER = """
- hosts: h1
  gather_facts: false
  tasks:
    - ansible.builtin.debug:
        msg: "peer=<{{ hostvars['h2'].ansible_facts.hostname | default('unknown') }}
          {{ hostvars['h2'].ansible_facts.date_time is defined }}>"
"""


class Runs(unittest.TestCase):
    """ansible-playbook with the repository's ansible.cfg in a throwaway home."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        self.inventory = self.dir / "inventory"
        self.inventory.write_text(
            f"[all:vars]\nansible_connection=local\nansible_python_interpreter={sys.executable}\n[all]\nh1\nh2\n"
        )
        (self.dir / "play.yml").write_text(PLAY)
        (self.dir / "peer.yml").write_text(PEER)
        self.env = {**unrecorded.env(), "HOME": str(self.dir), "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"),
                    "ANSIBLE_INVENTORY": str(self.inventory)}  # fmt: skip
        del self.env["ANSIBLE_CACHE_PLUGIN_CONNECTION"]  # the place ansible.cfg names
        self.cache = self.dir / ".cache" / "deepops" / "ansible-facts"

    def run_play(self, play, *args):
        run = subprocess.run(
            [str(BIN / "ansible-playbook"), *args, str(self.dir / play)],
            env=self.env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("WARNING", run.stdout + run.stderr)
        return run.stdout

    def test_every_run_gathers_once_and_keeps_little(self):
        seen = []
        for _ in range(2):
            out = self.run_play("play.yml")
            self.assertEqual(out.count("TASK [Gathering Facts]"), 1)
            seen.append(re.search(r"now=<(\d+)>", out).group(1))
        self.assertLess(int(seen[0]), int(seen[1]))
        twice = subprocess.run(
            [str(BIN / "ansible-playbook"), str(self.dir / "play.yml"), str(self.dir / "play.yml")],
            env=self.env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(twice.stdout.count("TASK [Gathering Facts]"), 1, "once a run, whatever its plays")
        self.assertEqual(sorted(os.listdir(self.cache)), ["h1", "h2"])
        kept = json.loads((self.cache / "h1").read_text())
        self.assertIn("ansible_hostname", kept)
        self.assertEqual([k for k in kept if not inventory_facts.KEEP.fullmatch(k) and k != "ansible_local"
                          and k.removeprefix("ansible_") not in
                          [re.sub(r"[-:.]", "_", i) for i in kept["ansible_interfaces"]]], [])  # fmt: skip
        self.assertNotIn("macaddress", (self.cache / "h1").read_text())

    def test_a_limited_run_knows_the_hosts_it_leaves_out(self):
        self.assertIn("peer=<unknown False>", " ".join(self.run_play("peer.yml").split()))
        self.run_play("play.yml")
        self.assertRegex(
            " ".join(self.run_play("peer.yml", "-l", "h1").split()), r"peer=<(?!unknown)\S+ False>"
        )
        self.assertIn("unknown", self.run_play("peer.yml", "--flush-cache"))

    def test_another_inventory_neither_reads_nor_writes_what_is_kept(self):
        self.run_play("play.yml")
        before = {p.name: p.read_text() for p in self.cache.iterdir()}
        other = self.dir / "other"
        other.write_text(self.inventory.read_text() + "h3\n")
        self.run_play("play.yml", "-i", str(other))
        self.assertIn("peer=<unknown", self.run_play("peer.yml", "-i", str(other)))
        self.assertEqual({p.name: p.read_text() for p in self.cache.iterdir()}, before)


if __name__ == "__main__":
    unittest.main()
