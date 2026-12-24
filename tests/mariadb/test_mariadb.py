#!/usr/bin/env python3
"""roles/mariadb: whose packages a host takes, what counts as the installed series, and
that an older one is refused; the Galera packages of each series."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

NOTE, REFUSE = load("roles/mariadb/tasks/version.yml")[1:]
UBUNTU = {"os_family": "Debian", "distribution": "Ubuntu"}
ROCKY = {"os_family": "RedHat", "distribution": "Rocky"}


def values(facts=UBUNTU, **own):
    return {**role_variables("mariadb"), "ansible_facts": facts, "inventory_hostname": "h1", **own}


def series(version, rc=0):
    v = values(mariadb_version={"rc": rc, "stdout": version})
    return render(NOTE["set_fact"]["mariadb_installed_branch"], v)


class Repository(unittest.TestCase):
    def test_ubuntu_takes_the_vendor_s_unless_the_site_names_no_series(self):
        repo = render("{{ mariadb_repo }}", values(mariadb_branch="12.3"))
        self.assertEqual((repo["state"], repo["uris"]), ("present", "https://deb.mariadb.org/12.3/ubuntu"))
        self.assertEqual(render("{{ mariadb_repo.state }}", values(mariadb_branch="")), "absent")
        self.assertFalse(render("{{ mariadb_from_vendor }}", values(ROCKY)))


class Series(unittest.TestCase):
    def test_the_series_of_each_packager_s_version(self):
        for version, want in (("1:10.11.14-0ubuntu0.24.04.1", "10.11"), ("1:12.3.4+maria~ubu2404", "12.3"),
                              ("10.11.15", "10.11")):  # fmt: skip
            self.assertEqual(str(series(version)), want)
        self.assertEqual(series("", rc=1), "", "no server")

    def test_a_server_newer_than_the_series_is_refused(self):
        for facts, branch, installed, held in (
            (UBUNTU, "12.3", "10.11", True), (UBUNTU, "12.3", "12.3", True), (UBUNTU, "12.3", "", True),
            (UBUNTU, "11.8", "12.3", False), (UBUNTU, "", "12.3", True), (ROCKY, "11.8", "12.3", True),
        ):  # fmt: skip
            v = values(facts, mariadb_branch=branch, mariadb_installed_branch=installed)
            with self.subTest(branch=branch, installed=installed):
                self.assertEqual(bool(render("{{ " + REFUSE["assert"]["that"] + " }}", v)), held)


class Galera(unittest.TestCase):
    def test_the_cluster_s_part_is_a_package_of_its_own_since_12_3(self):
        for installed, has in (("10.11", False), ("12.3", True)):
            v = {**role_variables("galera"), "ansible_facts": UBUNTU, "mariadb_installed_branch": installed}
            packages = render("{{ _galera_packages[ansible_facts.os_family] }}", v)
            self.assertEqual("mariadb-server-galera" in packages, has, installed)
            self.assertIn("galera-4", packages)

    def test_an_upgrade_installs_what_the_series_it_goes_to_needs(self):
        """A server of 12.3 without its cluster part starts alone: the packages are chosen by
        the series the step goes to, not by the one installed."""
        step = next(t for t in load("roles/galera/tasks/upgrade.yml") if "vars" in t)
        for series, has in (("11.8", False), ("12.3", True)):
            v = {**role_variables("galera"), "ansible_facts": UBUNTU, "mariadb_installed_branch": "11.8",
                 "galera_series": series}  # fmt: skip
            packages = render(step["vars"]["mariadb_packages"], v)
            self.assertEqual(packages[0], "mariadb-server")
            self.assertEqual("mariadb-server-galera" in packages, has, series)

    def test_a_cluster_goes_one_long_term_series_at_a_time_from_its_oldest_server(self):
        play = load("playbooks/slurm-cluster/mariadb-galera-step.yml")[0]
        note = play["tasks"][0]["block"][-1]

        def step(installed, branch="12.3"):
            hosts = {f"h{i}": {"mariadb_installed_branch": v} for i, v in enumerate(installed)}
            return render(note["set_fact"]["mariadb_step"], values(
                mariadb_branch=branch, slurm_db_hosts=list(hosts), hostvars=hosts, **note["vars"]))  # fmt: skip

        self.assertEqual(str(step(["10.11"] * 3)), "11.4")
        self.assertEqual(str(step(["11.4", "10.11", "11.4"])), "11.4", "a run stopped half way goes on")
        self.assertEqual(str(step(["11.8"] * 3)), "12.3")
        self.assertEqual(step(["12.3"] * 3), "")
        self.assertEqual(step(["10.11"] * 3, branch=""), "", "the distribution's stays")

    def test_the_newest_series_is_the_one_the_role_installs(self):
        v = role_variables("mariadb")
        self.assertEqual(v["mariadb_long_term"][-1], v["mariadb_branch"])

    def test_in_step_needs_every_server_there(self):
        wait = load("roles/galera/tasks/in_step.yml")[0]

        def held(size, status="Primary", state="Synced", rc=0):
            said = {"rc": rc, "stdout": "" if rc else f"{size},{status},{state}\n"}
            return bool(render("{{ " + wait["until"] + " }}", values(
                galera_hosts=["h1", "h2", "h3"], galera_step_state=said)))  # fmt: skip

        self.assertTrue(held(3))
        self.assertFalse(held(2), "one is away")
        self.assertFalse(held(3, state="Joined"))
        self.assertFalse(held(1, status="non-Primary"))
        self.assertFalse(held(3, rc=1), "the server does not answer")

    def test_no_server_stops_before_the_others_are_in_step(self):
        steps = [t.get("include_tasks") or t["include_role"]["tasks_from"]
                 for t in load("roles/galera/tasks/upgrade.yml")]  # fmt: skip
        self.assertEqual(steps, ["in_step.yml", "upgrade", "in_step.yml"])
        serial = load("playbooks/slurm-cluster/mariadb-galera-step.yml")[1]
        self.assertEqual((serial["serial"], serial["order"], serial["any_errors_fatal"]),
                         (1, "reverse_inventory", True))  # fmt: skip


class Upgrade(unittest.TestCase):
    def test_nothing_starts_until_the_packages_are_done_and_everything_starts_again_after(self):
        block = next(t for t in load("roles/mariadb/tasks/upgrade.yml") if "block" in t)

        def steps(tasks):
            return [t["include_role"]["tasks_from"] if "include_role" in t else "packages" for t in tasks]

        self.assertEqual(steps(block["block"]), ["hold", "stateful_before", "packages"])
        self.assertEqual(steps(block["always"]), ["release", "stateful_after"])


if __name__ == "__main__":
    unittest.main()
