"""A command an alert, a guide, a message or a doc tells an administrator to run with sudo is
one sudo finds. The RHEL family's sudo looks in no directory of /usr/local, where deepops
installs its own, so `sudo cluster-bot unban` answered "command not found" on every host of
one cluster (2026-12-27); roles/cluster_sudoers gives sudo Ubuntu's order there. One more was
found on no platform: installed in /usr/local/libexec, for a timer, and told by its name."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402

VARS = yaml.safe_load((ROOT / "roles/cluster_sudoers/vars/main.yml").read_text())
PATH = VARS["_cluster_sudoers_path"].split(":")
# Ubuntu's own secure_path (its /etc/sudoers, conformance/cluster_sudoers.yml secure-path).
UBUNTU = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin".split(":")
# The commands of the distribution, or of a vendor's package, in /usr/sbin or /usr/bin (a
# snap's in /snap/bin; Slurm's in slurm_install_prefix, /usr): not deepops' to install. A new name is added here once it is one.
SYSTEM = {
    "apparmor_parser", "apt", "apt-get", "apt-mirror", "bash", "cat", "cp", "curl", "dnf", "docker", "env", "fail2ban-client",
    "fio", "firewall-cmd", "fuser", "genisoimage", "grub-editenv", "install", "ipmitool", "journalctl",
    "ldapmodify", "maas", "mkdir", "mlxconfig", "mount", "nft", "quotaoff", "rm", "scontrol", "sed",
    "semanage", "ssh", "systemctl", "systemd-run", "tar", "tune2fs", "umount", "unattended-upgrade", "wget",
    "xfs_quota", "xorriso",
}  # fmt: skip
# Where people are told what to run: every text of the repository but what tests it, the
# upstream documents' quotes and the port that says what the Python says.
TEXTS = ("docs", "playbooks", "roles", "scripts", "skills", "config.example", "*.md", ":!roles/galaxy",
         ":!roles/*/molecule")  # fmt: skip
# `sudo`, its options (-u NAME and its like with their value) and assignments, then the command.
SUDO = re.compile(
    r"(?:^|&&|\|\|?|;|\$ |\$\(|\bssh \S+ '?)\s*sudo"
    r"(?:\s+(?:-[uUgpCRDTh]\s+(?:<[^>]*>|\S+)|-[A-Za-z]+|--[\w-]+(?:=\S+)?|[A-Z_]+=\S+))*\s+([a-z/][\w./+-]*)"
)
SPAN = re.compile(r"`([^`]{1,400})`")
FOLD = re.compile(r"\s*\n[\s#]*")
OURS = re.compile(r"/usr/local/(sbin|bin|libexec)/([A-Za-z][\w.-]*)")


def told(text, markdown):
    """The commands TEXT gives to sudo: in a code span, and in MARKDOWN's fenced blocks."""
    found, prose, fenced = [], [], False
    for line in text.splitlines():
        if markdown and line.lstrip().startswith("```"):
            fenced = not fenced
        elif fenced:
            found += SUDO.findall(line.strip())
        else:
            prose.append(line)
    for span in SPAN.findall("\n".join(prose)):
        found += SUDO.findall(FOLD.sub(" ", span).strip())
    return found


def installed():
    """{name: the directories of /usr/local the roles install it in}, and the cluster commands
    (roles/cluster_tools), which its publishing loop puts in /usr/local/bin."""
    out = {}
    for path in tracked("roles/*/defaults/*.yml", "roles/*/vars/*.yml", "roles/*/tasks/*.yml"):
        for line in path.read_text().splitlines():
            if not line.lstrip().startswith("#"):
                for where, name in OURS.findall(line):
                    out.setdefault(name, set()).add(f"/usr/local/{where}")
    # Told where it stood until it moved, to be removed.
    window = load("roles/maintenance_window/vars/main.yml")
    earlier = Path(window["_maintenance_window_earlier_command"])
    out[earlier.name].discard(str(earlier.parent))
    for name in load("roles/cluster_tools_defaults/defaults/main.yml")["cluster_tools_builtin"]:
        out.setdefault(name, set()).add("/usr/local/bin")
    return out


