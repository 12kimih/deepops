"""cluster_tools.user_path_check: when the suite runs by itself, and what it reports."""

import ast
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
sys.path.insert(0, str(ROOT / "scripts/validation"))
from cluster_tools import user_path_check as upc  # noqa: E402
from cluster_tools.exits import NoAnswer  # noqa: E402

import validate_user_paths as suite  # noqa: E402
from ansible_yaml import render, role_defaults, role_vars  # noqa: E402
from repo_scan import tracked  # noqa: E402

HOUR = 3600


class Looks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.record = Path(self.dir.name) / "record"
        self.record.write_text("one")
        self.boot = Path(self.dir.name) / "boot"
        self.boot.write_text("boot-1")
        self.cfg = {
            "suite": [], "state_dir": self.dir.name, "textfile": "", "watched": [str(self.record), "/nonexistent"],
            "period_days": 7, "timeout": 1,
        }  # fmt: skip
        self.runs = 0
        self.failed = []

    def look(self, hour):
        def run(cfg):
            self.runs += 1
            return {step: {"what": f"the {step}", "why": "no"} for step in self.failed}

        return upc.look(self.cfg, hour * HOUR, run, str(self.boot))

    def test_a_change_is_judged_once_it_has_settled_and_then_left_alone(self):
        self.look(1)
        self.assertEqual(self.runs, 0)  # never seen before: it may still be under way
        self.look(2)
        self.assertEqual(self.runs, 1)
        self.look(3)
        self.assertEqual(self.runs, 1)
        self.record.write_text("two")
        self.look(4)
        self.record.write_text("three")
        self.look(5)
        self.assertEqual(self.runs, 1)
        self.look(6)
        self.assertEqual(self.runs, 2)
        self.boot.write_text("boot-2")
        self.look(7)
        self.look(8)
        self.assertEqual(self.runs, 3)

    def test_a_host_nothing_changed_on_is_proven_weekly(self):
        self.look(1)
        self.look(2)
        self.look(2 + 7 * 24 - 1)
        self.assertEqual(self.runs, 1)
        self.look(2 + 7 * 24)
        self.assertEqual(self.runs, 2)

    def test_a_failure_is_tried_again_each_hour_until_it_passes(self):
        self.look(1)
        self.failed = ["enroot_import"]
        self.assertIn(self.said("enroot_import", 1), upc.metrics(self.look(2), 5, ""))
        text = upc.metrics(self.look(3), 5, "suite 1\n")
        self.assertIn(self.said("enroot_import", 2), text)
        self.assertIn("suite 1\n", text)
        self.failed = []
        self.assertNotIn("deepops_user_path_failed{", upc.metrics(self.look(4), 5, ""))
        self.look(5)
        self.assertEqual(self.runs, 3)

    def said(self, step, runs):
        return f'deepops_user_path_failed{{step="{step}",what="the {step}"}} {runs}\n'

    def test_each_step_counts_its_own_failures(self):
        # Two runs in a row that failed, each at another step, were an alert of the second.
        self.look(1)
        self.failed = ["web"]
        self.look(2)
        self.failed = ["enroot_import"]
        text = upc.metrics(self.look(3), 5, "")
        self.assertIn(self.said("enroot_import", 1), text)
        self.assertNotIn('step="web"', text)

    def test_a_suite_that_gives_no_result_fails_the_look_and_runs_again(self):
        self.look(1)
        self.look(2)
        self.record.write_text("two")
        self.look(3)
        kept = (Path(self.dir.name) / "state.json").read_text()
        cfg = {**self.cfg, "suite": ["/bin/sh", "-c", "echo broken >&2; exit 2", "x"], "timeout": 10}
        for hour in (4, 5):
            with self.assertRaisesRegex(NoAnswer, "exit 2: broken"):
                upc.look(cfg, hour * HOUR, boot_id=str(self.boot))
            self.assertEqual((Path(self.dir.name) / "state.json").read_text(), kept)

    def test_a_result_names_the_steps_that_failed(self):
        checks = '{"checks": [{"name": "a", "status": "pass", "reason": ""}, {"name": "b", "what": "it", "status": "fail", "reason": "why"}]}'
        cfg = {**self.cfg, "suite": ["/bin/sh", "-c", f"echo '{checks}'; exit 1", "x"], "timeout": 10}
        self.assertEqual(upc.run_suite(cfg), {"b": {"what": "it", "why": "why"}})


