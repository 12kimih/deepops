"""slurm_job_submit_policy against slurm.conf's partitions (roles/slurm job_submit.yml):
a policy naming a partition slurm.conf lacks routed jobs to it and slurmctld refused
each; a default GPU type with no partitions routed nowhere. Each is refused before the
script is written; Ansible runs the role's own check. And the policy's defaults, under the
keys a site names."""

import datetime
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402

DEFAULTS = role_variables("slurm")

PARTITIONS = [{"PartitionName": n} for n in ("cpu", "a100", "h100", "h100-long")]
POLICY = {
    "cpu_partitions": "cpu",
    "gpu_partitions": {"a100": "a100", "h100": ["h100", "h100-long"]},
    "default_gpu_type": "a100",
}


def check(slurm_conf=None, variables=None, **policy):
    return role_tasks.run(
        "roles/slurm/tasks/job_submit.yml",
        ["Check the submit policy against the partitions"],
        {
            "slurm_job_submit_policy_defaults": DEFAULTS["slurm_job_submit_policy_defaults"],
            "slurm_submit_policy": DEFAULTS["slurm_submit_policy"],
            "slurm_job_submit_policy": {**POLICY, **policy},
            "slurm_partitions": PARTITIONS,
            "slurm_job_submit_template": "etc/slurm/job_submit.lua.j2",
            "slurm_conf": slurm_conf or {},
            "slurm_accounting_declared": {},
            "slurm_accounting_file": "",
            "_slurm_counted_gpus": {},
            "_slurm_gpu_defaults": {},
            "_slurm_core_cpus": 1,
            "_slurm_task_per_core": False,
            "_slurm_partitions_sized": PARTITIONS
            if variables is None
            else variables.get("slurm_partitions", PARTITIONS),
            "_slurm_cpu_partitions": {},
            **{
                k: DEFAULTS[k]
                for k in (
                    "_slurm_partitions",
                    "_slurm_conf_partitions",
                    "_slurm_conf_licenses",
                    "_slurm_licenses",
                )
            },
            **(variables or {}),
        },
    )


class PolicyDefaults(unittest.TestCase):
    """2026-12-26: a site's policy replaced the role's whole, so one that left out
    strict_gpu_type stopped the play in the template ("object of type 'dict' has no
    attribute 'strict_gpu_type'"), while other keys had a default there."""

    TWO = {"gpu_partitions": {"a100": ["a100"]}, "gpu_jobs_use_defaults": True}
    NODE = {
        "CPUs": 8,
        "Boards": 1,
        "SocketsPerBoard": 1,
        "CoresPerSocket": 8,
        "ThreadsPerCore": 1,
        "RealMemory": 1000,
    }

    def lua(self, policy):
        template = (ROOT / "roles/slurm/templates/etc/slurm/job_submit.lua.j2").read_text()
        return render(template, {
            **DEFAULTS,
            "groups": {"all": ["n1"], "slurm-master": ["n1"], "slurm-node": ["n1"]},
            "hostvars": {"n1": {"slurm_node_conf": self.NODE}},
            "slurm_partitions": [{"PartitionName": "a100", "Nodes": "n1"}],
            "slurm_job_submit_policy": policy, "job_submit_holds_file": "", "job_submit_holds_max_age": 1,
            "slurm_accounting_declared": {},
        })  # fmt: skip

    def test_a_policy_of_two_keys_is_the_defaults_with_them(self):
        two = self.lua(self.TWO)
        self.assertEqual(two, self.lua({**DEFAULTS["slurm_job_submit_policy_defaults"], **self.TWO}))
        for line in (
            r'\["a100"\] = \{ "a100" \},',
            "local GPU_JOBS_USE_DEFAULTS = true",
            "local STRICT_GPU_TYPE       = false",
            "local FORCE_GPU_PARTITION   = false",
            "local INTERACTIVE_JOBS      = true",
            r"local GPUS_PER_NODE         = \{  \}",
            r"local ACCOUNTS_KEPT         = \{ +\}",
        ):
            self.assertRegex(two, line)
        # A site may work its map out of the hosts.
        worked_out = {**self.TWO, "gpu_partitions": "{{ dict(['a' ~ 100] | zip([['a100']])) }}"}
        self.assertEqual(two, self.lua(worked_out))
        code, out = check(cpu_partitions="", default_gpu_type="", gpu_partitions=self.TWO["gpu_partitions"])
        self.assertEqual(code, 0, out)

    def test_an_account_named_alone_keeps_the_others_defaults(self):
        self.assertRegex(
            self.lua({"accounts": {"gpu": "team"}}), r'local ACCOUNTS += \{\n +\["gpu"\] = "team",\n\}'
        )

    def test_the_defaults_have_one_place(self):
        """No reader takes the site's mapping alone, and the template has no default of its own."""
        template = (ROOT / "roles/slurm/templates/etc/slurm/job_submit.lua.j2").read_text()
        self.assertNotIn("default(", template)
        used = re.compile(r"slurm_job_submit_policy(\.\w|,| \||\)| -?[%}])")
        alone = {
            str(p.relative_to(ROOT))
            for p in tracked("roles/**/*.yml", "roles/**/*.j2", "playbooks/**/*.yml")
            for line in p.read_text(errors="replace").splitlines()
            if used.search(line) and not line.lstrip().startswith("#")
        }
        self.assertEqual(alone, {"roles/slurm_paths/defaults/main.yml"})