class Told(unittest.TestCase):
    def setUp(self):
        self.ours, self.said = installed(), {}
        for path in tracked(*TEXTS):
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            for command in told(text, path.suffix == ".md"):
                self.said.setdefault(command, set()).add(path.relative_to(ROOT).as_posix())

    def test_every_command_given_to_sudo_is_in_its_path(self):
        self.assertGreaterEqual(
            set(self.said),
            {"cluster-bot", "host-drift", "maintenance-window", "home-links", "systemctl"},
            "the texts are read",
        )
        lost = []
        for command, places in sorted(self.said.items()):
            name = command.rsplit("/", 1)[-1]
            if command.startswith("/usr/local/"):
                ok = command.rsplit("/", 1)[0] in self.ours.get(name, ())
            elif "/" in command:
                ok = True  # the distribution's, by its path
            else:
                ok = command in SYSTEM or self.ours.get(name, set()) & set(PATH) & set(UBUNTU)
            if not ok:
                lost.append(f"sudo {command} ({', '.join(sorted(places))}): installed in "
                            f"{', '.join(sorted(self.ours.get(name, ()))) or 'no directory the roles name'}")  # fmt: skip
        self.assertEqual(lost, [], "a command people run goes in /usr/local/sbin (docs/deepops/naming.md); "
                                   "one of the distribution's is listed in SYSTEM")  # fmt: skip

    def test_no_distribution_command_is_listed_that_nobody_is_told(self):
        self.assertEqual(sorted(SYSTEM - set(self.said)), [])
        self.assertEqual(sorted(SYSTEM & set(self.ours)), [], "one of deepops' own is not the system's")

    def test_an_alert_and_a_guide_name_no_command_of_a_directory_nobody_searches(self):
        """Without `sudo` before it, too: the reader is root or puts it there."""
        hidden = {name for name, where in self.ours.items() if not where & set(PATH)}
        found = []
        for path in tracked("roles/prometheus/files/rules/*.yml", "scripts/docs/site/guides/*.md"):
            for span in SPAN.findall(path.read_text()):
                words = FOLD.sub(" ", span).split()
                # A unit or a metric may have the program's name: a command has words after it.
                if len(words) > 1 and words[0] in hidden:
                    found.append(f"{path.relative_to(ROOT)}: `{' '.join(words)}`")
        self.assertEqual(found, [])

    def test_what_is_read_as_a_command(self):
        for text, commands in (
            ("run `sudo host-drift show` or `sudo -u a /usr/local/sbin/x -y`", ["host-drift", "/usr/local/sbin/x"]),
            ("the `sudo` group, sudo on Ubuntu, `sudo -v`", []),
            ("# as root (`sudo\n# maintenance-window CONFIG check`)", ["maintenance-window"]),
            ("```\n$ sudo -n systemctl stop x && sudo rm y\nsudo is here\n```", ["systemctl", "rm", "is"]),
        ):  # fmt: skip
            with self.subTest(text):
                self.assertEqual(told(text, True), commands)


class SecurePath(unittest.TestCase):
    TASKS = {t["name"]: t for t in load("roles/cluster_sudoers/tasks/main.yml") if "name" in t}
    WRITE, LEAVE = "Let sudo find the commands in /usr/local", "Leave /usr/local out of sudo's path while others may write there"  # fmt: skip
    REFUSE = "Require /usr/local to be root's alone"

    def on(self, family="RedHat", **changed):
        """What the role does on a host of FAMILY whose /usr/local is root's 0755 but for
        CHANGED ({directory's last word: stat values, None for a missing one})."""
        stats = []
        for path in VARS["_cluster_sudoers_path_dirs"]:
            over = changed.get(path.rsplit("/", 1)[-1], {})
            whole = {"exists": True, "path": path, "uid": 0, "gid": 0, "wgrp": False, "woth": False}
            stats.append({"stat": {"exists": False} if over is None else {**whole, **over}})
        if family != "RedHat":
            stats = [{"skipped": True} for _ in stats]
        self.variables = {**role_variables("cluster_sudoers"), "ansible_facts": {"os_family": family},
                          "inventory_hostname": "n1", "cluster_sudoers_path_dirs": {"results": stats}}  # fmt: skip
        did = [n for n in (self.WRITE, self.LEAVE) if condition(self.TASKS[n]["when"], self.variables)]
        refuse = self.TASKS[self.REFUSE]
        if condition(refuse["when"], self.variables) and not condition(
            refuse["assert"]["that"], self.variables
        ):
            did.append(self.REFUSE)
        return did

    def test_the_rhel_family_is_given_ubuntus_order(self):
        self.assertEqual(self.on(), [self.WRITE])
        self.assertEqual(PATH, UBUNTU[:-1])
        self.assertEqual(self.on("Debian"), [], "its own sudoers says it")
        items = "{{ _cluster_sudoers_path_items }}"
        self.assertEqual(render(items, self.variables), [])
        self.on()
        self.assertEqual(render(items, self.variables), ["file:" + VARS["_cluster_sudoers_path_file"]])

    def test_a_directory_others_may_write_in_is_refused_and_named(self):
        for changed in ({"bin": {"wgrp": True}}, {"sbin": {"woth": True}}, {"local": {"uid": 1000}}):
            with self.subTest(changed):
                self.assertEqual(self.on(**changed), [self.LEAVE, self.REFUSE])
                [name] = changed
                said = render(self.TASKS[self.REFUSE]["assert"]["fail_msg"], self.variables)
                self.assertRegex(said, rf"^/usr/(local/)?{name} on n1 ")
        self.assertEqual(self.on(sbin=None), [self.WRITE], "one not made yet: only root can make it")

    def test_the_file_is_one_sudo_reads_and_the_roles_own(self):
        name = Path(VARS["_cluster_sudoers_path_file"]).name
        self.assertRegex(name, r"^[\w-]+$", "sudo skips a name with a dot")
        self.assertIn("_cluster_sudoers_path_items", VARS["cluster_sudoers_items"])
        classify = self.TASKS["Classify the sudoers drop-ins"]["vars"]["cluster_sudoers_unmanaged_names"]
        self.assertIn("_cluster_sudoers_path_file | basename", classify, "a prune leaves it")
        write = self.TASKS[self.WRITE]["copy"]
        self.assertEqual(
            (write["validate"], write["mode"], write["owner"]), ("visudo -cf %s", "0440", "root")
        )
        self.on()
        with tempfile.NamedTemporaryFile("w", suffix="-sudoers") as f:
            f.write(render(write["content"], self.variables))
            f.flush()
            try:
                read = subprocess.run(
                    ["/usr/sbin/visudo", "-cf", f.name], capture_output=True, text=True, check=False
                )
            except FileNotFoundError:
                self.skipTest("visudo is not installed here")
        self.assertEqual(read.returncode, 0, read.stdout + read.stderr)


if __name__ == "__main__":
    unittest.main()
