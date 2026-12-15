"""cluster_tools.job_cgroup: whose a process is, by the cgroup structure, on every case of
tests/lib/slurm_cgroups.json (the epilog's bash is tested on the same cases,
tests/slurm-epilog). Before, a job was found by a job_<id> directory name: on Slurm 26.05,
which names it by the job's SLUID, no process was ever in a job (2026-11-27)."""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import job_cgroup  # noqa: E402

sys.path.insert(0, str(ROOT / "tests/lib"))
from repo_scan import tracked  # noqa: E402

SPEC = ROOT / "tests/lib/slurm_cgroups.json"
# The two readers of a job's cgroup path; nothing else parses one.
READERS = {
    "roles/cluster_tools_lib/files/cluster_tools/job_cgroup.py",
    "roles/slurm/templates/etc/slurm/shared/lib/epilog-job-scope.sh",
}
# A job cgroup path in code: the scope's name, the v1 user directory, or a job_<id> match.
PARSING = re.compile(r"slurmstepd[\\.]+scope|/slurm/uid_|job_\(\\d|job_\(\[0-9|job_\[0-9")


class Spec(unittest.TestCase):
    def test_every_case(self):
        cases = json.loads(SPEC.read_text())["cases"]
        self.assertGreater(len(cases), 0)
        kinds = set()
        for case in cases:
            with self.subTest(case["name"]):
                self.assertEqual(job_cgroup.classify(case["cgroup"]), (case["kind"], case["keys"]))
                kinds.add(case["kind"])
        self.assertEqual(kinds, {"job", "slurm", "none", "bad"}, "the spec covers every kind")

    def test_the_spec_has_both_namings_and_both_versions(self):
        keys = [k for case in json.loads(SPEC.read_text())["cases"] for k in case["keys"]]
        self.assertTrue(any(k.startswith("job_") for k in keys))
        self.assertTrue(any(not k.startswith("job_") for k in keys), "a SLUID-named job")
        cgroups = [case["cgroup"] for case in json.loads(SPEC.read_text())["cases"]]
        self.assertTrue(
            any(c.startswith("0::") for c in cgroups) and any("/slurm/uid_" in c for c in cgroups)
        )


class JobDirectory(unittest.TestCase):
    def test_the_job_directory_is_the_one_under_the_scope_on_cgroup_v2(self):
        """What a job holds is read from its own cgroup (its memory, cluster_tools.
        host_evidence): the directory, by the same structure classify() reads."""
        for case in json.loads(SPEC.read_text())["cases"]:
            with self.subTest(case["name"]):
                path = job_cgroup.job_path(case["cgroup"])
                v2 = case["kind"] == "job" and case["cgroup"].startswith("0::")
                if not v2:
                    self.assertIsNone(path, "no job, or cgroup v1: every controller has a tree of its own")
                    continue
                self.assertEqual(path.rsplit("/", 1)[1], case["keys"][0])
                self.assertTrue(case["cgroup"][3:].startswith(path))

    def test_a_job_is_its_peoples_not_roots(self):
        from collections import Counter

        self.assertEqual(job_cgroup.owner(Counter({0: 5, 1001: 2})), 1001, "root's are slurmstepd's")
        self.assertEqual(job_cgroup.owner(Counter({1001: 1, 1002: 3})), 1002)
        self.assertEqual(job_cgroup.owner(Counter({0: 2})), 0)


class JobDirs(unittest.TestCase):
    def test_every_job_directory_of_every_scope_found_without_a_process(self):
        """Under system.slice by default and under a slice of its own (CgroupSlice),
        never the scope's "system" (slurmstepd's), nothing where no scope is."""
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            for path in (
                "system.slice/slurmstepd.scope/system",
                "system.slice/slurmstepd.scope/s9ASM9W2FZ5K00/step_0",
                "system.slice/slurmstepd.scope/job_7",
                "slurm.slice/slurm-a.slice/n1_slurmstepd.scope/job_8",
                "user.slice/user-1000.slice/user@1000.service/app.slice/x",
                "init.scope",
            ):
                Path(root, path).mkdir(parents=True)
            self.assertEqual(
                job_cgroup.job_dirs(root),
                [
                    "/slurm.slice/slurm-a.slice/n1_slurmstepd.scope/job_8",
                    "/system.slice/slurmstepd.scope/job_7",
                    "/system.slice/slurmstepd.scope/s9ASM9W2FZ5K00",
                ],
            )
            self.assertEqual(
                job_cgroup.scopes(root),
                ["/slurm.slice/slurm-a.slice/n1_slurmstepd.scope", "/system.slice/slurmstepd.scope"],
            )
        with tempfile.TemporaryDirectory() as root:
            Path(root, "system.slice/ssh.service").mkdir(parents=True)
            self.assertIsNone(job_cgroup.job_dirs(root))
            Path(root, "system.slice/slurmstepd.scope/system").mkdir(parents=True)
            self.assertEqual(job_cgroup.job_dirs(root), [], "a scope and no job")


class OneReader(unittest.TestCase):
    def test_no_other_code_parses_a_job_cgroup_path(self):
        found, scanned = [], 0
        for path in tracked("roles", "scripts", "playbooks"):
            name = path.relative_to(ROOT).as_posix()
            if name in READERS or path.suffix == ".md":
                continue
            scanned += 1
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            if PARSING.search(text):
                found.append(name)
        self.assertGreater(scanned, 100)
        self.assertEqual(found, [], "use cluster_tools.job_cgroup (or the epilog's lib)")

    def test_the_pattern_finds_the_old_parsers(self):
        for old in (r'JOB = re.compile(r"/job_(\d+)(?:/|$)")', '[[ "$path" =~ (^|/)job_([0-9]+)(/|$) ]]',
                    "/system.slice/slurmstepd.scope/job_1"):  # fmt: skip
            self.assertRegex(old, PARSING)


if __name__ == "__main__":
    unittest.main()
