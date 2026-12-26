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
            **{k: DEFAULTS[k] for k in ("_slurm_conf_partitions", "_slurm_conf_licenses")},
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

    def test_a_types_partitions_bring_the_same_where_a_job_is_sized_once(self):
        def shares(core, long, **policy):
            return check(
                variables={
                    "_slurm_core_cpus": core,
                    "_slurm_gpu_defaults": {
                        "a100": {"cpus": 4, "memory": 1},
                        "h100": {"cpus": 8, "memory": 2},
                        **long,
                    },
                },
                **{"gpu_jobs_use_defaults": True, **policy},
            )

        same, other = {"h100-long": {"cpus": 8, "memory": 2}}, {"h100-long": {"cpus": 10, "memory": 2}}
        for core, long, policy in (
            (2, same, {}),
            (1, other, {}),  # Slurm gives each partition's own
            (2, other, {"gpu_jobs_use_defaults": False}),
            (2, other, {"named_partitions": ["h100-long"]}),  # no job is offered both
        ):
            with self.subTest(core=core, long=long, policy=policy):
                code, out = shares(core, long, **policy)
                self.assertEqual(code, 0, out)
        for long in (other, {"h100-long": {"cpus": 8, "memory": 3}}):
            code, out = shares(2, long)
            self.assertNotEqual(code, 0, out)
            self.assertRegex(out, r"different CPUs or memory.*named_partitions: h100\.")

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
