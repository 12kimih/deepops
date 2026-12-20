#!/usr/bin/env python3
"""One accounting database per cluster: slurmdbd and its MariaDB run on the DbdHost
(roles/slurm_paths slurm_dbd_host, the first slurm-master) and nowhere else. A second
controller (slurm_enable_ha) runs slurmctld only: with every slurm-master running its
own MariaDB and slurmdbd, the second one held a database nothing pointed at, and the
maintenance check demanded both on it.

Each guard is evaluated as a task would, for the first and the second controller of an
HA pair; the upgrade playbook stops every controller before the backup (one slurmctld
left running kept writing the shared StateSaveLocation while it was copied)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_variables, same_name  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
GROUPS = {"slurm-master": ["ctl01", "ctl02"], "slurm-node": ["node01"], "slurm-nfs": []}


def values(role, host, **extra):
    return {**role_variables(role), "groups": GROUPS, "hostvars": {}, "inventory_hostname": host, **extra}


def walk(items, whens=()):
    """Every task of a task list with the conditions of the blocks around it."""
    for task in items or []:
        own = task.get("when")
        here = (*whens, *([own] if isinstance(own, str) else (own or [])))
        if "block" in task:
            yield task, here
            for part in ("block", "rescue", "always"):
                yield from walk(task.get(part), here)
        else:
            yield task, here


def named(path, name):
    found = [(t, w) for t, w in walk(load(path)) if same_name(t.get("name"), name)]
    if not found:
        raise LookupError(f"{path} has no task named {name}")
    return found[0]


class DbdHost(unittest.TestCase):
    def test_only_the_first_controller_is_the_dbd_host(self):
        self.assertTrue(render("{{ is_dbd_host | bool }}", values("slurm", "ctl01")))
        self.assertFalse(render("{{ is_dbd_host | bool }}", values("slurm", "ctl02")))
        self.assertFalse(render("{{ is_dbd_host | bool }}", values("slurm", "node01")))

    def test_each_cluster_writes_its_own_accounting_to_the_one_dbd(self):
        """Several clusters in one inventory share the first one's slurmdbd; each cluster's
        primary controller adds the cluster and converges its associations there."""
        groups = {"slurm-master": ["ctl01", "ctl02"], "slurm-node": ["ctl01", "ctl02"], "slurm-nfs": []}
        hostvars = {"ctl01": {"slurm_cluster_name": "a"}, "ctl02": {"slurm_cluster_name": "b"}}
        for host in ("ctl01", "ctl02"):
            v = {**values("slurm", host), "groups": groups, "hostvars": hostvars}
            with self.subTest(host=host):
                self.assertTrue(render("{{ is_cluster_primary | bool }}", v))
                self.assertEqual(render(v["_slurm_conf_computed"]["AccountingStorageHost"], v), "ctl01")
        self.assertFalse(
            render("{{ is_cluster_primary | bool }}", values("slurm", "ctl02")), "one cluster: HA"
        )
        path = ROOT / "roles/slurm/tasks/controller.yml"
        for name in ("Create cluster", "Create account", "Create users", "Converge Slurm accounting",
                     "Create the QoS slurm.conf may name before slurmctld reads it"):  # fmt: skip
            _, whens = named(path, name)
            with self.subTest(task=name):
                self.assertIn("is_cluster_primary", " ".join(map(str, whens)))
                self.assertNotIn("is_dbd_host", " ".join(map(str, whens)))

    def test_the_conf_files_name_the_dbd_host(self):
        for host in ("ctl01", "ctl02"):
            v = values("slurm", host)
            self.assertEqual(render(v["_slurm_dbd_conf_computed"]["DbdHost"], v), "ctl01")
            self.assertEqual(render(v["_slurm_conf_computed"]["AccountingStorageHost"], v), "ctl01")

    def test_the_database_tasks_run_on_the_dbd_host_alone(self):
        tasks = {
            "roles/slurm/tasks/controller.yml": [
                "Start mariadb", "Configure the accounting database",
                "Setup slurm db user", "Configure slurmdbd.conf", "Start slurmdbd", "Wait for slurmdbd to be available",
                "Create cluster", "Create account", "Create users", "Converge Slurm accounting",
            ],
            "roles/slurm/tasks/service-files.yml": ["Let slurmdbd finish a database conversion"],
            "roles/slurm/handlers/main.yml": ["Restart slurmdbd"],
        }  # fmt: skip
        # slurm_db_preview_pending: a run, not a preview of one (controller.yml sets it).
        site = {
            "ansible_facts": {"os_family": "Debian"},
            "slurm_accounting_file": "",
            "slurm_db_preview_pending": False,
        }
        for path, names in tasks.items():
            for name in names:
                task, whens = named(path, name)
                self.assertNotIn("run_once", task, name)
                for host, runs in (("ctl01", True), ("ctl02", False)):
                    v = values("slurm", host, **site)
                    held = condition(list(whens), v) if name != "Converge Slurm accounting" else (
                        condition(list(whens), {**v, "slurm_accounting_file": "accounting.yml"}))  # fmt: skip
                    self.assertEqual(held, runs, f"{name} on {host}")

    def test_the_other_controller_retires_slurmdbd(self):
        for name in (
            "Stop slurmdbd where it is not the DbdHost",
            "Remove slurmdbd.conf where it is not the DbdHost",
        ):
            _task, whens = named("roles/slurm/tasks/controller.yml", name)
            self.assertFalse(condition(list(whens), values("slurm", "ctl01")), name)
            self.assertTrue(condition(list(whens), values("slurm", "ctl02")), name)

    def test_the_database_packages_go_on_the_dbd_host_alone(self):
        """One task installs a controller's packages, the database's on the DbdHost only."""
        task, _ = named(
            "roles/slurm/tasks/controller.yml", "Install the accounting database and what manages it"
        )
        for family in ("Debian", "RedHat"):
            facts = {"ansible_facts": {"os_family": family}}
            first = render(task["repo_package"]["name"], values("slurm", "ctl01", **facts))
            second = render(task["repo_package"]["name"], values("slurm", "ctl02", **facts))
            self.assertIn("mariadb-server", first, family)
            self.assertNotIn("mariadb-server", second, family)

    def test_the_slurmdbd_files_are_claimed_on_the_dbd_host_alone(self):
        site = {"is_compute": False, "slurm_fix_shm": False, "ansible_facts": {"os_family": "Debian"}}
        for host, claimed in (("ctl01", True), ("ctl02", False)):
            v = values("slurm", host, **site)
            items = render(v["slurm_items"], v)
            self.assertEqual(any("slurmdbd" in i for i in items), claimed, host)

    def test_the_maintenance_check_wants_the_database_on_the_dbd_host_alone(self):
        def units(host):
            v = values("maintenance", host)
            return set(render(v["maintenance_verify_units"], v))

        self.assertEqual(units("ctl01"), {"mariadb", "munge", "slurmdbd", "slurmctld"})
        self.assertEqual(units("ctl02"), {"munge", "slurmctld"})

    def test_the_backup_is_installed_where_the_deploy_places_it(self):
        """The registry places it on each cluster's first controller (first: cluster);
        the role installs it wherever it runs with a destination, and dumps the database
        only on the DbdHost."""
        task = load("roles/slurm_backup/tasks/main.yml")[1]
        base = {"slurm_backup_destinations": [{"path": "/backup"}], "slurm_backup_state": "present"}
        for host in ("ctl01", "ctl02"):
            v = {**values("slurm_backup", host), **base, **task["vars"]}
            self.assertEqual(render(task["include_tasks"], v), "present.yml", host)
        config = next(t for t in load("roles/slurm_backup/tasks/present.yml")
                      if same_name(t.get("name"), "Write the backup configuration"))  # fmt: skip
        self.assertIn("slurm_accounting_database if is_dbd_host | bool else ''", config["copy"]["content"])

    def test_a_backup_now_refuses_another_host(self):
        task, _ = named("roles/slurm_backup/tasks/now.yml", "Require the cluster's first controller")
        self.assertEqual(task["assert"]["that"], "is_cluster_primary | bool")


class UpgradeBackup(unittest.TestCase):
    GATE = "Stop and back up the controllers behind slurm_version"

    def plays(self):
        return load("playbooks/slurm-cluster/slurm-upgrade.yml")

    def stop_play(self, plays):
        """The play that stops and backs up the controllers, and its gated block."""
        index = next(i for i, p in enumerate(plays) if any(
            same_name(t.get("name"), self.GATE) for t in p.get("tasks") or []))  # fmt: skip
        gate = next(t for t in plays[index]["tasks"] if same_name(t.get("name"), self.GATE))
        return index, gate

    def test_every_controller_stops_before_the_serial_upgrade(self):
        plays = self.plays()
        backup, gate = self.stop_play(plays)
        upgrade = next(i for i, p in enumerate(plays) if any(
            same_name(t.get("name"), "Upgrade the controller") for t in p.get("tasks") or []))  # fmt: skip
        self.assertLess(backup, upgrade)
        self.assertNotIn("serial", plays[backup])
        self.assertEqual(plays[backup]["hosts"], "slurm-master")
        self.assertTrue(plays[backup]["any_errors_fatal"])
        names = [t.get("name") for t in gate["block"]]
        order = [names.index(n) for n in (
            "Stop every slurmctld for the upgrade", "Stop slurmdbd for the upgrade",
            "Refuse to back up while a Slurm daemon runs", "Back up the controller now")]  # fmt: skip
        self.assertEqual(order, sorted(order))
        stop = gate["block"][names.index("Stop every slurmctld for the upgrade")]
        self.assertEqual(stop["systemd_unit"]["name"], "slurmctld")
        self.assertNotIn("loop", stop)

    def test_only_a_controller_behind_the_version_stops_the_controllers(self):
        plays = self.plays()
        note = next(t for p in plays for t in p.get("tasks") or []
                    if same_name(t.get("name"), "Note whether this host is behind slurm_version"))  # fmt: skip
        _, gate = self.stop_play(plays)
        for installed, behind in (("25.05.9", True), ("26.05.6", False), ("", True)):
            fact = render(note["set_fact"]["slurm_upgrade_behind"],
                          {"slurm_installed_version": installed, "slurm_version": "26.05.6"})  # fmt: skip
            self.assertIs(fact, behind, installed)
        masters = {"groups": {"slurm-master": ["ctl01", "ctl02"]}}
        for hostvars, stops in (
            ({"ctl01": {"slurm_upgrade_behind": False}, "ctl02": {"slurm_upgrade_behind": True}}, True),
            ({"ctl01": {"slurm_upgrade_behind": False}, "ctl02": {"slurm_upgrade_behind": False}}, False),
            ({"ctl01": {"slurm_upgrade_behind": False}, "ctl02": {}}, True),  # not read: behind
        ):
            self.assertIs(condition(gate["when"], {**masters, "hostvars": hostvars}), stops, hostvars)

    def test_a_failed_backup_starts_every_controller_again(self):
        _, gate = self.stop_play(self.plays())
        block = next(t for t in gate["block"] if same_name(t.get("name"), "Back up the controller now"))
        start = next(
            t
            for t in block["rescue"]
            if same_name(t.get("name"), "Start every slurmctld again after the failed backup")
        )
        self.assertEqual(start["loop"], "{{ groups | machines('slurm-master') }}")
        self.assertEqual(start["delegate_to"], "{{ item }}")


if __name__ == "__main__":
    unittest.main()
