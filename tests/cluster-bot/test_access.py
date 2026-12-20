"""roles/cluster_bot_access: the bot's key reaches the dispatcher on a host that offers
it anything, and each other client's key (cluster_bot_access_clients) only a host that
offers one of its services, forced to those alone, from its own host's address; the sudo
rule allows exactly those forced commands. Rendered from the tasks themselves."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render  # noqa: E402

AUTHORIZE = {t["name"]: t for t in load("roles/cluster_bot_access/tasks/authorize.yml")}
MAIN = {t["name"]: t for t in load("roles/cluster_bot_access/tasks/main.yml")}
SERVE = "/usr/local/sbin/cluster-bot-serve /etc/cluster-bot-access"
CLIENT = {"name": "usage-report", "hosts": ["metric"], "key": "/var/lib/r/ssh/id_ed25519",
          "services": ["scratch-cleanup"]}  # fmt: skip
BASE = {
    "cluster_bot_serve": SERVE, "cluster_bot_serve_dir": "/etc/cluster-bot-access", "cluster_bot_user": "cluster-bot",
    "cluster_networks": ["192.0.2.0/24"],
    "hostvars": {"bot": {"cluster_address": "192.0.2.1"}, "metric": {"cluster_address": "192.0.2.2"}},
    "cluster_bot_access_service": {}, "cluster_bot_access_clients": [CLIENT],
}  # fmt: skip


class Authorize(unittest.TestCase):
    def here(self, offered, clients=(CLIENT,), bot="bot"):
        task = AUTHORIZE["Note what this host offers and to whom"]
        variables = dict(BASE, cluster_bot_host=bot, cluster_bot_access_clients=list(clients),
                         cluster_bot_access_offered={"files": [{"path": f"/etc/cluster-bot-access/{n}.json"}
                                                              for n in offered]})  # fmt: skip
        for name, value in task["vars"].items():  # in order: a later one reads an earlier
            variables[name] = render(value, variables)
        return {k: render(v, variables) for k, v in task["set_fact"].items()}

    def test_a_client_is_authorized_only_where_its_service_is_offered(self):
        self.assertEqual(self.here(["scratch-cleanup"])["_cluster_bot_access_clients_here"], [CLIENT])
        self.assertEqual(self.here(["bans"])["_cluster_bot_access_clients_here"], [])
        self.assertEqual(self.here(["scratch-cleanup"], clients=[dict(CLIENT, hosts=[])])
                         ["_cluster_bot_access_clients_here"], [], "a client that runs nowhere")  # fmt: skip

    def test_the_way_in_is_on_for_the_bot_or_a_client_and_never_without_a_service(self):
        self.assertTrue(self.here(["scratch-cleanup"], bot="")["_cluster_bot_access_on"], "the client alone")
        self.assertTrue(self.here(["bans"])["_cluster_bot_access_on"], "the bot alone")
        self.assertFalse(self.here(["bans"], bot="")["_cluster_bot_access_on"], "neither uses it")
        self.assertFalse(self.here([])["_cluster_bot_access_on"], "nothing offered")

    def keys(self, here, bot="bot", read=(("metric", "REPORT"),)):
        task = AUTHORIZE[
            "Allow the bot's key, for the dispatcher only, and each other client's, for its services"
        ]
        variables = dict(
            BASE, cluster_bot_host=bot, _cluster_bot_access_clients_here=here,
            _cluster_bot_access_bot_keys=[{"host": bot, "key": "ssh-ed25519 BOT"}] if bot else [],
            _cluster_bot_access_client_keys=[{"host": h, "name": CLIENT["name"], "key": f"ssh-ed25519 {k}"}
                                             for h, k in read if k],
        )  # fmt: skip
        for name, value in task["vars"].items():  # in order: a later one reads an earlier
            variables[name] = render(value, variables)
        return [
            line
            for line in render(task["copy"]["content"], variables).splitlines()
            if not line.startswith("#")
        ]

    def test_the_bot_on_each_failover_host_is_let_in_from_there(self):
        task = AUTHORIZE[
            "Allow the bot's key, for the dispatcher only, and each other client's, for its services"
        ]
        variables = dict(
            BASE, cluster_bot_host="bot", _cluster_bot_access_clients_here=[], _cluster_bot_access_client_keys=[],
            hostvars={**BASE["hostvars"], "bot2": {"cluster_address": "192.0.2.3"}},
            _cluster_bot_access_bot_keys=[{"host": "bot", "key": "ssh-ed25519 BOT"},
                                          {"host": "bot2", "key": "ssh-ed25519 BOT2"}],
        )  # fmt: skip
        for name, value in task["vars"].items():
            variables[name] = render(value, variables)
        lines = [
            line
            for line in render(task["copy"]["content"], variables).splitlines()
            if not line.startswith("#")
        ]
        self.assertEqual(lines, [
            f'command="sudo -n {SERVE}",restrict,from="192.0.2.1" ssh-ed25519 BOT',
            f'command="sudo -n {SERVE}",restrict,from="192.0.2.3" ssh-ed25519 BOT2',
        ])  # fmt: skip

    def test_each_key_is_forced_to_what_it_may_use_from_its_own_host(self):
        self.assertEqual(self.keys([CLIENT]), [
            f'command="sudo -n {SERVE}",restrict,from="192.0.2.1" ssh-ed25519 BOT',
            f'command="sudo -n {SERVE} scratch-cleanup",restrict,from="192.0.2.2" ssh-ed25519 REPORT',
        ])  # fmt: skip
        self.assertEqual(self.keys([]), [f'command="sudo -n {SERVE}",restrict,from="192.0.2.1" ssh-ed25519 BOT'],
                         "a host that offers none of its services")  # fmt: skip
        self.assertEqual(
            self.keys([CLIENT], bot=""),
            [f'command="sudo -n {SERVE} scratch-cleanup",restrict,from="192.0.2.2" ssh-ed25519 REPORT'],
        )
        self.assertEqual(self.keys([CLIENT], read=(("metric", None),)),
                         [f'command="sudo -n {SERVE}",restrict,from="192.0.2.1" ssh-ed25519 BOT'],
                         "a key not made yet")  # fmt: skip

    def test_the_sudo_rule_allows_exactly_the_forced_commands(self):
        task = MAIN["Let the bot run the dispatcher as root, only that"]
        variables = dict(BASE, cluster_bot_access_clients=[CLIENT, dict(CLIENT, name="other")])
        for name, value in task["vars"].items():  # in order: a later one reads an earlier
            variables[name] = render(value, variables)
        rule = render(task["copy"]["content"], variables).splitlines()[-1]
        self.assertEqual(rule, f"cluster-bot ALL=(root) NOPASSWD: {SERVE}, {SERVE} scratch-cleanup")


class ClientKeys(unittest.TestCase):
    def test_each_key_read_is_noted_with_its_host_and_client_and_a_missing_one_is_not(self):
        [_, note] = load("roles/cluster_bot_access/tasks/client_key.yml")
        got = render(note["set_fact"]["_cluster_bot_access_client_keys"], {
            "_cluster_bot_access_client_keys": [{"host": "x", "name": "y", "key": "k"}],
            "cluster_bot_access_client": CLIENT,
            "peer_read_output": {"metric": "ssh-ed25519 REPORT c\n", "other": ""}})  # fmt: skip
        self.assertEqual(got, [{"host": "x", "name": "y", "key": "k"},
                               {"host": "metric", "name": "usage-report", "key": "ssh-ed25519 REPORT c"}])  # fmt: skip


class Clients(unittest.TestCase):
    def test_the_scratch_space_offers_its_record_only_to_a_reader_on_another_host(self):
        offered = load("roles/scratch_space/vars/main.yml")["_scratch_space_offered"]
        service = load("roles/scratch_space/vars/main.yml")["_scratch_space_bot_service"]
        for hosts, mode, want in ((["metric"], "enforce", True), (["scratch"], "enforce", False),
                                  ([], "enforce", False), (["metric"], "off", False)):  # fmt: skip
            with self.subTest(hosts=hosts, mode=mode):
                got = render(offered, {"_scratch_space_mode": mode, "inventory_hostname": "scratch",
                                       "_scratch_space_bot_service": {"name": "scratch-cleanup"},
                                       "cluster_bot_access_clients": [dict(CLIENT, hosts=hosts)]})  # fmt: skip
                self.assertEqual(str(got).strip() == "True", want)
        self.assertIn(service["name"], CLIENT["services"])
        self.assertIn(service["name"],
                      [s for c in load("roles/slack_defaults/vars/main.yml")["cluster_bot_access_clients"]
                       for s in c["services"]], "the usage report's service is the one the cleanup offers")  # fmt: skip

    def test_the_report_reads_its_own_hosts_record_and_asks_the_others(self):
        where = load("roles/slurm_usage_report/vars/main.yml")["_slurm_usage_report_scratch_where"]
        got = render(where, {"_slurm_usage_report_scratch_hosts": ["metric", "scratch"],
                             "_slurm_usage_report_scratch_away": ["scratch"], "inventory_hostname": "metric",
                             "cluster_networks": ["192.0.2.0/24"],
                             "hostvars": {"scratch": {"cluster_address": "192.0.2.3"}}})  # fmt: skip
        self.assertEqual(got, {"metric": "", "scratch": "192.0.2.3"})


if __name__ == "__main__":
    unittest.main()
