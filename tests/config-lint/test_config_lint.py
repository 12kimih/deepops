"""config_lint.py: each check, and --fix."""

import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

spec = importlib.util.spec_from_file_location("config_lint", ROOT / "scripts" / "deepops" / "config_lint.py")
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)


def owned(**values):
    return {k: cl.settings.Owner([f"roles/r/defaults/main.yml#{k}"], v) for k, v in values.items()}


class Configs(unittest.TestCase):
    """A temporary config.example and site config, and fixed role defaults."""

    OWNERS = owned(x=1, y=[1, 2], z="a")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.example, self.site = base / "example", base / "site"
        for d in (self.example / "group_vars", self.site / "group_vars"):
            d.mkdir(parents=True)
        (self.site / "inventory").write_text("[g]\nh1\n")
        for patch in (
            mock.patch.multiple(cl, EXAMPLE=self.example, CONFIG=self.site),
            mock.patch.object(cl.settings, "owners", return_value=self.OWNERS),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, example=None, site=None):
        if example is not None:
            (self.example / "group_vars/all.yml").write_text(example)
        if site is not None:
            (self.site / "group_vars/all.yml").write_text(site)


class Commented(Configs):
    def test_defaults_and_examples_pass(self):
        self.write("#x: 1\n#y:\n#  - 1\n#  - 2\n#z: b  # example\n#free: 3  # example\n")
        self.assertEqual(cl.check_commented(), [])

    def test_a_stale_default_is_reported_and_fixed(self):
        self.write("# What x is.\n#x: 2\n#y: [1]\n")
        found = cl.check_commented()
        self.assertEqual(len(found), 2, found)
        self.assertIn("shows 2, its default", found[0])
        fix = cl.Fixes()
        cl.check_commented(fix)
        fix.apply()
        self.assertEqual(
            (self.example / "group_vars/all.yml").read_text(), "# What x is.\n#x: 1\n#y:\n#- 1\n#- 2\n"
        )
        self.assertEqual(cl.check_commented(), [])

    def test_an_unmarked_value_without_a_default_and_a_marked_default(self):
        found = (self.write("#free: 3\n#x: 1  # example\n"), cl.check_commented())[1]
        self.assertEqual(len(found), 2, found)
        self.assertIn("mark it # example", found[0])
        self.assertIn("drop the mark", found[1])


class Broadcast(Configs):
    def test_a_channel_wide_mention_is_reported_and_a_comment_is_not(self):
        self.write("x: '<!here> look'\n", "# not <!channel>\nx: \"<!channel>\"\nz: '<!subteam^S1>'\n")
        found = cl.check_broadcast()
        self.assertEqual(len(found), 2, found)
        self.assertIn("config.example/group_vars/all.yml:1: a value mentions a whole channel", found[0])
        self.assertEqual(found[1], "broadcast: config/group_vars/all.yml:2", "the site's only by where")

    def test_the_administrators_group_passes(self):
        self.write("x: '<!subteam^S1>'\n", "x: 1\n")
        self.assertEqual(cl.check_broadcast(), [])


class Machines(Configs):
    def test_a_list_made_from_a_group_itself_is_reported(self):
        """2026-12-16: a banner's links read each login's address, and the image being built
        is a host of the logins' group without one: the build stopped near its end."""
        loop = "x: >-\n  {%- for h in GROUP -%}{{ h }}{%- endfor -%}\n"
        self.write("x: 1\n", loop.replace("GROUP", "groups['slurm-login']"))
        self.assertEqual(cl.check_machines(), ["machines: config/group_vars/all.yml:2"])
        self.write("x: 1\n", loop.replace("GROUP", "groups | machines('slurm-login')"))
        self.assertEqual(cl.check_machines(), [])

    def test_a_membership_test_passes(self):
        self.write("x: \"{{ inventory_hostname in groups['slurm-login'] }}\"\n", "x: 1\n")
        self.assertEqual(cl.check_machines(), [])


class ClusterNames(Configs):
    """Every cluster goes by one scheme of names."""

    def test_a_title_off_the_scheme_is_reported(self):
        self.write("x: 1\n", "y: 1\ncluster_info: {name: lab-cluster, title: Lab GPU cluster}\n")
        self.assertEqual(cl.check_cluster_names(), ["cluster-names: config/group_vars/all.yml:2"])
        self.write("x: 1\n", "cluster_info: {name: lab-cluster, title: Lab cluster}\n")
        self.assertEqual(cl.check_cluster_names(), [])


