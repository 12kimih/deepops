#!/usr/bin/env python3
"""roles/thanos: every host's Grafana reads every host's Prometheus of the cluster, through
its Query and the hosts' sidecars, over mutual TLS; and only where the hosts each run their
own Prometheus (monitoring_scope host)."""

import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HOSTS = ["h1", "h2", "h3"]


def variables(**more):
    return {
        **role_variables("prometheus_paths"),
        **role_variables("thanos"),
        "ansible_managed": "",
        "inventory_hostname": "h1",
        "thanos_hosts": HOSTS,
        # h3 has no address in the inventory: reached by its name
        "hostvars": {"h1": {"ansible_host": "192.0.2.1"}, "h2": {"ansible_host": "192.0.2.2"}, "h3": {}},
        **more,
    }


def template(path, **more):
    return yaml.safe_load(render((ROOT / path).read_text(), variables(**more)))


class Query(unittest.TestCase):
    def test_it_reads_every_hosts_sidecar_at_its_address_over_mutual_tls(self):
        got = template("roles/thanos/templates/endpoints.yml.j2")
        self.assertEqual(
            [e["address"] for e in got["endpoints"]], ["192.0.2.1:10901", "192.0.2.2:10901", "h3:10901"]
        )
        self.assertTrue(all("client_config" not in e for e in got["endpoints"]), "every one by the default")
        tls = got["default_client_config"]["tls_config"]
        self.assertEqual(
            tls,
            {"enabled": True, "cert_file": "/etc/thanos/tls/server.crt",
             "key_file": "/etc/thanos/tls/server.key", "ca_file": "/etc/thanos/tls/ca.crt"},
        )  # fmt: skip

    def test_it_answers_on_loopback_and_reads_the_endpoints_file(self):
        args = render("{{ _thanos_query_args }}", variables())
        self.assertEqual(args[0], "query")
        self.assertIn("--http-address=127.0.0.1:10904", args)
        self.assertIn("--grpc-address=127.0.0.1:10903", args)
        self.assertIn("--endpoint.sd-config-file=/etc/thanos/endpoints.yml", args)
        self.assertFalse([a for a in args if a.startswith("--endpoint=")], "the deprecated flag")


class Sidecar(unittest.TestCase):
    def test_it_serves_its_prometheus_to_clients_of_the_cluster_ca_alone(self):
        args = render("{{ _thanos_sidecar_args }}", variables())
        self.assertEqual(args[0], "sidecar")
        self.assertIn("--prometheus.url=http://localhost:9090", args)
        self.assertIn("--grpc-address=:10901", args)
        self.assertIn("--http-address=127.0.0.1:10902", args)
        for flag in ("--grpc-server-tls-cert=", "--grpc-server-tls-key=", "--grpc-server-tls-client-ca="):
            self.assertTrue([a for a in args if a.startswith(flag)], flag)
        self.assertFalse(
            [a for a in args if a.startswith(("--objstore", "--tsdb.path"))], "it uploads nothing"
        )

    def test_the_containers_run_as_nobody_who_alone_reads_the_key(self):
        v = variables()
        self.assertEqual(render("{{ _thanos_user }}", v), "65534")
        mounts = render("{{ _thanos_mounts }}", v)
        self.assertEqual(mounts, [{"src": "/etc/thanos", "dst": "/etc/thanos", "readonly": True}])


