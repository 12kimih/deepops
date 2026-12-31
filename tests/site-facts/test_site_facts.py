"""scripts/docs/site_facts.py: the docs' facts from code and config, and the public file
holding only what PUBLIC allows (the user docs site is published)."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("site_facts", ROOT / "scripts/docs/site_facts.py")
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)


# A site's bot token, vaulted as a site keeps it: the cluster tells people
# (cluster_person_notices) unless a test says otherwise.
VAULTED_TOKEN = "slack_bot_token: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3132\n"


def site(tmp, all_yml="", host_vars=None, token=True):
    config = Path(tmp) / "config"
    (config / "group_vars").mkdir(parents=True)
    (config / "host_vars").mkdir()
    (config / "group_vars" / "all.yml").write_text((VAULTED_TOKEN if token else "") + all_yml)
    for host, text in (host_vars or {}).items():
        (config / "host_vars" / host).write_text(text)
    return config


# The submit policy of a site that names none of its keys.
POLICY = sf.settings(None)["slurm_submit_policy"]


class Facts(unittest.TestCase):
    def test_every_cluster_command_has_its_korean_summary(self):
        """The user docs and the Slack channel guides list the commands in Korean."""
        with tempfile.TemporaryDirectory() as tmp:
            names = sf.settings(site(tmp)).get("cluster_tools_builtin")
        self.assertTrue(names)
        for name, c in sf.commands(names).items():
            self.assertTrue(c["summary_ko"], f"{name}: Command(summary_ko=...)")

    def test_the_bots_subcommands_in_order_with_their_korean_help(self):
        out = sf.bot({"cluster_bot_command": "/c"}, {"fail2ban"})
        self.assertEqual(out["command"], "/c")
        self.assertEqual(out["subcommands"][-1]["name"], "help")
        self.assertTrue(all(s["help"] for s in out["subcommands"]))

    def test_commands_come_from_their_one_definition(self):
        got = sf.commands(["sq"])["sq"]
        flags = [f for o in got["options"] for f in o["flags"]]
        self.assertTrue(got["summary"] and got["usage"].startswith("sq"))
        self.assertIn("-u", flags)

    def test_an_option_carries_this_clusters_default(self):
        def default(got, flag):
            return next(o["default"] for o in got["sq"]["options"] if flag in o["flags"])

        own = sf.commands(["sq"], {"sq": {"queue": "all", "users": False}})
        self.assertEqual((default(own, "--queue"), default(own, "--users")), ("all", False))
        self.assertEqual(default(sf.commands(["sq"]), "--queue"), "all", "the option's own")
        self.assertNotIn("default", next(o for o in own["sq"]["options"] if "-u" in o["flags"]))

    def test_the_site_overrides_a_default_and_templates_and_vaulted_values_stay_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, "cluster_user_stale_days: 30\nslack_admin_group: \"{{ x }}\"\nsecret: !vault |\n  abc\n"
                               "slurm_enable_shared_space: true\n",
                          {"node1": "disk_quota_filesystems: {/data: {block_hard: 1T}}\n"})  # fmt: skip
            every = sf.facts(config)
        self.assertEqual(every["policy"]["stale_days"], 30)
        self.assertEqual(every["policy"]["grace_days"], 3, "the role default where the site sets none")
        self.assertNotIn(
            "cancel_after_hours", every["policy"], "retired 2026-12-14: the cancel comes at idle_hours"
        )
        self.assertNotIn(
            "idle_notify", every["policy"], "retired: the owner of a job leaving its GPUs idle is told by DM"
        )
        self.assertEqual(
            (every["policy"]["shared_stale_days"], every["policy"]["shared_grace_days"]),
            (30, 3),
            "the shared data's cleanup, from the site's stale_days and the default grace",
        )
        self.assertEqual(every["policy"]["leave_grace_days"], 14, "a number of its own, not the stale days")
        self.assertIsNone(every["chat"]["admin_group"], "a template is Ansible's to resolve")
        self.assertEqual(
            every["quotas"]["hosts"], {"node1": {"filesystems": {"/data": {"block_hard": "1T"}}}}
        )


class RetiredCommands(unittest.TestCase):
    """What the docs name by the code: each report's title."""

    def test_each_reports_message_title_is_the_codes(self):
        """The docs name each status message as the code titles it, read
        from the one place it is built (cluster_tools.cards.status_title), never typed."""
        data = sf.public(sf.facts(None))
        self.assertEqual(set(data["report_titles"]), set(data["reports"]))
        self.assertEqual(data["report_titles"],
                         {"usage": "Daily GPU usage", "weekly": "Weekly GPU usage", "monthly": "Monthly GPU usage",
                          "disk": "Daily storage usage"})  # fmt: skip


class KeptPrivate(unittest.TestCase):
    def test_what_the_sites_own_rules_keep_private_is_never_published(self):
        """2026-12-14: the partitions table published names a site's sensitive-patterns
        refuse; the public data holds to the site's own rules, as its docs repository does."""
        data = {"partitions": [{"name": "secret-a100"}], "names": {"title": "Lab cluster"}, "paths": {}}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sf.kept_private(data, tmp), (data, []), "no rules: as it is")
            (Path(tmp) / "sensitive-patterns").write_text(
                "regex:\\bsecret-\\w+==>gpu\npublic:regex:(?i)\\blab\\b==>example\n"
            )
            out, problems = sf.kept_private(data, tmp)
            self.assertNotIn("partitions", out, "the site keeps its partitions to itself")
            self.assertEqual((out["names"], problems), (data["names"], []), "public: rules pass")
            (Path(tmp) / "sensitive-patterns").write_text("regex:(?i)\\blab\\b==>example\n")
            out, problems = sf.kept_private(data, tmp)
            self.assertEqual(len(problems), 1, problems)
            self.assertTrue(problems[0].startswith("names: site rule 1"), problems)
            self.assertNotIn("Lab cluster", problems[0], "never the value")


class SiteMatches(unittest.TestCase):
    """The docs site's site_url and the config's cluster_info.docs_url were never
    compared (2026-11-27): the banner, the bot and the agent rules send people to one.
    Nor its site_name and the cluster's names (2026-12-14)."""

    def check(self, site_url, docs_url, site_name="Lab 클러스터 사용 가이드", title="Lab cluster"):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, f"cluster_info: {{docs_url: '{docs_url}', title: '{title}'}}\n")
            docs = Path(tmp) / "docs-site"
            (docs / "data").mkdir(parents=True)
            (docs / "zensical.toml").write_text(
                f'[project]\nsite_url = "{site_url}"\nsite_name = "{site_name}"\n'
            )
            return sf.site_mismatches(docs / "data" / "site.json", config)

    def test_the_same_address_passes_a_trailing_slash_aside(self):
        self.assertEqual(self.check("https://docs.example/guide/", "https://docs.example/guide"), [])

    def test_another_address_is_named(self):
        self.assertIn(
            "is not cluster_info.docs_url",
            " ".join(self.check("https://docs.example/a/", "https://docs.example/b/")),
        )

    def test_an_unset_docs_url_is_not_compared(self):
        self.assertEqual(self.check("https://docs.example/a/", ""), [])

    def test_the_site_name_is_the_clusters_guide(self):
        found = self.check("https://docs.example/a/", "", site_name="Lab GPU 클러스터 사용 가이드")
        self.assertIn("'Lab 클러스터 사용 가이드'", " ".join(found))
        self.assertEqual(self.check("https://docs.example/a/", "", title=""), [], "a cluster without a title")


class Resolved(unittest.TestCase):
    def test_a_setting_renders_over_only_the_names_it_uses(self):
        raw = {"a": 2, "b": "{{ a * 3 }}", "c": ["{{ b }}", "x"], "d": {"k": "{{ b }}"},
               "host": "{{ ansible_hostname }}", "loop": "{{ loop }}", "secret": object(), "e": "{{ secret }}"}  # fmt: skip
        self.assertEqual(sf.resolved("b", raw), 6)
        self.assertEqual(sf.resolved("c", raw), [6, "x"])
        self.assertEqual(sf.resolved("d", raw), {"k": 6})
        for name in ("host", "loop", "secret", "e", "unset"):
            self.assertIsNone(sf.resolved(name, raw), name)


