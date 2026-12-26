#!/usr/bin/env python3
"""roles/galera: how the hosts decide, from what each reported, whether a cluster runs,
which host starts one, and when they refuse; and the settings Galera requires."""

import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_variables, same_name  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TASKS = ROOT / "roles/galera/tasks/main.yml"
HOSTS = ["h1", "h2", "h3"]


def task(name):
    return next(t for t in load(TASKS) if same_name(t.get("name"), name))


def grastate(safe):
    text = f"# GALERA saved state\nversion: 2.1\nseqno:   -1\nsafe_to_bootstrap: {safe}\n"
    return {"content": base64.b64encode(text.encode()).decode()}


def report(status="", holds=False, safe=None):
    """What one host reported: its wsrep status, whether it holds the database, its
    grastate.dat (None: never in a cluster)."""
    return {
        "galera_status": {"stdout": f"wsrep_cluster_status\t{status}" if status else ""},
        "galera_data": {"stat": {"exists": holds}},
        "galera_grastate": grastate(safe) if safe is not None else {"failed": True},
    }


def decide(host, reports, play=HOSTS):
    hostvars = {h: {"inventory_hostname": h, **r} for h, r in reports.items()}
    v = {
        **role_variables("galera"),
        "galera_name": "db",
        "galera_hosts": HOSTS,
        "galera_database": "acct",
        "ansible_play_hosts": play,
        "inventory_hostname": host,
        "hostvars": hostvars,
        **hostvars[host],
        "ansible_facts": {"os_family": "Debian"},
    }
    t = task("Work out how the cluster forms")
    v.update(t["vars"])
    facts = {k: render(e, v) for k, e in t["set_fact"].items()}
    v.update(facts)
    refuse = task("Refuse to start a cluster without a host to start it from")
    v.update(refuse["vars"])
    held = all(render("{{ " + c + " }}", v) for c in refuse["assert"]["that"])
    return facts, held


class Decision(unittest.TestCase):
    def test_a_running_cluster_is_joined(self):
        reports = {"h1": report("Primary", safe=0), "h2": report(), "h3": report("Primary", safe=0)}
        facts, held = decide("h2", reports)
        self.assertTrue(facts["galera_formed"])
        self.assertFalse(facts["galera_in_cluster"])
        self.assertTrue(held)
        self.assertTrue(decide("h1", reports)[0]["galera_in_cluster"])

    def test_the_host_holding_the_database_starts_a_new_cluster(self):
        reports = {"h1": report(), "h2": report(holds=True), "h3": report()}
        facts, held = decide("h1", reports)
        self.assertFalse(facts["galera_formed"])
        self.assertEqual(facts["galera_seed"], "h2")
        self.assertTrue(held)

    def test_with_no_database_anywhere_the_first_starts(self):
        facts, held = decide("h3", {h: report() for h in HOSTS})
        self.assertEqual(facts["galera_seed"], "h1")
        self.assertTrue(held)

    def test_two_holders_are_refused(self):
        reports = {"h1": report(holds=True), "h2": report(holds=True), "h3": report()}
        facts, held = decide("h1", reports)
        self.assertEqual(facts["galera_seed"], "")
        self.assertFalse(held)

    def test_after_an_orderly_stop_the_last_to_leave_starts(self):
        reports = {
            "h1": report(holds=True, safe=0),
            "h2": report(holds=True, safe=0),
            "h3": report(holds=True, safe=1),
        }
        facts, held = decide("h1", reports)
        self.assertEqual(facts["galera_seed"], "h3")
        self.assertTrue(held)

    def test_after_a_crash_a_person_chooses(self):
        reports = {h: report(holds=True, safe=0) for h in HOSTS}
        facts, held = decide("h1", reports)
        self.assertEqual(facts["galera_seed"], "")
        self.assertFalse(held)

    def test_a_new_cluster_needs_every_host_in_the_run(self):
        reports = {"h1": report(holds=True), "h2": report()}
        _facts, held = decide("h1", reports, play=["h1", "h2"])
        self.assertFalse(held)


