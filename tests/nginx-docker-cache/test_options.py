#!/usr/bin/env python3
"""roles/nginx-docker-registry-cache publishes the proxy's port and nothing else. On the host's
network its image took 80 and 443 too, on every address: the web gateway on the same host never
served, its unit active all the same (2026-12-28)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

ROLE = "nginx-docker-registry-cache"


class Options(unittest.TestCase):
    def options(self, address="192.0.2.1", resolver="absent", upstreams=()):
        values = {
            **role_variables(ROLE),
            "cluster_address": address,
            "deepops_components": {"dns_resolver": resolver},
            "dns_resolver_upstreams": list(upstreams),
            "nginx_docker_cache_port": 3130,
        }
        [run] = [t["include_role"] and t["vars"]["container_service"] for t in load(f"roles/{ROLE}/tasks/present.yml")
                 if "container_service" in (t.get("vars") or {})]  # fmt: skip
        return render(run["options"], values)

    def test_its_port_alone_is_published_on_the_cluster_s_address(self):
        self.assertEqual(self.options(), ["--publish 192.0.2.1:3130:3128"])
        self.assertEqual(self.options("2001:db8::1"), ["--publish [2001:db8::1]:3130:3128"])
        self.assertEqual(self.options(""), ["--publish 3130:3128"], "no cluster_networks: every address")

    def test_it_is_given_the_site_s_resolvers_where_the_host_s_own_is_on_loopback(self):
        given = self.options(resolver="present", upstreams=["192.0.2.53", "192.0.2.54"])
        self.assertEqual(given[1:], ["--dns 192.0.2.53", "--dns 192.0.2.54"])
        self.assertEqual(
            len(self.options(upstreams=["192.0.2.53"])), 1, "else the host's, which Docker gives it"
        )


if __name__ == "__main__":
    unittest.main()
