"""A playbook that only depends on a shared component installs it where it is missing and
never moves it (cluster_tools, Docker, the container toolkit).

fail2ban.yml run to change one jail also switched the host's sq, qos, timers and SSH login
gate to the checkout's code, and any monitoring playbook could restart dockerd for a new
engine. Run for real: the roles' own task files, in scratch directories.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
import tool_modules  # noqa: E402
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402
import repo_files  # noqa: E402
import sandbox_path  # noqa: E402
from repo_scan import tracked  # noqa: E402

BIN = Path(sys.executable).parent
MODULES = tool_modules.package()


class Used(unittest.TestCase):
    """scripts/deepops/tool_modules.py: never fewer modules than a program can load."""

    def test_names_computed_at_run_time_are_the_known_ones(self):
        computed = [
            name for name, path in sorted(MODULES.items())
            if re.search(r"import_module\(|__import__\(|\bexec\(|runpy", path.read_text())
        ]  # fmt: skip
        self.assertEqual(computed, ["banner", "cli", "config"], "its docstring says why these are covered")

    def test_a_program_loads_nothing_outside_its_set(self):
        """Every command module imported for real, each in a package of its set alone."""
        commands = {
            m
            for p in tracked("roles/*/tasks/*.yml", "roles/*/vars/main.yml")
            for m in re.findall(r"module: cluster_tools\.(\w+)", p.read_text())
        }
        self.assertGreater(len(commands), 20)
        for command in sorted(commands & set(MODULES)):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tmp:
                os.mkdir(f"{tmp}/cluster_tools")
                for name in tool_modules.closure([command], MODULES):
                    shutil.copy(MODULES[name], f"{tmp}/cluster_tools/")
                code = f"import sys; sys.path.insert(0, {tmp!r}); import cluster_tools.{command}"
                done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_lazy_and_named_imports_count(self):
        text = 'def f():\n    from . import bans\n    return "cluster_tools.journald"\n'
        self.assertEqual(tool_modules.loads(text, MODULES), {"bans", "journald"})

    # maintenance and os_updates run as steps of a maintenance run, which looks first
    # (roles/maintenance/tasks/run.yml).
    LOOKED_AT_BY_THE_RUN = {"maintenance", "os_updates"}

    def test_a_role_that_installs_a_program_looks_at_the_package_before_it_changes_the_host(self):
        """roles/slurm looked while installing gres-topology, by which time the node's slurmd
        was stopped and its packages replaced."""
        installs = re.compile(r"tasks_from: (command|units_kept|gres_topology)\b")
        roles = {
            p.relative_to(ROOT).parts[1] for p in tracked("roles/*/tasks/*.yml") if installs.search(p.read_text())
        } - {"cluster_tools_lib"}  # fmt: skip
        self.assertGreater(len(roles), 20)
        without = set()
        for role in roles:
            meta = yaml_load.load((ROOT / "roles" / role / "meta" / "main.yml").read_text())
            needs = [d["role"] if isinstance(d, dict) else d for d in meta.get("dependencies") or []]
            if "cluster_tools_lib" not in needs:
                without.add(role)
        self.assertEqual(without, self.LOOKED_AT_BY_THE_RUN)
        steps = yaml_load.load((ROOT / "roles/maintenance/tasks/run.yml").read_text())
        self.assertEqual(steps[0]["ansible.builtin.include_role"]["name"], "cluster_tools_lib")


class Compared(unittest.TestCase):
    """plugins/filter/live_package.py: what the host said against what the play needs."""

    LIVE = ["a1  cli.py", "b1  slurm.py", "c1  ../cluster_bot/app.py"]

    def test_what_differs_or_is_missing_is_named_and_the_whole_is_seen(self):
        compared = in_tree.load("plugins/filter/live_package.py").live_package
        needs = {"cli.py": "a1", "slurm.py": "b1"}
        whole = {**needs, "../cluster_bot/app.py": "c1"}
        self.assertEqual(compared(self.LIVE, needs, whole),
                         {"other": [], "whole": True, "same": sorted(whole)})  # fmt: skip
        self.assertEqual(compared(self.LIVE, needs, {**whole, "new.py": "d1"}),
                         {"other": [], "whole": False, "same": sorted(needs)})  # fmt: skip
        got = compared(self.LIVE, {**needs, "slurm.py": "b2", "new.py": "d1"})
        self.assertEqual((got["other"], got["whole"]), (["new.py", "slurm.py"], False))
        self.assertEqual(compared([], needs, whole)["other"], sorted(needs))


class Package(unittest.TestCase):
    """roles/cluster_tools_lib as the dependency of a play's role (a stand-in named
    fail2ban, whose real files say what it uses)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        role = self.dir / "roles" / "fail2ban"
        for part, text in (
            ("meta", "dependencies: [cluster_tools_lib]\n"),
            ("tasks", '- ansible.builtin.file: {path: "{{ wrote }}", state: touch, mode: "0644"}\n'),
        ):
            (role / part).mkdir(parents=True)
            (role / part / "main.yml").write_text(text)
        # The role itself, its files this test's account's instead of root's.
        lib = self.dir / "roles" / "cluster_tools_lib"
        shutil.copytree(
            ROOT / "roles" / "cluster_tools_lib", lib, ignore=shutil.ignore_patterns("__pycache__")
        )
        # Never this host's own units: a real service that imports the package would be
        # looked up and restarted.
        (self.dir / "units").mkdir()
        for path in (lib / "tasks").glob("*.yml"):
            text = re.sub(r"    (owner|group): root\n", "", path.read_text())
            path.write_text(text.replace("/etc/systemd/system", str(self.dir / "units")))
        (self.dir / "roles" / "cluster_bot").symlink_to(ROOT / "roles" / "cluster_bot")
        for name in ("scripts", "plugins"):
            (self.dir / name).symlink_to(ROOT / name)
        (self.dir / "play.yml").write_text(
            "- hosts: localhost\n  connection: local\n  gather_facts: false\n  roles: [fail2ban]\n"
        )
        self.live = self.dir / "lib" / "cluster_tools"

    def deploy(self, *args, **extra):
        wrote = self.dir / "wrote"
        wrote.unlink(missing_ok=True)
        variables = {"cluster_tools_lib_dir": str(self.dir / "lib"), "cluster_tools_lib_config_dir": str(self.dir / "etc"),
                     "cluster_tools_lib_python": sys.executable, "wrote": str(wrote), "ansible_become": False, "deepops_dir": str(self.dir / "deepops"), "deepops_component_states": {"fail2ban": "present"}, "deepops_component_record": str(self.dir / "components.fact"), "component_record_become": False, **extra}  # fmt: skip
        run = subprocess.run(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", "-e", json.dumps(variables), *args, str(self.dir / "play.yml")],
            env=unrecorded.env(ANSIBLE_ROLES_PATH=f"{self.dir}/roles:{ROOT}/roles", HOME=str(self.dir)),
            capture_output=True, text=True, cwd=ROOT, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.said = " ".join((run.stdout + run.stderr).split())
        return run.returncode == 0, wrote.exists()

    def publish_old(self, **changed):
        """A host with a live release whose modules in CHANGED hold other text (None: none)."""
        self.assertEqual(self.deploy(), (True, True), self.said)
        for name, text in changed.items():
            path = self.live / f"{name}.py"
            path.write_text(text) if text is not None else path.unlink()
        return self.snapshot()

    def snapshot(self):
        return {p.name: p.read_text() for p in self.live.glob("*.py")}, os.readlink(self.live)

    def test_a_new_host_gets_the_package(self):
        self.assertEqual(self.deploy("--check")[0], True, self.said)
        self.assertEqual(self.deploy(), (True, True), self.said)
        self.assertEqual({p.stem for p in self.live.glob("*.py")}, set(MODULES))

    def test_a_package_that_is_all_this_checkouts_is_looked_at_once_a_run(self):
        self.publish_old()
        play = self.dir / "play.yml"
        play.write_text(play.read_text() * 2)
        looked = "Work out what this play's roles use of the package"
        self.assertEqual(self.deploy(), (True, True), self.said)
        self.assertEqual(self.said.count(looked), 1, self.said)
        (self.live / "usage_report.py").write_text("OLD = True\n")  # not what the role uses
        self.assertEqual(self.deploy(), (True, True), self.said)
        self.assertEqual(
            self.said.count(looked), 2, "other code somewhere: each play's own use is held to it"
        )

    def test_the_package_is_claimed_where_its_claim_is_missing_and_once(self):
        """Every play with a role of the package's claimed it again, on every host."""
        claims, record = "Record the files of cluster_tools_lib", self.dir / "components.fact"
        item = f"dir:{self.dir}/lib"
        self.assertEqual(self.deploy(), (True, True), self.said)
        self.assertEqual(self.said.count(claims), 1, "a new host")
        held = json.loads(record.read_text())
        self.assertEqual(held["items"][item], ["cluster_tools_lib"])
        self.assertEqual(self.deploy(), (True, True), self.said)
        self.assertNotIn(claims, self.said, "a host that has it")
        # What the record says counts, whoever changed it, never what an earlier play found.
        stale = {**held, "items": {**held["items"], "file:/etc/x": ["cluster_tools_lib"]}}
        for text in (json.dumps({**held, "items": {item: ["other"]}}), json.dumps(stale), None):
            record.unlink() if text is None else record.write_text(text)
            self.assertEqual(self.deploy(), (True, True), self.said)
            self.assertEqual(self.said.count(claims), 1, text)
            now = json.loads(record.read_text())["items"]
            self.assertIn("cluster_tools_lib", now[item])
            self.assertNotIn("file:/etc/x", now)
        for tags in ("x", "people"):
            self.assertTrue(self.deploy("--tags", tags)[0], self.said)
            self.assertNotIn(claims, self.said, "a run of some tags looks too")
        record.write_text("{")
        self.assertFalse(self.deploy()[0], "a record that cannot be read is named, not passed over")
        self.assertIn("is not JSON", self.said)

    def test_a_package_that_differs_elsewhere_is_kept_in_silence(self):
        before = self.publish_old(usage_report="OLD = True\n")
        self.assertEqual(self.deploy(), (True, True), self.said)
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn("cluster-tools.yml", self.said)

    def stopped(self, **changed):
        """A host whose live package has CHANGED, which the role uses, is left as it is."""
        before = self.publish_old(**changed)
        self.assertEqual(self.deploy(), (False, False), self.said)
        self.assertIn(f"{next(iter(changed))}.py differ", self.said)
        self.assertIn("Deploy with `uv run scripts/deepops/deploy.py`", self.said)
        self.assertEqual(self.snapshot(), before)
        # A preview shows the change it was run for, and what the deploy will refuse.
        self.assertTrue(self.deploy("--check")[0], self.said)
        self.assertIn(f"({next(iter(changed))}.py)", self.said)
        self.assertEqual(self.snapshot(), before)

    def test_other_code_in_what_the_role_uses_stops_the_host_before_anything_is_written(self):
        self.stopped(bans="OLD = True\n")

    def test_a_module_gone_of_what_the_role_uses_stops_the_host_as_other_code_does(self):
        self.stopped(render=None)

    def test_one_part_of_a_role_run_by_a_task_is_held_to_the_same_first(self):
        """slurm-upgrade.yml includes the role by its parts, `version` before any change."""
        (self.dir / "roles" / "fail2ban" / "tasks" / "part.yml").write_text(
            '- ansible.builtin.file: {path: "{{ wrote }}", state: touch, mode: "0644"}\n'
        )
        self.publish_old(bans="OLD = True\n")
        (self.dir / "play.yml").write_text(
            "- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
            "    - ansible.builtin.include_role: {name: fail2ban, tasks_from: part}\n"
        )
        self.assertEqual(self.deploy(), (False, False), self.said)
        self.assertIn("bans.py differ", self.said)

    def moved_by(self, **mover):
        self.publish_old()
        old = self.dir / "lib" / "releases" / "0ld" / "cluster_tools"
        old.mkdir(parents=True)
        for name in ("__init__", "bans"):
            (old / f"{name}.py").write_text("OLD = True\n")
        self.live.unlink()
        self.live.symlink_to(old)
        self.assertEqual(self.deploy()[0], False, self.said)
        self.assertEqual(self.deploy(**mover), (True, True), self.said)
        self.assertEqual((self.live / "bans.py").read_text(), MODULES["bans"].read_text())

    def test_the_packages_own_playbook_moves_it(self):
        self.moved_by(cluster_tools_lib_move=True)

    def test_a_site_deploy_moves_it(self):
        self.moved_by(deepops_site_run="slurm-cluster")

    def test_a_command_installed_by_its_part_alone_is_held_to_the_same(self):
        """os_updates includes tasks_from: units_kept and never the package's own tasks: on
        a new host its command had no package to import."""
        command = self.dir / "bin" / "x"
        (self.dir / "play.yml").write_text(
            "- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
            "    - ansible.builtin.include_role: {name: cluster_tools_lib, tasks_from: command}\n      vars:\n"
            f"        cluster_tools_lib_command: {{dest: {command}, module: cluster_tools.units_kept}}\n"
        )
        self.assertTrue(self.deploy()[0], self.said)
        self.assertTrue(command.exists() and (self.live / "units_kept.py").exists())
        command.unlink()
        self.assertTrue(self.deploy()[0], self.said)
        command.unlink()
        (self.live / "unit_guard.py").write_text("OLD = True\n")
        self.assertFalse(self.deploy()[0], self.said)
        self.assertIn("unit_guard.py differ", self.said)
        self.assertFalse(command.exists())

    def test_a_removal_needs_nothing_of_the_package(self):
        before = self.publish_old(bans="OLD = True\n")
        self.assertEqual(self.deploy(deepops_phase="remove"), (True, True), self.said)
        self.assertEqual(
            self.deploy(deepops_component_states={"fail2ban": "absent"}), (True, True), self.said
        )
        self.assertEqual(self.deploy(deepops_component_states={"fail2ban": "present"})[0], False, self.said)
        self.assertEqual(self.snapshot(), before)


class Programs(unittest.TestCase):
    """roles/docker and roles/nvidia_container_toolkit: their own main.yml, with stand-in
    present and absent files that say they ran."""

    CASES = (("docker", "dockerd", "docker_only_if_missing"),
             ("nvidia_container_toolkit", "nvidia-ctk", "nvidia_container_toolkit_only_if_missing"))  # fmt: skip

    def applied(self, role, program, there, *args, **variables):
        """(what ran, the roles noted as left)."""
        variables = {f"{role}_only_if_missing": False, **variables}  # roles/docker_restart's, for Docker
        with tempfile.TemporaryDirectory() as tmp:
            # The role's own files as it runs them (tasks, defaults, vars, templates): a copy
            # of named parts broke when a role gained vars/main.yml. Not its meta: the test
            # is of the role's own choice, without its dependencies. present and absent are
            # stubbed below.
            shutil.copytree(
                ROOT / "roles" / role,
                f"{tmp}/roles/{role}",
                ignore=shutil.ignore_patterns("molecule", "meta", "__pycache__"),
            )
            for state in ("present", "absent"):
                Path(tmp, "roles", role, "tasks", f"{state}.yml").write_text(
                    f"- ansible.builtin.debug: {{msg: RAN-{state}}}\n"
                )
            os.mkdir(f"{tmp}/bin")
            for name in ("sh", "env"):
                os.symlink(sandbox_path.system(name), f"{tmp}/bin/{name}")
            if there:
                Path(tmp, "bin", program).write_text("#!/bin/sh\n")
                os.chmod(f"{tmp}/bin/{program}", 0o755)
            # The look adds the system's own sbin, where this host may have the program.
            main = Path(tmp, "roles", role, "tasks", "main.yml")
            main.write_text(
                main.read_text().replace('PATH="$PATH:/usr/sbin:/usr/local/sbin" ', f"PATH={tmp}/bin ")
            )
            facts = {"os_family": "Debian", "distribution": "Ubuntu", "ansible_local": {"gpus": {"count": 1}}}
            Path(tmp, "play.yml").write_text(
                "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
                f"  vars: {{ansible_facts: {json.dumps(facts)}}}\n  roles: [{role}]\n  post_tasks:\n"
                "    - ansible.builtin.debug: {msg: \"left={{ component_record_left | join(',') }}.\"}\n"
            )
            run = subprocess.run(
                [str(BIN / "ansible-playbook"), "-i", "localhost,", *args, "-e", json.dumps(variables), f"{tmp}/play.yml"],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"), ANSIBLE_ROLES_PATH=f"{tmp}/roles"),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return re.findall(r"RAN-(\w+)", run.stdout), re.search(r"left=(.*?)\.", run.stdout).group(1)

    def test_a_dependency_installs_a_missing_one_and_leaves_one_that_is_there(self):
        for role, program, only in self.CASES:
            with self.subTest(role=role):
                for args in ((), ("--check",)):
                    self.assertEqual(
                        self.applied(role, program, False, *args, **{only: True}), (["present"], "")
                    )
                    self.assertEqual(self.applied(role, program, True, *args, **{only: True}), ([], role))
                self.assertEqual(
                    self.applied(role, program, True, **{only: True, f"{role}_state": "absent"}), ([], role)
                )

    def test_its_own_playbook_applies_it_whatever_is_there(self):
        for role, program, _ in self.CASES:
            with self.subTest(role=role):
                self.assertEqual(self.applied(role, program, True), (["present"], ""))
                self.assertEqual(
                    self.applied(role, program, True, **{f"{role}_state": "absent"}), (["absent"], "")
                )

    def test_every_playbook_that_depends_on_one_says_so_and_the_site_deploys_do_not(self):
        movers = {*repo_files.DEPLOYS, "playbooks/ngc-ready-server.yml"}
        marks = {"docker.yml": "docker_only_if_missing",
                 "nvidia-container-toolkit.yml": "nvidia_container_toolkit_only_if_missing"}  # fmt: skip
        seen = 0
        for path in tracked("playbooks/*.yml"):
            rel = path.relative_to(ROOT).as_posix()
            for play in yaml_load.load(path.read_text()) or []:
                target = str(play.get("import_playbook", "")) if isinstance(play, dict) else ""
                if os.path.basename(target) in marks:
                    seen += 1
                    only = (play.get("vars") or {}).get(marks[os.path.basename(target)], False)
                    self.assertEqual(only, rel not in movers, f"{rel}: {target}")
        self.assertGreater(seen, 15)


if __name__ == "__main__":
    unittest.main()
