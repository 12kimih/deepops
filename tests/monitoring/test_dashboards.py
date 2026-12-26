"""Conventions every shipped Grafana dashboard keeps.

Dashboards are filed in subject folders, the same on every cluster; a title says on its
own what a dashboard shows (no folder prefix, no cluster), and a stable lowercase UID
keeps links through renames. Panels are native ones that draw
a gap as a gap (no legacy graph panel and no "null as zero"). Recording rules a query
uses are defined in the shipped rule files, so a renamed rule cannot leave a panel empty.
"""

import json
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "roles/prometheus/files/rules"
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render  # noqa: E402
from repo_scan import tracked  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "validation"))
from validate_monitoring import metric_names  # noqa: E402


# Every dashboard deepops provisions, set -> folder -> files in src/dashboards/.
PATHS = yaml.safe_load((ROOT / "roles/prometheus_paths/defaults/main.yml").read_text())
SETS, FOLDERS = PATHS["grafana_dashboard_sets"], PATHS["grafana_dashboard_folders"]
LISTED = [name for by_folder in SETS.values() for names in by_folder.values() for name in names]
# In no set: roles/grafana puts it in the logs' organisation (library/grafana_logs_org.py),
# which the folders everyone opens are not in (tests/log-search holds it to that).
BY_API = ["log-search.json"]
GRAFANA = in_tree.load("plugins/filter/grafana.py")


def forms(nfs):
    """grafana_dashboard_forms on a cluster that serves or mounts NFS (NFS) or not."""
    switches = {"slurm_enable_nfs_server": nfs, "slurm_enable_nfs_client_nodes": nfs}
    return render(PATHS["grafana_dashboard_forms"], switches)


def dashboards(nfs=True):
    """(the path Grafana reads it from, the dashboard) of each listed file, in its form on
    a cluster with NFS or without (forms): installed under its own name."""
    form = forms(nfs)
    for path in sorted(ROOT / "src/dashboards" / name for name in LISTED):
        yield path.relative_to(ROOT), json.loads((path.parent / form.get(path.name, path.name)).read_text())


def panels(items):
    for panel in items:
        yield panel
        yield from panels(panel.get("panels", []))


def all_panels(dash):
    # Schema-16-and-older dashboards keep panels under rows.
    yield from panels(dash.get("panels", []))
    for row in dash.get("rows", []):
        yield from panels(row.get("panels", []))


HOST_LEGEND = re.compile(r"\{\{\s*(host|node|hostname)\s*\}\}")


class DashboardConventionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kinds = {nfs: list(dashboards(nfs)) for nfs in (True, False)}
        cls.dashboards = cls.kinds[True] + cls.kinds[False]
        cls.recorded = {
            rule["record"]
            for path in tracked(f"{RULES.relative_to(ROOT)}/*.yml")
            for group in yaml.safe_load(path.read_text())["groups"]
            for rule in group["rules"]
            if "record" in rule
        }

    def test_found(self):
        self.assertGreaterEqual(len(self.dashboards), 4)

    def test_every_dashboard_file_is_provisioned_and_no_set_shares_one(self):
        self.assertEqual(len(LISTED), len(set(LISTED)))
        self.assertEqual(
            sorted(LISTED + list(forms(False).values()) + BY_API),
            sorted(p.name for p in tracked("src/dashboards/*.json")),
        )
        stray = [
            str(p.relative_to(ROOT))
            for p in tracked("roles/*/files/*.json")
            if "panels" in json.loads(p.read_text())
        ]
        self.assertEqual(stray, [], "dashboards live in src/dashboards/, listed in grafana_dashboard_sets")

    def test_every_set_files_its_dashboards_in_declared_folders(self):
        for name, by_folder in SETS.items():
            with self.subTest(set=name):
                # A set's directory lies in its folder's (grafana_dashboards_dir/<folder>/<set>).
                self.assertNotIn(name, FOLDERS)
                self.assertLessEqual(set(by_folder), set(FOLDERS))
        # A set is named after the component that installs it: the grafana role gives a
        # folder a provider only where that component is (grafana_folders_filled).
        registry = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())
        self.assertLessEqual(set(SETS), set(registry["deepops_component_registry"]))
        for uid, title in FOLDERS.items():
            with self.subTest(folder=uid):
                self.assertRegex(uid, r"^[a-z]+$")
                # Grafana refuses _ and % in a folder's title, and alert rules a / in it.
                self.assertRegex(title, r"^[A-Z][A-Za-z ]*$")
        self.assertEqual(len(set(FOLDERS.values())), len(FOLDERS))

    def test_names_and_uids(self):
        for kind in self.kinds.values():
            self.names_and_uids(kind)

    def names_and_uids(self, kind):
        seen = {}
        for path, dash in kind:
            with self.subTest(path=str(path)):
                # Sentence case, no "Domain / " prefix: the folder says the subject.
                self.assertRegex(dash["title"], r"^[A-Z][A-Za-z]*( [a-zA-Z]+)*$")
                self.assertNotIn("dashboard", dash["title"].lower())
                self.assertRegex(dash["uid"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
                self.assertIsNone(dash.get("id"))
                self.assertTrue(dash.get("tags"))
                self.assertNotIn(dash["uid"], seen, f"uid also used by {seen.get(dash['uid'])}")
                seen[dash["uid"]] = path
                # The file is named after the UID: Grafana tracks provisioned dashboards
                # by file, so a UID change must come with a new file.
                self.assertEqual(path.stem, dash["uid"])

    def test_a_cluster_without_nfs_gets_forms_that_read_and_name_none(self):
        self.assertEqual(forms(True), {})
        without = dict(self.kinds[False])
        for path, dash in self.kinds[True]:
            form = without[path]
            with self.subTest(path=str(path)):
                # The same UID and folder: every alert's link still opens it.
                self.assertEqual(form["uid"], dash["uid"])
                if form == dash:
                    continue
                self.assertNotRegex(json.dumps(form), r"(?i)\bnfs", "neither reads nor names NFS")
                self.assertNotIn(":nfs_", json.dumps(form))
        self.assertNotEqual(without, dict(self.kinds[True]), "the storage dashboards take their forms")
        # Each form is installed under its file's name, from its own file.
        got = GRAFANA.grafana_dashboard_set(SETS, "grafana", FOLDERS, "/d", forms(False))
        self.assertIn(
            {"src": "storage-io-local.json", "dest": "/d/storage/grafana/storage-io.json"}, got["files"]
        )
        got = GRAFANA.grafana_dashboard_set(SETS, "grafana", FOLDERS, "/d", forms(True))
        self.assertIn({"src": "storage-io.json", "dest": "/d/storage/grafana/storage-io.json"}, got["files"])

    def test_gaps_stay_gaps(self):
        for path, dash in self.dashboards:
            for panel in all_panels(dash):
                with self.subTest(path=str(path), panel=panel.get("title")):
                    self.assertNotEqual(panel.get("type"), "graph")
                    self.assertNotEqual(panel.get("nullPointMode"), "null as zero")

    def test_hosts_drawn_one_line_each_are_in_the_sites_order(self):
        for path, dash in self.dashboards:
            for panel in all_panels(dash):
                legends = [t.get("legendFormat") or "" for t in panel.get("targets", [])]
                if panel.get("type") != "timeseries" or not all(HOST_LEGEND.fullmatch(x) for x in legends):
                    continue
                with self.subTest(path=str(path), panel=panel.get("title")):
                    self.assertNotIn("sortBy", panel["options"]["legend"])
                    for target in panel["targets"]:
                        self.assertIn('"_place", "$1", "place"', target["expr"])

    def test_recording_rules_exist(self):
        for path, dash in self.dashboards:
            for panel in all_panels(dash):
                for target in panel.get("targets", []):
                    # A recorded name is level:metric:operation; validate_monitoring's reading
                    # of PromQL finds it whole (rate5m included), strings and selectors aside.
                    for name in sorted(n for n in metric_names(target.get("expr", "")) if ":" in n):
                        with self.subTest(path=str(path), panel=panel.get("title"), rule=name):
                            self.assertIn(name, self.recorded)


def data_links(dash):
    """(panel title, url) of every data link: on a panel's fields and in its overrides."""
    for panel in all_panels(dash):
        config = panel.get("fieldConfig") or {}
        for item in (config.get("defaults") or {}).get("links") or []:
            yield panel.get("title"), item["url"]
        for override in config.get("overrides") or []:
            for prop in override.get("properties") or []:
                if prop.get("id") == "links":
                    for item in prop["value"]:
                        yield panel.get("title"), item["url"]


class NavigationTests(unittest.TestCase):
    """A user finds their jobs and nodes: every dashboard lists the others, and a job or a
    host on one opens the dashboard about it."""

    @classmethod
    def setUpClass(cls):
        cls.dashboards = {dash["uid"]: dash for _, dash in dashboards()}
        cls.variables = {
            uid: {v["name"] for v in dash["templating"]["list"]} for uid, dash in cls.dashboards.items()
        }

    def test_every_dashboard_lists_the_others(self):
        for uid, dash in self.dashboards.items():
            with self.subTest(uid=uid):
                self.assertIn("deepops", dash["tags"])
                menus = [link for link in dash["links"] if link.get("type") == "dashboards"]
                self.assertEqual([m["tags"] for m in menus], [["deepops"]])

    def test_each_data_link_opens_a_shipped_dashboard_with_its_variables(self):
        found = 0
        for uid, dash in self.dashboards.items():
            for title, url in data_links(dash):
                found += 1
                with self.subTest(uid=uid, panel=title, url=url):
                    match = re.fullmatch(r"/d/([a-z0-9-]+)\?((?:var-\w+=[^&]+&)*)\$\{__url_time_range\}", url)
                    self.assertIsNotNone(match, "a link keeps the time range")
                    self.assertIn(match[1], self.dashboards)
                    for name in re.findall(r"var-(\w+)=", match[2]):
                        self.assertIn(name, self.variables[match[1]])
        self.assertGreater(found, 0)

    def test_a_user_picks_their_own_jobs_on_the_gpu_allocation(self):
        dash = self.dashboards["slurm-gpu-allocation"]
        chosen = {v["name"]: v for v in dash["templating"]["list"] if v["name"] in ("user", "job_id")}
        self.assertEqual(sorted(chosen), ["job_id", "user"])
        for v in chosen.values():
            self.assertTrue(v["multi"] and v["includeAll"])
            self.assertEqual(v["current"]["value"], ["$__all"])
        for panel in all_panels(dash):
            if panel.get("title") in ("Allocations now", "GPU utilization by job", "GPU memory by job"):
                for target in panel["targets"]:
                    with self.subTest(panel=panel["title"]):
                        self.assertIn('user=~"$user", job_id=~"$job_id"', target["expr"])


class SlurmNativeMetricsTests(unittest.TestCase):
    """The Slurm dashboard reads slurmctld's own metrics: every name must be one the
    pinned Slurm serves (tests/cluster-tools/slurm-names.json, from its source by
    scripts/deepops/slurm_names.py), on an endpoint Prometheus scrapes."""

    @classmethod
    def setUpClass(cls):
        import sys

        sys.path.insert(0, str(ROOT / "scripts/validation"))
        from validate_monitoring import metric_names

        cls.metric_names = staticmethod(metric_names)
        served = json.loads((ROOT / "tests/cluster-tools/slurm-names.json").read_text())["metrics"]
        scraped = yaml.safe_load((ROOT / "roles/prometheus/defaults/main.yml").read_text())[
            "prometheus_slurmctld_metrics"
        ]
        cls.served, cls.scraped = served, scraped

    def test_every_scraped_set_is_an_endpoint(self):
        self.assertEqual(sorted(set(self.scraped) - set(self.served)), [])

    def test_the_slurm_dashboard_reads_only_scraped_native_metrics(self):
        available = {name for s in self.scraped for name in self.served[s]}
        names = set()
        for name in ("slurm-scheduler.json",):
            dash = json.loads((ROOT / "src/dashboards" / name).read_text())
            for panel in panels(dash.get("panels", [])):
                for target in panel.get("targets", []):
                    names |= self.metric_names(target.get("expr", ""))
        self.assertTrue(names)
        self.assertEqual(sorted(names - available), [])


if __name__ == "__main__":
    unittest.main()
