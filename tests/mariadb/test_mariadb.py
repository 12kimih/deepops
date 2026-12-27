#!/usr/bin/env python3
"""roles/mariadb: whose packages a host takes, what counts as the installed series, and
that an older one is refused; the Galera packages of each series."""

import sys
import unittest
from base64 import b64encode
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402

NOTE, REFUSE = load("roles/mariadb/tasks/version.yml")[1:]
UBUNTU = {"os_family": "Debian", "distribution": "Ubuntu"}
ROCKY = {"os_family": "RedHat", "distribution": "Rocky", "distribution_major_version": "9"}


def _flat(tasks):
    return [t for task in tasks for t in (task.get("block") or [task])]


def values(facts=UBUNTU, **own):
    return {**role_variables("mariadb"), "ansible_facts": facts, "inventory_hostname": "h1", **own}


def series(version, rc=0):
    v = values(mariadb_version={"rc": rc, "stdout": version})
    return render(NOTE["set_fact"]["mariadb_installed_branch"], v)


class Repository(unittest.TestCase):
    def test_ubuntu_takes_the_vendor_s_unless_the_site_names_no_series(self):
        repo = render("{{ mariadb_repo }}", values(mariadb_branch="12.3"))
        self.assertEqual((repo["state"], repo["uris"]),
                         ("present", "https://dlm.mariadb.com/repo/mariadb-server/12.3/repo/ubuntu"))  # fmt: skip
        self.assertEqual(render("{{ mariadb_repo.state }}", values(mariadb_branch="")), "absent")
        self.assertFalse(
            render("{{ mariadb_from_vendor }}", values({"os_family": "Debian", "distribution": "Debian"}))
        )

    def test_the_rhel_family_takes_the_same_series_by_its_packages_names(self):
        v = values(ROCKY, mariadb_branch="12.3")
        repo = render("{{ mariadb_repo }}", v)
        self.assertEqual((repo["state"], repo["uris"]),
                         ("present", "https://dlm.mariadb.com/repo/mariadb-server/12.3/yum/rhel/9/$basearch"))  # fmt: skip
        self.assertIn("MariaDB-server", render("{{ mariadb_packages }}", v))
        self.assertEqual(
            render("{{ mariadb_packages }}", values(ROCKY, mariadb_branch="")), ["mariadb-server"]
        )
        self.assertEqual(
            render("{{ mariadb_items }}", values(mariadb_branch="12.3")), [], "Debian's unit does it"
        )
        # The rpm's own drop-in too, or it passes for a change by hand (HostHandChangeNew).
        claimed = render("{{ mariadb_items }}", v)
        self.assertTrue(any(i.endswith("/migrated-from-my.cnf-settings.conf") for i in claimed), claimed)