class Order(Configs):
    """The partitions of one cluster took `urgent,high,low` where sq, qos and every message
    said low first: a site's lists were its own to order (2026-12-28)."""

    ACCOUNTING = (
        "qos:\n  low: {}\n  high: {priority: 20, preempt: [low]}\naccounts:\n  a: {qos: [low, high]}\n"
    )

    def order(self, accounting=ACCOUNTING, site="x: 1\n"):
        (self.site / "files/slurm").mkdir(parents=True, exist_ok=True)
        (self.site / "files/slurm/accounting.yml").write_text(accounting)
        self.write("x: 1\n", site)
        return cl.check_order()

    def test_lists_that_ascend_pass(self):
        self.assertEqual(self.order(site="p:\n  - {PartitionName: g, AllowQos: 'low,high'}\n"), [])
        self.assertEqual(self.order(site="p:\n  - {PartitionName: g, AllowQos: ALL, qos: other}\n"), [])

    def test_every_list_is_held_to_it(self):
        site = "p:\n  - PartitionName: g\n    AllowQos: high,low\n  - PartitionName: h\n    DenyQos: [high, low]\n"
        self.assertEqual(self.order(site=site), [f"order: config/group_vars/all.yml:{n}" for n in (3, 5)])
        spec = self.ACCOUNTING.replace("[low, high]", "[high, low]")
        self.assertEqual(self.order(spec), ["order: config/files/slurm/accounting.yml:5"])
        spec = "qos:\n  high: {priority: 20}\n  low: {}\naccounts: {}\n"
        self.assertEqual(
            self.order(spec), ["order: config/files/slurm/accounting.yml:2"], "the file's own order"
        )

    def test_a_person_s_list_is_too(self):
        (self.site / "people.yml").write_text("people:\n  carol: {accounts: {a: {qos: [high, low]}}}\n")
        self.assertEqual(self.order(), ["order: config/people.yml:2"])

    def test_a_partition_s_own_qos_stands_after_those_jobs_run_on(self):
        spec = self.ACCOUNTING.replace("accounts:", "  gpu: {}\naccounts:")
        site = "p:\n  - PartitionName: g\n    QOS: gpu\n"
        self.assertEqual(self.order(spec, site), [])

    def test_qos_of_one_priority_stand_as_the_file_lists_them(self):
        spec = "qos:\n  low: {}\n  high_t2: {priority: 9}\n  high_t1: {priority: 9}\naccounts: {}\n"
        self.assertEqual(self.order(spec, "AllowQos: low,high_t2,high_t1\n"), [])
        self.assertEqual(
            self.order(spec, "AllowQos: low,high_t1,high_t2\n"), ["order: config/group_vars/all.yml:1"]
        )

    def test_one_way_of_counting_a_person_s_cpus(self):
        """The middle QoS of three counted CPUs, its neighbours the license of CPU-only jobs."""
        spec = (
            "qos:\n  low:\n    max_tres_per_user: {license/cpu: 8}\n"
            "  medium:\n    priority: 9\n    max_tres_per_user: {cpu: 4}\naccounts: {}\n"
        )
        marked = "slurm_job_submit_policy:\n  cpu_job_license: cpu\n"
        self.order(spec, marked)
        self.assertEqual(cl.check_cpu_caps(), ["cpu-caps: config/files/slurm/accounting.yml:4"])
        self.order(spec.replace("{cpu: 4}", "{license/cpu: 4}"), marked)
        self.assertEqual(cl.check_cpu_caps(), [])
        self.order(spec, 'slurm_job_submit_policy:\n  cpu_job_license: ""\n')
        self.assertEqual(cl.check_cpu_caps(), [], "no license marks them: cpu is the one way")

    def test_the_lines_people_copy_name_no_qos_that_is_gone(self):
        """2026-12-31: with one high for every team, the job examples still told of high_* of
        each team's: they are data, so no test of the code and no page's check read them."""
        (self.site / "files/slurm/examples").mkdir(parents=True)
        (self.site / "files/slurm/accounting.yml").write_text(
            "accounts: {}\nqos: {low: {}, mid: {}, high: {}}\n"
        )
        self.write(site="slurm_job_submit_policy: {renamed_qos: {high_a: {qos: high}, mid: {qos: high}}}\n")
        (self.site / "files/slurm/examples/1.sbatch").write_text(
            "#SBATCH --qos=low   # your team's high_* starts sooner\n#SBATCH --qos=high_a\n"
            "srun --qos=<name> x\nsbatch --qos high,mid a.sh  # sq shows gpu_*\nsbatch --qos=high,low a.sh\n"
        )
        at = "qos-names: config/files/slurm/examples/1.sbatch"
        self.assertEqual(cl.check_qos_names(), [f"{at}:1", f"{at}:2", f"{at}:4"])


class ChannelIds(Configs):
    """A channel taken by #name stops working the day it is renamed: a warning, never a
    failure, so a site moves to the IDs when it can."""

    def test_a_channel_by_purpose_wants_its_id_beside_its_name(self):
        self.write("x: 1\n", "y: 1\nslack_channels: {status: '#s', admin: '#a'}\n")
        self.assertEqual(cl.check_channel_ids(), ["channel-ids: config/group_vars/all.yml:2"])
        self.write(
            "x: 1\n",
            "slack_channels: {status: '#s', admin: '#a'}\nslack_channel_ids: {status: C01, admin: C02}\n",
        )
        self.assertEqual(cl.check_channel_ids(), [])

    def test_a_name_is_warned_of_and_an_id_or_a_comment_is_not(self):
        self.write("#slack_alert_channel: '#alerts'\n", 'slack_alert_channel: "#ops-alerts"\n')
        found = cl.check_channel_ids()
        self.assertEqual(found, ["channel-ids: config/group_vars/all.yml:1"], "the site's only by where")
        self.write("x: 1\n", "slack_alert_channel: C0123ABCD\n")
        self.assertEqual(cl.check_channel_ids(), [])

    def test_a_warning_never_fails_the_run(self):
        self.write("x: 1\n", "slack_alert_channel: '#ops-alerts'\n")
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cl.run(["channel-ids"], None), 0)
        self.assertIn("warning: channel-ids: config/group_vars/all.yml:1", err.getvalue())
        self.assertIn("channel-ids", cl.ADVISORY)


