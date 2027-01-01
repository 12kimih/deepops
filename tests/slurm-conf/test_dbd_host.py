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
                "Setup slurm db user", "Configure slurmdbd.conf",
                "Create cluster", "Create account", "Create users", "Converge Slurm accounting",
            ],
            "roles/slurm/tasks/dbd_run.yml": ["Start slurmdbd", "Wait for slurmdbd to be available"],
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
        """The server, and its Ansible modules' driver, on the DbdHost only."""
        _, whens = named("roles/slurm/tasks/controller.yml", "Install the accounting database")
        self.assertTrue(condition(list(whens), values("slurm", "ctl01")))
        self.assertFalse(condition(list(whens), values("slurm", "ctl02")))
        task, _ = named("roles/slurm/tasks/controller.yml", "Install what manages the accounting database")
        for family in ("Debian", "RedHat"):
            facts = {"ansible_facts": {"os_family": family}}
            first = render(task["repo_package"]["name"], values("slurm", "ctl01", **facts))
            second = render(task["repo_package"]["name"], values("slurm", "ctl02", **facts))
            self.assertIn("mysql", " ".join(first).lower(), family)
            self.assertNotIn("mysql", " ".join(second).lower(), family)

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
        where it holds a copy (is_db_host)."""
        task = load("roles/slurm_backup/tasks/main.yml")[1]
        base = {"slurm_backup_destinations": [{"path": "/backup"}], "slurm_backup_state": "present"}
        for host in ("ctl01", "ctl02"):
            v = {**values("slurm_backup", host), **base, **task["vars"]}
            self.assertEqual(render(task["include_tasks"], v), "present.yml", host)
        config = next(t for t in load("roles/slurm_backup/tasks/present.yml")
                      if same_name(t.get("name"), "Write the backup configuration"))  # fmt: skip
        self.assertIn("slurm_accounting_database if is_db_host | bool else ''", config["copy"]["content"])

    def test_a_backup_now_refuses_another_host(self):
        task, _ = named("roles/slurm_backup/tasks/ready.yml", "Require the cluster's first controller")
        self.assertEqual(task["assert"]["that"], "is_cluster_primary | bool")


# Three servers, each its own cluster, in the inventory's failover order (the second first).
FAILOVER = {"slurm-master": ["s1", "s2", "s3"], "slurm-node": ["s1", "s2", "s3"], "slurm-nfs": [],
            "failover": ["s2", "s1", "s3"]}  # fmt: skip


def failover_values(role, host, **extra):
    hostvars = {h: {"slurm_cluster_name": h} for h in FAILOVER["slurm-master"]}
    return {**values(role, host), "groups": FAILOVER, "hostvars": hostvars, **extra}


class FailoverDatabase(unittest.TestCase):
    """Three hosts or more in the failover order: each holds the accounting database, one
    Galera cluster (roles/galera), and slurmdbd runs on the one that holds their lease."""

    def test_every_failover_host_holds_the_database(self):
        for host in ("s1", "s2", "s3"):
            v = failover_values("slurm", host)
            with self.subTest(host=host):
                self.assertTrue(render("{{ is_db_host | bool }}", v))
                self.assertTrue(render("{{ slurm_db_galera | bool }}", v))
        self.assertEqual(render("{{ slurm_db_hosts }}", failover_values("slurm", "s1")), ["s2", "s1", "s3"])

    def test_slurmdbd_runs_on_the_holder_of_the_lease(self):
        """Any of them can: each names itself, and runs it only while it holds the lease; the
        first of the order converts the database in an upgrade, when the lease is stopped."""
        for host in ("s1", "s2", "s3"):
            for state in ("active", "inactive"):
                v = failover_values("slurm", host, slurm_dbd_target={"stdout": state}, slurm_upgrade=False)
                with self.subTest(host=host, target=state):
                    self.assertTrue(render("{{ is_dbd_host | bool }}", v))
                    self.assertEqual(render("{{ _slurm_dbd_here | bool }}", v), state == "active")
                    self.assertEqual(
                        render("{{ _slurm_dbd_here | bool }}", {**v, "slurm_dbd_converting": True}),
                        host == "s2",
                    )
                    self.assertEqual(render(v["_slurm_dbd_conf_computed"]["DbdHost"], v), host)
                    self.assertEqual(
                        render(v["_slurm_conf_computed"]["AccountingStorageHost"], v), "localhost"
                    )
                    self.assertNotIn("AccountingStorageBackupHost", v["_slurm_conf_computed"])
        one = values("slurm", "ctl01", slurm_upgrade=False)
        self.assertTrue(render("{{ _slurm_dbd_here | bool }}", one), "one host: always there, no lease read")

    def test_the_lease_alone_starts_and_stops_slurmdbd(self):
        path = "roles/slurm/tasks/service-files.yml"
        for name, line in (("Start slurmdbd with the one-host services", "Wants=slurmdbd.service"),
                           ("Stop slurmdbd with the one-host services", "PartOf={{ failover_target }}")):  # fmt: skip
            task, _ = named(path, name)
            self.assertIn(line, task["vars"]["_text"])
            for v, follows in ((failover_values("slurm", "s3"), True), (values("slurm", "ctl01"), False)):
                self.assertEqual(render(task["vars"]["_follows"], v), follows, name)
        for path in ("roles/slurm/tasks/dbd_run.yml", "roles/slurm/tasks/convert.yml"):
            task, _ = named(path, "Start slurmdbd")
            enabled = task["systemd_unit"]["enabled"]
            self.assertFalse(render(enabled, failover_values("slurm", "s2")), "the boot starts it nowhere")
            self.assertTrue(render(enabled, values("slurm", "ctl01")))

    def test_every_host_asks_them_in_the_failover_order(self):
        text = (ROOT / "roles/slurm/templates/slurmdbd-proxy.conf.j2").read_text()
        v = {**failover_values("slurm", "s3"), "ansible_managed": "managed"}
        servers = [
            line.split()[1:] for line in render(text, v).splitlines() if line.strip().startswith("server ")
        ]
        self.assertEqual([s[0] for s in servers if s[0] != "{"], ["s2:6819", "s1:6819", "s3:6819"])
        self.assertEqual(["backup;" in s for s in servers if s[0] != "{"], [False, True, True])

    def test_the_galera_ports_are_reserved_where_it_runs(self):
        groups = {**FAILOVER, "slurm-cluster": ["s1", "s2", "s3"]}
        for g, reserved in ((groups, True), ({**groups, "failover": ["s2", "s1"]}, False)):
            v = {**failover_values("service_ports_defaults", "s1"), "groups": g, "sshd_listen_ports": [22]}
            ports = {int(p) for p in render(v["service_ports_managed"], v)}
            self.assertEqual({4567, 4568, 4444} <= ports, reserved, g["failover"])

    def test_two_hosts_keep_one_database(self):
        """Two cannot keep a quorum when one stops: the first holds it alone, no backup."""
        groups = {**FAILOVER, "failover": ["s2", "s1"]}
        for host, db in (("s2", True), ("s1", False), ("s3", False)):
            v = {**failover_values("slurm", host), "groups": groups}
            with self.subTest(host=host):
                self.assertEqual(render("{{ is_db_host | bool }}", v), db)
                self.assertFalse(render("{{ slurm_db_galera | bool }}", v))
                self.assertFalse(render("{{ slurm_dbd_on_lease | bool }}", v))

    def test_an_upgrade_converts_on_the_dbd_host_alone(self):
        _task, whens = named("roles/slurm/tasks/convert.yml", "Start slurmdbd")
        for host, runs in (("s2", True), ("s1", False)):
            self.assertEqual(condition(list(whens), failover_values("slurm", host)), runs, host)
        _task, whens = named("roles/slurm/tasks/dbd_run.yml", "Start slurmdbd")
        for host, runs in (("s2", True), ("s1", False)):
            v = failover_values("slurm", host, slurm_dbd_converting=True, slurm_accounting_file="",
                                slurm_db_preview_pending=False, ansible_facts={"os_family": "Debian"})  # fmt: skip
            self.assertEqual(condition(list(whens), v), runs, host)


class UpgradeLease(unittest.TestCase):
    """An upgrade stops the lease on every host before the first converts the database, and
    runs it again, that host's first, once every controller is upgraded."""

    def test_the_lease_waits_for_the_conversion(self):
        plays = load("playbooks/slurm-cluster/slurm-upgrade.yml")
        order = []
        for play in plays:
            for task, _ in walk(play.get("tasks")):
                role = task.get("include_role") or {}
                if role.get("name") == "failover_lease":
                    order.append(role["tasks_from"])
                elif role.get("name") == "slurm" and play["hosts"].startswith("slurm-upgrade-first"):
                    order.append(role["tasks_from"])
        self.assertEqual(order[0], "pause")
        self.assertEqual(order[-1], "resume")
        self.assertEqual(len(order), 4, order)
        task, _ = named(
            "roles/slurm/tasks/controller.yml", "Pick the host of the cluster's one-host services"
        )
        # The step on the nodes, a controller among them, ran the role after the lease was
        # resumed and stopped it again: the pause is the controllers' step's alone.
        paused = task["vars"]["failover_lease_paused"]
        converting = []
        for play in plays:
            for step, _ in walk(play.get("tasks")):
                given = step.get("vars") or {}
                if given.get("slurm_upgrade") is True:
                    v = values("slurm", "ctl01", slurm_upgrade=True)
                    v.update({k: x for k, x in given.items() if k == "slurm_dbd_converting"})
                    if render(paused, v):
                        converting.append(play["hosts"])
        self.assertEqual(converting, ["slurm-upgrade-first:slurm-upgrade-primaries:slurm-upgrade-after"])


