"""Every package transaction of deepops' own carries deepops_package_mark (roles/deepops_paths),
so apt's and dnf's history tell it from a person's (roles/host_drift): setup.sh's install
of the checks' tools read as a hand install on the head node (2026-12-09). apt-get carries
it as an option, dnf as the transaction's comment."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import ansible_files, module, tasks, tracked  # noqa: E402

# A command line that runs apt-get or dnf as root (sudo, or setup.sh's as_sudo), not a
# message; dnf's own commands that change nothing (config-manager) need no mark.
RUN = re.compile(r"^\s*(?:as_)?sudo\b.*\b(apt-get|dnf\b(?! config-manager))")
MARKED = re.compile(r"APT_RUN|DNF_RUN|DeepOps::Run=")
# dnf's commands that make a transaction its history keeps (dnf(8)); of module, group and
# mark, the subcommands that change something (module list, group info only read).
DNF_TRANSACTION = {"install", "reinstall", "remove", "erase", "upgrade", "update", "downgrade",
                   "distro-sync", "swap", "autoremove"}  # fmt: skip
DNF_CHANGING = {
    "module": {"enable", "disable", "reset", "install", "remove", "switch-to"},
    "group": {"install", "remove", "upgrade", "mark"},
    "mark": {"install", "remove", "group"},
}


def transaction(text):
    """Whether TEXT (an argv, a list or its Jinja) runs a dnf transaction; the comment's
    own expression is no part of the command."""
    return dnf_transaction(re.findall(r"[\w.:=-]+", re.sub(r"--comment=[^,\]]*", "", text)))


def marked(text):
    return "--comment=" in text and "deepops_package_mark" in text


def dnf_transaction(words):
    """Whether WORDS (an argv's) run a dnf command that changes the installed set."""
    if "dnf" not in words:
        return False
    command = [w for w in words[words.index("dnf") + 1 :] if not w.startswith("-")]
    if not command:
        return False
    if command[0] in DNF_CHANGING:
        return len(command) > 1 and command[1] in DNF_CHANGING[command[0]]
    return command[0] in DNF_TRANSACTION


class AptMarks(unittest.TestCase):
    def test_every_scripts_apt_run_is_marked(self):
        unmarked = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in tracked("scripts")
            if path.suffix == ".sh"
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if RUN.search(line) and not MARKED.search(line)
        ]
        self.assertEqual(unmarked, [], 'run it as setup.sh does: "${APT_RUN[@]}"')

    def test_every_roles_dnf_transaction_is_marked(self):
        """A task's dnf run on a host names the mark in --comment; one inside a container
        (the Slurm build's) leaves its history there."""
        unmarked, seen = [], 0
        for path in ansible_files():
            for task in tasks(path):
                name, args = module(task)
                if name in (None, "docker_container_exec", "community.docker.docker_container_exec"):
                    continue
                argv = args.get("argv")
                text = argv if isinstance(argv, str) else ", ".join(map(str, argv or []))
                if transaction(text):
                    seen += 1
                    if not marked(text):
                        unmarked.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
        # An argv a role keeps in its variables (enroot's capability restore).
        for path in tracked("roles"):
            if path.parent.name not in ("vars", "defaults") or path.suffix != ".yml":
                continue
            for key, value in (yaml.safe_load(path.read_text()) or {}).items():
                if isinstance(value, str) and transaction(value):
                    seen += 1
                    if not marked(value):
                        unmarked.append(f"{path.relative_to(ROOT)}: {key}")
        self.assertGreater(seen, 4, "the scan finds the roles' dnf transactions")
        self.assertEqual(unmarked, [], "add --comment=<deepops_package_mark>=<role>")

    def test_setup_reads_the_mark_where_the_roles_do(self):
        mark = re.search(
            r'^deepops_package_mark: "(.*)"$',
            (ROOT / "roles/deepops_paths/defaults/main.yml").read_text(),
            re.M,
        )
        self.assertIsNotNone(mark, "setup.sh reads this line")
        self.assertIn("roles/deepops_paths/defaults/main.yml", (ROOT / "scripts/setup.sh").read_text())


if __name__ == "__main__":
    unittest.main()
