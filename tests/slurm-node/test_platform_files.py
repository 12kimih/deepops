#!/usr/bin/env python3
"""roles/slurm on hosts whose distribution lacks a file or directory the role edits, and
the accounting database's first start. Each stopped or exposed a real run in a container
of the platform (2026-12-26)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, role_variables  # noqa: E402

TASKS = "roles/slurm/tasks/"


def index(tasks, name):
    return next(i for i, t in enumerate(tasks) if t.get("name") == name)


class Files(unittest.TestCase):
    def test_a_host_without_logind_conf_in_etc_is_left_alone(self):
        """Rocky Linux 10 ships it under /usr/lib/systemd: lineinfile failed on it."""
        edit = next(t for t in load(TASKS + "shmfix.yml") if "lineinfile" in t)
        for there in (True, False):
            self.assertEqual(
                condition(edit["when"], {"slurm_logind_conf": {"stat": {"exists": there}}}), there
            )

    def test_a_login_host_gets_the_directory_of_sackd_s_options_first(self):
        """Ubuntu has no /etc/sysconfig; only a compute node's tasks made it."""
        tasks = load(TASKS + "misc-node.yml")
        made = next(
            i for i, t in enumerate(tasks) if t.get("file", {}).get("path") == "{{ slurm_sysconf_dir }}"
        )
        self.assertLess(made, index(tasks, "Point sackd at the controllers"))

    def test_the_repository_s_signer_has_the_agent_that_holds_its_key(self):
        self.assertLessEqual(
            {"gpg", "gpg-agent"}, set(role_variables("slurm")["_slurm_pkg_formats"]["Debian"]["repo_tools"])
        )


class Database(unittest.TestCase):
    def test_its_settings_are_written_before_its_first_start(self):
        """Rocky Linux's server listened on every address until the next reboot."""
        tasks = load(TASKS + "controller.yml")
        written = next(i for i, t in enumerate(tasks) if t.get("include_tasks") == "database-dropin.yml")
        self.assertLess(index(tasks, "Install the accounting database"), written)
        self.assertLess(written, index(tasks, "Start mariadb"))


if __name__ == "__main__":
    unittest.main()