class UpgradeOrder(unittest.TestCase):
    def test_the_clusters_go_together_once_the_database_is_converted(self):
        """One after the other, the last of five clusters took no jobs while four were upgraded."""
        plays = load("playbooks/slurm-cluster/slurm-upgrade.yml")
        play = next(p for p in plays if p.get("hosts", "").startswith("slurm-upgrade-first"))
        for first, primaries, batches in (
            (["a1"], ["b1", "c1"], [1, 2, 1]), (["a1"], [], [1, 1]), ([], ["a1", "b1"], [2, 1]), ([], [], [1]),
        ):  # fmt: skip
            groups = {"slurm-upgrade-first": first, "slurm-upgrade-primaries": primaries}
            self.assertEqual(render(play["serial"], {"groups": groups}), batches)
            self.assertEqual(
                render(play["serial"], {"groups": {k: v for k, v in groups.items() if v}}), batches
            )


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
            "Get the backup ready before anything stops", "Stop every slurmctld for the upgrade", "Stop slurmdbd for the upgrade",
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
        # Of several clusters on one database, only those of the run (a -l) decide.
        masters = {
            "ansible_play_hosts_all": ["ctl01", "ctl02"],
            "groups": {"slurm-master": ["ctl01", "ctl02", "off01"]},
        }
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
        self.assertEqual(start["loop"], "{{ ansible_play_hosts_all }}")
        self.assertEqual(start["delegate_to"], "{{ item }}")

    def test_a_limited_run_holds_its_clusters_controllers_and_the_database_host(self):
        """Two clusters on one accounting database: one may stay out of the run, never the
        host that converts the database nor a controller of the cluster upgraded."""
        gate = next(t for p in self.plays() for t in p.get("tasks") or []
                    if same_name(t.get("name"), "Refuse a limited run without the controllers"))  # fmt: skip
        own = {"_slurm_masters": ["b1", "b2"], "slurm_dbd_host": "a1"}
        wanted = render(gate["vars"]["_controllers"], own)
        self.assertEqual(wanted, ["b1", "b2", "a1"])
        self.assertEqual(
            render(gate["vars"]["_controllers"], {**own, "slurm_dbd_host": ""}), own["_slurm_masters"]
        )
        that = gate["assert"]["that"]
        for hosts, taken in ((["a1", "b1", "b2"], True), (["b1", "b2"], False), (["a1", "b1"], False)):
            self.assertIs(
                condition(that, {"_controllers": wanted, "ansible_play_hosts_all": hosts}), taken, hosts
            )


