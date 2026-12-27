"""A cluster command that Slurm runs, installed from its role and run as Slurm runs it.

slurm.conf names a program and Slurm runs it with an argv of its own: MailProg as
`MailProg -s SUBJECT USER`, nothing more, in an environment holding the job's variables
alone, no PATH (Slurm 26.05.6 src/slurmctld/agent.c _mail_proc and _build_mail_env,
src/slurmctld/job_mgr.c job_common_env_vars). No argument of ours rides along (roles/
slurm checks MailProg equals the command), so a command that needs one passes it itself
(cluster_tools_lib_command.args). job-notice, wanting its config first and given none,
exited 2 on every notice while the module's own tests called main() with the config.

Every program slurm.conf names (the slurm_programs_keys of roles/slurm) that is a
cluster command (a tasks_from: command registration) must be in SLURM_CALLS, with the
argv and environment Slurm gives it; each is installed from its role's registration,
the args resolved from the role's variables, and run with exactly those.
"""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import ansible_yaml  # noqa: E402
import bounds  # noqa: E402
import repo_scan  # noqa: E402
from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.template import Templar, trust_as_template  # noqa: E402
from command_launcher import install  # noqa: E402

NAME = re.compile(r"(?<![\w.'\"])[A-Za-z_]\w*")
SLURM_VARS = "roles/slurm/vars/main.yml"
SLURM_DEFAULTS = "roles/slurm/defaults/main.yml"
# A job's END notice as slurmctld sends it: the subject agent.c writes, the job's mail
# user (its own user unless --mail-user), and job_common_env_vars' variables with
# _build_mail_env's and _set_job_time's, every value a placeholder.
END_ENV = {
    "SLURM_CLUSTER_NAME": "cluster", "SLURM_JOB_ACCOUNT": "team", "SLURM_JOB_ID": "42",
    "SLURM_JOBID": "42", "SLURM_JOB_NAME": "train", "SLURM_JOB_USER": "alice",
    "SLURM_JOB_UID": "1001", "SLURM_JOB_GID": "1001", "SLURM_JOB_GROUP": "alice",
    "SLURM_JOB_NODELIST": "node1", "SLURM_JOB_PARTITION": "batch",
    "SLURM_JOB_START_TIME": "1000", "SLURM_JOB_END_TIME": "4723",
    "SLURM_JOB_EXIT_CODE": "0", "SLURM_JOB_EXIT_CODE2": "0:0", "SLURM_JOB_DERIVED_EC": "0",
    "SLURM_JOB_STATE": "COMPLETED", "SLURM_JOB_MAIL_TYPE": "Ended",
    "SLURM_JOB_RUN_TIME": "01:02:03", "SLURM_JOB_EXIT_CODE_MAX": "0",
}  # fmt: skip
SLURM_CALLS = {
    "MailProg": {
        "argv": ["-s", "Slurm Job_id=42 Name=train Ended, Run time 01:02:03, COMPLETED, ExitCode 0", "alice"],
        "env": END_ENV,
    },
}


def trusted(value):
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trusted(v) for v in value]
    return value


def names(value):
    """The variable names a value's templates may give (a condition's are not: `A if
    COND else B` gives A or B)."""
    found = set()
    for expr in re.findall(r"\{\{(.*?)\}\}", str(value), re.S):
        expr = re.sub(r"\bif\b.*?\belse\b", " ", re.sub(r"'[^']*'|\"[^\"]*\"", "", expr), flags=re.S)
        found |= set(NAME.findall(expr))
    return found


def registrations():
    """(role, cluster_tools_lib_command) for every command a role installs."""
    found = []
    for path in repo_scan.ansible_files():
        facts = {}
        for task in repo_scan.tasks(path):
            mod, args = repo_scan.module(task)
            if mod == "set_fact":
                facts.update(args)
            own = mod in ("include_tasks", "import_tasks") and "roles/cluster_tools_lib/tasks" in str(path)
            if not (own and "command.yml" in str(args)) and not (
                mod in ("include_role", "import_role") and args.get("tasks_from") == "command"
            ):
                continue
            command = (task.get("vars") or {}).get("cluster_tools_lib_command")
            if isinstance(command, str):  # "{{ x }}", set by a set_fact before it
                command = facts[next(iter(names(command)))]
            parts = Path(path).relative_to(ROOT).parts
            if command:
                found.append((parts[1] if parts[0] == "roles" else None, command))
    # A role's list of them (cluster_tools_lib_commands), in its vars.
    for path in repo_scan.tracked("roles/*/vars/main.yml"):
        for name, value in (repo_scan.load(path) or {}).items():
            if name.endswith("_own_commands"):
                found += [(path.relative_to(ROOT).parts[1], command) for command in value]
    return found