class PolicyPartitions(unittest.TestCase):
    def test_a_matching_policy_passes(self):
        code, out = check()
        self.assertEqual(code, 0, out)
        code, out = check(cpu_partitions="", gpu_partitions={}, default_gpu_type="")
        self.assertEqual(code, 0, "the default policy names nothing: " + out)

    def test_a_partition_slurm_conf_lacks_is_refused(self):
        code, out = check(cpu_partitions="cpu, cpu-long")
        self.assertNotEqual(code, 0, out)
        self.assertIn("does not have", out)
        self.assertIn("cpu-long", out)
        code, out = check(gpu_partitions={"a100": "a100", "h100": ["h100", "h200"]})
        self.assertNotEqual(code, 0, out)
        self.assertIn("h200", out)

    def test_a_default_type_without_partitions_is_refused(self):
        code, out = check(default_gpu_type="l40s")
        self.assertNotEqual(code, 0, out)
        self.assertIn("default_gpu_type l40s is no key of gpu_partitions", out)

    def test_a_partition_may_hold_several_types(self):
        code, out = check(gpu_partitions={"a100": ["a100", "h100"], "h100": ["h100", "h100-long"]})
        self.assertEqual(code, 0, out)

    def test_a_types_partitions_may_bring_its_gpus_different_shares(self):
        one = {"memory": 2, "core_cpus": 2, "mixed": False}
        given = {"a100": {"cpus": 8, **one}, "h100": {"cpus": 20, **one}, "h100-long": {"cpus": 32, **one}}
        code, out = check(
            variables={"_slurm_gpu_defaults": given, "_slurm_core_cpus": 2}, gpu_jobs_use_defaults=True
        )
        self.assertEqual(code, 0, out)

    def test_a_core_for_each_task_is_refused_where_slurm_sizes_the_gpu_jobs(self):
        for flag, core, use, good in ((True, 2, True, False), (True, 1, True, True), (True, 2, False, True)):
            with self.subTest(flag=flag, core=core, use=use):
                one = {"cpus": 8, "memory": 2, "core_cpus": core, "mixed": False}
                code, out = check(
                    variables={"_slurm_gpu_defaults": {p: one for p in ("a100", "h100", "h100-long")},
                               "_slurm_core_cpus": core, "_slurm_task_per_core": flag},
                    gpu_jobs_use_defaults=use,
                )  # fmt: skip
                self.assertEqual(code == 0, good, out)
                if not good:
                    self.assertIn("without CR_ONE_TASK_PER_CORE", out)

    def test_a_gpu_partition_says_what_a_gpu_brings(self):
        """2026-12-26: a GPU partition added without a DefCpuPerGPU gave a job of any number of
        GPUs one CPU, where the policy lets nobody ask for more, and the watch of the jobs'
        sizes, which compares with that default, had nothing to say."""
        one = {"cpus": 8, "memory": 2, "core_cpus": 2, "mixed": False}
        given = {"a100": one, "h100": one, "h100-long": one}
        for lacks, use, good in (
            (None, True, True), ("h100-long", True, False), ("h100-long", False, True)
        ):  # fmt: skip
            with self.subTest(lacks=lacks, gpu_jobs_use_defaults=use):
                code, out = check(
                    variables={"_slurm_gpu_defaults": {p: d for p, d in given.items() if p != lacks}},
                    gpu_jobs_use_defaults=use,
                )
                self.assertEqual(code == 0, good, out)
                if not good:
                    self.assertRegex(out, r"each would get one CPU: h100-long\.")

    def test_nodes_of_other_threads_in_one_gpu_partition_are_refused(self):
        one = {"cpus": 8, "memory": 2, "core_cpus": 2, "mixed": False}
        for mixed, good in (("a100", False), ("cpu", True)):
            given = {p: {**one, "mixed": p == mixed} for p in ("a100", "h100", "h100-long", "cpu")}
            code, out = check(variables={"_slurm_gpu_defaults": given}, gpu_jobs_use_defaults=True)
            self.assertEqual(code == 0, good, out)
            if not good:
                self.assertIn("give each kind its own partition: a100.", out)

    def test_the_named_and_the_approved_partitions_must_exist(self):
        code, out = check(named_partitions=["h100-long"], partition_access={"a100": [{"user": "alice"}]})
        self.assertEqual(code, 0, out)
        for policy in ({"named_partitions": ["spare"]}, {"partition_access": {"spare": []}}):
            code, out = check(**policy)
            self.assertNotEqual(code, 0, out)
            self.assertIn("spare", out)

    def test_a_partition_given_its_own_gpu_counts_must_exist(self):
        code, out = check(gpus_per_node_by_partition={"h100": [8], "h100-long": [4]})
        self.assertEqual(code, 0, out)
        code, out = check(gpus_per_node_by_partition={"h100-whole": [8]})
        self.assertNotEqual(code, 0, out)
        self.assertIn("h100-whole", out)

    def test_an_approval_ends_with_a_day(self):
        for ends, good in (("2027-01-31", True), (datetime.date(2027, 1, 31), True), ("next week", False)):
            code, out = check(partition_access={"a100": [{"user": "alice", "ends": ends}]})
            self.assertEqual(code == 0, good, out)

    def test_a_qos_license_must_be_declared(self):
        code, out = check({"Licenses": "high:64"}, qos_licenses={"high": "high", "lab": "high"})
        self.assertEqual(code, 0, out)
        code, out = check(qos_licenses={"high": "high"})
        self.assertNotEqual(code, 0, out)
        self.assertIn("slurm_conf.Licenses does not declare: high", out)
        self.assertEqual(check({"Licenses": "cpu:100000"}, cpu_job_license="cpu")[0], 0)
        self.assertIn("does not declare: cpu", check(cpu_job_license="cpu")[1])

    def test_a_qos_that_plans_nothing_ahead_is_for_nodes_that_keep_their_gpus_cores(self):
        kept = {"restricted": True}
        more = {
            "_slurm_cpu_twins": {"h100-long": ["h100-long.cpu"]},
            "_slurm_partition_cores": {"a100": kept, "h100": kept, "h100-long": {"restricted": False}},
            "slurm_accounting_file": "x.yml",
            "slurm_accounting_declared": {"qos": {"side": {"flags": ["NoReserve"]}, "low": {}}},
        }
        code, out = check(variables=more, gpu_partition_cpu_qos="side")
        self.assertEqual(code, 0, out)
        code, out = check(variables=more, gpu_partition_cpu_qos="low")
        self.assertNotEqual(code, 0)
        self.assertIn("QoS low, which the accounting file must declare with flags", out)
        code, out = check(variables={**more, "_slurm_cpu_twins": {}}, gpu_partition_cpu_qos="side")
        self.assertNotEqual(code, 0)
        self.assertRegex(out, r"which these partitions do not:\s+h100-long")

    def test_time_tiers_end_open(self):
        good = [{"qos": "short", "max": "1-00:00:00"}, {"qos": "long"}]
        code, out = check(time_qos=good)
        self.assertEqual(code, 0, out)
        for bad in (
            [{"qos": "short", "max": "1-00:00:00"}],
            [{"qos": "short"}, {"qos": "long"}],
            [{"max": "1"}, {"qos": "long"}],
        ):
            code, out = check(time_qos=bad)
            self.assertNotEqual(code, 0, out)
            self.assertIn("time_qos", out)


if __name__ == "__main__":
    unittest.main()