class Role(unittest.TestCase):
    def test_the_suite_is_shipped_with_every_module_and_setting_it_reads(self):
        files = yaml.safe_load((ROOT / "roles/user_path_check/vars/main.yml").read_text())
        files = set(files["_user_path_check_files"])
        self.assertEqual([f for f in files if not (ROOT / f).is_file()], [])
        texts = [(ROOT / f).read_text() for f in files if f.endswith(".py")]
        beside = {p.stem for p in tracked("scripts/validation/*.py")}
        used = {m for t in texts for m in re.findall(r"^\s*(?:import|from) (\w+)", t, re.M)} & beside
        self.assertEqual(used - {Path(f).stem for f in files}, set())
        # role_default("ROLE", "NAME"[, PART]): PART is defaults unless named (role_defaults.py)
        calls = {m for t in texts for m in re.findall(r'role_\w+\(\s*"(\w+)",\s*"\w+"(?:,\s*"(\w+)")?', t)}
        self.assertIn(("enroot", "vars"), calls)
        read = {f"roles/{role}/{part or 'defaults'}/main.yml" for role, part in calls}
        self.assertEqual(read - files, set())

    def test_every_module_the_suite_imports_is_pythons_or_installed_with_it(self):
        # 2026-12-26: the first run on Rocky ended with "No module named 'yaml'".
        variables = role_vars("user_path_check")
        suite = [ROOT / name for name in variables["_user_path_check_files"] if name.endswith(".py")]
        own = {path.stem for path in suite} | {"cluster_tools"}
        needed = set()
        for node in (n for path in suite for n in ast.walk(ast.parse(path.read_text()))):
            if isinstance(node, ast.Import):
                needed |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                needed.add(node.module.split(".")[0])
        self.assertEqual(needed - own - sys.stdlib_module_names, set(variables["_user_path_check_modules"]))
        for packages in variables["_user_path_check_modules"].values():
            self.assertEqual(set(packages), {"Debian", "RedHat"})

    def test_the_account_has_the_id_range_a_person_has(self):
        """Without one its rootless podman could unpack no image, on every host with podman."""
        variables = {
            **role_defaults("podman"),
            **role_vars("podman"),
            "people": {"kim": {"uid": 10001, "status": "active"}},
        }
        ranges = {r["name"]: r for r in render(variables["podman_subids"], variables)}
        self.assertEqual(set(ranges), {"kim", "user-path-check"})
        self.assertEqual({r["count"] for r in ranges.values()}, {65536})


class Causes(unittest.TestCase):
    """The alert leaves out the steps a cause with an alert of its own explains: by the
    steps' names, which a renamed or a new step must not slip out of."""

    def explained(self):
        """{cause: the suite's local steps the rule leaves to it}"""
        rules = yaml.safe_load((ROOT / "roles/prometheus/files/rules/user-path-check.yml").read_text())
        rules = [rule for group in rules["groups"] for rule in group["rules"]]
        expr = next(rule["expr"] for rule in rules if rule.get("alert") == "UserPathFailed")
        said = re.findall(
            r'step=~"([^"]+)"}\s+and on \(\) deepops:user_path_cause:firing{cause="(\w+)"}', expr
        )
        causes = next(r["expr"] for r in rules if r.get("record") == "deepops:user_path_cause:firing")
        self.assertEqual({cause for _, cause in said}, set(re.findall(r'"cause", "(\w+)"', causes)))
        local = [name for name, step in suite.STEPS.items() if step.tier == "local"]
        return {cause: {n for n in local if re.fullmatch(steps, n)} for steps, cause in said}

    def test_each_cause_explains_the_steps_that_stand_on_it(self):
        explained = self.explained()
        reads = {name: argv[0] for name, argv, _ in suite.SLURM_READS}
        tools = {name for name, *_ in suite.TOOLS}
        self.assertEqual(explained["controller"], tools | set(reads))
        accounting = {name for name, command in reads.items() if command in ("sacct", "sacctmgr", "sreport")}
        self.assertEqual(explained["accounting"], tools | accounting)
        self.assertEqual(explained["dashboards"], {"web", "docs_links"})


if __name__ == "__main__":
    unittest.main()