class Retired(Configs):
    def test_a_config_setting_a_retired_name_is_reported(self):
        self.write("#x: 1\n#old_example: 1\n", "x: 2\nold_site: 3\n")
        with mock.patch.object(cl, "retired", return_value={"old_site": "x", "old_example": "x"}):
            found = cl.check_retired()
        self.assertEqual(found, ["retired: config/group_vars/all.yml:2: old_site is retired: set x instead"])

    def test_a_config_setting_deepops_layer_is_reported(self):
        self.write("#x: 1\n", "x: 2\nthing_defaults: {a: 1}\nlone_defaults: 1\n")
        owners = {"thing": None, "thing_defaults": None, "lone_defaults": None}
        with mock.patch.object(cl.settings, "owners", return_value=owners):
            found = cl.check_layers()
        self.assertEqual(
            found,
            [
                "layers: config/group_vars/all.yml:2: thing_defaults is deepops' layer, which this"
                " would replace whole: set thing, which goes over it"
            ],
        )


class MappingKeys(Configs):
    def test_a_key_the_mapping_lacks_is_reported(self):
        self.write(
            "#x: 1\n",
            "info: {name: c}\n"
            'links: ["{{ info.name }}", "{{ info.dashboard_url }}", "{{ inventory_dir ~ \'/people.yml\' }}"]\n',
        )
        with mock.patch.object(cl, "tracked", return_value=[]):  # no role defaults: the site's mapping
            keys = cl.mapping_keys([tree for _, tree, _ in cl.configs()])
        self.assertEqual(keys, {})  # only a mapping some role defaults counts
        with mock.patch.object(cl, "mapping_keys", return_value={"info": {"name"}}):
            found = cl.check_mapping_keys()
        # A private config is named by place only (found(): its values stay private).
        self.assertEqual(found, ["mapping-keys: config/group_vars/all.yml:2"])


class Inventory(unittest.TestCase):
    TEXT = (
        "[all]\nm ansible_host=10.0.0.1\nn1\n# n9 commented\n"
        "[kube_node]\n#n2\n[k8s_cluster:children]\nkube_node\n"
        "[slurm-node]\nn1\n[slurm-cluster:children]\nslurm-node\nslurm-master\n"
        "[slurm-master]\nm\n[all:vars]\nansible_user=x\n"
    )

    def test_hosts_through_child_groups_and_never_a_vars_line(self):
        self.assertEqual(cl.group_hosts(self.TEXT, "slurm-cluster"), {"m", "n1"})
        self.assertEqual(cl.group_hosts(self.TEXT, "k8s_cluster"), set())
        self.assertEqual(cl.group_hosts(self.TEXT, "all"), {"m", "n1"})
        self.assertEqual(cl.group_hosts(self.TEXT, "absent"), set())


