"""roles/cluster_bot: the administrators' command (cluster-bot.j2, `sudo cluster-bot
notices|tidy|restyle|restore [--dry-run]`) runs the bot's code with the interpreter, path, config and user of
the bot's unit, both rendered from the same role vars. Before, the owner was handed a
line of internal paths copied from the unit, which drifts when the unit changes."""

import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

TEMPLATES = ROOT / "roles/cluster_bot/templates"
SITE = {"deepops_dir": "/opt/x", "cluster_tools_lib_dir": "/usr/local/lib/tools", "cluster_bot_user": "bot user",
        "system_accounts": {"bot user": {"home": "/var/lib/bot"}}, "cluster_bot_prefs_file": "/var/lib/p/p.json",
        "node_exporter_unprivileged_dir": "/var/lib/x/textfile", "ansible_managed": "Ansible managed",
        "deepops_services_slice": "system-deepops.slice", "failover_target": "deepops-primary.target"}  # fmt: skip


def rendered(name):
    variables = {**role_defaults("deepops_paths"), **load("roles/cluster_bot/vars/main.yml"), **SITE}
    return render((TEMPLATES / name).read_text(), variables)


class AdminCommand(unittest.TestCase):
    def test_the_command_and_the_unit_run_the_same_python_path_config_and_user(self):
        unit = rendered("cluster-bot.service.j2")
        exec_start = shlex.split(re.search(r"^ExecStart=(.*)$", unit, re.M)[1])
        path = re.search(r"^Environment=PYTHONPATH=(.*)$", unit, re.M)[1]
        user = re.search(r"^User=(.*)$", unit, re.M)[1]
        script = rendered("cluster-bot.j2")
        line = re.search(r"^exec (runuser .*?\"\$@\")", script.replace("\\\n", " "), re.M | re.S)[1]
        argv = shlex.split(line)
        self.assertEqual(argv[:5], ["runuser", "-u", user, "--", "env"])
        self.assertEqual(argv[5], f"PYTHONPATH={path}")
        self.assertEqual(argv[6], exec_start[0], "the interpreter")
        self.assertEqual(argv[7:10], ["-m", "$module", exec_start[-1]], "the config")
        # Each subcommand is the bot's module of that name.
        self.assertIn('notices|tidy|restyle|restore) module="cluster_bot.$1"', script)
        self.assertIn("unban) module=cluster_bot.bans", script)
        for sub in ("notices", "tidy", "restyle"):
            self.assertTrue((ROOT / f"roles/cluster_bot/files/cluster_bot/{sub}.py").is_file())
        self.assertEqual(exec_start[1:3], ["-m", "cluster_bot.app"])

    def test_it_says_its_usage_and_wants_root(self):
        with tempfile.TemporaryDirectory() as d:
            script = Path(d, "cluster-bot")
            script.write_text(rendered("cluster-bot.j2"))
            script.chmod(0o755)
            run = lambda *a: subprocess.run([str(script), *a], capture_output=True, text=True)  # noqa: E731
            self.assertEqual(run().returncode, 2)
            self.assertEqual(run("bogus").returncode, 2)
            if os.geteuid() != 0:
                for sub in ("notices", "tidy", "restyle"):
                    done = run(sub, "--dry-run")
                    self.assertEqual(done.returncode, 1)
                    self.assertIn("sudo", done.stderr)

    def test_the_role_installs_it_and_records_it(self):
        tasks = (ROOT / "roles/cluster_bot/tasks/present.yml").read_text()
        self.assertIn("src: cluster-bot.j2", tasks)
        self.assertIn(
            "file:{{ _cluster_bot_admin_command }}",
            load("roles/cluster_bot/vars/main.yml")["cluster_bot_items"],
        )


class OneHost(unittest.TestCase):
    """The bot is on each failover host and runs on one at a time: its service and its
    timers are part of the one-host services' target and started by it alone, never at
    boot or with every timer (roles/failover_lease)."""

    def test_the_bot_and_its_timers_run_with_the_target(self):
        for name in ("cluster-bot.service.j2", "cluster-bot-scopes.timer.j2"):
            with self.subTest(name=name):
                text = rendered(name)
                self.assertIn("PartOf=deepops-primary.target", text)
                if "[Install]" in text:
                    self.assertIn("WantedBy=deepops-primary.target", text)
                    self.assertNotIn("WantedBy=multi-user.target", text)
                    self.assertNotIn("WantedBy=timers.target", text)

    def test_nothing_starts_a_one_host_unit_off_the_target(self):
        # A role whose units run with the target starts or restarts them, in a task or
        # a handler, only where the target runs: a restart starts a stopped unit, and so
        # started the bot on every failover host at once.
        from repo_scan import ansible_files, conditioned_tasks, tracked

        roles = {
            ROOT / "roles" / Path(t).resolve().relative_to(ROOT).parts[1]
            for t in tracked("roles/*/templates/*.j2")
            if "WantedBy={{ failover_target }}" in (ROOT / t).read_text()
        }
        self.assertIn(ROOT / "roles" / "cluster_bot", roles)
        for path in ansible_files():
            if not any((ROOT / path).resolve().is_relative_to(r) for r in roles):
                continue
            for task, conditions in conditioned_tasks(path):
                state = str((task.get("systemd_unit") or {}).get("state", ""))
                if "start" in state:
                    with self.subTest(path=path, task=task.get("name")):
                        self.assertRegex(f"{state} {conditions}", r"_here\b")


if __name__ == "__main__":
    unittest.main()