class UpgradeNodes(unittest.TestCase):
    """slurmd changes under the jobs that run (upgrades.html), and is down for that long:
    one left running would start new jobs with the other release's slurmstepd."""

    UPGRADE = "playbooks/slurm-cluster/slurm-upgrade.yml"

    def drains(self, host, **facts):
        play = next(p for p in load(self.UPGRADE) if p.get("hosts") == "slurm-node")
        facts = {"slurm_foreign_packages": [], **facts}
        return render(play["vars"]["_drain"], values("slurm_paths", host, **facts))

    def test_a_node_keeps_its_jobs_between_this_roles_packages(self):
        self.assertFalse(self.drains("node01"))
        self.assertTrue(self.drains("node01", slurm_upgrade_drain="true"))

    def test_another_builds_node_is_drained(self):
        self.assertTrue(self.drains("node01", slurm_foreign_packages=["slurm-slurmd"]))
        self.assertFalse(self.drains("ctl01", slurm_foreign_packages=["slurm-slurmctld"]))

    def test_a_node_with_jobs_runs_no_diagnostics(self):
        facts = {"install_dcgm": True, "maintenance_gpus_baseline": 8}
        for idle, level in ((True, 1), (False, 0)):
            v = values("maintenance", "node01", **facts, maintenance_verify_idle=idle)
            self.assertEqual(int(render("{{ maintenance_verify_dcgm_level }}", v)), level)

    def test_slurmd_is_down_while_its_build_changes(self):
        block, _ = named("roles/slurm/tasks/packages.yml", "Change the Slurm packages")
        self.assertEqual(
            [t["name"] for t in block["block"]],
            ["Stop slurmd while its build changes", "Install the Slurm packages"],
        )
        stop, start = block["block"][0], block["always"][0]
        cases = (
            # compute, controller, installed version, its patches, those wanted: stopped, started here
            ((True, False, "26.05.6", [], []), (True, True)),
            ((True, True, "26.05.6", [], []), (True, False)),  # slurmctld is stopped: slurmd_after_ctld.yml
            ((True, True, "26.11.1", [], ["nodedefaults"]), (True, True)),  # slurmctld runs
            ((True, False, "26.11.1", [], []), (False, False)),
            ((True, False, "", [], ["nodedefaults"]), (False, False)),
            ((False, True, "26.05.6", [], []), (False, False)),
            ((True, False, "26.11.1", [], ["nodedefaults"]), (True, True)),
            ((True, False, "26.11.1", ["nodedefaults"], []), (True, True)),
            ((True, False, "26.11.1", ["nodedefaults"], ["nodedefaults"]), (False, False)),
        )
        for (compute, controller, installed, built, wanted), expected in cases:
            v = values(
                "slurm",
                "node01",
                is_compute=compute,
                is_controller=controller,
                slurm_installed_version=installed,
                slurm_installed_patches=built,
                slurm_patches=wanted,
                slurm_version="26.11.1",
                slurm_upgrade=installed != "26.11.1",
            )
            v["_slurmd_changes"] = render(block["vars"]["_slurmd_changes"], v)
            with self.subTest(
                compute=compute, controller=controller, installed=installed, built=built, wanted=wanted
            ):
                self.assertEqual((condition(stop["when"], v), condition(start["when"], v)), expected)

    def timeouts(self, **facts):
        facts = {"slurm_upgrade": False, "slurm_cluster_hosts": ["ctl01", "node01", "node02"], **facts}
        v = values("slurm", "ctl01", **facts)
        v["groups"] = {
            "slurm-master": ["ctl01"],
            "slurm-node": ["node01", "node02"],
            "slurm-cluster": ["ctl01", "node01", "node02"],
        }
        v["hostvars"] = {
            "ctl01": {},
            "node01": {"slurm_upgrade_behind": facts.get("behind", True)},
            "node02": {},
        }
        layers = render(v["_slurm_conf_layers"], v)
        conf = {k: val for layer in layers for k, val in layer.items()}
        return conf.get("SlurmdTimeout"), conf.get("SlurmctldTimeout")

    def test_an_upgrade_runs_under_raised_timeouts(self):
        """A slurmctld started after a long stop marked its node DOWN, and ended the jobs
        there, 100 s later, while its slurmd was still starting."""
        site = {"slurm_conf": {"SlurmdTimeout": 120}}
        usual = (120, None)
        self.assertEqual(self.timeouts(**site), usual)
        self.assertEqual([int(t) for t in self.timeouts(**site, slurm_upgrade=True)], [7200, 7200])
        self.assertEqual(self.timeouts(**site, slurm_upgrade=True, behind=False), usual)
        names = [t["name"] for p in load(self.UPGRADE) for t in p.get("tasks", [])]
        self.assertLess(
            names.index("Check every slurmd this run upgraded"), names.index("Put the usual timeouts back")
        )

    def test_a_node_left_out_of_the_run_is_named_and_not_failed(self):
        task, _ = named(
            "roles/slurm/tasks/upgrade-nodes.yml",
            "Sort the nodes not on slurm_version by whether this run upgraded them",
        )
        groups = {**GROUPS, "slurm-upgrade-nodes": ["n1", "n2"]}
        lines = ["n1 26.11.1", "n1 26.11.1", "n2 26.05.6", "n3 26.05.6", "n10 26.11.1"]
        v = {
            **values(
                "slurm", "ctl01", slurm_version="26.11.1", slurm_upgrade_versions={"stdout_lines": lines}
            ),
            "groups": groups,
        }
        v["_old"] = render(task["vars"]["_old"], v)
        facts = task["ansible.builtin.set_fact"] if "ansible.builtin.set_fact" in task else task["set_fact"]
        self.assertEqual(render(facts["slurm_upgrade_failed"], v), ["n2"])
        self.assertEqual(render(facts["slurm_upgrade_left"], v), ["n3"])