class IdleVars(Configs):
    def test_vars_of_a_group_without_hosts_or_of_an_unknown_host_are_dead(self):
        (self.site / "inventory").write_text(Inventory.TEXT)
        for rel in (
            "group_vars/k8s_cluster.yml",
            "group_vars/slurm-node.yml",
            "host_vars/m",
            "host_vars/old",
        ):
            (self.site / rel).parent.mkdir(exist_ok=True)
            (self.site / rel).write_text("a_setting: 1\n")
        (self.site / "group_vars/kube_node").mkdir()
        (self.site / "group_vars/kube_node/x.yml").write_text("a_setting: 1\n")
        self.write(site="a_setting: 1\n")
        tree = [t for label, t, _ in cl.configs() if label == "config"][0]
        self.assertEqual(
            cl.idle_vars(tree),
            {
                "group_vars/k8s_cluster.yml": "group k8s_cluster has no hosts in the inventory",
                "group_vars/kube_node/x.yml": "group kube_node has no hosts in the inventory",
                "host_vars/old": "host old is not in the inventory",
            },
        )

    def test_the_files_are_those_ansible_reads_for_their_host_or_group(self):
        """A host named with dots kept only its first part (gpu1.example), so its vars
        read as a stranger's; a note or a backup in a group's directory is no one's vars."""
        (self.site / "inventory").write_text("[all]\ngpu1.example.org\n")
        for rel in ("host_vars/gpu1.example.org", "host_vars/gpu1.example.org.yml~",
                    "group_vars/kube_node/README.md", "group_vars/kube_node/x.yml~"):  # fmt: skip
            (self.site / rel).parent.mkdir(exist_ok=True)
            (self.site / rel).write_text("a_setting: 1\n")
        self.write(site="a_setting: 1\n")
        tree = [t for label, t, _ in cl.configs() if label == "config"][0]
        self.assertEqual(cl.idle_vars(tree), {})

    def test_a_host_pattern_holds_the_hosts_ansible_makes_of_it(self):
        """node[01:03] is node01 to node03 (Ansible's INI host ranges), not one host."""
        (self.site / "inventory").write_text("[slurm-node]\nnode[01:03]\n")
        (self.site / "host_vars").mkdir(exist_ok=True)
        for name in ("node02", "node04"):
            (self.site / "host_vars" / f"{name}.yml").write_text("a_setting: 1\n")
        self.write(site="a_setting: 1\n")
        tree = [t for label, t, _ in cl.configs() if label == "config"][0]
        self.assertEqual(cl.idle_vars(tree), {"host_vars/node04.yml": "host node04 is not in the inventory"})

    def test_the_copy_a_clone_starts_from_is_no_site(self):
        """scripts/setup.sh copies config.example to config/: every group in it was dead and
        every comment a copy, so the check of a new clone failed before a line was written."""
        example = (cl.EXAMPLE / "inventory").read_text() if (cl.EXAMPLE / "inventory").exists() else "#node\n"
        (cl.EXAMPLE / "inventory").write_text(example)
        self.write(site="a_setting: 1\n")
        (self.site / "inventory").write_text(example)
        self.assertEqual([label for label, _, _ in cl.configs()], ["config.example"])
        (self.site / "inventory").write_text(example + "[slurm-node]\nn1\n")
        self.assertEqual([label for label, _, _ in cl.configs()], ["config.example", "config"])

    def test_another_config_is_no_reader(self):
        self.assertEqual(cl.config_of("config.example/group_vars/all.yml"), "config.example")
        self.assertEqual(cl.config_of(f"{cl.EXAMPLE}/inventory"), "config.example")
        self.assertEqual(cl.config_of("config/group_vars/all.yml"), "config")
        self.assertIsNone(cl.config_of("roles/r/defaults/main.yml"))


class Removals(Configs):
    def test_only_explicit_removal_components_may_be_named(self):
        self.write(
            "#deepops_component_removals: [ghost]\n", "deepops_component_removals: [drv, plain, ghost]\n"
        )
        registry = (
            "deepops_component_registry:\n  drv: {rules: [], removal: explicit}\n  plain: {rules: []}\n"
        )
        (Path(self.tmp.name) / "registry.yml").write_text(registry)
        with mock.patch.object(cl, "REGISTRY_FILE", Path(self.tmp.name) / "registry.yml"):
            found = cl.check_removals()
        self.assertEqual(found, [
            "removals: config/group_vars/all.yml:1: plain is not a component with removal: explicit",
            "removals: config/group_vars/all.yml:1: ghost is not a component with removal: explicit",
        ])  # fmt: skip


class Switches(Configs):
    """2026-12-16: the quota switch stood on the one host that sets the quotas, and every
    other host, asking where the quotas are, read its own switch: off."""

    OWNERS = owned(app_on=False)
    REGISTRY = (
        "deepops_component_registry:\n"
        "  app: {rules: [{switch: '{{ app_on }}', group: app-server}]}\n"
        "  own: {rules: [{switch: '{{ app_on }}', group: app-server}]}\n"
    )

    def check(self, asked, **files):
        (self.site / "inventory").write_text(
            "[slurm-cluster]\nnode01\nnode02\nnode03\n[app-server]\nnode03\n[server-cluster]\nbox\n"
        )
        for d in ("group_vars", "host_vars"):
            (self.site / d).mkdir(exist_ok=True)
            for f in (self.site / d).iterdir():
                f.unlink()
        for rel, text in files.items():
            (self.site / (rel.replace("__", "/").replace("_cluster", "-cluster") + ".yml")).write_text(text)
        (Path(self.tmp.name) / "registry.yml").write_text(self.REGISTRY)
        with (
            mock.patch.object(cl, "REGISTRY_FILE", Path(self.tmp.name) / "registry.yml"),
            mock.patch.object(cl, "asked_components", return_value=set(asked)),
        ):
            return cl.check_switches()

    def test_a_switch_on_one_host_that_others_ask_about_is_reported(self):
        (found,) = self.check(["app"], host_vars__node03="app_on: true\n")
        self.assertIn("(app on app-server) differs on node03", found)

    def test_the_clusters_switch_passes_whatever_another_kind_of_cluster_has(self):
        self.assertEqual(self.check(["app"], group_vars__slurm_cluster="app_on: true\n"), [])

    def test_a_component_no_other_host_asks_about_is_free(self):
        self.assertEqual(self.check([], host_vars__node03="app_on: true\n"), [])

    def test_what_the_roles_ask_about_is_found(self):
        self.assertLessEqual({"disk_quota", "prometheus", "node_exporter"}, cl.asked_components())


