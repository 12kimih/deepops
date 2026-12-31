"""roles/log_search and what stands on it: the component's place, the password that guards
the lines, and what Grafana (roles/grafana), Prometheus and the listener are given while it
runs. The feed runs in test_feed.py; who reads what, through a running Grafana, in
tests/grafana-sign-in/test_logs.py."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import in_tree  # noqa: E402
import yaml  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402
from cluster_tools import log_search, prom  # noqa: E402

PASSWORD = "unit-Pass_1"
ON = {"log_search": "present", "grafana": "present"}
PEOPLE = {"alice": {"uid": 1001, "roles": ["admin"]}, "bob": {"uid": 1002},
          "carol": {"uid": 1003, "roles": ["admin"], "status": "left"}}  # fmt: skip


def template(path, values):
    return render((ROOT / "roles" / path).read_text(), {**values, "ansible_managed": "test"})


def grafana(**more):
    return {**role_variables("grafana"), "deepops_components": ON, "people": PEOPLE, "ldap_suffix": "dc=x",
            "ldap_server_hosts": ["h"], "ldap_server_names": ["h"], "ldap_reader_passwords": {"grafana": "r"},
            "grafana_cfg_pass": "p", "log_search_password": PASSWORD, "slack_team_id": "T1",
            "grafana_root_url": "https://g.example.com/", "grafana_slack_client_id": "c", "grafana_slack_client_secret": "s",
            "slack_members": {"alice": "U0ALICE", "bob": "U0BOB", "carol": "U0CAROL"}, **more}  # fmt: skip


class Component(unittest.TestCase):
    def desired(self, **switches):
        components = in_tree.load("plugins/filter/components.py")
        v = {**role_variables("deploy_defaults"), "slurm_clusters": [["m1", "m2", "n1"]], **switches}
        registry = render("{{ deepops_component_registry }}", v)
        groups = {
            "slurm-master": ["m1", "m2"],
            "slurm-cluster": ["m1", "m2", "n1"],
            "all": ["m1", "m2", "n1"],
        }
        wanted = components.FilterModule().filters()["component_hosts"]
        return wanted(registry, groups, "log_search", [], clusters=v["slurm_clusters"])

    def test_it_is_off_until_a_site_turns_it_on(self):
        self.assertEqual(self.desired(), [])

    def test_it_is_on_the_log_servers_host_alone(self):
        self.assertEqual(self.desired(slurm_enable_log_search=True), ["m1"])
        self.assertEqual(self.desired(slurm_enable_log_search=True, slurm_enable_rsyslog_server=False), [])

    def test_each_host_that_is_a_cluster_searches_its_own_lines(self):
        alone = {"slurm_enable_log_search": True, "slurm_enable_rsyslog_server": False}
        self.assertEqual(self.desired(slurm_clusters=[["m1"], ["m2"]], **alone), ["m1", "m2"])
        self.assertEqual(self.desired(slurm_clusters=[["m1", "n1"], ["m2"]], **alone), ["m2"])
        self.assertEqual(self.desired(slurm_clusters=[["m1"], ["m2"]], slurm_enable_log_search=True), ["m1"])

    def test_only_a_log_server_takes_other_hosts_lines(self):
        for server in ("present", "absent"):
            with self.subTest(server=server):
                v = {**role_variables("log_search"), "deepops_components": {"rsyslog_server": server},
                     "ansible_facts": {"os_family": "Debian"}}  # fmt: skip
                items = render("{{ log_search_items }}", v)
                self.assertEqual(
                    "file:/etc/rsyslog.d/deepops-remote.d/log-search.conf" in items, server == "present"
                )

    def test_a_disk_without_room_is_refused_at_the_first_install(self):
        tasks = {t["name"]: t for t in load("roles/log_search/tasks/present.yml")}
        refuse = tasks["Refuse an index its disk has no room for"]
        that = refuse["assert"]["that"]
        for blocks, fits in ((40 * 2**18, True), (39 * 2**18, False)):
            with self.subTest(blocks=blocks):
                v = {"log_search_max_disk": "24GiB", "log_search_min_free_disk": "16GiB",
                     "log_search_disk": {"stdout": f"{blocks} 4096"}, **refuse["vars"]}  # fmt: skip
                self.assertEqual(render("{{ %s }}" % that, v), fits)

    def test_the_deploy_installs_it_after_the_listener_and_removes_it_before(self):
        plays = [
            Path(p["import_playbook"]).name
            for p in load("playbooks/slurm-cluster.yml")
            if "import_playbook" in p
        ]
        search = [i for i, name in enumerate(plays) if name == "log-search.yml"]
        listener = [i for i, name in enumerate(plays) if name == "rsyslog-server.yml"]
        self.assertEqual((len(search), len(listener)), (2, 2))
        self.assertLess(listener[0], search[0])
        self.assertLess(search[1], listener[1])


class VictoriaLogs(unittest.TestCase):
    def setUp(self):
        self.v = {**role_variables("log_search"), "ansible_facts": {"os_family": "RedHat"},
                  "log_search_password": PASSWORD, "rsyslog_log_retention_days": 30}  # fmt: skip
        self.args = render("{{ _log_search_args }}", self.v)

    def test_it_answers_on_loopback_and_asks_for_a_password(self):
        self.assertIn("-httpListenAddr=127.0.0.1:9428", self.args)
        self.assertIn("-httpAuth.username=deepops", self.args)
        self.assertIn("-httpAuth.password=file:///etc/victoria-logs/password", self.args)
        self.assertNotIn(PASSWORD, " ".join(self.args), "any account of the host reads a process's arguments")

    def test_it_reaches_as_far_back_as_the_files_and_is_bounded(self):
        self.assertIn("-retentionPeriod=30d", self.args)
        self.assertIn(f"-retention.maxDiskSpaceUsageBytes={self.v['log_search_max_disk']}", self.args)

    def test_no_task_prints_the_password(self):
        tasks = load("roles/log_search/tasks/present.yml") + load("roles/log_search/tasks/feed_check.yml")
        for task in tasks:
            if "log_search_password " in json.dumps({k: v for k, v in task.items() if k != "assert"}):
                self.assertTrue(task.get("no_log"), task["name"])
        feed = next(t for t in load("roles/log_search/tasks/feed.yml") if "template" in t)
        self.assertEqual((feed["diff"], feed["template"]["mode"]), (False, "0600"))

    def test_an_empty_password_stops_the_role_first(self):
        first = load("roles/log_search/tasks/present.yml")[0]
        self.assertIn("log_search_password | length > 0", first["assert"]["that"])


class Neighbours(unittest.TestCase):
    """What the other roles write while it runs, and that they write none of it otherwise."""

    def test_the_directorys_sign_in_maps_the_administrators_alone(self):
        toml = template("grafana/templates/ldap.toml.j2", grafana(grafana_logs_org_found={"org_id": 7}))
        self.assertEqual(toml.count("org_id = 7"), 1)
        self.assertIn('group_dn = "uid=alice,ou=people,dc=x"\norg_role = "Editor"\norg_id = 7', toml)
        for name in ("bob", "carol"):
            self.assertNotIn(name, toml)

    def test_without_an_organisation_yet_nobody_is_mapped(self):
        for v in (grafana(), grafana(grafana_logs_org_found={"org_id": 7}, deepops_components={})):
            toml = template("grafana/templates/ldap.toml.j2", v)
            self.assertNotIn("org_id", toml)
            self.assertNotIn("group_search_filter", toml)

    def test_slack_maps_the_administrators_alone_and_no_link_leaves(self):
        ini = template("grafana/templates/grafana.ini.j2", grafana())
        self.assertIn("org_mapping = logs:1:Viewer logs:Logs:Editor\n", ini)
        self.assertIn('contains(`["U0ALICE"]`, "https://slack.com/user_id")', ini)
        for section in ("snapshots", "public_dashboards"):
            self.assertIn(f"[{section}]\nenabled = false\n", ini)
        ini = template("grafana/templates/grafana.ini.j2", grafana(deepops_components={}))
        for word in ("org_mapping", "[snapshots]", "[public_dashboards]"):
            self.assertNotIn(word, ini)

    def test_no_provisioned_data_source_reaches_the_lines(self):
        """Provisioned ones are in the organisation everyone is in."""
        text = template("grafana/templates/prometheus-datasource.yml.j2", grafana())
        self.assertEqual([d["type"] for d in yaml.safe_load(text)["datasources"]], ["prometheus"])

    def test_prometheus_reads_the_counts_without_the_password(self):
        v = {**role_variables("prometheus"), "inventory_hostname": "h", "log_search_password": PASSWORD,
             "prometheus_slurmctld_targets": [], "cluster_info": {"name": "c1"}, "alertmanager_clustered": False}  # fmt: skip
        jobs = {}
        for state in ("present", "absent"):
            text = template(
                "prometheus/templates/prometheus.yml.j2", {**v, "deepops_components": {"log_search": state}}
            )
            self.assertNotIn(PASSWORD, text)
            jobs[state] = {j["job_name"]: j for j in yaml.safe_load(text)["scrape_configs"]}
        self.assertEqual(jobs["present"]["log-search"]["params"], {"authKey": ["metrics"]})
        self.assertNotIn("log-search", jobs["absent"])

    def test_the_secret_is_made_only_where_the_search_is_on(self):
        for on in (True, False):
            v = {
                **role_variables("prometheus_paths"),
                "inventory_dir": "/site",
                "slurm_enable_log_search": on,
            }
            path = render("{{ log_search_password_file }}", v)
            self.assertEqual(path, "/site/files/monitoring/log-search-password" if on else "")
        self.assertIn(
            "log_search_password_file", role_variables("prometheus_paths")["monitoring_site_secrets"]
        )


class Dashboard(unittest.TestCase):
    dash = json.loads((ROOT / "src/dashboards/log-search.json").read_text())

    def test_it_reads_the_logs_data_source_alone(self):
        source = render("{{ _grafana_logs_datasource }}", grafana())
        for panel in self.dash["panels"]:
            for target in panel["targets"]:
                self.assertEqual(
                    target["datasource"], {"type": source["type"], "uid": source["uid"]}, panel["title"]
                )

    def test_its_hosts_are_the_sites_in_their_order(self):
        """VictoriaLogs answers a field's values by their count or name: neither is the order
        every other list has."""
        hosts = ["node3", "node10", "login1"]
        given = {"slurm_hosts_shown": hosts, "_grafana_logs_dashboard_built": json.dumps(self.dash)}
        made = render("{{ _grafana_logs_dashboard }}", grafana(**given))
        found = {v["name"]: v for v in made["templating"]["list"]}["host"]
        self.assertEqual((found["type"], found["query"].split(",")), ("custom", hosts))
        self.assertNotIn("@", json.dumps(made["templating"]), "a mark left in")

    def test_it_is_provisioned_nowhere_else(self):
        sets = role_variables("prometheus_paths")["grafana_dashboard_sets"]
        self.assertNotIn("log-search.json", json.dumps(sets), "the folders everyone opens")


class Queue(unittest.TestCase):
    def test_it_counts_the_queues_files_and_not_its_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, size in (("q.00000001", 10), ("q.00000002", 5), ("q.qi", 99), ("other.00000001", 7)):
                (Path(tmp) / name).write_bytes(b"x" * size)
            out = Path(tmp) / "q.prom"
            self.assertEqual(log_search.main([str(out), f"{tmp}/q", "4096"]), 0)
            denied = PermissionError(13, "Permission denied", tmp)
            with mock.patch("os.listdir", side_effect=denied), mock.patch("os.scandir", side_effect=denied):
                self.assertEqual(log_search.main([f"{tmp}/unread.prom", f"{tmp}/q", "4096"]), 3)
            self.assertFalse(Path(tmp, "unread.prom").exists(), "an unread queue is not an empty one")
            got = {name: float(value) for (name, _), value in prom.parse(out.read_text()).items()}
        self.assertEqual(got["log_search_queue_bytes"], 15)
        self.assertEqual(got["log_search_queue_max_bytes"], 4096)

    def test_a_wrong_call_says_how(self):
        self.assertNotEqual(log_search.main(["a", "b", "4g"]), 0)


if __name__ == "__main__":
    unittest.main()