class Slurm(unittest.TestCase):
    def test_preemption_times_follow_killwait_from_the_sites_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text("ClusterName=c\nKillWait=45\nResumeTimeout=600\n")
            got = sf.slurm_values(config)
        self.assertEqual(
            got,
            {"kill_wait_seconds": 45, "preempt_grace_seconds": 45, "sigkill_after_seconds": 90,
             "resume_timeout_seconds": 600, "preempt_user_signal": False, "clusters": 0},
        )  # fmt: skip
        self.assertNotIn("resume_timeout_seconds", sf.PUBLIC["slurm"], "an admin timing")

    def test_the_slurm_clusters_counted_as_the_roles_group_them(self):
        """2026-12-22: a site of several Slurm clusters (each host's slurm_cluster_name, one
        slurmdbd) read as one: its pages said one cluster's partitions held every server.
        The count is public; the names, a site's hosts, are not."""
        inventory = "[slurm-master]\na\nb\n[slurm-node]\na\nb\nc\n[slurm-cluster:children]\nslurm-master\nslurm-node\n"
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, host_vars={"a": "slurm_cluster_name: a\n", "b": "slurm_cluster_name: b\n"})
            (config / "inventory").write_text(inventory)
            self.assertEqual([list(c) for c in sf.slurm_clusters(config)], [["a"], ["b"], ["c"]])
            self.assertEqual(sf.slurm_values(config)["clusters"], 3)
            for host in ("a", "b"):
                (config / "host_vars" / host).write_text("")
            self.assertEqual(sf.slurm_values(config)["clusters"], 1, "no names: one cluster")
        self.assertIn("clusters", sf.PUBLIC["slurm"])

    def test_what_the_facts_cannot_read_is_refused_never_said_as_off(self):
        """2026-12-26: an accounting file the site names and does not have read as a site
        without QoS or limits, and a switch that does not render as a component that is off."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/moved.yml"\n')
            with self.assertRaisesRegex(SystemExit, "moved.yml, which is no file"):
                sf.accounting_spec(config)
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            registry = {
                "grafana": {"rules": [{"group": "slurm-cluster", "switch": "{{ only_the_host_knows }}"}]}
            }
            with (
                mock.patch.object(sf, "_yaml", return_value={"deepops_component_registry": registry}),
                self.assertRaisesRegex(SystemExit, "does not render"),
            ):
                sf.components_on(config, {})

    def test_killwait_as_slurm_reads_it_and_a_qos_grace_of_its_own(self):
        """2026-12-09: "KillWait = 120" or a trailing comment lost the times, and a
        preempted QoS's own grace_time went unsaid."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n')
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text("ClusterName=c\nKillWait = 120  # s\n")
            (config / "files/accounting.yml").write_text(
                "qos:\n  low: {grace_time: 300}\n  high: {preempt: [low]}\n  mid: {preempt: [scav]}\n  scav: {}\n"
            )
            got = sf.slurm_values(config)
        self.assertEqual(
            (got["kill_wait_seconds"], got["preempt_grace_seconds"], got["sigkill_after_seconds"]),
            (120, 300, 420),
        )

    def test_preemption_by_partition_tier_takes_the_partitions_grace(self):
        """2026-12-14: under preempt/partition_prio the QoS's grace never applies; a
        cluster with none claimed a SIGKILL at twice KillWait."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text(
                "ClusterName=c\nKillWait=120\nPreemptType=preempt/partition_prio\n"
                "PartitionName=a Nodes=n1 PriorityTier=2\nPartitionName=b Nodes=n1 PriorityTier=1\n"
            )
            got = sf.slurm_values(config)
            self.assertEqual((got["preempt_grace_seconds"], got["sigkill_after_seconds"]), (0, 120))
            (config / "files/slurm/slurm.conf").write_text(
                "ClusterName=c\nKillWait=120\nPreemptType=preempt/partition_prio\n"
                "PartitionName=b Nodes=n1 PriorityTier=1 GraceTime=60\n"
            )
            got = sf.slurm_values(config)
            self.assertEqual((got["preempt_grace_seconds"], got["sigkill_after_seconds"]), (60, 180))

    def test_each_partition_people_see_and_whether_it_may_be_preempted(self):
        """2026-12-14: the pages typed their partitions by hand. Under partition_prio a
        partition's jobs may be preempted where a higher tier shares a node, a hidden one
        too, unless its PreemptMode is OFF; a hidden or closed partition is never listed. They stand
        in the commands' order: the one without GPUs first, one that spans another's nodes and
        more last."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files/slurm").mkdir(parents=True)
            conf = config / "files/slurm/slurm.conf"
            conf.write_text(
                "ClusterName=c\nPreemptType=preempt/partition_prio\n"
                "NodeName=n[1-2] CPUs=4 Gres=gpu:a:2,gpu:b:2\nNodeName=n3 CPUs=4\n"
                "PartitionName=top Nodes=n1 PriorityTier=3 MaxTime=1-00:00:00\n"
                "PartitionName=low Nodes=n[1-2] PriorityTier=1 Default=YES MaxTime=UNLIMITED\n"
                "PartitionName=calm Nodes=n2 PriorityTier=0 PreemptMode=OFF\n"
                "PartitionName=cpu Nodes=n3\n"
                "PartitionName=urgent Nodes=n3 PriorityTier=9 Hidden=YES\n"
                "PartitionName=old Nodes=n1 State=DRAIN\n"
            )
            self.assertEqual([p["name"] for p in sf.cluster(config)["partitions"]][-1], "low")
            self.assertNotIn("old", [p["name"] for p in sf.cluster(config)["partitions"]], "takes no job")
            got = {p["name"]: p for p in sf.partitions(config)}
            self.assertEqual(list(got), ["cpu", "top", "calm", "low"])
            self.assertEqual(
                {n: (p["preemptible"], p["tier"], p["nodes"], p["gpus"]) for n, p in got.items()},
                {
                    "top": (False, 3, 1, 4),
                    "low": (True, 1, 2, 4),
                    "calm": (False, 0, 1, 4),
                    "cpu": (True, 1, 1, 0),
                },
            )
            self.assertEqual((got["top"]["max_time_seconds"], got["low"]["max_time_seconds"]), (86400, None))
            self.assertTrue(got["low"]["default"])
            conf.write_text(conf.read_text().replace("preempt/partition_prio", "preempt/qos"))
            self.assertEqual({p["preemptible"] for p in sf.partitions(config)}, {None}, "the QoS decide")
        self.assertEqual(sf.PUBLIC["partitions"], set(got["top"]))

    def test_each_qos_people_use_with_its_tier_partitions_and_license(self):
        """2026-12-14: a page typed its QoS by hand. The table comes from the accounting
        file and the partitions: a partition's own QOS= and root's QoS are left out, a QoS
        no account lists is granted person by person, and QoS on one license share its
        per-person limit."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n')
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text(
                "ClusterName=c\nPreemptType=preempt/qos\nNodeName=n1 CPUs=4\n"
                "PartitionName=p Nodes=n1 AllowQos=fast,slow,over QOS=shape MaxTime=30-0\n"
                "PartitionName=q Nodes=n1 AllowQos=slow,lab,over MaxTime=1-0\n"
            )
            (config / "files/accounting.yml").write_text(
                "qos:\n"
                "  fast: {priority: 200, preempt: [slow], max_wall: 1-00:00:00, max_tres_per_user: {cpu: 8}}\n"
                "  slow: {priority: 100}\n"
                "  lab: {priority: 200, max_wall: 7-00:00:00}\n"
                "  over: {priority: 300, max_wall: 60-00:00:00, flags: [PartitionTimeLimit]}\n"
                "  shape: {max_tres_per_user: {license/fast: 1}}\n"
                "  diag: {priority: 100}\n"
                "accounts:\n"
                "  root: {qos: [diag]}\n"
                "  team: {qos: [fast, slow]}\n"
            )
            policy = {
                "qos_licenses": {"fast": "fast", "lab": "fast"},
                "time_qos": [{"qos": "fast", "max": "1-00:00:00"}, {"qos": "slow"}],
            }
            got = {q["name"]: q for q in sf.qos_table(config, sf.partitions(config), {**POLICY, **policy})}
        self.assertEqual(
            list(got),
            ["slow", "fast", "lab", "over"],
            "by priority, the lowest first, then as the file lists them",
        )
        self.assertEqual(
            {n: (q["partitions"], q["tier"], q["preempt"], [(t["partitions"], t["seconds"]) for t in q["times"]], q["max_cpus_per_person"], q["own"])
             for n, q in got.items()},
            {
                "fast": (["p"], 2, ["slow"], [(["p"], 86400)], 8, False),
                "slow": (["p", "q"], 1, [], [(["p"], 30 * 86400), (["q"], 86400)], None, False),
                "lab": (["q"], 2, [], [(["q"], 86400)], None, True),
                "over": (["p", "q"], 3, [], [(["p", "q"], 60 * 86400)], None, True),
            },
        )  # fmt: skip
        self.assertEqual(
            (got["fast"]["shares_license"], got["fast"]["running_per_person"]), (["fast", "lab"], 1)
        )
        self.assertEqual((got["slow"]["shares_license"], got["slow"]["running_per_person"]), ([], None))
        self.assertEqual(
            [got[n]["by_time"] for n in got],
            [{"max_seconds": None, "first": False}, {"max_seconds": 86400, "first": True}, None, None],
        )
        self.assertEqual(sf.PUBLIC["qos"], set(got["fast"]))

    def test_a_tier_says_each_kind_of_job_it_takes_and_how_long(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n')
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text(
                "ClusterName=c\nPreemptType=preempt/qos\nNodeName=n1 CPUs=4 Gres=gpu:a:1\n"
                "PartitionName=a Nodes=n1 MaxTime=7-0\nPartitionName=cpu Nodes=n1 MaxTime=30-0\n"
            )
            (config / "files/accounting.yml").write_text(
                "qos:\n"
                "  low: {priority: 100, jobs: {cpu: {max_wall: 30-00:00:00}, gpu: {max_wall: 1-00:00:00}}}\n"
                "  medium: {priority: 200, jobs: {cpu: {max_wall: 7-00:00:00, max_cpus_per_user: 8}}}\n"
                "  high: {priority: 300, preempt: [low, medium],\n"
                "         jobs: {cpu: {max_wall: 1-00:00:00, max_cpus_per_user: 4}, gpu: {}}}\n"
                "accounts:\n  root: {qos: [low], default_qos: low}\n"
                "  team: {qos: [low, medium, high], default_qos: low, qos_gpus: {high: {a: 1}}}\n"
            )
            policy = {
                "cpu_partitions": "cpu",
                "gpu_partitions": {"a": ["a"]},
                "interactive_gpu_qos": "^high$",
            }
            parts, policy = sf.partitions(config), {**POLICY, **policy}
            table = sf.qos_table(config, parts, policy)
            kinds = sf.tiers_by_kind(config, parts, table, policy)
        day = 86400
        self.assertEqual({k: set(q) for k, rows in kinds.items() for q in rows[:1]}, {
            k: {"name", "default", "max_seconds", "max_cpus_per_person", "team_gpus", "sessions", "preempts",
                "preempted_by"} for k in ("cpu", "gpu")
        })  # fmt: skip
        self.assertEqual(
            {k: [(q["name"], q["default"], q["max_seconds"], q["max_cpus_per_person"], q["team_gpus"]) for q in rows]
             for k, rows in kinds.items()},
            {"cpu": [("low", True, 30 * day, None, False), ("medium", False, 7 * day, 8, False),
                     ("high", False, day, 4, False)],
             "gpu": [("low", True, day, None, False), ("high", False, 7 * day, None, True)]},
        )  # fmt: skip
        got = {
            q["name"]: (q["kinds"], {p: t["seconds"] for t in q["times"] for p in t["partitions"]}, q["max_cpus_per_person"], q["shared"], q["sessions"])
            for q in table
        }  # fmt: skip
        self.assertEqual(
            got,
            {
                "low": (["cpu", "gpu"], {"a": day, "cpu": 30 * day}, None, True, False),
                "medium": (["cpu"], {"cpu": 7 * day}, 8, False, False),
                "high": (["cpu", "gpu"], {"a": 7 * day, "cpu": day}, 4, True, True),
            },
        )
        self.assertEqual(
            {k: [(q["preempts"], q["preempted_by"]) for q in rows] for k, rows in kinds.items()},
            {
                "cpu": [([], ["high"]), ([], ["high"]), (["low", "medium"], [])],
                "gpu": [([], ["high"]), (["low"], [])],
            },
        )

    def test_partitions_open_to_every_qos_give_both_kinds_the_same(self):
        """2026-12-31: a site whose one partition names no QoS, and takes the partitions of each GPU
        type from its nodes' settings: its facts could not be written, then had no tier."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(
                tmp,
                'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n'
                "slurm_submit_policy:\n  cpu_partitions: batch\n"
                "  gpu_partitions: \"{{ dict(slurm_gres | map(attribute='Type') | product(['batch'])) }}\"\n",
                {
                    f"n{i}.yml": f"slurm_gres: [{{Name: gpu, Type: {kind}, Count: 1}}]\n"
                    for i, kind in enumerate("ab", 1)
                },
            )
            (config / "inventory").write_text("[slurm-node]\nn1\nn2\n")
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text(
                "ClusterName=c\nPreemptType=preempt/qos\nNodeName=n1 CPUs=4 Gres=gpu:a:1\n"
                "PartitionName=batch Nodes=n1 MaxTime=7-0\n"
            )
            (config / "files/accounting.yml").write_text(
                "qos:\n  low: {priority: 100, max_wall: 1-00:00:00}\n  high: {priority: 200, preempt: [low]}\n"
                "accounts:\n  team: {qos: [low, high], default_qos: low}\n"
            )
            policy = {**POLICY, **sf.policy_values(config, sf.settings(config))}
            self.assertEqual(policy["gpu_partitions"], {"a": "batch", "b": "batch"})
            parts = sf.partitions(config)
            kinds = sf.tiers_by_kind(config, parts, sf.qos_table(config, parts, policy), policy)
        self.assertEqual(kinds["cpu"], kinds["gpu"])
        self.assertEqual(
            [(q["name"], q["max_seconds"]) for q in kinds["gpu"]], [("low", 86400), ("high", 604800)]
        )

    def test_a_qos_the_administrators_alone_hold_is_on_no_page(self):
        """An emergency tier: every partition takes it and no one who reads a page can use it."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n')
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text(
                "ClusterName=c\nNodeName=n1 CPUs=4\nPartitionName=p Nodes=n1 AllowQos=slow,urgent\n"
            )
            (config / "files/accounting.yml").write_text(
                "qos: {slow: {priority: 100}, urgent: {priority: 200, preempt: all}}\n"
                "accounts: {admin: {qos: [slow, urgent]}, team: {qos: [slow]}}\n"
            )
            person = "  {}: {{uid: {}, accounts: {{{}: {{}}}}, roles: [{}]}}\n"
            roster = lambda *rows: "people:\n" + "".join(person.format(*r) for r in rows)  # noqa: E731
            amy, bob = ("amy", 1001, "admin", "admin"), ("bob", 1002, "team", "")
            (config / "people.yml").write_text(roster(amy, bob))
            self.assertEqual(sf.admins_qos(config), {"urgent"})
            parts = sf.partitions(config)
            self.assertEqual([p["qos"] for p in parts], [["slow"]])
            table = sf.qos_table(config, parts, POLICY)
            self.assertEqual([(q["name"], q["tier"]) for q in table], [("slow", 1)])
            # One other person in that account, and it is people's.
            (config / "people.yml").write_text(roster(amy, ("bob", 1002, "admin", "")))
            self.assertEqual([p["qos"] for p in sf.partitions(config)], [["slow", "urgent"]])
            self.assertEqual(
                [q["preempt"] for q in sf.qos_table(config, sf.partitions(config), POLICY)], [[], ["slow"]]
            )

    def test_the_partitions_time_limits_where_every_one_agrees(self):
        """A job without --time gets one day. The pages said "the QoS's
        longest" by hand; the limits are read where Slurm reads them, and stated only where
        every partition has the same."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files/slurm").mkdir(parents=True)
            conf = config / "files/slurm/slurm.conf"
            conf.write_text("ClusterName=c\nPartitionName=DEFAULT MaxTime=7-00:00:00\n"
                            "PartitionName=a Nodes=n1 DefaultTime=1-00:00:00\n"
                            "PartitionName=b Nodes=n2 DefaultTime=24:00:00\n")  # fmt: skip
            got = sf.slurm_values(config)
            self.assertEqual((got["default_time_seconds"], got["max_time_seconds"]), (86400, 604800))
            conf.write_text(
                "ClusterName=c\nPartitionName=a Nodes=n1 DefaultTime=60\nPartitionName=b Nodes=n2\n"
            )
            got = sf.slurm_values(config)
            self.assertNotIn("default_time_seconds", got, "the partitions differ: nothing to state")
            self.assertNotIn("max_time_seconds", got, "none sets one")
        self.assertIn("default_time_seconds", sf.PUBLIC["slurm"])

    def test_whether_a_preempted_job_gets_its_signal(self):
        """PreemptParameters=send_user_signal; the pages said by hand that
        --signal never comes at a preemption."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files/slurm").mkdir(parents=True)
            conf = config / "files/slurm/slurm.conf"
            conf.write_text("ClusterName=c\n")
            self.assertIs(sf.slurm_values(config)["preempt_user_signal"], False)
            conf.write_text("ClusterName=c\nPreemptParameters=strict_order,send_user_signal\n")
            self.assertIs(sf.slurm_values(config)["preempt_user_signal"], True)
        self.assertIn("preempt_user_signal", sf.PUBLIC["slurm"])

    def test_without_a_site_template_the_roles(self):
        self.assertIn("kill_wait_seconds", sf.slurm_values(None))

    def test_a_value_through_ansibles_bool_filter_resolves(self):
        # HealthCheckInterval follows slurm_health_check_program, which reads
        # slurm_install_nhc | bool: without the filter it went missing once a site had no
        # slurm.conf copy of its own.
        self.assertEqual(sf.slurm_values(None)["health_check_interval_seconds"], 300)
        self.assertEqual(sf.resolved("b", {"a": "yes", "b": "{{ 1 if a | bool else 0 }}"}), 1)


class Cluster(unittest.TestCase):
    def test_nodes_and_partitions_from_the_literal_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files/slurm").mkdir(parents=True)
            (config / "files/slurm/slurm.conf").write_text(
                "NodeName=n1 NodeAddr=192.0.2.1 CPUs=8 RealMemory=1000 Gres=gpu:t:2{{ tmp_disk('n1') }}\n"
                "PartitionName=p Nodes=n1 MaxTime=1-00:00:00 State=UP\n"
            )
            got = sf.cluster(config)
        self.assertEqual(got["nodes"], [{"name": "n1", "cpus": 8, "memory_mb": 1000, "gres": "gpu:t:2"}])
        self.assertEqual(got["partitions"], [{"name": "p", "nodes": "n1", "max_time": "1-00:00:00"}])
        self.assertNotIn("192.0.2.1", json.dumps(got), "no address")
        self.assertNotIn("cluster", sf.PUBLIC, "infrastructure stays private")

    def test_without_a_site_file_from_the_settings_the_role_renders(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(
                tmp,
                'slurm_node_policy: {NodeAddr: "{{ ansible_host }}", RealMemory: 1000}\n'
                "slurm_partition_conf: {MaxTime: 1-00:00:00, State: UP}\n"
                "slurm_partitions: [{PartitionName: p, Nodes: n1}]\n",
                {
                    "n1": "slurm_node_conf: {CPUs: 8, Weight: 3}\n"
                    'slurm_gres: [{Name: gpu, Type: t, File: "/dev/nvidia[0-1]"}]\n'
                },  # fmt: skip
            )
            (config / "inventory").write_text("[slurm-master]\nc1\n[slurm-node]\nn1 ansible_host=192.0.2.1\n")
            got = sf.cluster(config)
        self.assertEqual(got["nodes"], [{"name": "n1", "cpus": 8, "memory_mb": 1000, "gres": "gpu:t:2"}])
        self.assertEqual(got["partitions"], [{"name": "p", "nodes": "n1", "max_time": "1-00:00:00"}])
        self.assertNotIn("192.0.2.1", json.dumps(got), "no address")

    def test_a_hosts_file_with_an_extension_is_its_own(self):
        """host_vars/n1.yml, as Ansible reads it: it was looked for as host_vars/n1 alone,
        and the node shown without its GPUs."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(
                tmp,
                "slurm_partitions: [{PartitionName: p, Nodes: n1}]\n",
                {"n1.yml": 'slurm_gres: [{Name: gpu, Type: t, File: "/dev/nvidia[0-1]"}]\n'
                           'disk_quota_filesystems: {"/data": {}}\n', "n1.yml~": "{}\n"},
            )  # fmt: skip
            (config / "inventory").write_text("[slurm-node]\nn1\n")
            self.assertEqual([n["gres"] for n in sf.cluster(config)["nodes"]], ["gpu:t:2"])
            self.assertEqual(sf.host_quotas(config), {"n1": {"filesystems": {"/data": {}}}})

    def test_a_nodes_line_may_be_its_hardware_groups(self):
        """Nodes of one kind share their line and GPUs in group_vars/<group>, as Ansible
        reads it; a host's own file is over its group's. They were shown without GPUs."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(
                tmp,
                "slurm_partitions: [{PartitionName: p, Nodes: ALL}]\n",
                {"n2.yml": 'slurm_gres: [{Name: gpu, Type: u, File: "/dev/nvidia[0-3]"}]\n'},
            )
            (config / "group_vars" / "gpu-nodes.yml").write_text(
                'slurm_gres: [{Name: gpu, Type: t, File: "/dev/nvidia[0-7]"}]\n'
                'disk_quota_filesystems: {"/data": {}}\n'
            )
            (config / "inventory").write_text("[slurm-node]\nn[1:3]\n[gpu-nodes]\nn[1:2]\n")
            gres = {n["name"]: n["gres"] for n in sf.cluster(config)["nodes"]}
            self.assertEqual(gres, {"n1": "gpu:t:8", "n2": "gpu:u:4", "n3": ""})
            self.assertEqual(sorted(sf.host_quotas(config)), ["n1", "n2"])

    def test_the_docs_read_the_same_filters(self):
        filters = sf._slurm_conf.FilterModule().filters()
        self.assertIs(filters["slurm_conf_cluster"], sf._slurm_conf.slurm_conf_cluster)
        self.assertIs(filters["slurm_cluster"], sf._slurm_conf.slurm_cluster)


class Quota(unittest.TestCase):
    def test_the_temporary_increases_rule_is_public_without_its_host(self):
        text = ("cluster_quota_increase: {host: h1, filesystem: /data, factor: 1.5, places: 5, guaranteed_days: 30,"
                " max_days: 90, notice_days: 3, fill: 0.8}\n")  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, text, {"h1": 'disk_quota_filesystems: {"/data": {block_hard: 2T}}\n'})
            rule = sf.public(sf.facts(config))["policy"]["quota_increase"]
        self.assertEqual((rule["filesystem"], rule["factor"]), ("/data", 1.5))
        self.assertNotIn("host", rule)

    def test_the_bot_offers_the_requests_it_takes(self):
        def names(*on, **settings):
            return [s["name"] for s in sf.bot({"cluster_bot_command": "/c", **settings}, on)["subcommands"]]

        self.assertEqual(names(), ["usage", "help"])
        self.assertEqual(names("fail2ban"), ["unban", "usage", "help"])
        self.assertEqual(names("shared_space"), ["data", "usage", "help"])
        repo = {"cluster_bot_github_repo": "lab/config"}
        self.assertEqual(names(**repo), ["usage", "help"])
        self.assertEqual(names(cluster_account_requests={"host": "h1"}), ["join", "leave", "usage", "help"])
        self.assertIn("project", names("shared_space", **repo))
        self.assertIn("quota", names(cluster_quota_increase={"factor": 1.5}))

    def test_limited_filesystems_with_derived_files_and_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, "disk_quota_inodes_per_tib: 1000\n",
                          {"h1": 'disk_quota_filesystems: {"/": {}, "/data": {block_hard: 2T}}\n',
                           "h2": 'disk_quota_filesystems: {"/fast": {block_hard: 512G, inode_hard: 7},'
                                 ' "/half": {block_hard: 500G}, "/k": {block_hard: 50G, inode_hard: 250k}}\n'})  # fmt: skip
            got = sf.facts(config)["quota"]
            ratio = sf.public(sf.facts(config))["policy"]["inodes_per_tib"]
        self.assertEqual(ratio, 1000, "the docs state the ratio, never read it back from a limit")
        self.assertEqual(
            got["/data"],
            {
                "block_hard_bytes": 2 * 2**40,
                "block_warn_bytes": int(2 * 2**30 * 0.9) * 1024,
                "inode_hard": 2000,
                "inode_warn": 1800,
                "exception_bytes": 3 * 2**40,
            },
        )
        self.assertEqual(got["/fast"]["inode_hard"], 7, "an inode_hard of its own wins")
        self.assertEqual(got["/half"]["inode_hard"], 490, "derived as the role sets it: two figures")
        self.assertEqual(got["/k"]["inode_hard"], 250000, "with its unit, as the role reads it")
        self.assertNotIn("/", got, "a filesystem that only counts has no limits to show")
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, "", {"h1": 'disk_quota_filesystems: {"/data": {block_hard: 2T}}\n',
                                    "h2": 'disk_quota_filesystems: {"/data": {block_hard: 3T}}\n'})  # fmt: skip
            with self.assertRaisesRegex(SystemExit, "/data has other limits on h2"):
                sf.facts(config)
        self.assertEqual(sf.public({"quota": {"/data": dict(got["/data"], extra=1)}})["quota"]["/data"].keys(),
                         sf.QUOTA_FIELDS)  # fmt: skip


class Dates(unittest.TestCase):
    def test_the_schedule_passes_only_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "schedule.yml").write_text("notice_day: 2030-01-02\n")
            self.assertEqual(sf.facts(config)["dates"], {"notice_day": "2030-01-02"})
            (config / "schedule.yml").write_text("notice_day: soon\n")
            with self.assertRaises(SystemExit):
                sf.facts(config)
        self.assertEqual(
            sf.public({"dates": {"a": "2030-01-02", "b": "10.0.0.1"}})["dates"], {"a": "2030-01-02"}
        )

    def test_the_schedule_carries_hours_windows_and_what_follows_a_window(self):
        """A window announced with its hours passed unmet; the schedule
        held its day alone, so nothing but the notice read it. A window is stated once,
        with its hours, and what begins when it ends says so instead of restating them."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "schedule.yml").write_text(
                "notice_day: 2030-01-02\n"
                "downtime: {start: 2030-01-09T02:00, end: 2030-01-09T10:00}\n"
                "limits_from: {after: downtime}\n"
                "opening: 2030-01-10 09:30\n"
            )
            got = sf.facts(config)
            self.assertEqual(got["dates"], {"notice_day": "2030-01-02", "downtime": "2030-01-09",
                                            "limits_from": "2030-01-09", "opening": "2030-01-10"})  # fmt: skip
            self.assertEqual(got["times"], {"limits_from": "2030-01-09T10:00", "opening": "2030-01-10T09:30"})
            self.assertEqual(
                got["windows"], {"downtime": {"start": "2030-01-09T02:00", "end": "2030-01-09T10:00"}}
            )
            self.assertEqual(sf.public(got)["windows"], got["windows"])
            self.assertEqual(sf.public(got)["times"], got["times"])
            for bad in ("w: {start: 2030-01-09T10:00, end: 2030-01-09T02:00}\n", "a: {after: nothing}\n",
                        "w: {start: 2030-01-09, end: 2030-01-10}\n", "t: 2030-01-09T25:00\n"):  # fmt: skip
                (config / "schedule.yml").write_text(bad)
                with self.subTest(bad=bad), self.assertRaises(SystemExit):
                    sf.facts(config)
        self.assertEqual(
            sf.public({"times": {"a": "soon"}, "windows": {"w": {"start": "x", "end": "y"}}})["times"], {}
        )

    def test_the_docs_show_channels_by_name_never_an_id(self):
        """A channel ID (C...) names nothing to a reader; the IDs the tools post by are in
        slack_channel_ids, which the docs never print."""
        names = {"status": "#s", "help": "#h"}
        self.assertEqual(sf.chat_channels({"slack_channels": names}), names)
        self.assertIsNone(sf.chat_channels({}))
        with self.assertRaises(SystemExit) as e:
            sf.chat_channels({"slack_channels": {"status": "#s", "admin": "C0123ABCD"}})
        self.assertIn("admin", str(e.exception))
        self.assertNotIn("C0123ABCD", str(e.exception), "the value is the site's")

    def test_a_windows_lines_name_their_channels_role(self):
        self.assertEqual(
            sf.events({"slack_channels": {"status": "#s", "help": "#h"}}), {"maintenance": "status"}
        )
        self.assertEqual(
            sf.events({"slack_channels": {"status": "#s", "help": "#h"}, "maintenance_window_channel": "#h"}),
            {"maintenance": "help"},
        )
        by_id = {"slack_channels": {"help": "#h"}, "slack_channel_ids": {"help": "C1"}}
        self.assertEqual(sf.events({**by_id, "maintenance_window_channel": "C1"}), {"maintenance": "help"})
        self.assertEqual(
            sf.public({"events": {"maintenance": "status", "other": "x"}})["events"],
            {"maintenance": "status"},
        )