def slurm_programs():
    """{slurm.conf key: the variable names its value reaches} for every program
    slurm.conf names, through every role variable on the way."""
    keys = set()
    for path in ("roles/slurm/tasks/compute.yml", "roles/slurm/tasks/controller.yml"):
        for task in repo_scan.tasks(ROOT / path):
            keys.update((task.get("vars") or {}).get("slurm_programs_keys") or [])
    defined = {}
    for path in repo_scan.role_var_files():
        defined.update(repo_scan.load(path) or {})
    values = {**(ansible_yaml.load(SLURM_DEFAULTS).get("slurm_conf_defaults") or {}),
              **ansible_yaml.load(SLURM_VARS)["_slurm_conf_computed"]}  # fmt: skip
    reached = {}
    for key in keys & set(values):
        seen, todo = set(), names(values[key])
        while todo:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                todo |= names(defined.get(name, ""))
        reached[key] = seen
    return keys, reached


class SlurmRunsCommands(unittest.TestCase):
    def test_every_slurm_program_that_is_a_cluster_command_is_run_as_slurm_runs_it(self):
        keys, reached = slurm_programs()
        self.assertGreaterEqual(len(keys), 10, "the slurm.conf program keys were not found")
        commands = registrations()
        self.assertGreaterEqual(len(commands), 30, "the command registrations were not found")
        called = {}
        for key, seen in reached.items():
            for role, command in commands:
                dest = names(command["dest"])
                if len(dest) == 1 and dest <= seen:
                    called[key] = (role, command)
        self.assertEqual(
            sorted(called),
            sorted(SLURM_CALLS),
            "a slurm.conf program that is a cluster command: add how Slurm calls it",
        )
        for key, (role, command) in called.items():
            with self.subTest(key=key, command=command["dest"]):
                self.run_as_slurm(key, role, command)

    def run_as_slurm(self, key, role, command):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            variables = {**ansible_yaml.role_defaults(role), **ansible_yaml.role_vars(role),
                         "cluster_tools_lib_config_dir": str(d / "etc"), "deepops_state_dir": str(d / "state")}  # fmt: skip
            command = Templar(loader=DataLoader(), variables=trusted(variables)).template(trusted(command))
            CONFIG_WRITERS[command["module"]](d, command.get("args") or [])
            program = install(d / "program", command)
            call = SLURM_CALLS[key]
            done = subprocess.run(
                [str(program), *call["argv"]],
                env=call["env"],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=bounds.CHILD,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            CONFIG_CHECKS[command["module"]](self, d, done)


def job_notice_config(d, args):
    """The config the role writes, at the path the command passes (its first argument),
    with a placeholder token and dry_run: nothing reaches Slack."""
    (d / "token").write_text("test-token\n")
    cfg = Path(args[0]) if args else d / "missing.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"token_file": str(d / "token"), "members": {"alice": "UALICE"},
                               "email_domain": "example.org", "state_file": str(d / "notice" / "state.json"),
                               "coalesce_seconds": 600, "prefs_file": str(d / "prefs.json"), "dry_run": True,
                               "dm_metrics": "", "notify_medium": "slack"}))  # fmt: skip


def job_notice_sent(test, d, done):
    """The notice was rendered for the job's user and recorded as their open message."""
    test.assertIn("`42` train", done.stdout)
    lines = json.loads((d / "notice" / "state.json").read_text())["UALICE"]["lines"]
    test.assertEqual(len(lines), 1)
    test.assertTrue(lines[0].startswith("`42` train"), lines)


CONFIG_WRITERS = {"cluster_tools.job_notice": job_notice_config}
CONFIG_CHECKS = {"cluster_tools.job_notice": job_notice_sent}


if __name__ == "__main__":
    unittest.main()
