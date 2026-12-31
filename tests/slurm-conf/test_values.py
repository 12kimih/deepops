#!/usr/bin/env python3
"""slurm_conf_values, slurm_kill_wait, slurm_conf_node_values: the one reading of a
setting, as Slurm reads the file, for the plays and the docs alike (2026-12-09: the
plays read KillWait with ^KillWait=, the docs with their own pattern)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

conf = in_tree.load("plugins/filter/slurm_conf.py")


class Values(unittest.TestCase):
    def test_a_setting_as_slurm_reads_it(self):
        text = 'killwait = 120  # seconds\nRebootProgram="/bin/systemctl reboot"\nKillWait=90\n'
        v = conf.slurm_conf_values(text)
        self.assertEqual(v["killwait"], "90", "the last one wins")
        self.assertEqual(v["rebootprogram"], "/bin/systemctl reboot", "quotes off")
        self.assertEqual(conf.slurm_kill_wait("KillWait = 120 # note\n"), 120)
        self.assertEqual(conf.slurm_kill_wait(""), 30, "Slurm's default")

    def test_a_time_limit_in_each_of_slurms_forms(self):
        cases = {"60": 3600, "30:00": 1800, "04:00:00": 14400, "2-12": 216000, "1-00:30": 88200,
                 "7-00:00:00": 604800, "UNLIMITED": None, "": None}  # fmt: skip
        self.assertEqual({t: conf.slurm_time_seconds(t) for t in cases}, cases)
        for bad in ("1d", "a-b", "1:2:3:4"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                conf.slurm_time_seconds(bad)

    def test_the_qos_its_partitions_name(self):
        text = (
            "PartitionName=DEFAULT AllowQos=ALL\nPartitionName=a QOS=part AllowQos=low,High\n"
            "PartitionName=b DenyQos=long\nQOS=no\n"
        )
        self.assertEqual(conf.slurm_conf_qos(text), ["high", "long", "low", "part"])

    def test_the_accounting_files_default_qos(self):
        default = conf.slurm_accounting_default_qos
        self.assertEqual(default({"accounts": {"root": {"qos": ["low"], "default_qos": "low"}}}), "low")
        self.assertEqual(
            [default(s) for s in (None, {}, {"accounts": {"root": {"qos": ["normal"]}}})], [""] * 3
        )

    def test_the_backfill_window_covers_the_longest_time_limit(self):
        bf = conf.slurm_backfill_parameters
        self.assertIsNone(bf([{"PartitionName": "a", "MaxTime": "1-00:00:00"}]), "Slurm's default suffices")
        self.assertEqual(
            bf([{"MaxTime": "1-0"}, {"MaxTime": "7-00:00:00"}]), ["bf_window=10080", "bf_resolution=420"]
        )
        self.assertEqual(
            bf([{"PartitionName": "a"}], {"MaxTime": "30-0"}), ["bf_window=43200", "bf_resolution=1800"]
        )
        self.assertEqual(
            bf([{"MaxTime": "60"}, {}]), ["bf_window=43200", "bf_resolution=1800"], "no MaxTime: unlimited"
        )
        self.assertEqual(
            bf([{"PartitionName": "a", "maxtime": "14-0"}], {"MaxTime": "1-0"}),
            ["bf_window=20160", "bf_resolution=840"],
            "a key in any case",
        )
        self.assertEqual(bf([{"MaxTime": "INFINITE"}]), ["bf_window=43200", "bf_resolution=1800"])
        self.assertEqual(bf([{"MaxTime": "90-0"}]), ["bf_window=43200", "bf_resolution=1800"], "Slurm's most")

    def test_a_shared_default_time_never_passes_a_partitions_max_time(self):
        """Slurmctld logged "partition maint DefaultTime exceeds MaxTime
        (720 > 240)" for the shared twelve hours on a four-hour partition."""
        shared = {"DefaultTime": "12:00:00"}
        short = conf.slurm_partition_settings([shared, {}, {"PartitionName": "p", "MaxTime": "04:00:00"}])
        self.assertNotIn("DefaultTime", short, "the partition's MaxTime is its default")
        long = conf.slurm_partition_settings([shared, {}, {"PartitionName": "p", "MaxTime": "1-00:00:00"}])
        self.assertEqual(long["DefaultTime"], "12:00:00")
        open_ = conf.slurm_partition_settings([shared, {}, {"PartitionName": "p", "MaxTime": "UNLIMITED"}])
        self.assertEqual(open_["DefaultTime"], "12:00:00")
        with self.assertRaises(conf.Error):
            conf.slurm_partition_settings(
                [shared, {}, {"PartitionName": "p", "MaxTime": 60, "DefaultTime": 120}]
            )

    def test_a_partitions_value_and_the_default_lines(self):
        text = "PartitionName=DEFAULT MaxTime=7-0\nPartitionName=a Nodes=n1\nPartitionName=b Nodes=n2 MaxTime=60\n"
        self.assertEqual(conf.slurm_partition_values(text, "MaxTime"), {"a": "7-0", "b": "60"})
        # Each holds for the lines after it, until the next.
        text = "PartitionName=DEFAULT MaxTime=1-0\nPartitionName=a\nPartitionName=DEFAULT MaxTime=7-0\nPartitionName=b\n"
        self.assertEqual(conf.slurm_partition_values(text, "MaxTime"), {"a": "1-0", "b": "7-0"})

    def test_each_node_of_a_line_gets_its_value(self):
        text = "NodeName=n[1-2] CPUs=4 TmpDisk=100\nNodeName=n3 CPUs=4\n"
        self.assertEqual(conf.slurm_conf_node_values(text, "TmpDisk"), {"n1": "100", "n2": "100"})

    def test_another_file_reads_by_its_own_parameters(self):
        self.assertEqual(conf.slurm_conf_values("PluginDir = /usr/lib/slurm\n", "slurmdbd.conf"),
                         {"plugindir": "/usr/lib/slurm"})  # fmt: skip


class RootsQos(unittest.TestCase):
    def test_a_qos_the_root_account_alone_lists_is_told_to_nobody(self):
        accounts = {"root": {"qos": ["low", "urgent"]}, "all": {"qos": ["low", "high"]}, "bare": None}
        self.assertEqual(conf.slurm_accounting_roots_qos({"accounts": accounts}), ["urgent"])
        self.assertEqual(conf.slurm_accounting_roots_qos(None), [])

    def test_the_rest_is_told_in_the_sites_order(self):
        values = role_variables("slurm")
        values.update(slurm_accounting_file="f", slurm_qos_shown=["low", "medium", "high", "lab", "urgent"],
                      slurm_accounting_declared={"accounts": {"root": {"qos": ["low", "urgent"]}, "all": {"qos": ["low"]}}})  # fmt: skip
        self.assertEqual(render(values["_slurm_qos_told"], values), ["low", "medium", "high", "lab"])


if __name__ == "__main__":
    unittest.main()