class SlurmdAfterSlurmctld(unittest.TestCase):
    """slurmd takes its configuration from slurmctld: on a host that runs both, whose
    slurmctld an upgrade has stopped, the restart its packages notify waits for slurmctld
    (the first upgrade of such a host ended with slurmd's start timed out)."""

    HANDLERS = load("roles/slurm/handlers/main.yml")

    def acts(self, **facts):
        """(slurmd restarts now, its restart is noted) once "Restart slurmd" is notified."""
        now = next(h for h in self.HANDLERS if h["name"] == "Restart slurmd")
        noted = next(h for h in self.HANDLERS if h.get("listen") == "Restart slurmd")
        return condition(now["when"], facts), condition(noted["when"], facts)

    def test_a_controllers_slurmd_waits_for_its_slurmctld(self):
        self.assertEqual(self.acts(is_compute=True, slurm_ctld_first=True), (False, True))
        self.assertEqual(self.acts(is_compute=True, slurm_ctld_first=False), (True, False))
        self.assertEqual(self.acts(is_compute=False, slurm_ctld_first=True), (False, False))
        notes = load("roles/slurm/tasks/run-notes.yml")[0]["set_fact"]
        for controller in (True, False):
            self.assertIs(render(notes["slurm_ctld_first"], {"is_controller": controller}), controller)

    def test_the_noted_restart_follows_slurmctld(self):
        run = load("roles/slurm/tasks/slurmd_after_ctld.yml")[1]
        for pending, upgrade, compute, expected in (
            (True, True, True, (True, "restarted")),
            (False, True, True, (True, "started")),  # an earlier run left it down
            (False, False, True, (False, "started")),
            (False, True, False, (False, "started")),
        ):
            v = {"slurm_slurmd_restart_pending": pending, "slurm_upgrade": upgrade, "is_compute": compute}
            self.assertEqual(
                (condition(run["when"], v), render(run["systemd_unit"]["state"], v)), expected, v
            )
        for path, starts in (
            ("controller", "Run slurmctld on its configuration"),
            ("convert", "Convert the controller's state"),
        ):
            names = [t.get("name") for t in load(f"roles/slurm/tasks/{path}.yml")]
            waits = names.index("Restart the slurmd that waited for slurmctld")
            self.assertGreater(waits, next(i for i, n in enumerate(names) if same_name(n, starts)), path)
            flush = [
                i
                for i, t in enumerate(load(f"roles/slurm/tasks/{path}.yml"))
                if t.get("meta") == "flush_handlers"
            ]
            self.assertTrue(flush and flush[-1] < waits, path)


if __name__ == "__main__":
    unittest.main()
