#!/usr/bin/env python3
"""What a judgement stands for, and what puts a program behind it (rust/tools/judged.py), in a small
repository made here: three programs, two crates, a module two of them load."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import judged  # noqa: E402
import port_map  # noqa: E402

PYTHON = "roles/cluster_tools_lib/files/cluster_tools"
MAP = """[packages.base]
wave = 0
crates = "ct-text"
why = "x"
modules = ["__init__", "cli", "shared"]

[packages.one]
wave = 1
crates = "ct-one"
why = "x"
modules = ["alone", "asks", "asked"]

[packages.two]
wave = 2
crates = "ct-two"
why = "x"
modules = ["far"]

[splits]

[ported]
modules = ["alone", "asks", "asked"]
"""
LOCK = """[[package]]
name = "cluster-tools"
version = "0.0.0"
dependencies = ["used 1.0"]

[[package]]
name = "used"
version = "1.0"

[[package]]
name = "used"
version = "2.0"
"""
FILES = {
    f"{PYTHON}/__init__.py": "", f"{PYTHON}/cli.py": "", f"{PYTHON}/shared.py": "", f"{PYTHON}/alone.py": "from . import shared\n",
    f"{PYTHON}/asks.py": "def main():\n    from .asked import x\n", f"{PYTHON}/asked.py": "from . import shared\n", f"{PYTHON}/far.py": "from . import alone\n", f"{PYTHON}/unported.py": "",
    "roles/cluster_tools_lib/vars/main.yml": "_cluster_tools_lib_shared_modules: []\n", "rust/port.toml": MAP,
    "rust/Cargo.toml": "", "rust/Cargo.lock": LOCK, "rust/rust-toolchain.toml": "", "rust/PAGE.md": "",
    "rust/crates/ct-text/Cargo.toml": "", "rust/crates/ct-one/Cargo.toml": "[dependencies]\nct-text = {}\n", "rust/crates/ct-one/src.rs": "",
    "rust/crates/ct-text/src.rs": "", "rust/crates/ct-two/Cargo.toml": "", "rust/crates/cluster-tools/Cargo.toml": "",
    **{f"rust/judge/cases/{name}.py": f'BREAKS = [\n    ("{name}", "a", "b"),\n    ("{name}", "c", "d"),\n]\n' for name in ("alone", "asks", "asked", "far")},
}  # fmt: skip
TOLD = "summary: 3 functions, 9 of 9 calls answered, 0 differ\n"


class Judged(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        env = {"GIT_CONFIG_GLOBAL": "/dev/null", **{f"GIT_{who}_{what}": "x@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}  # fmt: skip
        tracked = port_map.repo_files.tracked
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(judged, "ROOT", self.top), mock.patch.object(port_map, "ROOT", self.top),
                      mock.patch.object(port_map, "MAP", self.top / "rust/port.toml"),
                      mock.patch.object(port_map.repo_files, "tracked", lambda *specs: tracked(*specs, root=self.top))):  # fmt: skip
            patch.start()
            self.addCleanup(patch.stop)
        judged.git("init", "-q")
        self.first = self.commit(FILES)

    def commit(self, files, subject="x"):
        for name, text in files.items():
            (self.top / name).parent.mkdir(parents=True, exist_ok=True)
            (self.top / name).write_text(text)
        judged.git("add", "-A")
        judged.git("commit", "-qm", subject)
        judged.present.cache_clear()
        return judged.git("rev-parse", "HEAD")

    def judge(self, told=TOLD, **cases):
        """A run over CASES ({file of cases: how many of its three differ}), recorded."""
        with tempfile.TemporaryDirectory() as run:
            Path(run, "told").write_text(f"{judged.begin(sorted(cases))}\n{told}")
            Path(run, "cases.json").write_text(json.dumps({name: [3, differ, 0] for name, differ in cases.items()}))  # fmt: skip
            return judged.record(run)[1]

    def behind(self):
        """Of the three of one package; the fourth has a test of its own."""
        return sorted(name for name, why in judged.programs().items() if why and name != "far")

    def test_nothing_is_judged_at_first_and_each_by_itself(self):
        self.assertEqual(self.behind(), ["alone", "asked", "asks"])
        self.assertEqual(judged.programs()["alone"], "it was never judged")
        self.assertEqual(self.judge(alone=0, asks=0), [])
        self.assertEqual(self.behind(), ["asked", "asks"], "one it loads is not judged")
        self.judge(asked=0)
        self.assertEqual(self.behind(), [], "a second run of the commit adds to the first")

    def test_a_record_says_of_how_many_cases_nothing_is_known(self):
        self.judge(alone=0, asks=0, asked=0)
        self.assertEqual(judged.left_out(), {})
        with tempfile.TemporaryDirectory() as run:
            Path(run, "told").write_text(f"{judged.begin(['alone'])}\n{TOLD}")
            Path(run, "cases.json").write_text('{"alone": [3, 0, 0, 2]}')
            judged.record(run)
        self.assertEqual(judged.left_out(), {"alone": 2})
        self.assertEqual(self.behind(), [])

    def test_a_program_needs_no_judgement_of_rust_it_does_not_stand_on(self):
        self.judge(far=0, asks=0)
        self.assertEqual((judged.programs()["far"], self.behind()), ("", ["alone", "asked", "asks"]))
        self.commit({f"{PYTHON}/alone.py": ""}, "fix(x): alone")
        self.assertRegex(judged.programs()["far"], r"its Python moved with \w+ \(fix\(x\): alone\): alone$")

    def test_what_differs_is_told_and_not_recorded(self):
        self.assertEqual(self.judge(alone=0, asks=0, asked=1), ["asked"])
        self.assertEqual(self.behind(), ["asked", "asks"])

    def test_a_change_of_the_python_puts_behind_what_can_load_it_and_names_the_commit(self):
        self.judge(alone=0, asks=0, asked=0)
        self.commit({f"{PYTHON}/unported.py": "1", "rust/PAGE.md": "1", "docs/x.md": "1"})
        self.assertEqual(self.behind(), [])
        commit = self.commit({f"{PYTHON}/asked.py": "from . import shared  # 1\n"}, "fix(x): a subject")
        self.assertEqual(self.behind(), ["asked", "asks"])
        self.assertRegex(
            judged.programs()["asked"],
            rf"its Python moved with {commit[:7]}\w* \(fix\(x\): a subject\): asked$",
        )
        self.commit({f"{PYTHON}/asked.py": FILES[f"{PYTHON}/asked.py"]})
        self.assertEqual(self.behind(), [], "judged as it is again")
        self.commit({f"{PYTHON}/shared.py": "1"})
        self.assertEqual(self.behind(), ["alone", "asked", "asks"])

    def test_a_change_of_the_rust_or_of_the_cases_puts_behind_what_stands_on_it(self):
        self.judge(alone=0, asks=0, asked=0)
        self.commit({"rust/crates/ct-two/Cargo.toml": "# 1", "rust/judge/judge.py": "1"})
        self.assertEqual(self.behind(), [])
        self.commit({"rust/judge/cases/alone.py": FILES["rust/judge/cases/alone.py"] + "\n"})
        self.assertEqual(self.behind(), ["alone"])
        for name, text in (
            ("rust/crates/ct-text/src.rs", "1"),
            ("rust/Cargo.lock", LOCK.replace('version = "1.0"', 'version = "1.0"\nchecksum = "x"')),
            ("rust/Cargo.toml", "[profile.release]\nlto = true\n"),
            ("rust/crates/ct-one/src.rs", "1"),
        ):
            self.judge(alone=0, asks=0, asked=0)
            self.commit({name: text})
            self.assertEqual(self.behind(), ["alone", "asked", "asks"], name)

    def test_a_crate_of_another_binary_puts_none_behind(self):
        other = '\n[[package]]\nname = "other"\nversion = "0.0.0"\ndependencies = ["used 2.0"]\n'
        self.commit({"rust/Cargo.toml": "[workspace.dependencies]\n"})
        self.judge(alone=0, asks=0, asked=0)
        self.commit(
            {
                "rust/Cargo.lock": LOCK + other,
                "rust/Cargo.toml": '[workspace.dependencies]\nother = { path = "crates/other" }\n',
                "rust/crates/other/Cargo.toml": "",
            }
        )
        self.assertEqual(self.behind(), [])
        self.commit({"rust/Cargo.lock": LOCK.replace('["used 1.0"]', '["used 1.0", "other"]') + other})
        self.assertEqual(self.behind(), ["alone", "asked", "asks"])

    def test_a_push_is_told_what_it_leaves_to_the_python_and_never_refused(self):
        self.judge(alone=0, asks=0, asked=0)
        self.assertEqual(judged.ready(self.first), ({}, {}))
        self.commit({f"{PYTHON}/alone.py": ""})
        self.assertEqual(list(judged.ready(self.first)[0]), ["alone", "far"])
        self.commit({"rust/judge/cases/asks.py": FILES["rust/judge/cases/asks.py"] + "\n"})
        self.assertEqual(
            judged.ready(self.first)[0]["asks"], "its Rust or its cases changed since it was judged"
        )
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(judged.main(["ready", self.first]), 0)
        self.assertIn("3 programs run in Python until they are judged", said.getvalue())
        self.judge(asks=0)
        self.assertNotIn("asks", judged.ready(self.first)[0])

    def test_one_the_site_runs_in_rust_is_warned_of(self):
        self.judge(alone=0, asks=0, asked=0)
        site = self.top / "site"
        (site / "group_vars/all").mkdir(parents=True)
        for text, live in (
            ("cluster_tools_lib_rust_programs: [alone, asks]\nother: [asked]\n", {"alone", "asks"}),
            ("a: 1\ncluster_tools_lib_rust_programs:\n  - alone  # asked\n  # far\n  - asks\nb:\n  - asked\n", {"alone", "asks"}),
            ("cluster_tools_lib_rust_programs: []\nb: [asked]\n", set()),
            ("cluster_tools_lib_rust_programs:\nb:\n  - asked\n", set()),
        ):  # fmt: skip
            (site / "group_vars/all/x.yml").write_text(text)
            with self.subTest(text), mock.patch.dict(os.environ, DEEPOPS_CONFIG_DIR=str(site)):
                self.assertEqual(judged.switched_on(), live)
        (site / "group_vars/all/x.yml").write_text("cluster_tools_lib_rust_programs: [alone, asks]\n")
        self.commit({f"{PYTHON}/alone.py": ""})
        said = io.StringIO()
        with mock.patch.dict(os.environ, DEEPOPS_CONFIG_DIR=str(site)), contextlib.redirect_stdout(said):
            self.assertEqual(judged.main(["ready", self.first]), 0)
        warned = [line for line in said.getvalue().splitlines() if line.startswith("warning: ")]
        self.assertEqual([line.split()[1] for line in warned], ["alone"])

    def test_a_module_the_map_does_not_name_refuses_nobody(self):
        self.commit({f"{PYTHON}/fresh.py": "", f"{PYTHON}/asks.py": "from . import fresh\n"})
        plan, files = port_map.tomllib.loads(MAP), {name: self.top / f"{PYTHON}/{name}.py" for name in ("alone", "asked", "asks", "cli", "far", "fresh", "shared")}  # fmt: skip
        wrong, found = port_map.problems(plan, files)
        self.assertEqual(wrong, [])
        self.assertIn("fresh: in no package of rust/port.toml, so not ported", "\n".join(found))
        plan["packages"]["two"]["modules"].append("alone")
        self.assertEqual(port_map.problems(plan, files)[0], ["alone is in one and in two"])

    def test_a_run_that_proves_nothing_is_not_recorded(self):
        unsaid = "DIFFERS f: 1 of 3, of ?\n" + TOLD.replace("0 differ", "1 differ")
        for told in ("", TOLD.replace("0 differ", "1 differ"), TOLD.replace("9 of 9", "8 of 9"), unsaid):
            with self.assertRaisesRegex(ValueError, "functions all programs share"):
                self.judge(told, alone=0)
        with self.assertRaisesRegex(ValueError, "no program"):
            self.judge(alone=1)
        with tempfile.TemporaryDirectory() as run:
            Path(run, "told").write_text(judged.begin([]) + "\n" + TOLD)
            Path(run, "cases.json").write_text('{"alone": [3, 0, 0]}')
            self.commit({"docs/x.md": "1"})
            with self.assertRaisesRegex(ValueError, "did not judge"):
                judged.record(run)
        (self.top / "rust/PAGE.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "the tree has changes"):
            judged.begin([])
        self.assertEqual(judged.records(), {})

    def test_a_shared_function_that_differs_keeps_back_who_loads_its_module(self):
        told = "DIFFERS f: 2 of 3, of asked far\n  [1]\n" + TOLD.replace("0 differ", "2 differ")
        self.assertEqual(self.judge(told, alone=0, asks=0, asked=0), ["asked", "asks"])
        self.assertEqual(self.behind(), ["asked", "asks"])

    def test_a_lost_break_is_refused_until_it_is_said(self):
        self.judge(alone=0)
        less = 'BREAKS = [\n    ("alone", "a", "b"),\n]\n'
        self.commit({"rust/judge/cases/alone.py": less})
        with self.assertRaisesRegex(ValueError, "alone: it had 2 breaks, 1 are left"):
            self.judge(alone=0)
        self.judge(asks=0)  # the others wait for none of it
        self.commit({"rust/judge/cases/alone.py": less + 'FEWER = (3, 1, "another step")\n'})
        with self.assertRaisesRegex(ValueError, "alone: it had 2 breaks, 1 are left"):
            self.judge(alone=0)
        self.commit({"rust/judge/cases/alone.py": less + 'FEWER = (2, 1, "no answer shows it")\n'})
        self.assertEqual(self.judge(alone=0), [])

    def test_a_break_a_merge_leaves_out_is_refused(self):
        start = self.first
        more = FILES["rust/judge/cases/alone.py"].replace("]", '    ("alone", "e", "f"),\n]')
        side = self.commit({"rust/judge/cases/alone.py": more})
        judged.git("checkout", "-q", "--detach", start)
        self.commit({"docs/x.md": "1"})
        judged.git("merge", "-q", "-s", "ours", "-m", "x", side)
        judged.present.cache_clear()
        with self.assertRaisesRegex(ValueError, "alone: it had 3 breaks, 2 are left"):
            self.judge(alone=0)


class Here(unittest.TestCase):
    def test_every_file_of_cases_has_a_mark_and_its_own_module_or_crate(self):
        for case, now in judged.present().items():
            self.assertRegex(now["mark"], r"^[0-9a-f]{16}$")
            self.assertGreater(len(now["rust"]), 6, case)

    def test_the_first_programs_hang_on_no_report(self):
        now = judged.present()
        for name in ("neighbour_metrics", "journald", "log_search", "pin_watch", "raid_metrics"):
            self.assertNotIn("slack", now[name]["modules"], name)


if __name__ == "__main__":
    subprocess.run(["git", "--version"], check=True, stdout=subprocess.DEVNULL)
    unittest.main()