class Settings(unittest.TestCase):
    def test_the_mandatory_options_are_set(self):
        text = (ROOT / "roles/galera/templates/zz-deepops-galera.cnf.j2").read_text()
        for line in (
            "wsrep_on = ON",
            "binlog_format = ROW",
            "default_storage_engine = InnoDB",
            "innodb_autoinc_lock_mode = 2",
            "innodb_doublewrite = 1",
            "encrypt = 3",
            "wsrep_sst_method = mariabackup",
        ):
            self.assertIn(line, text)
        for option in ("socket.ssl_cert=", "socket.ssl_key=", "socket.ssl_ca=", "pc.recovery=TRUE"):
            self.assertIn(option, text)

    def test_no_host_s_settings_follow_the_order_of_the_hosts(self):
        """A failover order that moved (galera_hosts is slurm_db_hosts, in that order)
        changes no host's settings nor the CA: a change would restart every server, and a
        CA made anew elsewhere would sign every certificate again, the hosts trusting the
        old and the new refusing each other (2026-12-21)."""
        base = {
            **role_variables("galera"),
            "hostvars": {h: {"ansible_host": f"10.0.0.{h[1]}"} for h in HOSTS},
        }
        peers = [
            render("{{ _galera_peers }}", {**base, "galera_hosts": order}) for order in (HOSTS, HOSTS[::-1])
        ]
        self.assertEqual(peers[0], peers[1])
        self.assertEqual(peers[0], ["10.0.0.1", "10.0.0.2", "10.0.0.3"])
        names = [t.get("name") for t in load(TASKS)]
        holder = task("Find the host that holds the cluster's CA")
        self.assertEqual(holder["include_role"], {"name": "internal_ca", "tasks_from": "holder"})
        self.assertLess(names.index(holder["name"]), names.index("Issue the host's certificate"))
        self.assertEqual(
            render("{{ _galera_ca_host }}", {**base, "galera_hosts": HOSTS, "internal_ca_holder": "h3"}), "h3"
        )

    def test_hosts_restart_one_at_a_time(self):
        self.assertEqual(task("Join the cluster or take its new settings one host at a time")["throttle"], 1)

    def test_a_server_in_the_cluster_restarts_only_for_what_it_has_not_read(self):
        join = task("Join the cluster or take its new settings one host at a time")
        unit = {
            **role_variables("galera_defaults"),
            **role_variables("galera"),
            "ansible_facts": {"os_family": "RedHat"},
        }
        for inside, state in ((True, "current"), (False, "restarted")):
            self.assertEqual(render(join["systemd_unit"]["state"], {"galera_in_cluster": inside}), state)
        reads = render(join["systemd_unit"]["reads"], unit)
        self.assertEqual(
            [Path(r).name for r in reads], ["zz-deepops-galera.cnf", "ca.crt", "server.crt", "server.key"]
        )
        seed = {"inventory_hostname": "h2", "galera_seed": "h2"}
        self.assertFalse(
            condition(join["when"], {**seed, "galera_formed": False}), "it just started the cluster"
        )
        self.assertTrue(condition(join["when"], {**seed, "galera_formed": True}))

    def test_a_host_leaves_its_cluster_whole_or_goes_on_leaving(self):
        """What says that a host was in one goes last: with the settings gone and the server
        not restarted yet, a run that stopped there left it in the cluster for good."""
        steps = load("roles/galera/tasks/absent.yml")
        leave = steps[1]["block"]
        self.assertEqual(steps[0]["stat"]["path"], "{{ galera_dropin }}")
        self.assertEqual(
            [next(k for k in s if k in ("file", "systemd_unit")) for s in leave], ["file", "systemd_unit"]
        )
        self.assertEqual((steps[-1]["systemd_dropin"]["path"], steps[-1]["systemd_dropin"]["state"]),
                         ("{{ galera_dropin }}", "absent"))  # fmt: skip
        self.assertEqual(leave[1]["systemd_unit"]["reads"], "{{ galera_cnf | dirname }}")
        names = [t["name"] for t in load("roles/galera/tasks/main.yml")]
        self.assertLess(names.index("Give a joining host the time to copy the database, and start it until its peers are back"),
                        names.index("Write the cluster's settings"))  # fmt: skip


if __name__ == "__main__":
    unittest.main()
