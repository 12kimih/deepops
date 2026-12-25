"""roles/nginx-docker-registry-cache-client: the command that rebuilds each family's trust
store reaches its task (no host needed)."""

import re
import unittest
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles/nginx-docker-registry-cache-client"


class TrustStore(unittest.TestCase):
    def test_no_key_is_a_method_of_a_dictionary(self):
        """`table[family].update` is the dictionary's own method in Jinja, never its key: the
        rebuild failed on every host, and no client trusted the proxy's CA (2026-12-26)."""
        table = yaml.safe_load((ROLE / "vars/main.yml").read_text())["_nginx_docker_cache_trust"]
        read = set(
            re.findall(
                r"_nginx_docker_cache_trust\[ansible_facts\.os_family\]\.(\w+)",
                (ROLE / "tasks/trust.yml").read_text(),
            )
        )
        for family, entry in table.items():
            with self.subTest(family=family):
                self.assertEqual(set(entry), read)
                self.assertEqual([key for key in entry if hasattr(dict, key)], [])


if __name__ == "__main__":
    unittest.main()
