"""roles/cluster_sudoers prunes with the run's own way to root in mind. The drop-in
bootstrap-sudo.yml wrote for the login Ansible comes in as was pruned like any other,
taking the run's only sudo grant with it: now it stays while `sudo -l -U` shows that
login no other grant, and every prune is made with a way back (roles/way_back) that the
host undoes unless become works again over a new connection. bootstrap-sudo.yml named
the file after the login, which sudo skips for a login with a dot, and ran on every
host of the inventory without a limit."""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import role_tasks  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import load, same_name  # noqa: E402

spec = importlib.util.spec_from_file_location("sudoers", ROOT / "plugins/filter/sudoers.py")
sudoers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sudoers)

OWN = "alice ALL=(ALL) NOPASSWD:ALL\n"
ONLY = """Matching Defaults entries for alice on n1:
    env_reset, mail_badpass

User alice may run the following commands on n1:
    (ALL) NOPASSWD: ALL
"""
MORE = ONLY + "    (ALL : ALL) ALL\n"


class Filters(unittest.TestCase):
    def test_the_name_is_one_sudo_reads(self):
        self.assertEqual(sudoers.sudoers_dropin_name("alice"), "alice")
        self.assertEqual(sudoers.sudoers_dropin_name("first.last"), "first_last")
        self.assertEqual(sudoers.sudoers_dropin_name("a~"), "a_")

    def test_another_grant(self):
        self.assertFalse(sudoers.sudoers_other_grant(ONLY, OWN))
        self.assertTrue(sudoers.sudoers_other_grant(MORE, OWN))
        self.assertFalse(sudoers.sudoers_other_grant("User alice is not allowed to run sudo on n1.\n", OWN))
        # Comments, Defaults and aliases are not grants of the file.
        commented = "# bootstrap\nDefaults:alice !lecture\nCmnd_Alias X = /bin/true\n" + OWN
        self.assertFalse(sudoers.sudoers_other_grant(ONLY, commented))


def note(login, listing, unmanaged=("alice", "stray")):
    import base64

    variables = {
        "cluster_sudoers_prune": True,
        "cluster_sudoers_unmanaged": list(unmanaged),
        "cluster_sudoers_login": {"stdout": login},
        "cluster_sudoers_login_rule": {"content": base64.b64encode(OWN.encode()).decode()},
        "cluster_sudoers_login_grants": {"stdout": listing},
    }
    tasks = ["Note the drop-ins to remove"]
    play = role_tasks.tasks("roles/cluster_sudoers/tasks/main.yml", tasks)
    play.append({"ansible.builtin.debug": {"msg": "PRUNE={{ cluster_sudoers_prune_now | join(',') }}"}})
    import yaml

    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "play.yml").write_text(yaml.safe_dump(
            [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": variables, "tasks": play}]
        ))  # fmt: skip
        done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,",
                               str(Path(d) / "play.yml")], cwd=ROOT, capture_output=True, text=True,
                              env=unrecorded.env(), timeout=unrecorded.TIMEOUT)  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    return next(line for line in done.stdout.splitlines() if "PRUNE=" in line).split("PRUNE=")[1].strip('" ')


class Prune(unittest.TestCase):
    def test_the_runs_only_grant_stays(self):
        self.assertEqual(note("alice", ONLY), "stray")

    def test_it_goes_where_sudo_shows_another(self):
        self.assertEqual(note("alice", MORE), "alice,stray")

    def test_another_logins_file_goes(self):
        self.assertEqual(note("bob", ONLY), "alice,stray")

    def test_the_removal_is_proven_and_undone_otherwise(self):
        tasks = load("roles/cluster_sudoers/tasks/prune.yml")
        block = next(t for t in tasks if same_name(t.get("name"), "Remove unmanaged sudoers drop-ins"))
        steps = [(t.get("include_role") or {}).get("tasks_from") or "remove" for t in block["block"]]
        self.assertEqual(steps, ["check", "arm", "remove", "confirm"])
        confirm = block["block"][-1]["include_role"]
        self.assertTrue(confirm["apply"]["become"])
        self.assertIn("cluster_sudoers_prune_now", block["vars"]["way_back_restore"])


class Bootstrap(unittest.TestCase):
    PLAY = ROOT / "playbooks/bootstrap/bootstrap-sudo.yml"

    def test_the_grant_is_named_as_sudo_reads_it(self):
        [play] = load("playbooks/bootstrap/bootstrap-sudo.yml")
        grant = next(
            t for t in play["tasks"] if str(t.get("name", "")).startswith("Grant password-less sudo")
        )
        self.assertTrue(grant["copy"]["dest"].endswith("| sudoers_dropin_name }}"))

    def test_without_a_limit_it_refuses_before_anything(self):
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
             str(self.PLAY)], cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(),
            timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("name the new nodes with -l", " ".join(done.stdout.split()))
        self.assertNotIn("Install sudo package", done.stdout)


if __name__ == "__main__":
    unittest.main()
