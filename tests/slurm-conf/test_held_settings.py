#!/usr/bin/env python3
"""The settings of Slurm's files a site that holds Slurm back still gets (roles/slurm
tasks/settings.yml, plugins/filter/slurm_conf.py slurm_conf_carry).

The role writes slurm.conf whole and for its newest release, so a held site got none of
it: a license the submit policy puts on jobs, or the QoS of a job that names none, waited
for the upgrade. What brings them must change nothing the Slurm that runs cannot take."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, role_variables  # noqa: E402

spec = importlib.util.spec_from_file_location("slurm_conf", ROOT / "plugins/filter/slurm_conf.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

RUNNING = """# written by an older release
ClusterName=c
SchedulerType=sched/backfill   # kept
AccountingStorageTRES=gres/gpu
OldKeyOfThatRelease=1
NodeName=n[1-2] CPUs=8
PartitionName=cpu Nodes=n1 AllowQos=short,long Default=YES  # the CPU one
PartitionName=gpu Nodes=n2
PartitionName=gone Nodes=n2 AllowQos=short
"""
WANTED = """ClusterName=c
SchedulerType=sched/builtin
AccountingStorageTRES=gres/gpu,license/cpu
Licenses=cpu:1000
KillWait=60
UnkillableStepProgram=/etc/slurm/shared/bin/u.sh
SelectType=select/linear
SlurmstepdParameters=x
NodeName=n[1-2] CPUs=16
PartitionName=cpu Nodes=n1 AllowQos=low,high Default=NO
PartitionName=gpu Nodes=n2 AllowQos=low
PartitionName=new Nodes=n2 AllowQos=low
"""
OLD = "26.05.6"


class Carry(unittest.TestCase):
    def test_the_safe_settings_and_no_other_byte(self):
        got = sc.slurm_conf_carry(RUNNING, WANTED, "slurm.conf", OLD)
        self.assertEqual(
            got,
            RUNNING.replace("TRES=gres/gpu", "TRES=gres/gpu,license/cpu")
            .replace("AllowQos=short,long Default=YES  #", "AllowQos=low,high Default=no  #")
            .replace("Nodes=n2\nPartitionName=gone", "Nodes=n2 AllowQos=low\nPartitionName=gone")
            + "KillWait=60\nLicenses=cpu:1000\nUnkillableStepProgram=/etc/slurm/shared/bin/u.sh\n",
        )
        self.assertEqual(
            sc.slurm_conf_carry(got, WANTED, "slurm.conf", OLD), got, "a second run changes nothing"
        )
        kept = "\n".join(sc.slurm_conf_kept(got, WANTED, "slurm.conf", OLD))
        for said in (
            "SchedulerType: sched/backfill -> sched/builtin (names a program",
            "SlurmstepdParameters: (unset) -> x (Slurm 26.05 does not read it, or",
            "node n1: CPUs: 8 -> 16 (a node",
            "partition new:",
            "SelectType: (unset) -> select/linear (when changed, all job information",
        ):
            self.assertIn(said, kept)

    def test_a_few_of_them_by_name(self):
        got = sc.slurm_conf_carry(RUNNING, WANTED, "slurm.conf", OLD, ["Licenses", "SelectType"])
        self.assertEqual(
            got, RUNNING + "Licenses=cpu:1000\n", "a name asked for is no way round what costs jobs"
        )
        self.assertIn(
            "(not asked for", "".join(sc.slurm_conf_kept(got, WANTED, "slurm.conf", OLD, ["Licenses"]))
        )

    def test_a_gpus_cpus_stay_with_the_flag_that_says_how_they_count(self):
        """12 whole cores under CR_ONE_TASK_PER_CORE are 24 CPUs without it: the number alone,
        with the flag kept back, gave each GPU 24 cores (a preview, 2026-12-29)."""
        flag = "SelectTypeParameters=CR_Core_Memory,CR_ONE_TASK_PER_CORE\n"
        running = flag + "PartitionName=gpu Nodes=n2 DefCpuPerGPU=12 AllowQos=short\n"
        wanted = (
            "SelectTypeParameters=CR_Core_Memory\nPartitionName=gpu Nodes=n2 DefCpuPerGPU=24 AllowQos=low\n"
        )
        got = sc.slurm_conf_carry(running, wanted, "slurm.conf", OLD)
        self.assertEqual(got, running.replace("AllowQos=short", "AllowQos=low"))
        kept = "\n".join(sc.slurm_conf_kept(got, wanted, "slurm.conf", OLD))
        self.assertIn("12 -> 24 (counted by SelectTypeParameters' CR_ONE_TASK_PER_CORE, which stays)", kept)
        # The flag the same on both sides, or no matter of it: the number goes in.
        for same in (flag + wanted.split("\n", 1)[1], wanted):
            before = running if same.startswith(flag) else running.replace(",CR_ONE_TASK_PER_CORE", "")
            self.assertRegex(sc.slurm_conf_carry(before, same, "slurm.conf", OLD), "(?i)DefCpuPerGPU=24")

    def test_a_release_whose_settings_are_not_known_is_refused(self):
        with self.assertRaisesRegex(sc.Error, "not known"):
            sc.slurm_conf_carry(RUNNING, WANTED, "slurm.conf", "23.11.4")

    def test_a_setting_the_site_does_not_have_stays(self):
        self.assertEqual(sc.slurm_conf_carry(RUNNING, "ClusterName=c\n", "slurm.conf", OLD), RUNNING)

    def test_a_line_it_cannot_edit_is_refused(self):
        for said in ("Licenses=a:1\nLicenses=b:1\n", "Licenses=a:1,\\\nb:1\n"):
            with self.subTest(said), self.assertRaises(sc.Error):
                sc.slurm_conf_carry(RUNNING + said, WANTED, "slurm.conf", OLD)

    def test_slurmdbds_default_qos_and_never_its_database(self):
        running = "DbdHost=a\nStoragePass=x\nPurgeJobAfter=24month\n"
        wanted = "DbdHost=b\nStoragePass=y\nPurgeJobAfter=1month\nDefaultQOS=low\n"
        got = sc.slurm_conf_carry(running, wanted, "slurmdbd.conf", OLD)
        self.assertEqual(got, running + "DefaultQOS=low\n")
        kept = "\n".join(sc.slurm_conf_kept(got, wanted, "slurmdbd.conf", OLD))
        self.assertIn("StoragePass: (secret) -> (another secret)", kept)

    def test_every_release_a_site_may_be_held_at_is_known(self):
        oldest = role_variables("slurm")["_slurm_jobs_oldest"]
        self.assertIn(oldest, [*sc.PARAMETERS["later"], ".".join(sc.PARAMETERS["version"].split(".")[:2])])


class Tasks(unittest.TestCase):
    TASKS = load("roles/slurm/tasks/settings.yml")

    def test_it_installs_nothing_and_takes_the_files_from_those_that_run(self):
        files = [t["include_tasks"] for t in self.TASKS if "include_tasks" in t]
        included = {f["file"] if isinstance(f, dict) else f for f in files}
        self.assertEqual(
            included,
            {
                "setup-role.yml",
                "accounting.yml",
                "conf-left.yml",
                "conf-keep.yml",
                "controller_restart.yml",
                "dbd_run.yml",
            },
        )
        self.assertFalse([t["name"] for t in self.TASKS if "template" in t or "repo_package" in t])

    def test_the_password_is_never_printed(self):
        """The comparison shows a secret as that (slurm_conf_diff); the file itself is in no output."""
        for task in self.TASKS:
            if (
                "set_fact" in task
                and "_dbd" in str(task)
                or "slurmdbd.conf" in str(task.get("slurp") or task.get("copy"))
            ):
                self.assertTrue(task.get("no_log"), task["name"])


if __name__ == "__main__":
    unittest.main()