class WhoIsTold(unittest.TestCase):
    """The docs read whom the cluster tells as every role does (cluster_person_notices,
    roles/deploy_defaults vars): slack with a bot token. Without one, or on none, no
    page promises a DM: notify is none, no job notice, no repeat."""

    def facts(self, all_yml="", token=True):
        with tempfile.TemporaryDirectory() as tmp:
            facts = sf.public(sf.facts(site(tmp, all_yml, token=token)))
        return facts["services"], {r["id"]: r for r in facts["rules"]}

    def test_slack_with_a_token_tells(self):
        services, rules = self.facts()
        self.assertEqual((services["notify"], services["job_notices"]), ("slack", True))
        self.assertNotIn("repeat_hours", rules["tunnel"], "nothing told again")

    def test_no_token_or_none_tells_nobody(self):
        for all_yml, token in (("", False), ("cluster_notify_medium: none\n", True),
                               ("slurm_enable_job_notices: true\n", False)):  # fmt: skip
            with self.subTest(all_yml=all_yml, token=token):
                services, rules = self.facts(all_yml, token)
                self.assertEqual((services["notify"], services["job_notices"]), ("none", False))
                self.assertNotIn("알림", rules["gpu-idle"]["action"])

    def test_a_rule_whose_enforcer_is_not_installed_is_off(self):
        """The usage report enforces the idle GPU and I/O rules, the scratch space's
        cleanup the scratch rule: off with them, whatever else is on."""
        _, rules = self.facts("slurm_enable_monitoring: false\nslurm_enable_scratch_space: false\n")
        self.assertEqual({i: rules[i]["active"] for i in ("gpu-idle", "io-heavy", "scratch-purge")},
                         dict.fromkeys(("gpu-idle", "io-heavy", "scratch-purge"), False))  # fmt: skip
        _, rules = self.facts("slurm_enable_scratch_space: true\n")
        self.assertTrue(rules["scratch-purge"]["active"])


