"""Tests for cluster_tools.site and its agreement with the role that writes the file."""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import brought, load  # noqa: E402
from cluster_tools import site  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402


class SiteTests(unittest.TestCase):
    def test_reads_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cluster.json"
            path.write_text(json.dumps({"docs_url": "https://docs.example/", "ssh_port": 2222}))
            self.assertEqual(site.info(str(path)), {"docs_url": "https://docs.example/", "ssh_port": 2222})

    def test_a_command_goes_on_without_facts_and_says_when_they_are_broken(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(site.info(str(Path(d) / "none.json")), {})
            self.assertEqual(said.getvalue(), "", "no file: a copy run elsewhere")
            broken = Path(d) / "broken.json"
            broken.write_text("{not json")
            self.assertEqual(site.info(str(broken)), {})
            self.assertEqual(site.info(str(broken)), {})
            self.assertEqual(said.getvalue().count(f"site facts: {broken}: not JSON"), 1, "once")

    def test_a_program_that_acts_by_a_fact_refuses_without_it(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c.json"
            for text, why in (
                (None, "cannot be read"),
                ("{", "not JSON"),
                ("[]", "not a JSON object"),
                ('{"name": "x"}', "service_uids is missing"),
            ):
                site._read.cache_clear()
                if text is not None:
                    path.write_text(text)
                with self.subTest(text), self.assertRaisesRegex(ConfigError, why):
                    site.fact("service_uids", str(path))
            site._read.cache_clear()
            path.write_text('{"service_uids": []}')
            self.assertEqual(site.fact("service_uids", str(path)), [])

    def test_callers_cannot_change_the_cache(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c.json"
            path.write_text('{"name": "x"}')
            site.info(str(path))["name"] = "changed"
            self.assertEqual(site.info(str(path))["name"], "x")

    def test_hosts_in_the_inventorys_order_then_natural(self):
        """Every list of hosts (the disk report, usage storage, sq, the GPU report) in one order:
        the inventory's, where a login node usually comes first; a host it does not name
        after them, gpu2 before gpu10."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c.json"
            path.write_text(json.dumps({"hosts": ["master", "gpu1", "gpu2", "gpu10"]}))
            names = ["gpu10", "nfs", "gpu2", "x10", "master", "x9", "gpu1"]
            self.assertEqual(
                sorted(names, key=lambda h: site.host_key(h, str(path))),
                ["master", "gpu1", "gpu2", "gpu10", "nfs", "x9", "x10"],
            )
            self.assertEqual(sorted(["gpu10", "gpu2", "a"], key=site.natural), ["a", "gpu2", "gpu10"])

    def test_the_role_writes_where_the_module_reads(self):
        defaults = load(ROOT / "roles/cluster_tools_lib/defaults/main.yml")
        info_file = defaults["cluster_tools_lib_info_file"].replace(
            "{{ cluster_tools_lib_config_dir }}", defaults["cluster_tools_lib_config_dir"]
        )
        self.assertEqual(info_file, site.PATH)
        self.assertEqual(
            set(load(ROOT / "roles/cluster_info_defaults/defaults/main.yml")["cluster_info"]),
            {"name", "title", "docs_url", "login_host", "ssh_port"},
        )
        self.assertEqual(
            set(defaults["cluster_tools_lib_derived_info"]),
            {
                "dashboard_url",
                "prometheus_url",
                "clusters",
                "gpu_allocation_interval",
                "status_top",
                "status_site",
                "scratch_root",
                "submit_policy",
                "accounting",
                "shared_root",
                "folders_weighed",
                "io_share_measured",
                "job_examples_dir",
                "hosts",
                "command_defaults",
                "pool_order",
                "gpu_order",
                "pools",
                "partitions_renamed",
                "job_order",
                "service_uids",
            },
        )

    def test_the_scratch_root_is_published_only_where_the_scratch_space_is_on(self):
        defaults = load(ROOT / "roles/cluster_tools_lib/defaults/main.yml")
        meta = load(ROOT / "roles/cluster_tools_lib/meta/main.yml")
        self.assertEqual(
            defaults["cluster_tools_lib_derived_info"]["scratch_root"],
            "{{ scratch_space_root if slurm_enable_scratch_space | bool else false }}",
        )
        self.assertIn("deploy_defaults", [d["role"] for d in meta["dependencies"]])

    def test_the_submit_policy_is_published_without_who_may_use_a_partition(self):
        """The user-path validator reads the policy here: a configless login has no
        job_submit.lua (2026-12-15)."""
        import sys

        sys.path.insert(0, str(ROOT / "tests/lib"))
        from ansible_yaml import render, role_variables

        values = role_variables("cluster_tools_lib")
        values.update(role_variables("slurm_paths"))
        values["slurm_job_submit_policy"] = {
            "gpus_per_node_by_partition": {"x4": [4]},
            "partition_access": {"own": [{"user": "someone", "ends": "2027-01-01"}]},
        }
        published = render("{{ cluster_tools_lib_derived_info.submit_policy }}", values)
        self.assertEqual(published["partition_access"], ["own"])
        self.assertEqual(published["gpus_per_node_by_partition"], {"x4": [4]})
        self.assertNotIn("someone", str(published))
        self.assertIn("slurm_paths", brought("cluster_tools_lib"))

    def test_the_clusters_are_published_in_failover_order_with_their_monitoring(self):
        """sq -a lists every Slurm cluster in the failover order of their primaries, each
        read with the Prometheus that watches it: each server's own (monitoring_scope
        host), or the one of the whole cluster."""
        import sys

        sys.path.insert(0, str(ROOT / "tests/lib"))
        from ansible_yaml import render, role_variables

        values = {**role_variables("cluster_tools_lib"), **role_variables("prometheus_paths")}
        hosts = ["s1", "s2", "s3"]
        values.update(
            groups={"all": hosts, "slurm-master": hosts, "failover": ["s2", "s3", "s1"], "ungrouped": []},
            hostvars={h: {"slurm_cluster_name": h, "monitoring_scope": "host"} for h in hosts},
            slurm_clusters=[[h] for h in hosts],
            prometheus_hosts=hosts,
            slurm_cluster_name="deepops",
            monitoring_scope="cluster",
        )
        published = render("{{ cluster_tools_lib_derived_info.clusters }}", values)
        self.assertEqual(
            published,
            [
                {"name": h, "prometheus_url": f"http://{h}:{values['prometheus_port']}"}
                for h in ("s2", "s3", "s1")
            ],
        )
        values["hostvars"] = {h: {"slurm_cluster_name": h} for h in hosts}
        published = render("{{ cluster_tools_lib_derived_info.clusters }}", values)
        self.assertEqual({c["prometheus_url"] for c in published}, {f"http://s1:{values['prometheus_port']}"})
        meta = load(ROOT / "roles/cluster_tools_lib/meta/main.yml")
        self.assertIn("prometheus_paths", [d["role"] for d in meta["dependencies"]])

    def test_each_feature_the_help_names_is_published_only_where_it_runs(self):
        # The commands' help leaves out what the cluster does not run (cli.said), by
        # the key set while it runs: a key never published would keep every part.
        from cluster_tools import cli

        derived = load(ROOT / "roles/cluster_tools_lib/defaults/main.yml")["cluster_tools_lib_derived_info"]
        deps = [d["role"] for d in load(ROOT / "roles/cluster_tools_lib/meta/main.yml")["dependencies"]]
        self.assertEqual(
            {cli.FEATURES[f]: " ".join(derived.get(cli.FEATURES[f], "").split()) for f in cli.FEATURES},
            {
                "folders_weighed": "{{ groups | machines | map('extract', hostvars) | selectattr('disk_quota_scan', "
                "'defined') | selectattr('disk_quota_scan') | list | length > 0 }}",
                "scratch_root": "{{ scratch_space_root if slurm_enable_scratch_space | bool else false }}",
                "shared_root": "{{ shared_space_root if slurm_enable_shared_space | bool else false }}",
                "io_share_measured": "{{ cluster_tools_lib_io_share }}",
            },
        )
        self.assertTrue({"scratch_space_defaults", "shared_space_defaults", "deploy_defaults"} <= set(deps))
        for fact in cli.FEATURES.values():  # empty, it is not published, and the feature reads as on
            self.assertNotIn("''", derived[fact], fact)

    def test_the_help_names_a_feature_only_where_it_runs(self):
        from cluster_tools import cli

        text = ("folders", ("scratch", " and scratch files"), ";", ("shared", " shared data"))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cluster.json"
            cases = (
                (None, "folders and scratch files; shared data"),  # no site file: all of it
                ({"scratch_root": "/scratch", "shared_root": ""}, "folders and scratch files;"),
                ({"scratch_root": "", "shared_root": "/home/shared"}, "folders; shared data"),
            )
            for info, said in cases:
                with self.subTest(info=info), mock.patch.object(site, "PATH", str(path)):
                    site._read.cache_clear()
                    if info is not None:
                        path.write_text(json.dumps(info))
                    self.assertEqual(cli.said(text), said)
            site._read.cache_clear()
        cli.features({"scratch": False})
        try:
            self.assertEqual(cli.said(text), "folders; shared data")
        finally:
            cli.features(None)

    def test_a_feature_that_is_off_is_told_through_the_published_file(self):
        """The facts as publish.yml writes them: it leaves an empty one out, and the help reads
        a fact that is not there as a feature that runs. An off scratch space was empty, so
        `usage --help` told of scratch files on clusters without one (2026-12-28)."""
        from ansible_yaml import render, role_variables
        from cluster_tools import cli

        tasks = load(ROOT / "roles/cluster_tools_lib/tasks/publish.yml")
        [copy] = [t["copy"] for t in tasks if t["name"] == "Publish the site facts"]
        derived = load(ROOT / "roles/cluster_tools_lib/defaults/main.yml")["cluster_tools_lib_derived_info"]
        text = ("folders", ("scratch", " and scratch files"), ("shared", "; shared data"))
        for on, said in ((True, "folders and scratch files; shared data"), (False, "folders")):
            values = {**role_variables("cluster_tools_lib"), "cluster_info": {"name": "c1"},
                      "slurm_enable_scratch_space": on, "slurm_enable_shared_space": on}  # fmt: skip
            values["cluster_tools_lib_derived_info"] = {
                k: derived[k] for k in ("scratch_root", "shared_root")
            }
            published = render(copy["content"], values)
            published = published if isinstance(published, str) else json.dumps(published)
            with self.subTest(on=on), tempfile.TemporaryDirectory() as d:
                path = Path(d) / "cluster.json"
                path.write_text(published)
                with mock.patch.object(site, "PATH", str(path)):
                    site._read.cache_clear()
                    self.assertEqual(cli.said(text), said)
        site._read.cache_clear()

    def test_shared_storage_is_named_only_where_an_export_is_measured(self):
        """`usage io` told of "your share of the shared storage's disk time" on a cluster that
        measures no export (2026-12-28): the fact as the role renders it, then the words."""
        from ansible_yaml import render, role_variables
        from cluster_tools import cli
        from cluster_tools.io_load import COMMAND

        values = {**role_variables("cluster_tools_lib"), "slurm_clusters": [["m1"]],
                  "groups": {"all": ["m1"], "slurm-master": ["m1"], "slurm-metric": ["m1"],
                             "slurm-cluster": ["m1"], "ungrouped": []}}  # fmt: skip
        measured = {"io_fairness_models": {"/home": {}}}
        for settings, share in (
            ({"slurm_enable_monitoring": True}, False),
            ({"slurm_enable_monitoring": True, **measured}, True),
            ({"slurm_enable_monitoring": False, **measured}, False),  # nothing judges it
        ):
            with self.subTest(settings=settings):
                fact = render(
                    "{{ cluster_tools_lib_derived_info.io_share_measured }}", {**values, **settings}
                )
                self.assertIs(fact, share)  # a text "False" would read as on
                cli.features({"io_share": share})
                try:
                    self.assertEqual("shared storage" in COMMAND.summary, share)
                    self.assertEqual("공유 스토리지" in COMMAND.summary_ko, share)
                    self.assertEqual("measured export" in COMMAND.help(full=True), share)
                    self.assertIn("your jobs' and logins' I/O", COMMAND.summary)
                finally:
                    cli.features(None)

    def test_every_fact_a_program_reads_is_published(self):
        # A key read but published by neither dict is always missing on a host.
        defaults = load(ROOT / "roles/cluster_tools_lib/defaults/main.yml")
        published = set(load(ROOT / "roles/cluster_info_defaults/defaults/main.yml")["cluster_info"]) | set(
            defaults["cluster_tools_lib_derived_info"]
        )
        package = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
        read = {
            key
            for path in package.glob("*.py")
            for key in re.findall(
                r"""(?:site_info|site\.info)\(\)(?:\.get\(|\[)["'](\w+)""", path.read_text()
            )
        }
        self.assertTrue(read, "no reader found: the pattern is stale")
        self.assertLessEqual(read, published)


class Names(unittest.TestCase):
    """One naming scheme for every cluster: <org>-cluster, '<Org>
    cluster', '<Org> 클러스터', '<Org> 클러스터 사용 가이드'."""

    def test_the_names_follow_from_the_title(self):
        self.assertEqual(
            site.names("lab-cluster", "Lab cluster"),
            {"name": "lab-cluster", "title": "Lab cluster", "title_ko": "Lab 클러스터",
             "guide": "Lab 클러스터 사용 가이드"},
        )  # fmt: skip
        self.assertEqual(site.names("", "Big cluster")["name"], "big-cluster")
        self.assertEqual(site.names(), {})

    def test_a_name_off_the_scheme_is_refused(self):
        for name, title in (
            ("lab-cluster", "Lab GPU cluster"),
            ("lab-cluster", "Lab"),
            ("lab", "Lab cluster"),
            ("big-cluster", "Lab cluster"),
            ("lab-cluster", ""),
        ):
            with self.subTest(title=title), self.assertRaises(ValueError):
                site.names(name, title)


if __name__ == "__main__":
    unittest.main()