class Homes(Configs):
    OWNERS = owned(directory_service="none", people_manage_accounts=False)

    def test_a_directory_needs_a_host_that_makes_the_homes(self):
        """2026-12-16: the accounts moved to a directory and no host made the homes: the
        next person added to the roster would have had none."""
        self.write("{}\n", "directory_service: ldap\n")
        (found,) = cl.check_homes()
        self.assertIn("accounts come from ldap, but no host makes the homes", found)
        self.write(site="directory_service: ldap\npeople_manage_accounts: true\n")
        self.assertEqual(cl.check_homes(), [])

    def test_no_directory_needs_none(self):
        self.write("{}\n", "{}\n")
        self.assertEqual(cl.check_homes(), [])


class Redundant(Configs):
    def test_a_restated_default_is_reported_and_fixed(self):
        self.write("x: 1\nz: b\n", "# site: kept on purpose\nx: 1\ny: [1, 2]\nz: b\n")
        found = cl.check_redundant()
        self.assertEqual(found[0], "redundant: config.example/group_vars/all.yml:1: x: equals what it would be "
                                   "without it; comment it out")  # fmt: skip
        self.assertEqual(found[1:], ["redundant: config/group_vars/all.yml:3: equals what it would be without "
                                     "it; delete it, or say why in # site:"])  # fmt: skip
        fix = cl.Fixes()
        cl.check_redundant(fix)
        fix.apply()
        self.assertEqual((self.example / "group_vars/all.yml").read_text(), "#x: 1\nz: b\n")
        self.assertEqual(
            (self.site / "group_vars/all.yml").read_text(), "# site: kept on purpose\nx: 1\nz: b\n"
        )
        self.assertEqual(cl.check_redundant(), [])

    def test_under_the_commit_hook_the_site_is_read_as_committed_and_never_fixed(self):
        # pre-commit stashes this repository's unstaged edits, never the site's: a
        # half-done site edit must not fail another commit, nor a committed shadow hide.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(self.site)]
        self.write("", "x: 2\n")
        subprocess.run(git[:-2] + ["init", "-q", str(self.site)], check=True, env=env)
        subprocess.run(git + ["add", "-A"], check=True, env=env)
        subprocess.run(git + ["commit", "-qm", "c"], check=True, env=env)
        self.write(site="x: 1\n")
        (self.site / "group_vars/all").mkdir()
        by_hand = {k: v for k, v in os.environ.items() if k != "PRE_COMMIT"}
        with mock.patch.dict(os.environ, by_hand, clear=True):
            self.assertTrue(cl.check_redundant())
            self.assertTrue(cl.check_shadow())
        with mock.patch.dict(os.environ, {"PRE_COMMIT": "1"}):
            self.assertEqual(cl.check_redundant(), [])
            self.assertEqual(cl.check_shadow(), [])
            fix = cl.Fixes()
            cl.check_redundant(fix)
            self.assertEqual(fix.edits, {})


