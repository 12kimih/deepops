"""A node image's facts are its nodes': built in a chroot on its server, its facts.d
scripts read the server's /sys. roles/warewulf passes the facts the image play read from
the nodes (_warewulf_node_facts); roles/facts sets the image's hardware from them
(nodes_hardware, plugins/filter/components.py) with plugins/action/local_facts.py, which
roles/deploy_record also uses to set its record without running the scripts again."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

spec = importlib.util.spec_from_file_location("components", ROOT / "plugins/filter/components.py")
components = importlib.util.module_from_spec(spec)
spec.loader.exec_module(components)

PLAYBOOK = Path(sys.executable).with_name("ansible-playbook")
TOPOLOGY = {"cpu_topology": {"sockets": 2, "physical_cores": 8, "logical_cpus": 16}}


def run(args, local):
    """ansible_local after local_facts with ARGS on a host whose ansible_local is LOCAL,
    and the task's result."""
    play = [{
        "hosts": "localhost", "gather_facts": False, "connection": "local",
        "tasks": [
            {"name": "seed", "local_facts": {"facts": local}},
            {"name": "set", "local_facts": args, "ignore_errors": True},
            {"name": "read", "ansible.builtin.debug": {"var": "ansible_facts.ansible_local"}},
        ],
    }]  # fmt: skip
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "play.yml").write_text(json.dumps(play))
        env = unrecorded.env(
            ANSIBLE_ACTION_PLUGINS=str(ROOT / "plugins" / "action"),
            ANSIBLE_LOAD_CALLBACK_PLUGINS="1",
            ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
            ANSIBLE_LOCALHOST_WARNING="false",
        )
        done = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "play.yml"], cwd=tmp, env=env,
                              capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
    tasks = {t["task"]["name"]: t["hosts"]["localhost"] for t in json.loads(done.stdout)["plays"][0]["tasks"]}
    return tasks["read"].get("ansible_facts.ansible_local"), tasks["set"]


class LocalFacts(unittest.TestCase):
    def test_entries_are_set_and_dropped_and_the_rest_kept(self):
        local, result = run(
            {"facts": {"gpus": {"count": 8}}, "absent": ["topology", "missing"]},
            {"gpus": {"count": 0}, "topology": TOPOLOGY, "deepops_deploy": {"x": 1}},
        )
        self.assertFalse(result.get("changed"))
        self.assertEqual(local, {"gpus": {"count": 8}, "deepops_deploy": {"x": 1}})

    def test_it_refuses_what_is_not_a_table(self):
        _, result = run({"facts": ["gpus"]}, {})
        self.assertTrue(result.get("failed"))
        self.assertIn("facts: a dict", result["msg"])


class NodesHardware(unittest.TestCase):
    def test_the_image_has_what_any_node_has(self):
        hardware = components.nodes_hardware({
            "n1": {"gpus": {"count": 8, "device_ids": ["0x2330"], "nvswitches": 4}, "bmc": {"present": True},
                   "infiniband": {"present": False}},
            "n2": {"gpus": {"count": 4, "device_ids": ["0x2330", "0x1db6"], "nvlink_bridges": 2}, "bmc": {"present": False},
                   "infiniband": {"present": True}},
            "n3": {"gpus": {"count": 0, "device_ids": []}, "bmc": {}, "infiniband": {}},
        })  # fmt: skip
        self.assertEqual(
            hardware,
            {
                "gpus": {
                    "count": 8,
                    "device_ids": ["0x2330", "0x1db6"],
                    "nvswitches": 4,
                    "nvlink_bridges": 2,
                },
                "bmc": {"present": True},
                "infiniband": {"present": True},
            },
        )

    def test_no_node_has_none(self):
        self.assertEqual(
            components.nodes_hardware({}),
            {
                "gpus": {"count": 0, "device_ids": [], "nvswitches": 0, "nvlink_bridges": 0},
                "bmc": {"present": False},
                "infiniband": {"present": False},
            },
        )
        none = {"gpus": {"count": 0}, "bmc": {"present": False}, "infiniband": {"present": False}}
        self.assertFalse(components.has_hardware(components.nodes_hardware({"n": none}), "gpus"))

    def test_a_fact_a_node_lacks_is_unknown_not_none(self):
        """2026-12-14: an image built on facts cached before infiniband.fact existed read
        no InfiniBand on nodes that all had it and left out the RDMA userspace."""
        from ansible.errors import AnsibleFilterError

        stale = {"gpus": {"count": 8}, "bmc": {"present": True}}
        self.assertFalse(components.hardware_known(stale))
        with self.assertRaises(AnsibleFilterError) as e:
            components.nodes_hardware({"n1": stale})
        self.assertIn("n1", str(e.exception))

    def test_it_names_every_kind_of_hardware_a_component_can_need(self):
        self.assertEqual(set(components.nodes_hardware({})), set(components.HARDWARE))


class WarewulfNodeFacts(unittest.TestCase):
    def node_facts(self, hostvars):
        values = {
            **role_variables("warewulf"),
            "groups": {"warewulf-node": sorted(hostvars)},
            "hostvars": hostvars,
            # The nodes of the image's set, as image_open.yml passes each set's.
            "_warewulf_image_nodes": sorted(hostvars),
        }
        return render(values["_warewulf_node_facts"], values)

    def test_each_node_read_is_passed_and_one_not_read_left_out(self):
        facts = self.node_facts({
            "n1": {"ansible_facts": {"hostname": "n1", "memtotal_mb": 1000,
                                     "ansible_local": {"gpus": {"count": 8}, "bmc": {}, "infiniband": {},
                                                       "topology": TOPOLOGY}}},
            "n2": {},
            # Cached from before infiniband.fact: not read, so the play warns and stops.
            "n3": {"ansible_facts": {"hostname": "n3", "ansible_local": {"gpus": {"count": 8}, "bmc": {}}}},
        })  # fmt: skip
        self.assertEqual(list(facts), ["n1"])
        self.assertEqual(facts["n1"]["local"]["gpus"], {"count": 8})
        self.assertEqual((facts["n1"]["hostname"], facts["n1"]["memtotal_mb"]), ("n1", 1000))


if __name__ == "__main__":
    unittest.main()
