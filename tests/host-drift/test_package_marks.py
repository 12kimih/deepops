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


def runs(text):
    """The dnf command lines in TEXT (an argv, a list or its Jinja, a script), each from
    its dnf to the next: a script asked its repositories first and installed after, and
    its install went unseen (2026-12-23)."""
    return re.split(r"(?<![\w./-])(?=dnf(?![\w.-]))", text)[1:]


def transaction(run):
    """Whether RUN (one of runs()) changes the installed set; the comment's own expression
    is no part of the command."""
    run = re.sub(r"\{\{\s*deepops_package_mark\s*\}\}", "MARK", run)
    return dnf_transaction(re.findall(r"[\w.:=-]+", re.sub(r"--comment=(?:' ~ [^,\]]*|\S*)", "", run)))


def unmarked_runs(text):
    """(how many transactions TEXT runs, how many of them carry no mark)."""
    found = [run for run in runs(text) if transaction(run)]
    return len(found), sum(not ("--comment=" in run and "deepops_package_mark" in run) for run in found)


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
                if name.rpartition(".")[2] not in ("command", "shell") and not args.get("argv"):
                    continue
                argv = args.get("argv") or args.get("cmd") or args.get("_raw_params")
                text = argv if isinstance(argv, str) else ", ".join(map(str, argv or []))
                count, bare = unmarked_runs(text)
                seen += count
                if bare:
                    unmarked.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
        # An argv a role keeps in its variables (enroot's capability restore).
        for path in tracked("roles"):
            if path.parent.name not in ("vars", "defaults") or path.suffix != ".yml":
                continue
            for key, value in (yaml.safe_load(path.read_text()) or {}).items():
                count, bare = unmarked_runs(value) if isinstance(value, str) else (0, 0)
                seen += count
                if bare:
                    unmarked.append(f"{path.relative_to(ROOT)}: {key}")
        self.assertGreater(seen, 4, "the scan finds the roles' dnf transactions")
        self.assertEqual(unmarked, [], "add --comment=<deepops_package_mark>=<role>")

    def test_each_run_of_a_script_is_read(self):
        marked = "dnf --comment={{ deepops_package_mark }}=x -y"
        for text, want in {
            "p=$(dnf -q repoquery --available $p); dnf -y reinstall $p": (1, 1),
            f"dnf -q repoquery $p; {marked} reinstall $p": (1, 0),
            f"{marked} install a || dnf -y upgrade a": (2, 1),
            "['dnf', '--comment=' ~ deepops_package_mark ~ '=x', '-y', 'remove'] + names": (1, 0),
            "rpm -q dnf; dnf module list": (0, 0),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(unmarked_runs(text), want)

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