class ServicesAndPaths(unittest.TestCase):
    """What the pages say runs, from the switches that run it; never an address."""

    def test_the_dashboard_and_who_signs_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            first = sf.facts(config)["services"]
            boards = first.pop("dashboards")
            self.assertEqual(first, {"dashboard": True, "dashboard_login": [], "bot": False,
                              "job_notices": True, "notify": "slack", "shared_space": False, "slack": True, "folders_weighed": False},
                             "the defaults: monitoring with no address for people, job notices, told by Slack DM")  # fmt: skip
            # Every dashboard of Grafana and of the components the cluster runs, each by the
            # uid and title its file holds, in its folder: none of a component it does not run.
            self.assertIn({"uid": "gpu-nodes", "title": "GPU node", "folder": "Nodes"}, boards)
            sets = sf.settings(config)["grafana_dashboard_sets"]
            on = sf.components_on(config, sf.settings(config))
            self.assertNotIn("fs_usage", on)
            self.assertEqual(
                len(boards),
                sum(len(f) for n, s in sets.items() if n == "grafana" or n in on for f in s.values()),
            )
            self.assertNotIn("shared-filesystems", [b["uid"] for b in boards])
            (config / "group_vars" / "slurm-cluster.yml").write_text("slurm_enable_fs_usage: true\n")
            measured = [b["uid"] for b in sf.facts(config)["services"]["dashboards"]]
            self.assertIn("shared-filesystems", measured, "a cluster measuring its network filesystems")
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "slurm_enable_web_gateway: true\nslurm_enable_cluster_bot: true\nslurm_enable_job_notices: false\n"
                "web_gateway_server_name: grafana.example.org\n"
                "ldap_suffix: dc=example\ngrafana_slack_client_id: '1.2'\n"
            )
            every = sf.facts(config)
        self.assertEqual(
            every["services"],
            {
                "dashboard": True,
                "dashboard_login": ["account", "slack"],
                "bot": True,
                "job_notices": False,
                "notify": "slack",
                "shared_space": False,
                "slack": True,
                "folders_weighed": False,
                "dashboards": boards,
            },
        )
        self.assertNotIn("grafana.example.org", json.dumps(sf.public(every)))
        self.assertIn({"uid": "storage-io", "title": "NFS and disks", "folder": "Storage"}, boards)

    def test_what_one_host_runs_counts_for_the_cluster(self):
        """A gateway or a scan switched on in its host's own settings went unseen: the page
        told no one how to sign in."""
        with tempfile.TemporaryDirectory() as tmp:
            svc = sf.facts(site(tmp, "ldap_suffix: dc=example\n", {
                "hub": 'slurm_enable_web_gateway: true\ndisk_quota_scan: {"/home": people}\n'}))["services"]  # fmt: skip
        self.assertEqual(svc["dashboard_login"], ["account"])
        self.assertTrue(svc["folders_weighed"])

    def test_the_commands_name_shared_storage_where_an_export_is_measured(self):
        """`usage io` told of the shared storage's disk time on a cluster that measures none."""
        measured = 'io_fairness_models: {"/home": {}}\n'
        said = []
        for more in ("", measured):
            with tempfile.TemporaryDirectory() as tmp:
                usage = sf.facts(site(tmp, "ldap_suffix: dc=example\n" + more))["commands"]["usage"]
            said.append(json.dumps(usage, ensure_ascii=False))
        for words in ("shared storage", "공유 스토리지"):
            with self.subTest(words=words):
                self.assertNotIn(words, said[0])
                self.assertIn(words, said[1])

    def test_a_cluster_without_nfs_lists_its_own_forms(self):
        """A cluster on GPFS listed "NFS and disks", which it has no series of: each
        dashboard in the form the cluster installs (grafana_dashboard_forms)."""
        off = "slurm_enable_nfs_server: false\nslurm_enable_nfs_client_nodes: false\n"
        with tempfile.TemporaryDirectory() as tmp:
            boards = sf.facts(site(tmp, off))["services"]["dashboards"]
        self.assertIn({"uid": "storage-io", "title": "Disks", "folder": "Storage"}, boards)
        self.assertNotIn("NFS", json.dumps(boards))
        self.assertEqual(len({b["uid"] for b in boards}), len(boards))

    def test_the_shared_trees(self):
        on = "slurm_enable_scratch_space: true\nslurm_enable_shared_space: true\n"
        with tempfile.TemporaryDirectory() as tmp:
            out = sf.facts(site(tmp, on + "sm_prefix: /opt/sw\n"))["paths"]
        self.assertEqual(out["software"], "/opt/sw")
        self.assertEqual(out["scratch"], "/scratch", "the role default")
        self.assertTrue(out["shared"].startswith("/"), "a template over the system account's home")
        self.assertIn("datasets", out["shared_data"])

    def test_a_tree_the_cluster_does_not_have_is_none(self):
        """A cluster on its own storage and modules (OpenHPC's) had the pages say /scratch
        and /sw, the role defaults, though nothing made them."""
        off = (
            "slurm_enable_scratch_space: false\nslurm_enable_shared_space: false\nslurm_install_lmod: false\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = sf.facts(site(tmp, off))["paths"]
        self.assertEqual(out, {"scratch": None, "software": None, "shared": None, "shared_data": None})


class OnlyWhatRuns(unittest.TestCase):
    """2026-12-15: a cluster with no shared space, no bot and nobody told in Slack had
    data/site.json carry the bot's project and data requests, its Slack channels and
    reports, the shared data's cleanup and the scratch files `usage storage` lists; its
    pages named them. The data carries what the cluster runs, and nothing else."""

    def test_a_cluster_that_runs_none_of_them(self):
        off = "cluster_notify_medium: none\nslurm_enable_scratch_space: false\n"
        with tempfile.TemporaryDirectory() as tmp:
            every = sf.public(sf.facts(site(tmp, off)))
        self.assertEqual((every["services"]["slack"], every["services"]["shared_space"]), (False, False))
        for key in ("bot", "chat", "reports", "report_titles", "events", "schedules"):
            self.assertEqual(every[key], {}, key)
        self.assertFalse({"shared_stale_days", "shared_grace_days"} & set(every["policy"]))
        storage = next(s for s in every["commands"]["usage"]["subcommands"] if s["name"] == "storage")
        self.assertNotIn("scratch", json.dumps(storage, ensure_ascii=False))
        self.assertNotIn("/scratch", storage["summary_ko"])

    def test_the_channels_the_bot_keeps_where_nobody_is_told_go_by_purpose_alone(self):
        """The bot without its side for people: no bot for the pages, no Slack, and the
        purposes of the channels its guides are of, never a name."""
        quiet = ("cluster_notify_medium: none\nslurm_enable_cluster_bot: true\n"
                 "slack_channels: {admin: '#private-alerts', status: '#private-status'}\n")  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            bare = sf.public(sf.facts(site(tmp, quiet)))
        with tempfile.TemporaryDirectory() as tmp:
            docs = (
                "cluster_info: {name: lab-cluster, title: Lab cluster, docs_url: 'https://docs.example/'}\n"
            )
            every = sf.public(sf.facts(site(tmp, quiet + docs)))
        self.assertEqual(bare["chat"], {}, "no docs site to keep them by")
        self.assertEqual(
            (every["services"]["slack"], every["services"]["bot"], every["bot"]), (False, False, {})
        )
        self.assertEqual(every["chat"], {"kept": ["admin", "status"]})
        self.assertNotIn("private-", json.dumps(every))
        self.assertTrue(every["reports"] and every["report_titles"] and every["events"], "the guides' values")

    def test_a_cluster_that_runs_them_all(self):
        on = "slurm_enable_cluster_bot: true\nslurm_enable_shared_space: true\nslurm_enable_scratch_space: true\n"
        on += "cluster_bot_github_repo: lab/config\n"
        with tempfile.TemporaryDirectory() as tmp:
            every = sf.public(sf.facts(site(tmp, on)))
        self.assertEqual((every["services"]["slack"], every["services"]["shared_space"]), (True, True))
        self.assertTrue({"project", "data"} <= {s["name"] for s in every["bot"]["subcommands"]})
        self.assertTrue(every["chat"]["channels"] and every["reports"] and every["events"])
        self.assertEqual(set(every["schedules"]), {"scratch_purge"})
        self.assertTrue({"shared_stale_days", "shared_grace_days"} <= set(every["policy"]))
        storage = next(s for s in every["commands"]["usage"]["subcommands"] if s["name"] == "storage")
        self.assertIn("/scratch", storage["summary_ko"])


class InteractiveTeamQos(unittest.TestCase):
    def test_whether_gpu_sessions_must_name_a_team_qos_and_never_the_pattern(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            self.assertIs(
                sf.facts(config)["policy"]["interactive_team_qos"], False, "the role default: no rule"
            )
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                'slurm_job_submit_policy: {interactive_gpu_qos: ["^team_"]}\n'
            )
            every = sf.facts(config)
        self.assertIs(every["policy"]["interactive_team_qos"], True)
        self.assertNotIn("^team_", json.dumps(sf.public(every)))

    def test_the_tier_a_gpu_session_names_is_said_without_the_table(self):
        """The table of the QoS names partitions, so a site whose rules keep those private lost
        the name of the tier with it (2026-12-30)."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "files").mkdir(exist_ok=True)
            (config / "files/accounting.yml").write_text(
                "qos:\n  low: {priority: 100, jobs: {cpu: {}, gpu: {}}}\n"
                "  high: {priority: 300, jobs: {cpu: {}, gpu: {}}}\n"
                "accounts:\n  team: {qos: [low, high]}\n"
            )
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "slurm_accounting_file: '{{ inventory_dir }}/files/accounting.yml'\n"
                'slurm_job_submit_policy: {interactive_gpu_qos: ["^high$", "^urgent$"]}\n'
            )
            self.assertEqual(sf.public(sf.facts(config))["policy"]["session_qos"], ["high"])


class CpuJobsOnGpuNodes(unittest.TestCase):
    """The number the submit policy refuses a larger CPU job with (roles/slurm), from the config."""

    NODE = ("slurm_node_conf: {CPUs: 112, Boards: 1, SocketsPerBoard: 2, CoresPerSocket: 28, ThreadsPerCore: 2,"
            " RealMemory: 500000, CoreSpecCount: 4, Gres: 'gpu:gtype:8'%s}\n")  # fmt: skip
    CLUSTER = (
        "slurm_partitions: [{PartitionName: shared, Nodes: 'n[1-2]', DefCpuPerGPU: '{{ cores }}'}]\ncores: 6\n"
        "slurm_job_submit_policy: {cpu_partitions: shared, gpu_partitions: {gtype: [shared]},"
        " gpu_jobs_use_defaults: true, gpu_nodes_shared: %s, gpu_nodes_gpu_only: %s}\n"
    )

    def number(self, node="", shared="true", gpu_only="false", conf=None):
        with tempfile.TemporaryDirectory() as tmp:
            text = self.NODE % node if conf is None else conf
            config = site(tmp, host_vars={"n1.yml": text, "n2.yml": text})
            (config / "inventory").write_text(
                "[slurm-master]\nn1\n[slurm-node]\nn1\nn2\n[slurm-cluster:children]\nslurm-master\nslurm-node\n"
            )
            (config / "group_vars" / "slurm-cluster.yml").write_text(self.CLUSTER % (shared, gpu_only))
            return sf.cpu_jobs_on_gpu_nodes(config)

    def test_it_is_what_the_gpus_leave(self):
        self.assertEqual(self.number(), [(56 - 4 - 6 * 8) * 2], "the twin's MaxCPUsPerNode")
        self.assertEqual(self.number(node=", RestrictedCoresPerGPU: 6"), [8], "the named cores leave as many")

    def test_sizes_left_at_auto_are_worked_out_as_the_role_does(self):
        self.CLUSTER = self.CLUSTER.replace(", DefCpuPerGPU: '{{ cores }}'", "")
        self.NODE = self.NODE.replace(" CoreSpecCount: 4,", "")
        self.assertEqual(self.number(), [8])
        self.assertEqual(self.number(node=", RestrictedCoresPerGPU: auto"), [8])

    def test_no_number_where_none_holds_or_none_is_known(self):
        self.assertEqual(self.number(shared="false"), [])
        self.assertEqual(self.number(gpu_only="true"), [])
        self.assertEqual(sf.cpu_jobs_on_gpu_nodes(None), [])
        self.assertIsNone(self.number(conf="slurm_gres: [{Name: gpu, Type: gtype, Count: 8}]\n"))


class SubmitRules(unittest.TestCase):
    def test_the_job_rules_the_user_pages_state_from_the_submit_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            policy = sf.public(sf.facts(config))["policy"]
            self.assertEqual(policy["gpus_per_node"], [], "the role default: any count")
            self.assertIs(policy["interactive_jobs"], True)
            self.assertEqual(policy["max_cpus_per_gpu"], 0)
            for rule in (*sf.SUBMIT_RULES, "gpu_type_defaulted"):
                self.assertIs(policy[rule], False, rule)
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "slurm_job_submit_policy: {gpus_per_node: ['1', 2, 4, 8], default_gpu_type: gtype,"
                " strict_gpu_type: true, force_gpu_partition: true, gpu_jobs_use_defaults: true,"
                " force_cpu_partition: true,"
                " cpu_jobs_use_default_memory: true,"
                " gpu_nodes_shared: true, gpu_nodes_gpu_only: true, interactive_jobs: false, max_cpus_per_gpu: 14,"
                " partition_access: {rush: [{user: alice}]}}\n"
            )
            policy = sf.public(sf.facts(config))["policy"]
        self.assertIs(policy["interactive_jobs"], False)
        self.assertEqual(policy["max_cpus_per_gpu"], 14)
        self.assertNotIn("alice", json.dumps(policy), "who may use a partition is never public")
        self.assertEqual(policy["gpus_per_node"], [1, 2, 4, 8])
        for rule in (*sf.SUBMIT_RULES, "gpu_type_defaulted"):
            self.assertIs(policy[rule], True, rule)
        self.assertNotIn("gtype", json.dumps(policy), "a GPU type is the site's, never public")


class SubmitLimits(unittest.TestCase):
    """What the troubleshooting page says refuses a submission: the queued-job cap of the
    accounting file, as Slurm inherits it, and how the submit holds' refusals begin."""

    ACCOUNTING = (
        "accounts:\n  root: {members: [root]}\n"
        "  lab: {parent: root, max_submit_jobs: %s}\n"
        "  team: {parent: lab, members: [alice, %s]}\n"
    )

    def cap(self, lab, member="bob"):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n')
            (config / "files").mkdir()
            (config / "files" / "accounting.yml").write_text(self.ACCOUNTING % (lab, member))
            return sf.public(sf.facts(config))["policy"]["max_submit_jobs"]

    def test_the_cap_every_account_inherits(self):
        self.assertEqual(self.cap(500), 500, "team inherits lab's")
        self.assertEqual(self.cap(500, "{user: bob, max_submit_jobs: 500}"), 500)

    def test_the_caps_the_defaults_give(self):
        """2026-12-09: the docs' own copy of the inheritance skipped defaults and users."""

        def cap(text):
            with tempfile.TemporaryDirectory() as tmp:
                config = site(tmp, 'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n')
                (config / "files").mkdir()
                (config / "files" / "accounting.yml").write_text(text)
                return sf.public(sf.facts(config))["policy"]["max_submit_jobs"]

        lab = "accounts:\n  root: {members: [root]}\n  lab: {max_submit_jobs: 500, members: [alice]}\n"
        self.assertEqual(cap(lab + "defaults: {member: {max_submit_jobs: 200}}\n"), 200, "a member's default")
        self.assertEqual(cap("accounts:\n  lab: {members: [alice]}\ndefaults: {account: {max_submit_jobs: 500}}\n"),
                         500, "an account's default, its parent root by default")  # fmt: skip
        self.assertIsNone(
            cap(lab + "users:\n  bob: {accounts: {lab: {max_submit_jobs: 50}}}\n"), "a user's own"
        )

    def test_no_one_number_when_they_differ_or_none_is_set(self):
        self.assertIsNone(self.cap(500, "{user: bob, max_submit_jobs: 50}"))
        self.assertIsNone(self.cap("null"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(sf.facts(site(tmp))["policy"]["max_submit_jobs"], "accounting not managed")

    def test_the_refusals_begin_as_the_holds_write_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = sf.public(sf.facts(site(tmp)))
        self.assertTrue(sf.submit_holds.ends_holds({"a": {"ends": "2000-01-01", "login_expires": "x"}}, 10**10)["a"]
                        .startswith(out["messages"]["hold_ended"]))  # fmt: skip
        self.assertEqual(out["messages"]["hold_disk"], "Your disk use on")
        self.assertIs(out["policy"]["submit_holds"], False, "the role default")


class Durations(unittest.TestCase):
    def test_a_rule_files_duration_as_prometheus_reads_it(self):
        """2026-12-09: "500ms" read as 500 minutes, "1y" as nothing."""
        self.assertEqual(
            [sf._seconds(x) for x in ("15m", "1h30m", "500ms", "1y", None)], [900, 5400, 0.5, 31536000, 0]
        )
        with self.assertRaises(SystemExit):
            sf._seconds("15 minutes")


class Storage(unittest.TestCase):
    def test_each_measured_filesystems_speeds_and_nothing_else(self):
        model = "{rbps: 1200000000, wbps: 900000000, rrandiops: 1600, wrandiops: 500, rseqiops: 1}"
        with tempfile.TemporaryDirectory() as tmp:
            text = f"io_fairness_models:\n  /home: {{measured: x, command: y, model: {model}}}\n"
            out = sf.public(sf.facts(site(tmp, text)))["storage"]
        self.assertEqual(out, {"/home": {"read_bps": 1200000000, "write_bps": 900000000,
                                         "read_iops": 1600, "write_iops": 500}})  # fmt: skip


class RulesActive(unittest.TestCase):
    """site.json rules[].active: the role's own gates (_cluster_tools_usage_active), the
    ones that empty a rule's part of the rules file so usage says off (2026-11-27)."""

    VARS = ROOT / "roles/cluster_tools/vars/main.yml"
    # The rules file's part each gated rule empties (cluster_tools.rules reads it).
    PARTS = {"gpu_idle": "gpu-idle", "disk": "disk", "scratch": "scratch-purge", "io": "io-heavy",
             "login": "login-limits", "ssh": "ssh-rate"}  # fmt: skip

    def test_one_gate_per_rule_and_each_part_goes_through_its_own(self):
        import cluster_tools.rules as registry

        role = sf._yaml(self.VARS)
        self.assertEqual(list(role["_cluster_tools_usage_active"]), [r.id for r in registry.RULES])
        for part, rule in self.PARTS.items():
            with self.subTest(part=part):
                self.assertIn(
                    f"_cluster_tools_usage_active['{rule}']", role["_cluster_tools_usage_cfg"][part]
                )

    def test_a_switch_and_a_limit_turn_a_rule_on_and_a_narrower_group_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            active = {r["id"]: r["active"] for r in sf.facts(config)["rules"]}
            self.assertEqual(
                (active["disk"], active["login-limits"], active["queued-jobs"]), (False, False, True)
            )
            (config / "group_vars" / "all.yml").write_text('slurm_enable_disk_quota: "yes"\n')
            (config / "group_vars" / "slurm-login.yml").write_text(
                "cluster_tools_user_slice_limits: {TasksMax: 9}\n"
            )
            (config / "people.yml").write_text("people: {bob: {}}\n")
            active = {r["id"]: r["active"] for r in sf.facts(config)["rules"]}
            self.assertEqual((active["disk"], active["login-limits"]), (False, True), "quotas only count")
            (config / "host_vars" / "h1").write_text('disk_quota_filesystems: {"/data": {block_hard: 2T}}\n')
            self.assertTrue(self.active(config)["disk"], "a limit on a host's filesystem")
            (config / "host_vars" / "h1").write_text('disk_quota_filesystems: {"/data": {}}\n')
            (config / "people.yml").write_text('people: {bob: {disk_quota: {"/": {block_hard: 1G}}}}\n')
            self.assertTrue(self.active(config)["disk"], "their own on /, the role's default filesystem")
            (config / "people.yml").write_text(
                'people: {bob: {status: left, disk_quota: {"/": {block_hard: 1G}}}}\n'
            )
            self.assertFalse(self.active(config)["disk"], "no one active is limited")
            self.assertTrue(all(isinstance(r["active"], bool) for r in sf.public(sf.facts(config))["rules"]))

    def test_the_gpu_counts_rule_is_on_wherever_the_policy_says_them(self):
        """A cluster that states its counts by partition alone had the rule off, so
        `usage` never showed a job's GPUs on a node outside them."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            found = {}
            for text in ("{}", "{gpus_per_node: [4]}", "{gpus_per_node_by_partition: {a: [4], b: [4, 8]}}",
                         "{gpus_per_node_by_qos: {lab: [1]}}"):  # fmt: skip
                (config / "group_vars" / "slurm-cluster.yml").write_text(
                    f"slurm_enable_monitoring: true\nslurm_job_submit_policy: {text}\n"
                )
                found[text] = self.active(config)["gpu-per-node"]
        self.assertEqual(list(found.values()), [False, True, True, True], found)

    def test_a_rule_runs_where_the_inventory_has_hosts_for_it(self):
        """Standalone servers (playbooks/server-cluster.yml) run no jobs, so the rules
        about jobs are off there whatever the Slurm switches default to; what they
        install themselves is on."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, "server_enable_ssh_rate: true\n")
            (config / "inventory").write_text("[server-cluster]\nh1\nh2\n[server-metric]\nh1\n")
            servers = self.active(config)
            (config / "inventory").write_text("[slurm-master]\nh1\n[slurm-node]\nh2\n"
                                              "[slurm-cluster:children]\nslurm-master\nslurm-node\n"
                                              "[slurm-metric:children]\nslurm-master\n")  # fmt: skip
            slurm = self.active(config)
        jobs = ("gpu-idle", "gpu-outside-job", "queued-jobs", "container-outside-slurm")
        self.assertEqual({i: servers[i] for i in jobs}, dict.fromkeys(jobs, False))
        self.assertEqual({i: slurm[i] for i in jobs}, dict.fromkeys(jobs, True))
        self.assertEqual((servers["ssh-rate"], slurm["ssh-rate"]), (True, False))

    def test_what_runs_outside_jobs_is_ruled_where_it_is_ended(self):
        """Servers that are their own Slurm clusters are login nodes too: no node is
        jobs-only, so a person's processes and containers outside jobs are no rule there;
        a GPU outside jobs is one, but where its switch is off (allowed)."""
        own = ("[slurm-master]\nh1\nh2\n[slurm-node:children]\nslurm-master\n[slurm-login:children]\nslurm-master\n"
               "[slurm-cluster:children]\nslurm-master\n[slurm-metric:children]\nslurm-master\n")  # fmt: skip
        rules = ("process-outside-job", "gpu-outside-job", "container-outside-slurm")
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as off:
            config = site(tmp, "")
            (config / "inventory").write_text(own)
            servers = self.active(config)
            config = site(off, 'cluster_end_gpu_processes: "off"\ncluster_remove_containers: "off"\n')
            (config / "inventory").write_text(own)
            allowed = self.active(config)
        self.assertEqual(
            {i: servers[i] for i in rules}, {**dict.fromkeys(rules, False), "gpu-outside-job": True}
        )
        self.assertEqual({i: allowed[i] for i in rules}, dict.fromkeys(rules, False))

    def test_only_a_login_node_that_runs_no_jobs_limits_its_logins(self):
        """A login node is of slurm-login and not of slurm-node (roles/slurm_paths
        is_login_node): servers that are their own Slurm clusters, both at once, are where
        people work, so the docs state no login node's limits for them."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp, "")
            (config / "inventory").write_text(
                "[slurm-master]\nh1\n[slurm-node]\nh2\n[slurm-login:children]\nslurm-master\n"
            )
            self.assertTrue(sf.has_login_nodes(config))
            (config / "inventory").write_text("[slurm-master]\nh1\n[slurm-node:children]\nslurm-master\n"
                                              "[slurm-login:children]\nslurm-master\n")  # fmt: skip
            self.assertFalse(sf.has_login_nodes(config))
            self.assertEqual(sf.login_limits(config, {}, set()), {})

    def test_a_rule_says_when_it_tells(self):
        """The docs state the alert's time from the same sources as the tools; whether a
        rule forbids is no field (none only tells)."""
        with tempfile.TemporaryDirectory() as tmp:
            rows = {r["id"]: r for r in sf.public(sf.facts(site(tmp)))["rules"]}
        self.assertNotIn("forbids", rows["tunnel"])
        self.assertEqual(
            {i: (rows[i]["alert"], rows[i]["after_seconds"])
             for i in ("gpu-outside-job", "tunnel", "container-outside-slurm")},
            {"gpu-outside-job": ("GpuProcessOutsideJob", 900), "tunnel": ("EgressTunnelRunning", 300),
             "container-outside-slurm": ("ContainerOutsideSlurm", 0)},
        )  # fmt: skip
        self.assertNotIn("alert", rows["disk"])

    def test_when_the_administrators_hear_of_a_persons_alert_is_read_from_the_rule_files(self):
        """Asked who is told, the answer said the administrators hear
        of a GPU process outside a job with the person, and the rule file said they never
        do. The docs state it from the rule files: with the person (not class user), after
        the alert that escalates it has held, or never."""
        with tempfile.TemporaryDirectory() as tmp:
            rows = {r["id"]: r for r in sf.public(sf.facts(site(tmp)))["rules"]}
        self.assertEqual(
            {i: r["admins_after_seconds"] for i, r in rows.items() if "alert" in r},
            {"container-outside-slurm": 0, "tunnel": 0, "gpu-outside-job": None, "process-outside-job": None,
             "login-leftovers": None, "login-load": None, "outbound-connections": None, "gpu-per-node": None, "unrunnable-job": None, "login-limits": None},
        )  # fmt: skip
        self.assertNotIn("admins_after_seconds", rows["disk"])
        # The administrators' own alert of the same matter, with its own condition: a
        # card in use for a quarter of an hour, a host that refuses.
        self.assertEqual(
            {i: r["admins_alerts"] for i, r in rows.items() if r.get("admins_alerts")},
            {"gpu-outside-job": [{"alert": "GpuBusyWithoutJob", "after_seconds": 900,
                                  "about": "Slurm 잡 없이 사용 중인 GPU",
                                  "person_only": "GPU 메모리만 점유한 프로세스"}],
             "outbound-connections": [{"alert": "EgressConnectionsRejected", "after_seconds": 0,
                               "about": "외부 새 접속이 거부된 노드", "person_only": None}]},
        )  # fmt: skip

    def test_an_alert_added_to_the_rule_files_with_its_pairing_is_all_it_takes(self):
        own = {
            "alert": "Mine",
            "expr": "x > 0",
            "for": "15m",
            "labels": {"class": "user", "user_rule": "mine"},
        }
        both = {"alert": "Both", "expr": "y > 0", "labels": {"user_rule": "both"}}
        branch = {"alert": "Branch", "expr": 'label_replace(label_replace(z > 0, "class", "user", "", ""),\n'
                  ' "user_rule", "kept", "", "") or label_replace(w > 0, "user_rule", "open", "", "")'}  # fmt: skip
        later = {"alert": "MineUnattended", "for": "1d", "annotations": {"person_alert": "Mine"},
                 "expr": 'ALERTS{alertname="Mine", alertstate="firing"} == 1'}  # fmt: skip
        theirs = {
            "alert": "MineSeen",
            "for": "5m",
            "expr": "seen > 0",
            "annotations": {"person_alert": "Mine"},
        }
        other = {**theirs, "alert": "OtherSeen", "annotations": {"person_alert": "Other"}}

        def told(*alerts):
            return {
                i: (a["admins_after_seconds"], a["admins_alerts"])
                for i, a in sf.person_alerts(list(alerts)).items()
            }

        self.assertEqual(
            told(own, both, branch),
            {"mine": (None, []), "both": (0, []), "kept": (None, []), "open": (0, [])},
        )
        self.assertEqual(told(own, later)["mine"], (86400, []), "the one that reads it firing passes it on")
        self.assertEqual(
            told(own, later, theirs, other)["mine"],
            (86400, [{"alert": "MineSeen", "after_seconds": 300}]),
            "one with a condition of its own is the administrators' own, and another alert's is not this one's",
        )

    def test_the_tunnel_rule_carries_its_programs_and_whether_they_are_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "group_vars" / "all.yml").write_text(
                "egress_policy_tunnel_programs_allowed: [tailscaled]\nslurm_enable_ingress_policy: true\n"
            )
            facts = sf.public(sf.facts(config))
        got = next(r["values"] for r in facts["rules"] if r["id"] == "tunnel")
        self.assertEqual(
            (got["tunnel_programs_allowed"], got["egress_policy_mode"]), (["tailscaled"], "reject")
        )
        self.assertIn("cloudflared", got["tunnel_programs"])
        self.assertNotIn("tailscaled", got["tunnel_programs"])
        from cluster_tools import rules as cluster_rules

        self.assertLessEqual(
            set(got["tunnel_programs"]), set(cluster_rules.TUNNEL_EXAMPLES), "never the list"
        )
        self.assertIs(facts["policy"]["ports_closed"], True)

    def test_the_io_rule_carries_its_figures_to_the_public_data(self):
        """A notice typed "0.1초" and "5%" by hand; the rule's values hold
        them (cluster_tools.rules.figures), from the settings and the code."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "group_vars" / "all.yml").write_text(
                'io_fairness_models: {"/home": {}}\nprometheus_nfs_client_slow_ms: {"/home": 250}\n'
                "slurm_usage_report_io_share: 0.5\n"
            )
            values = {r["id"]: r["values"] for r in sf.public(sf.facts(config))["rules"]}
            got = values["io-heavy"]
            self.assertEqual(
                (got["io_mounts"], got["io_slow_seconds"], got["io_cancel_spared_share"]),
                (["/home"], {"/home": 0.25}, 0.1),
            )
            # 2026-12-14 audit: the names the I/O rule spares told how to slip past it.
            self.assertFalse({"io_kept_processes", "io_kept_editor_dirs"} & set(got))
            self.assertEqual(
                (
                    values["outbound-connections"]["egress_policy_connection_rate"],
                    values["outbound-connections"]["egress_policy_connection_burst"],
                ),
                ("20/minute", 30),
            )

    def test_loading_a_filter_leaves_sys_path_as_it_was(self):
        """Loading a filter leaves sys.path as it was: plugins/filter left there shadows
        other modules of the same name for whatever imports them next (2026-11-27)."""
        import sys

        before = list(sys.path)
        sf._filter("people")
        self.assertEqual(sys.path, before)

    @staticmethod
    def active(config):
        return {r["id"]: r["active"] for r in sf.facts(config)["rules"]}


class LoginLimits(unittest.TestCase):
    def test_the_login_groups_user_slice_limits_as_people_read_them(self):
        """The login nodes' per-person limits (cluster_tools_user_slice_limits in
        group_vars/slurm-login.yml): CPUQuota in CPUs, MemoryMax in GiB, TasksMax."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "group_vars" / "slurm-login.yml").write_text(
                'cluster_tools_user_slice_limits: {CPUQuota: "800%", MemoryMax: 64G, TasksMax: 4096, IOAccounting: "yes"}\n'
            )
            self.assertEqual(sf.facts(config)["login"], {"cpus": 8, "memory_gib": 64, "tasks": 4096})
            (config / "group_vars" / "slurm-login.yml").write_text(
                "cluster_tools_user_slice_limits: {CPUQuota: 250%, MemoryMax: 512M}\n"
            )
            self.assertEqual(
                sf.facts(config)["login"],
                {"cpus": 2.5, "memory_gib": 0.5, "tasks": 4096},
                "a limit the site leaves is deepops' default",
            )
            (config / "group_vars" / "slurm-login.yml").write_text(
                "cluster_tools_user_slice_limits: {MemoryMax: null, TasksMax: null}\n"
            )
            self.assertEqual(sf.facts(config)["login"], {"cpus": 16}, "a null drops a default")

    def test_a_roles_own_limits_beside_everyones(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "group_vars" / "slurm-login.yml").write_text(
                'cluster_tools_user_slice_limits: {CPUQuota: "800%", TasksMax: 4096}\n'
                'cluster_tools_user_slice_role_limits: {admin: {CPUQuota: "1600%"}}\n'
            )
            self.assertEqual(
                sf.facts(config)["login"],
                {"cpus": 8, "memory_gib": 32, "tasks": 4096, "by_role": {"admin": {"cpus": 16}}},
            )

    def test_the_directories_each_login_has_its_own_of(self):
        """roles/login_private_dirs' directories, public, only while its switch is on."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "slurm_enable_login_private_dirs: true\n"
            )
            every = sf.facts(config)
            want = {"cpus": 16, "memory_gib": 32, "tasks": 4096, "private_dirs": ["/tmp", "/var/tmp"]}
            self.assertEqual(every["login"], want)
            self.assertEqual(sf.public(every)["login"], want)
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "slurm_enable_login_private_dirs: true\nlogin_private_dirs_activation: window\n"
            )
            every = sf.facts(config)
            self.assertEqual(sf.public(every)["login"], {**want, "private_dirs_window": True})

    def test_a_component_is_where_some_host_runs_it(self):
        """What a page says a cluster runs is the component table's: standalone servers,
        their own Slurm clusters too, switch it for server-cluster, and a switch on for a
        group with no host runs nothing."""
        servers = "[server-cluster]\nh1\nh2\n[slurm-cluster:children]\nserver-cluster\n"
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as none:
            config = site(tmp)
            (config / "inventory").write_text(servers)
            (config / "group_vars" / "server-cluster.yml").write_text(
                "server_enable_login_private_dirs: true\nserver_enable_ingress_policy: true\n"
            )
            on = sf.facts(config)
            config = site(none)
            (config / "inventory").write_text(servers)
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "slurm_enable_login_private_dirs: true\n"
            )
            off = sf.facts(config)
        self.assertEqual(on["login"].get("private_dirs"), ["/tmp", "/var/tmp"])
        self.assertIs(on["policy"]["ports_closed"], True)
        self.assertNotIn("private_dirs", off["login"])
        self.assertIs(off["policy"]["ports_closed"], False)

    def test_what_one_person_may_hold_in_the_temporary_folders(self):
        """roles/local_tmp's limit, the login nodes' own over the cluster's; a 0 is none."""
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            (config / "group_vars" / "slurm-cluster.yml").write_text(
                "local_tmp_person_gib: 20\nlocal_tmp_person_files: 500000\n"
            )
            every = sf.facts(config)
            self.assertEqual(every["login"]["tmp"], {"gib": 20, "files": 500000})
            self.assertEqual(sf.public(every)["login"]["tmp"], {"gib": 20, "files": 500000})
            (config / "group_vars" / "slurm-login.yml").write_text(
                "local_tmp_person_gib: 50\nlocal_tmp_person_files: 0\n"
            )
            self.assertEqual(sf.facts(config)["login"]["tmp"], {"gib": 50})

    def test_the_login_nodes_get_deepops_limits_by_default(self):
        """cluster_tools_user_slice_limits_defaults, the same on every cluster."""
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sf.facts(site(tmp))["login"], {"cpus": 16, "memory_gib": 32, "tasks": 4096})