class Series(unittest.TestCase):
    def test_the_series_of_each_packager_s_version(self):
        for version, want in (("1:10.11.14-0ubuntu0.24.04.1", "10.11"), ("1:12.3.4+maria~ubu2404", "12.3"),
                              ("10.11.15 mariadb-server", "10.11"), ("12.3.4 MariaDB-server", "12.3")):  # fmt: skip
            self.assertEqual(str(series(version)), want)
        self.assertEqual(series("", rc=1), "", "no server")
        self.assertEqual(series(""), "", "rpm -qa finds none and says so with rc 0")

    def test_a_server_newer_than_the_series_is_refused(self):
        for facts, branch, installed, held in (
            (UBUNTU, "12.3", "10.11", True), (UBUNTU, "12.3", "12.3", True), (UBUNTU, "12.3", "", True),
            (UBUNTU, "11.8", "12.3", False), (UBUNTU, "", "12.3", True), (ROCKY, "11.8", "12.3", False), (ROCKY, "", "12.3", True),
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
            v = {**v, **role_variables("mariadb"), **role_variables("galera"), "ansible_facts": ROCKY}
            packages = render("{{ _galera_packages[ansible_facts.os_family] }}", v)
            self.assertEqual("MariaDB-server-galera" in packages, has, installed)

    def test_an_upgrade_installs_what_the_series_it_goes_to_needs(self):
        """A server of 12.3 without its cluster part starts alone: the packages are chosen by
        the series the step goes to, not by the one installed."""
        step = next(t for t in load("roles/galera/tasks/upgrade.yml") if "vars" in t)
        for series, has in (("11.8", False), ("12.3", True)):
            v = {**role_variables("mariadb"), **role_variables("galera"), "ansible_facts": UBUNTU, "mariadb_installed_branch": "11.8",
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
        self.assertEqual(str(step(["10.5"] * 3)), "10.6", "Rocky Linux 9's own, no long-term series")
        self.assertEqual(str(step(["10.11", "10.5", "10.6"])), "10.6", "the oldest by version, not by text")
        self.assertEqual(step(["", ""]), "", "no server yet")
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

    def test_a_cluster_stopped_whole_starts_from_the_last_to_leave_and_never_from_a_guess(self):
        tasks = load("roles/galera/tasks/start_together.yml")
        work, refuse = (next(t for t in tasks if k in t) for k in ("set_fact", "assert"))
        states = {0: "seqno: 7\nsafe_to_bootstrap: 0\n", 1: "seqno: 9\nsafe_to_bootstrap: 1\n"}

        def first(safe, running=()):
            hosts = {
                h: {"galera_unit": {"stdout": "active" if h in running else "inactive"},
                    "galera_grastate": {"content": b64encode(states[h == safe].encode()).decode()}}
                for h in ("h1", "h2", "h3")
            }  # fmt: skip
            v = {
                **role_variables("mariadb"),
                **role_variables("galera"),
                "ansible_facts": UBUNTU,
                "galera_hosts": list(hosts),
                "hostvars": hosts,
            }
            v.update({k: render(e, v) for k, e in work["set_fact"].items()})
            return v["galera_first"], bool(render("{{ " + refuse["assert"]["that"] + " }}", v))

        self.assertEqual(first("h2"), ("h2", True))
        self.assertEqual(first(None), ("", False), "a crash: a person finds the most advanced")
        self.assertEqual(first(None, running=("h1",)), ("", True), "the others join the one that runs")

    def test_the_servers_leave_one_after_another(self):
        """Three stopped at the same moment were every one safe_to_bootstrap: 0 (2026-12-25)."""
        work = next(t for t in load("roles/maintenance/tasks/stateful_before.yml") if "block" in t)["block"]
        stop = next(t for t in work if t.get("systemd_unit", {}).get("state") == "stopped")
        self.assertEqual(stop["throttle"], 1)


class Secure(unittest.TestCase):
    """What mariadb-secure-installation removes, of what the server says it holds."""

    def close(self, *lines):
        v = values(ROCKY, mariadb_open={"stdout_lines": list(lines)})
        return render("{{ _mariadb_close_statements }}", v), render("{{ _mariadb_test_tables }}", v)

    def test_all_the_vendor_s_rpm_leaves_goes(self):
        done, kept = self.close("account\tlocalhost", "account\th1.example", "database\ttest", "right\ttest",
                                "right\ttest\\\\_%")  # fmt: skip
        self.assertEqual(kept, [])
        self.assertEqual(done[:3], ["DROP USER IF EXISTS ''@'localhost'", "DROP USER IF EXISTS ''@'h1.example'",
                                    "DROP DATABASE IF EXISTS test"])  # fmt: skip
        self.assertIn(r"'test\\_%'", done[3], "a literal _ in the pattern, as the server keeps it")
        self.assertEqual(done[4], "FLUSH PRIVILEGES")

    def test_a_server_that_holds_none_is_left_alone(self):
        self.assertEqual(self.close(), ([], []))

    def test_a_test_database_somebody_filled_is_kept_and_closed(self):
        done, kept = self.close("database\ttest", "table\tresults", "right\ttest")
        self.assertEqual(kept, ["results"])
        self.assertFalse(any("DROP DATABASE" in s for s in done), done)
        self.assertEqual(done[-1], "FLUSH PRIVILEGES")


class Upgrade(unittest.TestCase):
    def test_a_server_of_an_older_series_is_left_to_its_upgrade(self):
        """A package only the newer series has took five running servers with it (2026-12-25)."""
        install = next(t for t in load("roles/mariadb/tasks/main.yml") if t.get("name") == "Install MariaDB")

        def installs(have, vendor=True, want="12.3"):
            values = {"mariadb_from_vendor": vendor, "mariadb_installed_branch": have, "mariadb_branch": want}
            return condition(install["when"], values)

        self.assertFalse(installs("10.11"))
        self.assertFalse(installs("11.8"))
        self.assertTrue(installs(""), "a new host")
        self.assertTrue(installs("12.3"))
        self.assertTrue(installs("10.11", vendor=False, want=""), "the distribution's own")

    def test_a_server_whose_data_the_vendor_s_would_not_read_is_refused_first(self):
        """MariaDB's server started empty beside Ubuntu 26.04's data (2026-12-26)."""
        tasks = load("roles/mariadb/tasks/main.yml")
        check = next(t for t in tasks if "assert" in t)
        added = next(i for i, t in enumerate(tasks) if t.get("include_role", {}).get("tasks_from") == "repo")
        self.assertLess(tasks.index(check), added, "nor may a maintenance upgrade find the repository")

        def refused(version, facts=UBUNTU, vendor=True):
            v = values(facts, mariadb_from_vendor=vendor, mariadb_version={"rc": 0, "stdout": version},
                       mariadb_installed_branch=str(series(version)))  # fmt: skip
            return condition(check["when"], v) and not condition(check["assert"]["that"], v)

        self.assertTrue(refused("1:11.8.6-5ubuntu0.1"))
        self.assertFalse(refused("1:10.11.14-0ubuntu0.24.04.1"), "Ubuntu 24.04's: its data is taken over")
        self.assertFalse(refused("1:11.8.10+maria~ubu2604"), "MariaDB's own")
        self.assertFalse(refused("1:11.8.6-5ubuntu0.1", vendor=False))
        self.assertFalse(refused("10.5.29 mariadb-server", ROCKY))
        self.assertFalse(refused(""), "a new host")

    def test_the_system_tables_are_upgraded_and_an_upgrade_that_was_not_says_so(self):
        """The program's label takes it into the server's SELinux domain, where it may neither
        write beside the data nor connect: it failed at every start, unsaid, and the tables
        stayed old (three servers, 2026-12-26)."""
        dropin = load("roles/mariadb/tasks/tables.yml")[0]["systemd_dropin"]["content"]
        self.assertIn(
            "ExecStartPost=-+/usr/bin/setpriv --no-new-privs /usr/bin/mariadb-upgrade --version-check --silent\n",
            dropin,
        )
        named = "Require the system tables to be of the server's version (RHEL family)"
        check = next(t for t in _flat(load("roles/mariadb/tasks/upgrade.yml")) if t["name"] == named)
        cannot = "FATAL ERROR: Upgrade failed"
        # 0: an upgrade is required; 1 with words: it could not ask.
        for rc, said, failed in ((1, "", False), (0, "", True), (1, cannot, True)):
            asked = {"mariadb_tables": {"rc": rc, "stderr": said}}
            self.assertEqual(condition(check["failed_when"], asked), failed)
            self.assertEqual(condition(check["until"], asked), not failed)

    def test_a_database_gone_after_the_upgrade_fails_it(self):
        check = load("roles/mariadb/tasks/upgrade.yml")[-1]

        def held(before, after):
            v = values(
                mariadb_databases_before={"stdout_lines": before},
                mariadb_databases_after={"stdout_lines": after},
            )
            return condition(check["assert"]["that"], {**v, **check["vars"]})

        self.assertTrue(held(["mysql", "acct"], ["mysql", "acct", "sys"]))
        self.assertFalse(held(["mysql", "acct"], ["mysql"]))
        self.assertTrue(held([], ["mysql"]), "a server that did not run")

    def test_a_first_install_may_replace_the_distribution_s_client_library(self):
        """A held package (os_updates_held_back): the install was refused where net-snmp had brought it."""
        install = next(t for t in load("roles/mariadb/tasks/main.yml") if "repo_package" in t)
        self.assertEqual(install["repo_package"]["replaces"], "{{ mariadb_replaces }}")

        def replaced(facts, branch="12.3"):
            return render("{{ mariadb_replaces }}", values(facts, mariadb_branch=branch))

        self.assertIn("mariadb-connector-c", replaced(ROCKY))
        self.assertEqual([replaced(ROCKY, ""), replaced(UBUNTU)], [[], []])

    def test_nothing_starts_until_the_packages_are_done_and_everything_starts_again_after(self):
        block = next(t for t in load("roles/mariadb/tasks/upgrade.yml") if "block" in t)

        def steps(tasks):
            return [t["include_role"]["tasks_from"] if "include_role" in t
                    else t.get("include_tasks") or next(k for k in t if k in ("repo_package", "systemd_unit"))
                    for t in tasks]  # fmt: skip

        def on(family, have="10.5.29 mariadb-server"):
            return [t for t in block["block"] if condition(t.get("when") or [], {
                "ansible_facts": {"os_family": family}, "mariadb_items": ["x"] if family == "RedHat" else [],
                "mariadb_version": {"stdout": have}, "mariadb_branch": "12.3",
                "mariadb_installed_branch": ".".join(have.split(".")[:2])})]  # fmt: skip

        self.assertEqual(steps(on("Debian")), ["preview", "hold", "stateful_before", "repo_package"])
        self.assertEqual(
            steps(on("RedHat")), ["preview", "stateful_before", "repo_package", "tables.yml", "systemd_unit"]
        )
        self.assertEqual(
            steps(on("RedHat", "11.8.6 MariaDB-server")),
            ["preview", "stateful_before", "absent", "repo_package", "tables.yml", "systemd_unit"],
            "MariaDB's package refuses to take the place of its own of another major version",
        )
        self.assertNotIn(
            "absent", steps(on("RedHat", "12.3.4 MariaDB-server")), "a second run removes no server"
        )
        self.assertEqual(
            steps(block["always"]), ["preview_end", "release", "start_together", "stateful_after"]
        )

    def test_all_is_downloaded_before_the_backup_and_the_stop(self):
        """A slow mirror lengthened the outage: the packages came after the stop (2026-12-26)."""
        block = next(t for t in load("roles/maintenance/tasks/stateful_before.yml") if "block" in t)["block"]

        def on(family):
            return [
                t for t in block if condition(t.get("when") or [], {"ansible_facts": {"os_family": family}})
            ]

        for family in ("Debian", "RedHat"):
            names = [t["name"] for t in on(family)]
            fetch = next(i for i, n in enumerate(names) if n.startswith("Download the upgrade"))
            self.assertLess(fetch, names.index("Back up each database first"), family)
            self.assertLess(fetch, names.index("Stop the databases' users, then the databases"), family)

    def test_the_download_is_the_transaction_the_upgrade_makes(self):
        v = role_variables("maintenance")
        argv = lambda name: next(  # noqa: E731
            t["command"]["argv"]
            for t in _flat(load("roles/maintenance/tasks/stateful_before.yml"))
            if t.get("name") == name
        )
        for names, want in ((["mariadb-server"], ["install", "mariadb-server"]), ([], ["dist-upgrade"])):
            values = {**v, "deepops_package_bounded": ["bounded"], "maintenance_upgrade_packages": names}
            simulated = render(argv("Simulate the upgrade"), values)
            fetched = render(argv("Download the upgrade while the databases serve (Debian)"), values)
            self.assertEqual(simulated[-len(want) :], want)
            self.assertEqual(fetched[-len(want) :], want)
            self.assertEqual(fetched[:3], ["bounded", "--fetch", "apt-get"])
        # dnf's: the module resolves with these arguments, dnf downloads with their options.
        resolved = next(
            t["dnf"] for t in _flat(load("roles/maintenance/tasks/stateful_before.yml")) if "dnf" in t
        )
        for names, nobest in ((["MariaDB-server"], False), ([], True)):
            values = {**v, "deepops_package_bounded": ["bounded"], "maintenance_upgrade_packages": names,
                      "maintenance_dnf_nobest": nobest, "omit": None}  # fmt: skip
            asked = {k: render(resolved[k], values) for k in ("name", "update_only", "allowerasing", "nobest", "disable_excludes")}  # fmt: skip
            want = ["bounded", "--fetch", "dnf", "-y"]
            want += ["--nobest"] if asked["nobest"] else []
            want += ["--allowerasing"] if asked["allowerasing"] else []
            want += [f"--disableexcludes={asked['disable_excludes']}"] if asked["disable_excludes"] else []
            want += ["upgrade"] if asked["update_only"] else ["install", *asked["name"]]
            fetched = render(argv("Download the upgrade while the databases serve (RHEL family)"), values)
            self.assertEqual(fetched, want)


if __name__ == "__main__":
    unittest.main()