class Copies(Configs):
    def test_a_copy_is_reported_and_deleted_but_the_inventory_and_its_variables_stay(self):
        for base in (self.example, self.site):
            (base / "helm").mkdir()
            (base / "helm/values.yml").write_text("a: 1\n")
            (base / "group_vars/all.yml").write_text("#x: 1\n")
            (base / "inventory").write_text("[g]\nh1\n")
        (self.example / "helm/other.yml").write_text("b: 1\n")
        (self.site / "helm/other.yml").write_text("b: 2\n")
        (self.site / "env.sh").write_text("export A=1\n")
        self.assertEqual(cl.check_copies(), ["copies: config/helm/values.yml:1"])
        fix = cl.Fixes()
        cl.check_copies(fix)
        fix.apply()
        self.assertFalse((self.site / "helm/values.yml").exists())
        self.assertTrue((self.site / "group_vars/all.yml").exists())
        self.assertTrue((self.site / "inventory").exists())
        self.assertEqual(cl.check_copies(), [])

    def test_setup_starts_a_site_config_with_what_the_check_leaves(self):
        setup = (ROOT / "scripts/setup.sh").read_text()
        parts = re.search(r"for part in ([\w ]+?) ; do", setup).group(1).split()
        self.assertEqual(tuple(parts), cl.INVENTORY_DIR)

    def test_setup_hands_the_shells_proxy_to_what_it_runs_as_root(self):
        # It read a tracked file the documents said to edit, and sync.py leaves a clone
        # with an edited file where it is.
        setup = (ROOT / "scripts/setup.sh").read_text()
        block = re.search(r"^PROXY=\(\)$.*?^as_sudo\(\) \{$.*?^\}$", setup, re.M | re.S).group(0)
        for env, said in (
            ({"https_proxy": "http://p:1"}, "-H env https_proxy=http://p:1 apt x y"),
            ({}, "apt x y"),
        ):
            with self.subTest(env=env):
                out = subprocess.run(
                    ["bash", "-euc", f"sudo() {{ echo \"$*\"; }}\n{block}\nas_sudo apt 'x y'"],
                    capture_output=True, text=True, check=True, timeout=bounds.CHILD,
                    env={"PATH": os.environ["PATH"], **env},
                ).stdout.strip()  # fmt: skip
                self.assertEqual(out, said)

    def test_setup_makes_the_password_file_ansible_needs_only_for_a_config_it_makes(self):
        """ansible.cfg names config/.vault-pass and Ansible starts nothing without it: the
        README's first command failed on every new machine. The config's own git ignores it
        (one `git add -A` as the documents say committed it); a config that came from
        somewhere is vaulted with a password of its own, so it is only told."""
        setup = (ROOT / "scripts/setup.sh").read_text()
        block = re.search(r"^if grep -i deepops README\.md.*?^fi$", setup, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"

            def run():
                return subprocess.run(
                    ["bash", "-euc", block], cwd=ROOT, capture_output=True, text=True, check=True,
                    env={**os.environ, "CONFIG_DIR": str(config), "ROOT_DIR": str(ROOT)}, timeout=bounds.CHILD,
                )  # fmt: skip

            run()
            password = config / ".vault-pass"
            self.assertGreaterEqual(len(password.read_text().strip()), 40)
            self.assertEqual(password.stat().st_mode & 0o777, 0o600)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q", str(config)], check=True, env=env)
            subprocess.run(["git", "add", "-A"], cwd=config, check=True, env=env)
            listed = [path.name for path in cl.tracked(root=config)]
            self.assertIn("inventory", listed)
            self.assertNotIn(".vault-pass", listed)
            before = password.read_text()
            self.assertNotIn("WARNING", run().stderr)
            self.assertEqual(password.read_text(), before)
            password.unlink()
            self.assertIn(".vault-pass is missing", run().stderr)
            self.assertFalse(password.exists())

    def test_a_tool_reads_the_site_file_else_config_example(self):
        with tempfile.TemporaryDirectory() as site:
            (Path(site) / "helm").mkdir()
            (Path(site) / "helm/mine.yml").write_text("a: 1\n")
            script = "source scripts/common.sh >/dev/null; deepops_config_file helm/mine.yml; deepops_config_file helm/metallb.yml"
            out = subprocess.run(
                ["bash", "-c", script],
                cwd=ROOT,
                env={**os.environ, "DEEPOPS_CONFIG_DIR": site, "DEEPOPS_VERSION": "test"},
                capture_output=True,
                text=True,
                check=True,
                timeout=bounds.CHILD,
            ).stdout.splitlines()
        self.assertEqual(out, [f"{site}/helm/mine.yml", f"{ROOT}/config.example/helm/metallb.yml"])


# This repository itself is checked by scripts/check.sh's config_lint step, every check.


class DocVars(unittest.TestCase):
    """A page naming a renamed variable sends the reader to a setting nothing reads
    (AGENTS.md once said nvidia_driver_ubuntu_use_open_kernel_modules: false)."""

    def problems(self, text):
        with tempfile.TemporaryDirectory() as d:
            doc = Path(d) / "page.md"
            doc.write_text(text)
            with (
                mock.patch.object(cl, "ROOT", Path(d)),
                mock.patch.object(cl, "CONFIG", Path(d) / "no-site"),
                mock.patch.object(cl, "tracked", return_value=[doc]),
                mock.patch.object(cl, "read_words", return_value={"slurm_install_nhc"}),
            ):
                return cl.check_doc_vars()

    def test_a_setting_and_a_table_name_are_checked(self):
        found = self.problems(
            "set `old_flag_name: false` here\n| `gone_setting` | yes |\n| `slurm_install_nhc` | `x_y: 1` |\n"
        )
        self.assertEqual(
            found,
            [
                "doc-vars: page.md:1: nothing reads old_flag_name",
                "doc-vars: page.md:2: nothing reads gone_setting",
            ],
        )

    def test_read_settings_and_prose_words_pass(self):
        self.assertEqual(self.problems("set `slurm_install_nhc: true`; the `no_wdelay` option\n"), [])


class DocAnchors(unittest.TestCase):
    """A section link must name a heading the page has: a renamed heading left a table
    of contents (and the site guides' links to the usage policy) pointing nowhere."""

    def test_github_slugs(self):
        text = (
            "# Firewall\n## Host firewall (roles/egress_policy)\n## `sq` and **qos**\n"
            "## 7. AI 사용 규정 (필독)\n## Notes\n## Notes\n```\n## not a heading\n```\n"
            '<a id="custom"></a>\n'
        )
        self.assertEqual(
            cl.slugs(text),
            {"firewall", "host-firewall-rolesegress_policy", "sq-and-qos", "7-ai-사용-규정-필독", "notes",
             "notes-1", "custom"},
        )  # fmt: skip

    def test_links_are_checked_on_the_page_and_across_pages(self):
        pages = [
            ("docs/a.md", "# A\n[ok](#a) [bad](#gone) [there](b.md#b-part) [no](b.md#nope)\n", None),
            ("docs/b.md", "# B part\n```\n[in code](#ignored)\n```\n[web](https://x.org/p#q)\n", None),
        ]
        with mock.patch.object(cl, "documents", return_value=pages):
            self.assertEqual(
                cl.check_doc_anchors(),
                [
                    "doc-anchors: docs/a.md:2: docs/a.md has no section #gone",
                    "doc-anchors: docs/a.md:2: docs/b.md has no section #nope",
                ],
            )


class DocRepeats(unittest.TestCase):
    """A section pasted in twice, the copies already disagreeing."""

    def test_a_run_of_text_seen_before_is_found(self):
        block = "".join(f"line {i}\n" for i in range(cl.DOC_REPEAT))
        self.assertEqual(cl.repeats("# T\n" + block + "middle\n" + block), (cl.DOC_REPEAT + 3, 2))

    def test_code_blocks_and_short_repeats_pass(self):
        code = "```\n" + "".join(f"out {i}\n" for i in range(cl.DOC_REPEAT)) + "```\n"
        short = "".join(f"line {i}\n" for i in range(cl.DOC_REPEAT - 1))
        self.assertIsNone(cl.repeats(code + "text\n" + code + short + "x\n" + short))


class CodeComments(unittest.TestCase):
    """2026-11-27: a comment named a script that never existed; only the
    *.md pages were checked."""

    def test_comments_and_docstrings_are_read_and_code_is_not(self):
        text = '"""Mod: roles/a/x.py."""\nX = "roles/not/a/comment"  # see plugins/b.py\ndef f():\n    """roles/c"""\n'
        self.assertEqual(
            {n: t.strip() for n, t in cl.comment_lines("m.py", text).items()},
            {1: "Mod: roles/a/x.py.", 2: "# see plugins/b.py", 4: "roles/c"},
        )
        self.assertEqual(
            cl.comment_lines("t.yml", "k: roles/v  # roles/w\n# roles/z\n"), {1: " roles/w", 2: " roles/z"}
        )

    def test_a_file_named_by_its_place_in_a_role_must_be_there(self):
        """Three comments named a tasks file by the name it had before (2026-12-28)."""
        known = {"roles/a/tasks/main.yml", "roles/a/tasks/new.yml", "roles/b/vars/main.yml"}
        ends = {"a/tasks/main.yml", "tasks/main.yml", "tasks/new.yml", "vars/main.yml", "main.yml"}

        def gone(line, own=True):
            return list(cl.gone_in_role(line, known, ends, own))

        self.assertEqual(gone("(tasks/old.yml), 0 while there is none"), ["tasks/old.yml"])
        self.assertEqual(gone("(tasks/new.yml), 0 while there is none"), [])
        self.assertEqual(gone("the component's vars/main.yml"), [])  # another role's
        self.assertEqual(gone("roles/a vars/main.yml"), ["roles/a/vars/main.yml"])
        self.assertEqual(gone("`roles/a` `tasks/new.yml`"), [])
        self.assertEqual(gone("tasks/old.yml", own=False), [])  # no role's text: whose, it does not say
        for other in ("tasks/*.yml", "tasks/<name>.yml", "/etc/files/x.conf", "templates/NAME.j2"):
            self.assertEqual(gone(other), [], other)

    def test_placeholders_stand_for_any_path(self):
        for path in ("roles/ROLE/defaults/main.yml", "tests/x/test_y.py", "roles/ROLE-x"):
            self.assertTrue(cl.placeholder(path), path)
        self.assertFalse(cl.placeholder("roles/slurm/tasks/main.yml"))

    def test_the_repository_names_only_what_it_has(self):
        self.assertEqual([p for p in cl.check_doc_paths() if "config/" not in p], [])


class SiteDocs(Configs):
    """The site's own guides hand out deepops' playbooks: a page there kept sending
    admins to playbooks deepops had removed, since only deepops' pages were checked."""

    def page(self, text):
        (self.site / "docs").mkdir()
        (self.site / "docs" / "own.md").write_text("x\n")
        (self.site / "admin-docs").mkdir()
        (self.site / "admin-docs" / "page.md").write_text(text)

    def test_a_gone_path_is_reported_by_position_only(self):
        self.page(
            "run playbooks/utilities/no-such-playbook.yml\nsee docs/own.md and playbooks/utilities/power.yml\n"
        )
        self.assertEqual(cl.check_doc_paths(), ["doc-paths: config/admin-docs/page.md:1"])

    def test_a_korean_particle_against_a_path_is_not_part_of_it(self):
        self.page("scripts/check.sh가 둘 다 합니다\nplaybooks/utilities/power.yml처럼 씁니다\n")
        self.assertEqual(cl.check_doc_paths(), [])

    def test_a_limit_to_a_site_host_passes_and_an_unknown_name_does_not(self):
        (self.example / "inventory").write_text((ROOT / "config.example" / "inventory").read_text())
        self.page(
            "`ansible-playbook -l h1 playbooks/utilities/stale-files.yml`\n"
            "`ansible-playbook -l nosuchhost playbooks/utilities/stale-files.yml`\n"
        )
        self.assertEqual(cl.check_doc_limits(), ["doc-limits: config/admin-docs/page.md:2"])

    def test_a_gpu_tool_over_ssh_needs_a_transient_unit(self):
        # Six such commands in one site guide printed "No devices were found".
        self.page(
            'ansible gpu1 -b -m shell -a "nvidia-smi -L"\n'
            'ansible gpu1 -b -a "systemd-run --wait --pipe --collect --quiet -- nvidia-smi -L"\n'
            'ansible gpu1 -b -m shell -a "dcgmi diag -r 1"\n'
            "ssh gpu1 nvidia-smi\n"
            "test with `srun --gpus=1 nvidia-smi`, never with bare SSH `nvidia-smi`\n"
        )
        self.assertEqual(
            cl.check_doc_gpu(),
            ["doc-gpu: config/admin-docs/page.md:1", "doc-gpu: config/admin-docs/page.md:4"],
        )


class Shadow(unittest.TestCase):
    """Ansible 2.22 checked: all/ beside all.yml, all.yml beside all.yaml, and
    host_vars/h/ beside h.yml each load only one of the two, silently."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.example, self.site = base / "example", base / "site"
        for d in (self.example / "group_vars", self.site / "group_vars", self.site / "host_vars"):
            d.mkdir(parents=True)
        patch = mock.patch.multiple(cl, EXAMPLE=self.example, CONFIG=self.site)
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_place_each_is_clean(self):
        (self.site / "group_vars/all.yml").write_text("a: 1\n")
        (self.site / "group_vars/slurm").mkdir()
        (self.site / "host_vars/gpu1.yml").write_text("b: 1\n")
        self.assertEqual(cl.check_shadow(), [])

    def test_two_places_are_reported(self):
        (self.site / "group_vars/all.yml").write_text("a: 1\n")
        (self.site / "group_vars/all").mkdir()
        (self.example / "group_vars/k8s.yml").write_text("")
        (self.example / "group_vars/k8s.yaml").write_text("")
        (self.site / "host_vars/gpu1").mkdir()
        (self.site / "host_vars/gpu1.yml").write_text("")
        found = cl.check_shadow()
        self.assertEqual(len(found), 3, found)
        self.assertTrue(any("config/group_vars: all/, all.yml" in f for f in found), found)
        self.assertTrue(any("config.example/group_vars: k8s.yaml, k8s.yml" in f for f in found), found)


class Vaulted(unittest.TestCase):
    """A vars file encrypted whole has no names settings.py can read without the vault
    password: a change there moved no component digest, and deploy.py left it undeployed."""

    setUp = Shadow.setUp

    def test_a_file_vaulted_whole_is_reported_and_a_value_vaulted_inline_is_not(self):
        (self.site / "group_vars/all.yml").write_text("a: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3132\n")
        self.assertEqual(cl.check_vaulted(), [])
        (self.site / "host_vars/gpu1.yml").write_text("$ANSIBLE_VAULT;1.1;AES256\n3132\n")
        self.assertEqual(cl.check_vaulted(), ["vaulted: config/host_vars/gpu1.yml:1"])


class Reach(Configs):
    """2026-12-14: a site set login_private_dirs_admins to people_admins, which only
    people_defaults defines and no role of the login-private-dirs play loaded: the deploy
    stopped there on an undefined variable."""

    OWNERS = {
        "admins": cl.settings.Owner(["roles/reader/defaults/main.yml"], []),
        "people_admins": cl.settings.Owner(["roles/people_defaults/defaults/main.yml"], []),
        "plain": cl.settings.Owner(["roles/other/defaults/main.yml"], 1),
    }

    def check(self, closures, site):
        self.write(None, site)
        words = {"reader": {"admins"}, "other": {"plain"}}
        with (
            mock.patch.object(cl, "role_closures", return_value=closures),
            mock.patch.object(cl, "role_words", return_value=words),
        ):
            return cl.check_reach()

    def test_a_default_the_reading_role_does_not_load_is_reported(self):
        site = 'mine: "{{ people_admins }}"\nadmins: "{{ mine + [\'x\'] }}"\n'
        found = self.check({"reader": {"reader"}, "deploy_defaults": {"deploy_defaults"}}, site)
        # Through the site's own setting too; a private config is named by place only.
        self.assertEqual(found, ["reach: config/group_vars/all.yml:2"])

    def test_one_its_dependencies_or_every_play_loads_passes(self):
        site = 'admins: "{{ people_admins }}"\nplain: "{{ 2 }}"\n'
        for closures in (
            {"reader": {"reader", "people_defaults"}},
            {"reader": {"reader"}, "deploy_defaults": {"deploy_defaults", "people_defaults"}},
        ):
            with self.subTest(closures=closures):
                self.assertEqual(self.check(closures, site), [])

    def test_only_what_is_evaluated_counts_as_a_read(self):
        node = {"fail_msg": "set admins", "when": "admins | length > 0", "msg": "{{ plain }}"}
        self.assertEqual(cl.evaluated_words(node), {"admins", "length", "plain"})


class Usage(unittest.TestCase):
    def test_every_check_is_described_in_the_usage(self):
        """2026-12-14: the usage listed 14 of 21 checks; each is described by its name at
        the start of a line, so --help names every check that runs."""
        described = set(re.findall(r"(?m)^([a-z][a-z-]+)(?:\s|$)", cl.__doc__))
        self.assertEqual(sorted(set(cl.CHECKS) - described), [])


if __name__ == "__main__":
    unittest.main()
