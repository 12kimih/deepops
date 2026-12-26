"""scripts/deepops/lint_paths.py: the parts of ansible-lint's work lint what one run lints."""

import collections
import inspect
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import ansible_lint  # noqa: E402
import lint_paths  # noqa: E402
import repo_files  # noqa: E402
import unrecorded  # noqa: E402

TOOL = str(ROOT / "scripts/deepops/lint_paths.py")
# What ansible-lint itself finds in the tree it stands in, run as a program: its
# configuration is the process's (the directory, the arguments). Which are roles is by the kind
# of the directories; the kind of 4,000 files, two thirds of its time, nobody asks here.
FOUND = """
from ansiblelint import cli, file_utils
kind = file_utils.kind_from_path
file_utils.kind_from_path = lambda path, **named: kind(path, **named) if path.is_dir() else ""
from ansiblelint.utils import get_lintables
options = cli.get_config(["-q"])
print("\\n".join(str(x.path) for x in get_lintables(opts=options, args=options.lintables or None)))
"""


def named(arguments):
    """The files and roles a part's ARGUMENTS name."""
    return arguments[: arguments.index("--exclude")]


class Parts(unittest.TestCase):
    def run_tool(self, *args, given=""):
        done = subprocess.run(
            [sys.executable, TOOL, *args], input=given, capture_output=True, text=True, check=True
        )  # fmt: skip
        return [line.split("\t") for line in done.stdout.splitlines()]

    def test_the_excluded_trees_are_left_out(self):
        patterns = ["roles/nvidia-dgx/", "roles/*/molecule/", "playbooks/old.yml"]
        paths = [
            "roles/nvidia-dgx/tasks/main.yml",
            "roles/nvidia-dgx-firmware/tasks/main.yml",
            "roles/x/molecule/default/refuse.yml",
            "roles/x/tasks/main.yml",
            "playbooks/old.yml",
            "playbooks/old.yml.bak",
        ]
        self.assertEqual(lint_paths.linted(paths, patterns), [paths[1], paths[3], paths[5]])

    def test_a_role_a_playbook_and_a_top_directory_are_a_part_each(self):
        parts = lint_paths.parts(
            ["roles/a/tasks/main.yml", "roles/a/files/x.py", "roles/b/README.md", "playbooks/k/p.yml",
             "playbooks/q.yml", "docs/a/b.md", "docs/c.md", "README.md", "roles/requirements.yml"]
        )  # fmt: skip
        self.assertEqual(
            {name: named(arguments) for name, arguments in parts.items()},
            {
                "roles/a": ["roles/a", "roles/a/files/x.py", "roles/a/tasks/main.yml"],
                "roles/b": ["roles/b/README.md"],  # no role: nothing a role has
                "playbooks/k/p.yml": ["playbooks/k/p.yml"],
                "playbooks/q.yml": ["playbooks/q.yml"],
                "docs": ["docs/a/b.md", "docs/c.md"],
                "top files": ["README.md"],
                "roles": ["roles/requirements.yml"],
            },
        )
        self.assertTrue(all(a[-3:] == ["--exclude", "roles/", "playbooks/"] for a in parts.values()))

    def test_together_they_name_what_one_run_finds_each_once(self):
        tracked = {str(p.relative_to(ROOT)) for p in repo_files.tracked(root=ROOT)}
        found = subprocess.run(
            [sys.executable, "-c", FOUND], cwd=ROOT, capture_output=True, text=True, check=True,
            env={**os.environ, "PYTHONWARNINGS": "ignore"},
        ).stdout.splitlines()  # fmt: skip
        # One run also takes what git does not track; the parts judge the index.
        one_run = {p for p in found if p in tracked or (ROOT / p).is_dir()}
        ours = collections.Counter(p for part in self.run_tool("steps") for p in named(part[1:]))
        self.assertEqual(set(ours), one_run)
        self.assertEqual({p: n for p, n in ours.items() if n > 1}, {})

    def test_a_change_asks_for_the_parts_that_hold_it(self):
        given = "roles/storage_scale_client/molecule/default/refuse.yml\nroles/slurm/tasks/main.yml\n"
        parts = self.run_tool("steps", "--changed", given=given)
        self.assertEqual([p[0] for p in parts], ["roles/slurm"])
        whole = {p[0]: p for p in self.run_tool("steps")}
        self.assertEqual(parts[0], whole["roles/slurm"], "the hook's part is the full check's")


