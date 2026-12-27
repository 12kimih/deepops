"""Every command line of the roles that brings packages from a repository is run by
plugins/packages/bounded.sh (deepops_package_bounded, roles/deepops_paths): its download
ends in time, and breaks nothing halfway. repo_package does so for the installs of its own."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import ansible_files, module, tasks, tracked  # noqa: E402

# What brings packages from a repository: dnf(8) and apt-get(8), and dnf's plugins'.
DOWNLOADS = re.compile(
    r"(?<![\w./-])(?:dnf|apt-get)(?![\w.-])(?:(?![;&|]|(?<![\w./-])(?:dnf|apt-get)(?![\w.-])).)*?"
    r"(?<![\w./=~-])(?:install|reinstall|upgrade|downgrade|distro-sync|dist-upgrade|build-dep|builddep|swap)(?![\w.-])",
    re.S,
)
# Not of those: dnf's record of why a package is there, and a simulation.
HARMLESS = re.compile(r"\bmark\b|(?<!\S)-s(?!\S)|--simulate|--downloadonly")
# Command lines of a package file on the host, which nothing is downloaded for.
LOCAL = {
    "roles/enroot/vars/main.yml": "the package file roles/enroot fetched, its capabilities restored",
    "roles/warewulf/tasks/image_boot.yml": "the package file roles/verified_download fetched, into the image",
}


def unbounded(text):
    """The command lines of TEXT that bring packages from a repository by themselves."""
    text = re.sub(r"[',\[\]\"]+", " ", text)
    found, at = [], 0
    for match in DOWNLOADS.finditer(text):
        before, at = text[at : match.start()], match.end()
        if not HARMLESS.search(match.group()) and not re.search(
            r"\bbounded\b|deepops_package_bounded", before
        ):
            found.append(match.group())
    return found


def texts():
    """(file, text) of each command a role or play runs, and of each it keeps in variables."""
    for path in ansible_files():
        if "/molecule/" in str(path):
            continue
        for task in tasks(path):
            _, args = module(task)
            if not isinstance(args, dict):
                continue
            argv = args.get("argv") or args.get("cmd") or args.get("_raw_params") or ""
            yield path, argv if isinstance(argv, str) else " ".join(map(str, argv))
            for value in (task.get("vars") or {}).values():  # a script the command is given
                if isinstance(value, str):
                    yield path, value
    for path in tracked("roles"):
        if path.parent.name in ("vars", "defaults") and path.suffix == ".yml":
            for value in (yaml.safe_load(path.read_text()) or {}).values():
                if isinstance(value, str):
                    yield path, value
        elif path.parent.name == "templates":
            yield path, "\n".join(x for x in path.read_text().splitlines() if not x.lstrip().startswith("#"))


class EveryDownload(unittest.TestCase):
    def test_every_command_that_brings_packages_is_bounded(self):
        offenders, seen, excused = [], 0, set()
        for path, text in texts():
            name = path.relative_to(ROOT).as_posix()
            seen += len(DOWNLOADS.findall(text))
            for line in unbounded(text):
                if name in LOCAL:
                    excused.add(name)
                else:
                    offenders.append(f"{name}: {line}")
        self.assertGreater(seen, 12, "the scan finds the roles' package commands")
        self.assertEqual(offenders, [], "run it by deepops_package_bounded (roles/deepops_paths)")
        self.assertEqual(excused, set(LOCAL), "a file of LOCAL has no such command any more")

    def test_the_scan_reads_each_form(self):
        for text, want in {
            "dnf -y install a": 1,
            "bounded 5 dnf -y install a": 0,
            "bounded 5 dnf -y install a || dnf -y upgrade a": 1,
            "deepops_package_bounded + ['dnf', '-y', 'module', 'install', item]": 0,
            "['apt-get', '-s', '-q', 'install'] + x": 0,
            "dnf -q mark install a": 0,
            "rpm -q dnf; echo install": 0,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(len(unbounded(text)), want)


if __name__ == "__main__":
    unittest.main()
