"""roles/cluster_bot_access: the bot's key reaches the dispatcher on a host that offers
it anything, and each other client's key (cluster_bot_access_clients) only a host that
offers one of its services, forced to those alone, from its own host's address; the sudo
rule allows exactly those forced commands. Rendered from the tasks themselves."""

import base64
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import repo_scan  # noqa: E402
from ansible_yaml import load, render  # noqa: E402

AUTHORIZE = {t["name"]: t for t in load("roles/cluster_bot_access/tasks/authorize.yml")}
ALLOW = "Allow the bot's key, for the dispatcher only, and each other client's, for its services"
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
    def lets_in(self, offered, clients=(CLIENT,), bot="bot", hosts=None):
        """{host: the names of the clients let in} of OFFERED, {host: its services; None: it was
        not reached}."""
        task = AUTHORIZE["Note what each host offers and to whom"]
        results = [
            {"item": h}
            if names is None
            else {"item": h, "files": [{"path": f"/etc/cluster-bot-access/{n}.json"} for n in names]}
            for h, names in offered.items()
        ]
        variables = dict(BASE, cluster_bot_host=bot, cluster_bot_access_clients=list(clients),
                         cluster_bot_access_offered={"results": results})  # fmt: skip
        got = render(task["set_fact"]["_cluster_bot_access_lets_in"], variables)
        return {h: [c["name"] for c in here] for h, here in got.items()}

    def test_a_client_is_authorized_only_where_its_service_is_offered(self):
        offered = {"a": ["scratch-cleanup"], "b": ["bans"], "c": [], "off": None}
        self.assertEqual(self.lets_in(offered), {"a": ["usage-report"], "b": []})
        self.assertEqual(self.lets_in(offered, clients=[dict(CLIENT, hosts=[])]), {"a": [], "b": []},
                         "a client that runs nowhere")  # fmt: skip

    def test_the_way_in_is_on_for_the_bot_or_a_client_and_never_without_a_service(self):
        offered = {"a": ["scratch-cleanup"], "b": ["bans"], "c": []}
        self.assertEqual(self.lets_in(offered, bot=""), {"a": ["usage-report"]}, "the client alone")

    def test_who_makes_a_key_has_it_let_in_on_every_host_it_is_for(self):
        """The report's key was made by a deploy of its own host alone, and its playbook had
        nobody else to let it in."""
        for role, hosts in (
            ("slurm_usage_report", "_slurm_usage_report_away"),
            ("cluster_bot", "_cluster_bot_reaches"),
        ):
            found = [t for t in repo_scan.tasks(ROOT / f"roles/{role}/tasks/present.yml")
                     if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "authorize"]  # fmt: skip
            self.assertEqual(
                [t["vars"]["cluster_bot_access_hosts"] for t in found], ["{{ " + hosts + " }}"], role
            )
        for name in ("Look for the services offered to the bot", "Create the bot's SSH directory", ALLOW):
            self.assertEqual(AUTHORIZE[name]["delegate_to"], "{{ item }}", name)

    def lines(self, here, **more):
        task = AUTHORIZE[ALLOW]
        variables = dict(BASE, item="host", _cluster_bot_access_lets_in={"host": here}, **{
                             "_cluster_bot_access_unread": [], "cluster_bot_access_before": {"results": []}, **more})  # fmt: skip
        for name, value in task["vars"].items():  # in order: a later one reads an earlier
            variables[name] = render(value, variables)
        text = render(task["copy"]["content"], variables)
        return [line for line in text.splitlines() if not line.startswith("#")]

    def keys(self, here, bot="bot", read=(("metric", "REPORT"),)):
        return self.lines(
            here, _cluster_bot_access_bot_keys=[{"host": bot, "key": "ssh-ed25519 BOT"}] if bot else [],
            _cluster_bot_access_client_keys=[{"host": h, "name": CLIENT["name"], "key": f"ssh-ed25519 {k}"}
                                             for h, k in read if k],
        )  # fmt: skip

    def test_the_bot_on_each_failover_host_is_let_in_from_there(self):
        hostvars = {**BASE["hostvars"], "bot2": {"cluster_address": "192.0.2.3"}}
        bots = [{"host": "bot", "key": "ssh-ed25519 BOT"}, {"host": "bot2", "key": "ssh-ed25519 BOT2"}]
        both = [
            f'command="sudo -n {SERVE}",restrict,from="192.0.2.{n}" ssh-ed25519 {k}'
            for n, k in ((1, "BOT"), (3, "BOT2"))
        ]
        given = {"hostvars": hostvars, "_cluster_bot_access_client_keys": []}
        self.assertEqual(self.lines([], _cluster_bot_access_bot_keys=bots, **given), both)
        before = base64.b64encode("\n".join(["# x", *both]).encode()).decode()
        self.assertEqual(
            self.lines([], _cluster_bot_access_bot_keys=bots[:1], **given, _cluster_bot_access_unread=["bot2"],
                       cluster_bot_access_before={"results": [{"item": "host", "content": before}]}),
            both, "a host that was off for this deploy stays let in")  # fmt: skip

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