class Once(unittest.TestCase):
    """scripts/deepops/ansible_lint.py: a playbook that is a part of its own is not checked
    again by each playbook that imports it."""

    def lint(self, tree, *names):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/deepops/ansible_lint.py"), *names],
            cwd=tree, capture_output=True, text=True, env=unrecorded.env(),
        )  # fmt: skip

    def test_only_a_playbook_of_no_part_is_asked_about(self):
        asked = []

        class Runtime:
            def has_playbook(self, playbook, *, basedir=None):
                asked.append(playbook)
                return False

        own = ansible_lint.own_parts()
        self.assertIn(ROOT / "playbooks/slurm-cluster/slurm.yml", own)
        ansible_lint.ask_once(Runtime, own)
        here = str(ROOT / "playbooks/slurm-cluster/../slurm-cluster/slurm.yml")
        self.assertTrue(Runtime().has_playbook(here))
        self.assertTrue(Runtime().has_playbook("slurm.yml", basedir=ROOT / "playbooks/slurm-cluster"))
        self.assertFalse(Runtime().has_playbook("submodules/kubespray/cluster.yml"))
        self.assertEqual(asked, ["submodules/kubespray/cluster.yml"])

    def test_ansible_lint_still_asks_through_what_is_replaced(self):
        from ansible_compat.runtime import Runtime
        from ansiblelint.utils import HandleChildren

        self.assertIn("runtime.has_playbook(", inspect.getsource(HandleChildren))
        self.assertIn("basedir", inspect.signature(Runtime.has_playbook).parameters)

    def test_its_questions_of_ansible_are_answered_as_ansibles_commands_do(self):
        """Three starts of Ansible in each of 420 parts, two fifths of a small one's time."""
        code = (
            "import json, sys; sys.path.insert(0, 'scripts/deepops'); import ansible_lint\n"
            "from ansible_compat.config import AnsibleConfig; from ansible_compat.runtime import Runtime\n"
            "import ansible_compat.config\n"
            "def said():\n"
            "    r = Runtime()\n"
            "    names = json.loads(r.run(['ansible-doc', '--json', '-l', '-t', 'become']).stdout)\n"
            "    return [str(r.version), sorted(names), {k: str(v) for k, v in r.config.data.items()}]\n"
            "theirs = said(); ansible_lint.ask_here(Runtime, AnsibleConfig)\n"
            "def none(*a, **k): raise AssertionError(a)\n"
            "ansible_compat.config.subprocess.run = ansible_compat.config.subprocess.Popen = none\n"
            "print(json.dumps([theirs, said()]))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env=unrecorded.env()
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        theirs, ours = json.loads(done.stdout.splitlines()[-1])
        for answers in (theirs, ours):
            answers[2].pop("DEFAULT_LOCAL_TMP")  # each process's own
        self.assertGreater(len(theirs[2]), 100)
        self.assertIn("ansible.builtin.sudo", theirs[1])
        self.assertEqual(ours, theirs)

    def test_what_it_finds_fails_as_ansible_lints_own_run_does(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "playbooks") as d:
            Path(d, "child.yml").write_text("---\n- name: Child\n  hosts: all\n  nonsense: 1\n")
            Path(d, "parent.yml").write_text(
                "---\n- name: Import it\n  ansible.builtin.import_playbook: child.yml\n"
            )
            got = self.lint(ROOT, str(Path(d, "parent.yml").relative_to(ROOT)))
            self.assertNotEqual(got.returncode, 0)
            self.assertIn("syntax-check", got.stdout)


if __name__ == "__main__":
    unittest.main()
