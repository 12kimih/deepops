"""roles/host_baseline tasks_from set_aside: what a role takes out of service goes to one
place, says where it is now, never over an earlier copy, and has an end there; and no role
keeps such things anywhere else."""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
import repo_scan  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import tmpfiles_age  # noqa: E402

TASKS = [
    "Check the request",
    "Look for the files to set aside",
    "Set aside {{ host_baseline_set_aside_kind }}",
]
SAY = [
    {
        "ansible.builtin.debug": {
            "msg": "at={{ host_baseline_set_aside.results | map(attribute='stdout') | join(',') }}="
        }
    }
]


class SetAside(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def aside(self, paths, kind="sshd"):
        code, out = role_tasks.run(
            "roles/host_baseline/tasks/set_aside.yml", TASKS,
            {"host_baseline_set_aside_paths": [str(p) for p in paths], "host_baseline_set_aside_kind": kind,
             "deepops_set_aside_dir": str(self.tmp / "aside")}, more=SAY)  # fmt: skip
        found = re.search(r"at=(.*?)=", out)
        return code, [Path(p) for p in found[1].split(",") if p] if found else out

    def test_moved_as_it_was_and_told_where(self):
        file, link = self.tmp / "50-cloud.conf", self.tmp / "gone.conf"
        file.write_text("PasswordAuthentication yes\n")
        file.chmod(0o600)
        os.utime(file, (1, 1))
        link.symlink_to("/nowhere")
        code, now = self.aside([file, link, self.tmp / "never-there"])
        self.assertEqual(code, 0, now)
        self.assertEqual([p.name for p in now], [str(p)[1:].replace("/", "_") for p in (file, link)])
        self.assertEqual((now[0].stat().st_mode & 0o777, now[0].stat().st_mtime), (0o600, 1))
        self.assertTrue(now[1].is_symlink())
        self.assertFalse(file.exists() or link.is_symlink())

    def test_an_earlier_copy_stays_a_dead_link_too(self):
        path = self.tmp / "a.conf"
        path.symlink_to("/nowhere")
        _, [first] = self.aside([path])
        path.write_text("second")
        _, [second] = self.aside([path])
        self.assertTrue(first.is_symlink())
        self.assertEqual(second.read_text(), "second")

    def test_a_kind_is_one_word(self):
        code, _ = self.aside([], kind="../elsewhere")
        self.assertNotEqual(code, 0)


class End(unittest.TestCase):
    def rule(self):
        write = next(t for t in load("roles/host_baseline/tasks/set_aside_dir.yml") if "copy" in t)
        values = {**role_variables("deepops_paths"), **role_variables("host_baseline")}
        [rule] = tmpfiles_age.rules(render(write["copy"]["content"], values))
        return rule, values

    def test_it_ends_by_the_day_it_came_not_by_its_own_age_or_a_read(self):
        rule, values = self.rule()
        self.assertEqual(rule.path, values["deepops_set_aside_dir"])
        self.assertEqual((rule.age, rule.age_by_file, rule.age_by_dir), (90 * 86400, "c", "c"))

    def test_no_role_has_a_place_of_its_own_for_them(self):
        """What /var/backups holds has an end: this directory's age, a count its role keeps
        (Grafana's copies, the directory's dumps), or the change that ends the wait (way_back)."""
        known = {"deepops-set-aside", "deepops-sudoers", "grafana", "netplan", "nft-table", "slapd"}
        named = set()
        for path in repo_scan.tracked("roles", "playbooks"):
            if path.suffix in (".yml", ".sh", ".py", ".j2"):
                named |= set(re.findall(r"/var/backups/([\w-]+)", path.read_text()))
        self.assertEqual(named, known)


if __name__ == "__main__":
    unittest.main()