class Threads(unittest.TestCase):
    def test_the_knobs_are_public_with_kind_reader_and_default(self):
        """roles/user_environment_defaults' table; the site's own replaces it."""
        with tempfile.TemporaryDirectory() as tmp:
            every = sf.facts(site(tmp))
            omp = next(v for v in every["threads"]["variables"] if v["name"] == "OMP_NUM_THREADS")
            self.assertEqual((omp["kind"], omp["value"]), ("threads", "{n}"))
            self.assertTrue(omp["reader"] and omp["default"])
            self.assertEqual(sf.public(every)["threads"], every["threads"])
            config = site(tmp + "/b", all_yml="user_environment_cpu_knobs: [{name: MAX_JOBS, kind: build}]\n")
            self.assertEqual(
                sf.facts(config)["threads"],
                {
                    "variables": [
                        {"name": "MAX_JOBS", "kind": "build", "value": "{n}", "reader": "", "default": ""}
                    ]
                },
            )


class PublicAllowList(unittest.TestCase):
    def test_only_allowed_keys_and_fields_reach_the_public_file(self):
        every = {
            "commands": {"sq": {"summary": "s", "usage": "sq", "options": [], "internal": 1}},
            "policy": {
                "stale_days": 60,
                "grace_days": 14,
                "warn_fraction": 0.9,
                "idle_hours": 2,
                "actions_days": 7,
                "cancel_after_hours": 6,
                "leave_grace_days": 60,
                "shared_stale_days": 60,
                "interactive_team_qos": True,
                "submit_holds_disk": True,
                "extra": 1,
            },  # fmt: skip
            "chat": {"channels": {"admin": "#x"}, "admin_group": "@ops", "admin_group_id": "S0"},
            "bot": {"command": "/c", "subcommands": [], "token": "x"},
            "reports": {"usage": "hourly", "weekly": "Mon", "disk": "daily", "host": "h"},
            "report_titles": {"usage": "Daily GPU usage", "host": "h"},
            "schedules": {"scratch_purge": "*-*-* 03:30:00", "host": "h"},
            "quotas": {"hosts": {"n": {}}},
            "anything_new": {"a": 1},
        }
        out = sf.public(every)
        self.assertEqual(set(out), set(sf.PUBLIC))
        self.assertEqual(set(out["commands"]["sq"]), {"summary", "usage", "options"})
        self.assertEqual(
            set(out["policy"]),
            {
                "stale_days",
                "grace_days",
                "warn_fraction",
                "idle_hours",
                "actions_days",
                "leave_grace_days",
                "shared_stale_days",
                "interactive_team_qos",
                "submit_holds_disk",
            },
        )
        self.assertEqual(out["chat"], {"channels": {"admin": "#x"}, "admin_group": "@ops"})
        self.assertEqual(set(out["bot"]), {"command", "subcommands"})
        self.assertEqual(set(out["reports"]), {"usage", "weekly", "disk"})
        self.assertEqual(out["report_titles"], {"usage": "Daily GPU usage"})
        self.assertEqual(out["schedules"], {"scratch_purge": "*-*-* 03:30:00"})
        self.assertEqual(set(out["commands"]["sq"]) - {"summary_ko"}, {"summary", "usage", "options"})

    def test_the_allow_list_holds_nothing_private(self):
        self.assertFalse({"slack", "quotas"} & set(sf.PUBLIC), "limits stay in the private file")
        self.assertEqual(
            sf.PUBLIC["chat"], {"channels", "admin_group", "kept"}, "the group's ID stays private"
        )


class Check(unittest.TestCase):
    def test_check_names_a_stale_file_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = site(tmp)
            out = Path(tmp) / "pub.json"
            self.assertEqual(sf.main(["--config", str(config), "--public", str(out)]), 0)
            self.assertEqual(sf.main(["--config", str(config), "--public", str(out), "--check"]), 0)
            out.write_text("{}\n")
            self.assertEqual(sf.main(["--config", str(config), "--public", str(out), "--check"]), 1)
            self.assertEqual(out.read_text(), "{}\n")

    def test_no_site_config_is_refused_not_published_as_the_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, said = Path(tmp) / "pub.json", io.StringIO()
            with contextlib.redirect_stderr(said):
                self.assertEqual(sf.main(["--config", str(Path(tmp) / "none"), "--public", str(out)]), 2)
            self.assertIn("no site config", said.getvalue())
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