class Alertmanagers(unittest.TestCase):
    """The hosts' Alertmanagers are one cluster, so an alert each host's Prometheus raises is
    posted once and repeats at the one interval (each posted it on its own, 2026-12-24)."""

    def variables(self, host="h1", hosts=("h1", "h2", "h3"), **more):
        addresses = {h: f"192.0.2.{i}" for i, h in enumerate(hosts, 1)}
        return {
            **variables(), **role_variables("alertmanager"), **role_variables("prometheus"),
            "inventory_hostname": host, "cluster_info": {"name": "c"}, "alertmanager_hosts": list(hosts),
            "alertmanager_clustered": len(hosts) > 1, "alertmanager_addresses": addresses, **more,
        }  # fmt: skip

    def test_each_names_every_other_and_sends_in_the_inventorys_order(self):
        args = render("{{ _alertmanager_cluster_args }}", self.variables("h2"))
        self.assertIn("--cluster.peer-name=01-h2", args)
        self.assertIn("--cluster.advertise-address=192.0.2.2:9094", args)
        self.assertEqual(
            [a for a in args if a.startswith("--cluster.peer=")],
            ["--cluster.peer=192.0.2.1:9094", "--cluster.peer=192.0.2.3:9094"],
        )

    def test_a_lone_one_has_no_gossip_and_answers_on_loopback_alone(self):
        v = self.variables(hosts=("h1",))
        self.assertEqual(render("{{ _alertmanager_cluster_args }}", v), ["--cluster.listen-address="])
        self.assertEqual(render("{{ alertmanager_listen_address }}", v), "127.0.0.1")
        self.assertEqual(render("{{ _prometheus_alertmanagers }}", v), ["localhost:9093"])
        self.assertEqual(render("{{ _alertmanager_ca }}", v), "")

    def test_every_prometheus_sends_to_all_of_them_over_tls(self):
        v = self.variables(prometheus_slurmctld_targets=[], deepops_components={"thanos": "present"})
        got = yaml.safe_load(render((ROOT / "roles/prometheus/templates/prometheus.yml.j2").read_text(), v))
        (one,) = got["alerting"]["alertmanagers"]
        self.assertEqual(
            one["static_configs"][0]["targets"], ["192.0.2.1:9093", "192.0.2.2:9093", "192.0.2.3:9093"]
        )
        self.assertEqual(one["scheme"], "https")
        self.assertEqual(one["tls_config"], {"ca_file": "/etc/prometheus/tls/alertmanager-ca.crt"})
        (own,) = [j for j in got["scrape_configs"] if j["job_name"] == "alertmanager"]
        self.assertEqual((own["scheme"], own["static_configs"][0]["targets"]), ("https", ["localhost:9093"]))

    def test_they_share_one_heartbeat_check(self):
        slugs = {render("{{ alertmanager_heartbeat_slug }}", self.variables(h)) for h in ("h1", "h2")}
        self.assertEqual(slugs, {"c-alertmanager"})
        self.assertEqual(render("{{ alertmanager_heartbeat_slug }}", self.variables(hosts=("h1",))), "c-h1")


class Grafana(unittest.TestCase):
    PATH = "roles/grafana/templates/prometheus-datasource.yml.j2"

    def source(self, thanos):
        v = {**role_variables("grafana"), "deepops_components": {"thanos": thanos}}
        return template(self.PATH, **v)["datasources"][0]

    def test_it_reads_the_query_where_thanos_runs(self):
        got = self.source("present")
        self.assertEqual(got["url"], "http://localhost:10904")
        self.assertEqual(got["jsonData"]["prometheusType"], "Thanos")
        self.assertEqual(got["uid"], "prometheus", "the dashboards' datasource, unchanged")

    def test_it_reads_its_own_prometheus_elsewhere(self):
        for state in ("absent", "kept"):
            with self.subTest(thanos=state):
                got = self.source(state)
                self.assertEqual(got["url"], "http://localhost:9090")
                self.assertNotIn("prometheusType", got["jsonData"])


class Prometheus(unittest.TestCase):
    PATH = "roles/prometheus/templates/prometheus.yml.j2"

    def jobs(self, thanos):
        v = {**role_variables("prometheus"), "deepops_components": {"thanos": thanos},
             "prometheus_slurmctld_targets": [], "cluster_info": {"name": "c1"},
             "alertmanager_clustered": False}  # fmt: skip
        return {j["job_name"]: j for j in template(self.PATH, **v)["scrape_configs"]}

    def test_it_scrapes_both_containers_where_thanos_runs(self):
        job = self.jobs("present")["thanos"]
        self.assertEqual(
            [(c["targets"], c["labels"]["module"]) for c in job["static_configs"]],
            [(["localhost:10902"], "thanos-sidecar"), (["localhost:10904"], "thanos-query")],
        )
        self.assertNotIn("thanos", self.jobs("absent"))


class Component(unittest.TestCase):
    def switches(self, **settings):
        registry = role_variables("deploy_defaults")["deepops_component_registry"]["thanos"]
        values = {"slurm_enable_monitoring": True, "server_enable_monitoring": True, **settings}
        return [render(rule["switch"], values) for rule in registry["rules"]]

    def test_it_is_where_each_host_runs_its_own_prometheus(self):
        self.assertEqual(self.switches(monitoring_scope="host"), [True, True])
        self.assertEqual(self.switches(monitoring_scope="cluster"), [False, False])
        self.assertEqual(
            self.switches(monitoring_scope="host", server_enable_monitoring=False), [True, False]
        )
        needs = role_variables("deploy_defaults")["deepops_component_registry"]["thanos"]["needs"]
        self.assertIn("prometheus", needs)


if __name__ == "__main__":
    unittest.main()
