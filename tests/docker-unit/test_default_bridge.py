"""docker0 lies in the site's address pools (roles/docker tasks/default_bridge.yml): dockerd
keeps the subnet it took at its first start, which the package makes before daemon.json is
written, so a new node kept 172.17.0.0/16 (2026-12-28)."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render  # noqa: E402

BLOCK = load("roles/docker/tasks/default_bridge.yml")[1]
SAY, FORGET = BLOCK["block"]


def network(name, gateway="", containers=()):
    return {
        "Name": name,
        "IPAM": {"Config": [{"Gateway": gateway}] if gateway else None},
        "Containers": {str(n): {"Name": c} for n, c in enumerate(containers)},
    }


class Bridge(unittest.TestCase):
    def judged(self, *networks, restart=True, **options):
        """(outside the pools, said, forgotten)"""
        values = {
            "docker_networks": {"stdout": json.dumps([network("host"), network("none"), *networks])},
            "docker_daemon_options": {"default-address-pools": [{"base": "10.99.0.0/16", "size": 26}], **options},
            "docker_daemon_restart": restart,
            "inventory_hostname": "n1",
        }  # fmt: skip
        values.update({k: render(v, values) for k, v in BLOCK["vars"].items() if k in ("_networks",)})
        values["_bridge"] = render(BLOCK["vars"]["_bridge"], values)
        values.update({k: render(BLOCK["vars"][k], values) for k in ("_gateway", "_made", "_on_it")})
        values["_kept_by"] = render(BLOCK["vars"]["_kept_by"], values)
        outside = condition(BLOCK["when"], values)
        said = render(SAY["debug"]["msg"], values) if outside and condition(SAY["when"], values) else ""
        return outside, said, outside and condition(FORGET["when"], values)

    def test_one_made_before_the_pools_is_forgotten(self):
        self.assertEqual(self.judged(network("bridge", "172.17.0.1")), (True, "", True))

    def test_one_in_the_pools_or_set_by_name_stays(self):
        self.assertEqual(self.judged(network("bridge", "10.99.0.1")), (False, "", False))
        self.assertEqual(
            self.judged(network("bridge", "172.17.0.1"), bip="172.17.0.1/16"), (False, "", False)
        )
        self.assertEqual(self.judged(), (False, "", False))

    def test_what_somebody_made_is_left_alone_and_said(self):
        for networks, restart, why in (
            ([network("bridge", "172.17.0.1"), network("web", "172.18.0.1")], True, "networks web."),
            ([network("bridge", "172.17.0.1", ["db"])], True, "containers on it: db."),
            ([network("bridge", "172.17.0.1", ["db"]), network("web")], True, "networks web; containers on it: db."),
            ([network("bridge", "172.17.0.1")], False, "docker_daemon_restart is false."),
        ):  # fmt: skip
            outside, said, forgotten = self.judged(*networks, restart=restart)
            self.assertTrue(outside)
            self.assertFalse(forgotten)
            self.assertTrue(said.endswith(why), said)

    def test_dockerd_starts_again_whatever_fails(self):
        self.assertEqual(FORGET["always"][0]["systemd_unit"]["state"], "started")


if __name__ == "__main__":
    unittest.main()
