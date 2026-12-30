#!/usr/bin/env python3
"""roles/slurm's config files from settings (plugins/filter/slurm_conf.py): every key
checked against Slurm's parameters, the site's settings over deepops' defaults, the
role's own values fixed, and a site's own files compared setting by setting.

The equivalence case is the one a site meets moving from its own files to the role's:
fixtures/ holds a site's slurm.conf, cgroup.conf, gres.conf, mpi.conf and slurmdbd.conf, and
fixtures/settings.yml the settings that say the same; the role's templates rendered with
them must differ in nothing (roles/slurm/tasks/conf-compare.yml runs the same check on
a real site). Run with Ansible's Python; no host is contacted.
"""

import importlib.util
import os
import re
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, role_variables, same_name  # noqa: E402

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
ROLE = ROOT / "roles/slurm"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
spec = importlib.util.spec_from_file_location("slurm_conf", ROOT / "plugins/filter/slurm_conf.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)
FILES = ("slurm.conf", "cgroup.conf", "gres.conf", "mpi.conf", "slurmdbd.conf")


def facts(cpus=8, sockets=1, cores=4, threads=2, mb=2048, gpus=2):
    return {
        "ansible_local": {
            "memory": {"total_mb": mb},
            "topology": {
                "cpu_topology": {
                    "logical_cpus": str(cpus),
                    "sockets": str(sockets),
                    "cores_per_socket": str(cores),
                    "threads_per_core": str(threads),
                },
            },
            "gpus": {"count": gpus, "device_ids": ["0x0000"] * gpus},
        }
    }


def variables(site=None, hosts=None, **overrides):
    """The role's variables with SITE (group_vars) over them; HOSTS each node's host_vars,
    as hostvars[node] reads them (group_vars under host_vars)."""
    site = site or {}
    nodes = hosts or {"node01": {}}
    values = {
        **role_variables("slurm"),
        **site,
        "groups": {"slurm-master": ["ctl01"], "slurm-node": list(nodes)},
        "slurm_db_password": "@slurm_db_password@",
        "slurm_job_private_dirs": [],
        **overrides,
    }
    values["hostvars"] = {n: {**values, "ansible_facts": facts(), **h} for n, h in nodes.items()}
    return values


def rendered(conf, values):
    return render((ROLE / "templates/etc/slurm" / conf).read_text(), values)


def lines(text):
    return [x for x in text.splitlines() if x and not x.startswith("#")]


class DefaultQos(unittest.TestCase):
    """2026-12-26: slurmdbd makes the QoS `normal` anew at each start unless DefaultQOS names
    the site's own, so one deleted at a deploy was back at the next restart."""

    def line(self, default, **site):
        values = variables({"_slurm_accounting_default_qos": default, **site})
        values["slurm_db_password"] = "x"
        return [x for x in lines(rendered("slurmdbd.conf", values)) if x.startswith("DefaultQOS")]

    def test_slurmdbd_keeps_the_accounting_files_own(self):
        self.assertEqual(self.line("low"), ["DefaultQOS=low"])
        self.assertEqual(self.line("low", slurm_dbd_conf={"DefaultQOS": "x"}), ["DefaultQOS=x"])
        self.assertEqual(self.line(""), [])


class Retention(unittest.TestCase):
    """Every kind of accounting record kept 24 months, archived first;
    one figure (slurm_db_keep_months)."""

    def dbd(self, **site):
        values = variables(site)
        values["slurm_db_password"] = "x"
        return [x for x in lines(rendered("slurmdbd.conf", values)) if x.startswith(("Purge", "Archive"))]

    def test_one_figure_for_every_record_each_archived_first(self):
        got = self.dbd(slurm_db_keep_months=24, slurm_db_archive_dir="/srv/archive")
        self.assertIn("ArchiveDir=/srv/archive", got)
        for purge, archive in sc.DB_RECORDS:
            self.assertIn(f"{purge}=24months", got)
            self.assertIn(f"{archive}=YES", got)
        self.assertEqual(len(got), 1 + 2 * len(sc.DB_RECORDS))

    def test_two_years_by_default_none_at_zero_and_a_sites_own_key_wins(self):
        self.assertIn("PurgeJobAfter=24months", self.dbd())
        self.assertEqual(self.dbd(slurm_db_keep_months=0), [])
        got = self.dbd(slurm_db_keep_months=24, slurm_dbd_conf={"PurgeStepAfter": "6months"})
        self.assertIn("PurgeStepAfter=6months", got)

    def test_refused_where_it_cannot_mean_anything(self):
        with self.assertRaises(sc.Error):
            sc.slurm_dbd_retention(-1, "/a")
        with self.assertRaises(sc.Error):
            sc.slurm_dbd_retention(24, "relative")


class Settings(unittest.TestCase):
    def test_a_later_layer_wins_and_null_leaves_a_key_out(self):
        out = sc.slurm_settings(
            [{"KillWait": 30, "MinJobAge": 300}, {"KillWait": 120, "MinJobAge": None}], "slurm.conf"
        )
        self.assertEqual(out, {"KillWait": 120})

    def test_keys_are_slurms_in_any_case_spelt_as_slurm_spells_them(self):
        self.assertEqual(list(sc.slurm_settings([{"waittime": 0}], "slurm.conf")), ["WaitTime"])
        self.assertEqual(
            list(sc.slurm_settings([{"DefCpuPerGPU": 4}], "slurm.conf", "partition")), ["DefCPUPerGPU"]
        )

    def test_a_misspelt_misplaced_or_defunct_key_is_refused(self):
        for layer, part, why in (
            ({"KilWait": 30}, "global", "not a global parameter"),
            ({"Weight": 1}, "global", "not a global parameter"),  # a node's
            ({"AccountingStorageUser": "slurm"}, "global", "defunct"),
        ):
            with self.subTest(layer=layer), self.assertRaisesRegex(sc.Error, why):
                sc.slurm_settings([layer], "slurm.conf", part)
        with self.assertRaisesRegex(sc.Error, "defunct"):
            sc.slurm_settings([{"CgroupAutomount": True}], "cgroup.conf")

    def test_the_roles_own_values_cannot_be_overridden(self):
        with self.assertRaisesRegex(sc.Error, "TmpFS is set by roles/slurm"):
            sc.slurm_settings([{"tmpfs": "/tmp"}], "slurm.conf", fixed={"TmpFS": "/x"})
        out = sc.slurm_settings([{"KillWait": 1}], "slurm.conf", fixed={"TmpFS": "", "ClusterName": "c"})
        self.assertEqual(out, {"ClusterName": "c", "KillWait": 1}, "an empty fixed value leaves the key out")

    def test_lines_in_order_lists_flags_quotes_and_repeated_keys(self):
        settings = sc.slurm_settings(
            [{"SlurmctldHost": ["a", "b"], "SelectTypeParameters": ["x", "y"], "RebootProgram": "/bin/systemctl reboot"},
             {"AllowSpecResourcesUsage": False}],
            "slurm.conf",
        )  # fmt: skip
        self.assertEqual(
            sc.slurm_lines(settings, "slurm.conf"),
            ["AllowSpecResourcesUsage=NO", 'RebootProgram="/bin/systemctl reboot"',
             "SelectTypeParameters=x,y", "SlurmctldHost=a", "SlurmctldHost=b"],
        )  # fmt: skip

    def test_a_record_starts_with_its_name(self):
        node = sc.slurm_settings([{"Weight": 1, "NodeName": "n1", "CPUs": 2}], "slurm.conf", "node")
        self.assertEqual(sc.slurm_record(node, "slurm.conf", "node"), "NodeName=n1 CPUs=2 Weight=1")
        with self.assertRaisesRegex(sc.Error, "needs PartitionName"):
            sc.slurm_record({"Nodes": "ALL"}, "slurm.conf", "partition")


class Values(unittest.TestCase):
    def test_what_slurms_parser_would_cut_is_refused(self):
        # parse_config.c ends the line at an unescaped '#' and drops backslashes, so
        # MailProg=/usr/local/bin/mail#wrap ran /usr/local/bin/mail with no error.
        for value in ("/usr/local/bin/mail#wrap", "C:\\x", 'a "b" c', "one\ntwo"):
            with self.subTest(value=value), self.assertRaisesRegex(Exception, "a Slurm value cannot hold"):
                sc.slurm_lines({"MailProg": value}, "slurm.conf")
        self.assertEqual(
            sc.slurm_lines({"MailProg": "/usr/bin/x y"}, "slurm.conf"), ['MailProg="/usr/bin/x y"']
        )

    def test_a_refused_password_is_named_and_not_shown(self):
        settings = sc.slurm_settings([{"StoragePass": "se#cret"}], "slurmdbd.conf")
        with self.assertRaises(Exception) as refused:
            sc.slurm_lines(settings, "slurmdbd.conf")
        self.assertRegex(str(refused.exception), "^StoragePass: a Slurm value cannot hold '#'$")


class Hardware(unittest.TestCase):
    def test_as_slurmd_reports_it_memory_in_whole_gib(self):
        host = {"ansible_facts": facts(cpus=96, sockets=2, cores=48, threads=1, mb=515_900, gpus=8)}
        self.assertEqual(
            sc.slurm_node_hardware(host, True, 4096),
            {"CPUs": 96, "Boards": 1, "SocketsPerBoard": 2, "CoresPerSocket": 48, "ThreadsPerCore": 1,
             "RealMemory": 515_072, "Gres": "gpu:8", "TmpDisk": 4096},
        )  # fmt: skip

    def test_gres_counts_the_nodes_gres_conf_lines_by_type(self):
        host = {
            "ansible_facts": facts(),
            "slurm_gres": [
                {"Name": "gpu", "Type": "a", "File": "/dev/nvidia[0-2]"},
                {"Name": "gpu", "Type": "a", "File": "/dev/nvidia3"},
                {"Name": "gpu", "Type": "b", "Count": 2},
            ],
        }
        self.assertEqual(sc.slurm_node_hardware(host)["Gres"], ["gpu:a:4", "gpu:b:2"])
        self.assertNotIn("Gres", sc.slurm_node_hardware(host, manage_gpus=False))


class Diff(unittest.TestCase):
    def test_the_same_settings_however_written(self):
        old = 'KillWait=120\nwaittime=0\nRebootProgram="/bin/systemctl reboot"  # x\nPartitionName=p Nodes=n[1-2] Default=yes\n'
        new = 'WaitTime = 0\nKillWait=120\nRebootProgram="/bin/systemctl reboot"\nPartitionName=p Default=YES Nodes=n1,n2\n'
        self.assertEqual(sc.slurm_conf_diff(old, new, "slurm.conf"), [])

    def test_every_global_node_partition_and_gres_difference(self):
        old = "MinJobAge=120\nNodeName=n1 CPUs=8 Weight=1\nPartitionName=p Nodes=n1 MaxTime=1-0\n"
        new = "NodeName=n1 CPUs=8 Weight=2\nPartitionName=p Nodes=n1\nPartitionName=q Nodes=n1\n"
        self.assertEqual(
            [sc.slurm_conf_difference_line(d) for d in sc.slurm_conf_diff(old, new, "slurm.conf")],
            ["slurm.conf: MinJobAge: 120 -> (unset)", "node n1: Weight: 1 -> 2",
             "partition p: MaxTime: 1-0 -> (unset)", "partition q: Nodes: (unset) -> n1",
             "partition q: PartitionName: (unset) -> q"],
        )  # fmt: skip
        gres = sc.slurm_conf_diff(
            "NodeName=n1 Name=gpu Type=a File=/dev/nvidia0 Cores=0-3\n",
            "NodeName=n1 Name=gpu Type=a File=/dev/nvidia0 Cores=0-7\n",
            "gres.conf",
        )
        self.assertEqual([(d["key"], d["old"], d["new"]) for d in gres], [("Cores", "0-3", "0-7")])

    def test_nodes_listed_together_or_apart_compare_node_by_node(self):
        # slurm.conf(5): a NodeName list gives each node the same values; Sockets is
        # SocketsPerBoard on one board; CPUs left out is the product; State is UNKNOWN.
        old = "NodeName=n[1-2] Sockets=2 CoresPerSocket=4 ThreadsPerCore=2 RealMemory=9 State=UNKNOWN\n"
        new = "".join(
            f"NodeName={n} CPUs=16 SocketsPerBoard=2 CoresPerSocket=4 ThreadsPerCore=2 RealMemory=9\n"
            for n in ("n1", "n2")
        )
        diff = sc.slurm_conf_diff(old, new, "slurm.conf")
        self.assertEqual({d["where"] for d in diff}, {"node n1", "node n2"})
        self.assertTrue(all(d.get("same") for d in diff), diff)
        self.assertEqual(sc.slurm_conf_risky(diff), [])
        fewer = sc.slurm_conf_diff(old, new.replace("CPUs=16", "CPUs=8", 1), "slurm.conf")
        self.assertEqual([r["change"] for r in sc.slurm_conf_risky(fewer)], ["node n1: CPUs=8"])
        gone = sc.slurm_conf_diff(old, new.splitlines()[0] + "\n", "slurm.conf")
        self.assertIn("node n2: NodeName=(unset)", [r["change"] for r in sc.slurm_conf_risky(gone)])
        defaults = "NodeName=DEFAULT RealMemory=9\nNodeName=n1 CPUs=2\n"
        self.assertIn(("node", "DEFAULT"), sc.slurm_conf_parse(defaults, "slurm.conf")["records"])

    def test_naming_the_cgroup_plugin_autodetect_found_is_no_risk(self):
        """CgroupPlugin left out is autodetect: naming cgroup/v2 on nodes that run the
        unified hierarchy keeps every running step where it is; elsewhere, or not known,
        it is refused as before."""
        diff = sc.slurm_conf_diff(
            "ConstrainCores=yes\n", "CgroupPlugin=cgroup/v2\nConstrainCores=yes\n", "cgroup.conf"
        )
        self.assertEqual(
            [r["change"] for r in sc.slurm_conf_risky(diff)], ["cgroup.conf: CgroupPlugin=cgroup/v2"]
        )
        v2 = {"cgroup.conf": {"cgroupplugin": "cgroup/v2"}}
        self.assertEqual(sc.slurm_conf_risky(diff, detected=v2), [])
        named = sc.slurm_conf_diff("CgroupPlugin=autodetect\n", "CgroupPlugin=cgroup/v2\n", "cgroup.conf")
        self.assertEqual(sc.slurm_conf_risky(named, detected=v2), [])
        v1 = sc.slurm_conf_diff("ConstrainCores=yes\n", "CgroupPlugin=cgroup/v1\n", "cgroup.conf")
        self.assertEqual(len(sc.slurm_conf_risky(v1, detected=v2)), 1)

    def test_a_gres_line_naming_several_nodes_is_one_per_node(self):
        old = "NodeName=g[1-2] Name=gpu Type=a File=/dev/nvidia[0-7]\n"
        new = "NodeName=g1 Name=gpu Type=a File=/dev/nvidia[0-7]\nNodeName=g2 Name=gpu Type=a File=/dev/nvidia[0-7]\n"
        self.assertEqual(sc.slurm_conf_diff(old, new, "gres.conf"), [])

    def test_a_line_continued_with_a_backslash_is_one_line(self):
        # parse_config.c _get_next_line: the comment goes first, then an odd number of
        # trailing backslashes joins the next line, less the last backslash.
        old = "PartitionName=p Nodes=n1 MaxTime=1-0 \\\n   PriorityTier=3 \\  \n   QOS=q\n"
        new = "PartitionName=p Nodes=n1 MaxTime=1-0 PriorityTier=3 QOS=q\n"
        self.assertEqual(sc.slurm_conf_diff(old, new, "slurm.conf"), [])
        self.assertEqual(
            sc._logical_lines("A=1 \\\\\nB=2\nC=3 # d \\\nE=4\nF=\\# g\n"),
            ["A=1 \\\\", "B=2", "C=3 ", "E=4", "F=\\# g"],
        )

    def test_the_cluster_name_in_either_case_is_one_name(self):
        diff = sc.slurm_conf_diff("ClusterName=Site_A\n", "ClusterName=site_a\n", "slurm.conf")
        self.assertTrue(diff[0].get("same"))
        self.assertEqual(sc.slurm_conf_risky(diff), [])
        other = sc.slurm_conf_diff("ClusterName=site_a\n", "ClusterName=site_b\n", "slurm.conf")
        self.assertEqual(len(sc.slurm_conf_risky(other)), 1)


class Equivalence(unittest.TestCase):
    """fixtures/: a site's own files, and the settings that say the same."""

    @classmethod
    def setUpClass(cls):
        cls.settings = yaml.safe_load((FIXTURES / "settings.yml").read_text())

    def test_the_roles_rendering_of_the_settings_says_what_the_sites_files_say(self):
        values = variables(self.settings["group_vars"], self.settings["hosts"])
        for conf in FILES:
            with self.subTest(conf=conf):
                diff = sc.slurm_conf_diff((FIXTURES / conf).read_text(), rendered(conf, values), conf)
                # A site file that writes Slurm's default out says the same as a rendering
                # that leaves it out (the role restates none).
                self.assertEqual([sc.slurm_conf_difference_line(d) for d in diff if not d.get("same")], [])

    def test_a_setting_left_out_is_a_difference(self):
        own = {k: v for k, v in self.settings["group_vars"]["slurm_conf"].items() if k != "MinJobAge"}
        site = {**self.settings["group_vars"], "slurm_conf": own}
        values = variables(site, self.settings["hosts"])
        diff = sc.slurm_conf_diff(
            (FIXTURES / "slurm.conf").read_text(), rendered("slurm.conf", values), "slurm.conf"
        )
        self.assertEqual(
            [(d["key"], d["old"], d["new"]) for d in diff if not d.get("same")], [("MinJobAge", "120", None)]
        )

    def test_a_default_written_out_or_left_out_is_the_same_to_slurm(self):
        """The role restates no Slurm default. Dropping such a line
        (a plugin of none included) is listed, the same to Slurm, and refused nowhere."""
        old = "AuthType=auth/munge\nSwitchType=switch/none\nSlurmctldPort=6817\nMinJobAge=120\n"
        diff = sc.slurm_conf_diff(old, "MinJobAge=120\n", "slurm.conf")
        self.assertEqual(
            [sc.slurm_conf_difference_line(d) for d in diff],
            ["slurm.conf: AuthType: auth/munge -> (unset), the same to Slurm",
             "slurm.conf: SlurmctldPort: 6817 -> (unset), the same to Slurm",
             "slurm.conf: SwitchType: switch/none -> (unset), the same to Slurm"],
        )  # fmt: skip
        self.assertEqual(sc.slurm_conf_risky(diff), [])
        changed = sc.slurm_conf_diff("AuthType=auth/munge\n", "AuthType=auth/slurm\n", "slurm.conf")
        self.assertEqual(len(sc.slurm_conf_risky(changed)), 1, "a real change of a risky key stays refused")
        secret = sc.slurm_conf_diff("AccountingStoragePass=/var/run/munge/munge.socket.2\n", "", "slurm.conf")
        self.assertEqual(sc.slurm_conf_difference_line(secret[0]),
                         "slurm.conf: AccountingStoragePass: (secret) -> (unset), the same to Slurm")  # fmt: skip

    def test_a_spelling_or_default_the_system_reads_alike_is_the_same(self):
        """The hand-kept files' spellings against the role's: /var/run is /run, a bare
        AuthInfo is a socket, a bare JobAcctGatherFrequency is the task interval, DbdAddr
        left out is DbdHost, and a partition's State=UP and OverSubscribe=NO are Slurm's."""
        cases = [
            (
                "slurm.conf",
                "SlurmctldPidFile=/var/run/slurmctld/x.pid\n",
                "SlurmctldPidFile=/run/slurmctld/x.pid\n",
            ),
            ("slurm.conf", "JobAcctGatherFrequency=30\nPriorityCalcPeriod=5\nPriorityMaxAge=7-0\n", ""),
            (
                "slurmdbd.conf",
                "AuthInfo=/var/run/munge/munge.socket.2\nDbdHost=m\nDbdAddr=m\n",
                "DbdHost=m\n",
            ),
            (
                "slurm.conf",
                "PartitionName=p Nodes=n1 State=UP OverSubscribe=NO\n",
                "PartitionName=p Nodes=n1\n",
            ),
        ]
        for conf, old, new in cases:
            with self.subTest(conf=conf, old=old):
                diff = sc.slurm_conf_diff(old, new, conf)
                self.assertTrue(
                    all(d.get("same") for d in diff), [sc.slurm_conf_difference_line(d) for d in diff]
                )
                self.assertEqual(sc.slurm_conf_risky(diff), [])
        # Listed all the same: slurmctld shows the value as written, and the restart's guard
        # lets a setting change only where a difference names it (2026-12-10, ARA 1141:
        # the pid files' spelling vanished from the list and the guard undid the switch).
        pid = sc.slurm_conf_diff(cases[0][1], cases[0][2], "slurm.conf")
        self.assertEqual([(d["key"], d["old"], d["new"], d.get("same")) for d in pid],
                         [("SlurmctldPidFile", "/var/run/slurmctld/x.pid", "/run/slurmctld/x.pid", True)])  # fmt: skip
        moved = sc.slurm_conf_diff("DbdHost=m\nDbdAddr=other\n", "DbdHost=m\n", "slurmdbd.conf")
        self.assertFalse(moved[0].get("same"), "an address other than DbdHost is a change")

    def test_a_port_at_slurms_default_is_left_out(self):
        self.assertEqual(sc.slurm_unless_default(6817, "slurm.conf", "SlurmctldPort"), "")
        self.assertEqual(sc.slurm_unless_default(7817, "slurm.conf", "SlurmctldPort"), 7817)


class Role(unittest.TestCase):
    def test_no_default_restates_slurms_own(self):
        """Deepops' defaults state only what differs from Slurm's
        (plugins/filter/slurm_conf.py DEFAULTS, NONE_IS_UNSET): 15 such keys had to be
        nulled one by one by a site that wanted Slurm's defaults."""
        v = role_variables("slurm")
        for conf, defaults in (
            ("slurm.conf", "slurm_conf_defaults"),
            ("cgroup.conf", "slurm_cgroup_conf_defaults"),
            ("mpi.conf", "slurm_mpi_conf_defaults"),
            ("slurmdbd.conf", "slurm_dbd_conf_defaults"),
        ):
            for key, value in (v[defaults] or {}).items():
                with self.subTest(conf=conf, key=key):
                    self.assertNotEqual(str(value), sc.slurm_default(conf, key), "Slurm's default already")
                    self.assertFalse(
                        key.lower() in sc.NONE_IS_UNSET.get(conf, ()) and "none" in str(value).lower(),
                        "a plugin of none is no plugin",
                    )

    def test_every_default_is_a_slurm_key_and_none_is_the_roles(self):
        v = role_variables("slurm")
        for conf, defaults, computed in (
            ("slurm.conf", "slurm_conf_defaults", "_slurm_conf_computed"),
            ("cgroup.conf", "slurm_cgroup_conf_defaults", "_slurm_cgroup_conf_computed"),
            ("gres.conf", "slurm_gres_conf_defaults", "_slurm_gres_conf_computed"),
            ("mpi.conf", "slurm_mpi_conf_defaults", "_slurm_mpi_conf_computed"),
            ("slurmdbd.conf", "slurm_dbd_conf_defaults", "_slurm_dbd_conf_computed"),
        ):
            with self.subTest(conf=conf):
                sc.slurm_settings([v[defaults]], conf)
                sc.slurm_settings([], conf, fixed=v[computed])
                self.assertFalse({k.lower() for k in v[defaults]} & {k.lower() for k in v[computed]})

    def test_pmix_keeps_its_files_where_every_task_can_write(self):
        """2026-12-13: without PMIxCliTmpDirBase the pmix plugin names TmpFS, the private
        directories' base only root writes, and Open MPI 4 hung in MPI_Init under srun."""
        private = role_variables("slurm_paths")["slurm_job_private_dirs"]
        self.assertEqual(
            lines(rendered("mpi.conf", variables(slurm_job_private_dirs=private))), ["PMIxCliTmpDirBase=/tmp"]
        )
        self.assertEqual(lines(rendered("mpi.conf", variables())), [], "TmpFS is Slurm's own then")
        with self.assertRaises(sc.Error):
            sc.slurm_settings([{"PMIxTmpDirBase": "/tmp"}], "mpi.conf")

    def test_the_default_partition_and_node(self):
        conf = lines(
            rendered("slurm.conf", variables(hosts={"node01": {"ansible_facts": facts(cpus=16, cores=8)}}))
        )
        self.assertIn(
            "NodeName=node01 Boards=1 CoreSpecCount=2 CoresPerSocket=8 CPUs=16 Gres=gpu:2 RealMemory=2048 SocketsPerBoard=1"
            " ThreadsPerCore=2 Weight=2",
            conf,
        )
        self.assertIn(
            "PartitionName=batch Default=YES DefaultTime=12:00:00 DefCPUPerGPU=4 DefMemPerCPU=160 MaxTime=7-00:00:00"
            " Nodes=ALL",
            conf,
        )

    def test_policy_then_host_over_what_the_role_measures(self):
        hosts = {
            "node01": {
                "slurm_node_policy": {"RealMemory": 1000, "Weight": 5},
                "slurm_node_conf": {"Weight": 7, "Gres": None},
            }
        }
        node = next(
            x for x in lines(rendered("slurm.conf", variables(hosts=hosts))) if x.startswith("NodeName=")
        )
        self.assertIn("RealMemory=1000", node)
        self.assertIn("Weight=7", node)
        self.assertNotIn("Gres=", node)

    def test_a_sites_typo_fails_the_rendering(self):
        with self.assertRaisesRegex(Exception, "KilWait is not a global parameter"):
            rendered("slurm.conf", variables({"slurm_conf": {"KilWait": 30}}))

    def test_tres_lists_each_gpu_type_of_the_nodes_gres_lines(self):
        hosts = {"a": {"slurm_gres": [{"Name": "gpu", "Type": "y", "File": "/dev/nvidia0"}]},
                 "b": {"slurm_gres": [{"Name": "gpu", "Type": "x", "File": "/dev/nvidia0"}]}}  # fmt: skip
        conf = lines(rendered("slurm.conf", variables(hosts=hosts)))
        self.assertIn("AccountingStorageTRES=gres/gpu,gres/gpu:x,gres/gpu:y", conf)

    def test_tres_lists_each_license_slurm_conf_declares(self):
        hosts = {"a": {"slurm_gres": [{"Name": "gpu", "Type": "x", "File": "/dev/nvidia0"}]}}
        conf = lines(
            rendered("slurm.conf", variables({"slurm_conf": {"Licenses": "high:64,db:2"}}, hosts=hosts))
        )
        self.assertIn("Licenses=high:64,db:2", conf)
        self.assertIn("AccountingStorageTRES=gres/gpu,gres/gpu:x,license/high,license/db", conf)

    def test_the_accounting_files_own_limits_bring_their_licenses(self):
        """One the site has too stays the site's, once."""
        spec = {
            "qos": {"high": {"jobs": {"cpu": {"max_cpus_per_user": 128}, "gpu": {}}}},
            "accounts": {"a": {"qos_gpus": {"high": {"x": 8}}}},
        }
        for site, listed in (
            ("", "cpu:1000000,high_x:1000000"),
            ("db:2, cpu:9", "db:2,cpu:9,high_x:1000000"),
        ):
            conf = lines(
                rendered(
                    "slurm.conf",
                    variables(
                        {"slurm_conf": {"Licenses": site}, "slurm_accounting_declared": spec},
                        hosts={"a": {"slurm_gres": [{"Name": "gpu", "Type": "x", "File": "/dev/nvidia0"}]}},
                    ),
                )
            )
            self.assertIn(f"Licenses={listed}", conf)
            tracked = next(x for x in conf if x.startswith("AccountingStorageTRES="))
            for name in (one.split(":")[0] for one in listed.split(",")):
                self.assertEqual(tracked.count(f"license/{name}"), 1)

    def test_no_gpus_and_no_licenses_track_nothing_more(self):
        conf = lines(rendered("slurm.conf", variables({"slurm_manage_gpus": False})))
        self.assertFalse([x for x in conf if x.startswith("AccountingStorageTRES=")])

    def test_the_compare_task_renders_both_with_the_password_a_placeholder(self):
        task = next(
            t
            for t in load("roles/slurm/tasks/conf-compare.yml")
            if same_name(t.get("name"), "Compare each site file with the role's rendering")
        )
        self.assertEqual(task["vars"]["slurm_db_password"], "@slurm_db_password@")
        self.assertEqual(sorted(i["conf"] for i in task["loop"]), sorted(FILES))


class Parameters(unittest.TestCase):
    def test_pinned_for_the_slurm_the_role_installs(self):
        self.assertEqual(sc.PARAMETERS["version"], role_variables("slurm")["slurm_version"])

    def test_the_generator_reads_slurms_tables(self):
        spec = importlib.util.spec_from_file_location(
            "slurm_parameters", ROOT / "scripts/deepops/slurm_parameters.py"
        )
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        text = 's_p_options_t slurm_conf_options[] = {\n\t{"KillWait", S_P_UINT16},\n\t{"Old", S_P_STRING, _defunct_option},\n\t{.key = "NodeName", .type = S_P_ARRAY, .handler = _parse},\n\t{NULL}\n};'
        self.assertEqual(
            gen.table(text, "s_p_options_t slurm_conf_options[] = {"),
            {"KillWait": {"type": "uint16", "defunct": False}, "Old": {"type": "string", "defunct": True},
             "NodeName": {"type": "array", "defunct": False}},
        )  # fmt: skip
        self.assertTrue(re.match(r"\d+\.\d+\.\d+$", sc.PARAMETERS["version"]))


if __name__ == "__main__":
    unittest.main()
