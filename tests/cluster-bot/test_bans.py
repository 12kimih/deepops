"""cluster_bot.bans through the request engine: an unban is asked only for an address
banned now, always waits for an administrator, is lifted on every host, and a host that
cannot be reached is said, never hidden. The service names the bot asks for are the ones
the roles offer, and the request reaches the host as words, never through a shell."""

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_bot import bans, remote, requests, rounds  # noqa: E402
from cluster_tools import rich, site, slack  # noqa: E402

sys.path.insert(0, str(ROOT / "tests/lib"))
from fake_slack import FakeChannel  # noqa: E402


def setUpModule():
    # The hosts' order is this machine's cluster's (cluster_tools.site): none here.
    unittest.enterModuleContext(mock.patch.object(site, "info", lambda path=None: {}))


BAN = {"ip": "192.0.2.7", "jail": "sshd", "since": "2026-11-20 03:12:44"}


class Host:
    """A stand-in for cluster-bans on one host."""

    def __init__(self, banned=(), down=False):
        self.banned, self.down, self.calls = list(banned), down, []

    def __call__(self, *words):
        self.calls.append(words)
        if self.down:
            raise requests.Failed("no route to host")
        if words[0] == "list":
            return list(self.banned)
        if words[0] == "ban":
            self.banned += [{"ip": ip, "jail": "sshd", "since": "2026-12-08 00:00:00"} for ip in words[1:]]
            return {"banned": list(words[1:])}
        hit = [b for b in self.banned if b["ip"] == words[1]]
        self.banned = [b for b in self.banned if b["ip"] != words[1]]
        return {"ip": words[1], "unbanned": len(hit)}


class Unban(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hosts = {"login": Host([BAN]), "node1": Host()}
        self.engine = requests.Engine(
            {"unban": bans.UnbanFeature(self.hosts, "/example")}, os.path.join(tmp.name, "p.json")
        )

    def req(self, ip="192.0.2.7"):
        return {"kind": "unban", "user": "alice", "ip": ip, "reason": "wrong password"}

    def test_a_banned_address_waits_for_an_administrator_then_goes_everywhere(self):
        held = self.engine.submit(self.req())
        self.assertEqual(held.status, "held")
        self.assertIn("login", held.text)
        self.assertIn("2026-11-20 03:12:44", held.text)
        done = self.engine.approve(held.key, "boss")
        self.assertEqual(done.status, "done")
        self.assertEqual(self.hosts["login"].banned, [])
        self.assertIn(("unban", "192.0.2.7"), self.hosts["node1"].calls, "every host is asked")

    def test_an_address_not_banned_or_not_an_address_is_refused(self):
        self.assertEqual(self.engine.submit(self.req("198.51.100.1")).status, "refused")
        self.assertEqual(self.engine.submit(self.req("nonsense")).status, "refused")

    def test_a_host_that_cannot_be_reached_is_said(self):
        self.hosts["node1"].down = True
        held = self.engine.submit(self.req())
        self.assertEqual(held.status, "held", "the hosts that answered are enough to ask")
        done = self.engine.approve(held.key, "boss")
        self.assertIn("node1", done.text)
        self.hosts["login"].down = True
        nobody = self.engine.submit(self.req())
        self.assertEqual(nobody.status, "refused", "no host answered: nothing to ask an administrator")
        self.assertIn("no route to host", nobody.text)


class Watch(unittest.TestCase):
    def setUp(self):
        self.hosts = {"login": Host([BAN]), "node1": Host()}
        self.feature, self.slack, self.seen, self.said = (
            bans.UnbanFeature(self.hosts, "/example"),
            FakeChannel(),
            {},
            [],
        )

    def round(self):
        bans.watch(self.feature, self.slack, "#admin", self.seen, self.said.append)

    def lists(self):
        return [m for m in self.slack.posts() if m["text"].startswith(("Banned addresses", "현재"))]

    def records(self):
        """The change records under the list (cluster_tools.slack.append), oldest first."""
        return [r for m in self.lists() for r in self.slack.thread(m["ts"]) if slack.recorded(r)]

    def logged(self):
        """What the change records show."""
        return "\n".join(rich.read(r["blocks"]) for r in self.records())

    def test_the_first_look_learns_what_is_banned_and_lists_it_once(self):
        self.round()
        self.assertEqual(
            [m["text"] for m in self.slack.posts()],
            ["Banned addresses: 1"],
            "no log for bans made before",
        )
        self.assertEqual(self.slack.pins, {self.lists()[0]["ts"]})
        self.round()
        self.assertEqual(len(self.slack.posts()), 1, "the list is edited in place")

    def test_new_bans_go_in_the_lists_thread_every_one_mentioning_no_one(self):
        """The list's body shows the bans now, its thread every change."""
        self.round()
        wave = [{"ip": f"198.51.100.{i}", "jail": "sshd", "since": f"2026-11-22 10:{i // 60:02d}:{i % 60:02d}"}
                for i in range(200)]  # fmt: skip
        self.hosts["node1"].banned = wave
        self.round()
        shown = self.logged()
        self.assertIn("New bans\n200 addresses", shown, "a title is a name, the count below it")
        self.assertTrue(all(b["ip"] in shown for b in wave), "every new ban, none cut")
        self.assertNotIn("<!", shown, "a record mentions no one")
        (listed,) = self.lists()
        self.assertEqual(listed["text"], "Banned addresses: 201")
        self.assertEqual(len(self.slack.posts()), 1, "no other message in the channel")
        self.hosts["node1"].banned = wave + [{**BAN, "ip": "198.51.100.250"}]
        self.round()
        self.assertEqual(
            [rich.read(r["blocks"]).splitlines()[:2] for r in self.records()][-1], ["New bans", "1 address"]
        )
        self.round()
        self.assertEqual(len([r for r in self.records() if "New bans\n1 address" in rich.read(r["blocks"])]), 1,
                         "a round with no change records nothing")  # fmt: skip

    def ips(self, host):
        return sorted(b["ip"] for b in self.hosts[host].banned)

    def test_a_ban_on_one_host_is_made_on_every_host_and_listed_once(self):
        self.hosts["node2"] = Host(down=True)
        self.round()
        self.assertEqual(self.ips("node1"), [BAN["ip"]])
        self.round()
        self.assertEqual(self.lists()[0]["text"], "Banned addresses: 1", "a copy is not another address")
        self.assertEqual(self.records(), [], "nor a new ban")
        self.hosts["node2"].down = False
        self.hosts["node1"].banned.append({**BAN, "ip": "198.51.100.9"})
        self.round()
        for host in self.hosts:
            self.assertEqual(self.ips(host), [BAN["ip"], "198.51.100.9"], host)
        self.assertIn("New bans\n1 address", self.logged())

    def test_hosts_that_keep_their_own_bans_are_passed_none_and_each_is_listed(self):
        self.round()  # shared until now: node1 has login's
        self.feature.shared = False
        self.hosts["login"].banned.append({**BAN, "ip": "198.51.100.9"})
        self.round()
        self.assertEqual(self.ips("node1"), [BAN["ip"]], "kept, and no new one passed")
        self.assertEqual(self.lists()[0]["text"], "Banned addresses: 2")
        self.assertNotIn("shared", self.seen)

    def test_a_ban_lifted_is_not_made_again_and_a_new_one_is_shared_anew(self):
        self.round()
        for host in ("node1", "login"):  # lifted by hand: the copy, then where it failed
            kept, self.hosts[host].banned = self.hosts[host].banned, []
            self.round()
            self.assertEqual(self.ips(host), [], host)
            self.hosts[host].banned = kept
        bans.UnbanFeature(self.hosts, "/example").apply({"ip": BAN["ip"]})
        self.round()
        self.assertEqual((self.ips("login"), self.ips("node1")), ([], []))
        self.assertIn("Lifted bans\n1 address", self.logged())
        self.hosts["node1"].banned = [BAN]
        self.round()
        self.assertEqual(self.ips("login"), [BAN["ip"]])

    def test_a_copy_whose_first_ban_is_gone_is_listed(self):
        self.round()
        self.hosts["login"].banned = []
        self.round()
        self.assertEqual(self.lists()[0]["text"], "Banned addresses: 1", "node1 still bans it")

    def test_a_lifted_ban_leaves_the_list_and_goes_in_the_log(self):
        """The list shows the bans now; one gone (an unban, by hand, its ban time over) left
        no trace: the day's log keeps it. A host that cannot be read
        lifts nothing."""
        self.round()
        self.hosts["node1"].banned = [{**BAN, "ip": "198.51.100.9"}]
        self.round()
        self.hosts["node1"].down = True  # unread: its ban is not lifted
        self.hosts["login"].banned = []
        self.round()
        self.assertIn("Lifted bans\n1 address", self.logged())
        self.assertNotIn("198.51.100.9", self.logged().split("Lifted bans")[1])
        self.assertIn(BAN["ip"], self.logged())
        self.assertEqual(self.lists()[0]["text"], "Banned addresses: 1")

    def test_the_list_is_a_summary_and_its_thread_every_ban(self):
        """2026-11-26: "외 17개 (가장 최근 40개만 보입니다)", and a body far too long."""
        many = [{"ip": f"203.0.113.{i}", "jail": "sshd", "since": f"2026-11-{1 + i // 10:02d} 00:00:{i % 60:02d}"}
                for i in range(250)]  # fmt: skip
        del self.hosts["node1"]  # which would keep its copies of what login lifts below
        self.hosts["login"].banned = many
        self.round()
        (listed,) = self.lists()
        body = rich.read(listed["blocks"])
        self.assertNotIn("외 ", body)
        self.assertNotIn("가장 최근 40", body)
        self.assertIn("By host\n- login: 250", body)
        self.assertIn("Newest: `203.0.113.249`", body)
        self.assertLess(len(body), 600, "the body is a summary")
        replies = self.slack.thread(listed["ts"])
        shown = "\n".join(rich.read(r["blocks"]) for r in replies)
        self.assertTrue(all(f"`{b['ip']}`" in shown for b in many), "every ban in the thread")
        self.assertLess(shown.index("203.0.113.249"), shown.index("203.0.113.0"), "newest first")
        self.hosts["login"].banned = many[:3]
        self.round()
        replies = self.slack.thread(listed["ts"])
        pages = [r for r in replies if not slack.recorded(r)]
        self.assertEqual(len(pages), 1, "the extra pages are deleted")
        self.assertIn(
            "Lifted bans\n247 addresses", self.logged(), "the 247 gone from the list are in its thread"
        )
        self.assertEqual(rich.read(replies[0]["blocks"]).count("`203.0.113."), 3)

    def test_a_lost_record_finds_the_list_and_posts_no_second(self):
        """2026-11-26: two copies of the list in the admin channel."""
        self.round()
        self.seen.pop("list")
        self.slack.__dict__.pop("_kept_scanned")  # a restart
        self.round()
        self.assertEqual(len(self.lists()), 1)

    def test_two_lists_from_before_the_mark_become_one(self):
        old = self.slack.add("현재 차단된 주소 57개")
        newer = self.slack.add("현재 차단된 주소 57개")
        self.slack.add("현재 차단된 주소 3개", bot=("B9", "A9"))  # another app's
        self.seen.update(bans={}, list={"channel": "CADMIN", "ts": old})
        self.round()
        mine = [m for m in self.lists() if m["bot_id"] == "B1"]
        self.assertEqual([m["ts"] for m in mine], [old], "the recorded copy kept, the other deleted")
        self.assertNotIn(newer, [m["ts"] for m in self.slack.posts()])
        self.assertEqual(len(self.lists()), 2, "another app's message is not the bot's to delete")

    def test_a_host_that_cannot_be_read_keeps_its_bans_and_is_named(self):
        self.round()
        self.hosts["login"].down = True
        self.round()
        self.assertIn("login sshd 192.0.2.7", self.seen["bans"])
        (listed,) = self.lists()
        self.assertEqual(listed["text"], "Banned addresses: 1", "listed as last seen")
        self.assertIn("login", rich.read(listed["blocks"]))
        self.hosts["login"].down = False
        self.round()
        self.assertEqual(
            [m["text"] for m in self.slack.posts()], ["Banned addresses: 1"], "back again is not new"
        )

    def test_a_first_round_that_read_no_host_tells_nothing_new_after(self):
        """The bot's key was refused on every host in its first round (2026-11-26): the
        next round, the first that read them, told all 57 bans as new."""
        for h in self.hosts.values():
            h.down = True
        self.round()
        for h in self.hosts.values():
            h.down = False
        self.round()
        self.assertEqual([m["text"] for m in self.slack.posts()], ["Banned addresses: 1"], "no log")
        self.hosts["node1"].banned = [{**BAN, "ip": "198.51.100.9"}]
        self.round()
        self.assertIn("New bans\n1 address", self.logged())

    def test_a_host_read_for_the_first_time_tells_nothing_new(self):
        self.hosts["node1"].down = True
        self.round()
        self.hosts["node1"].down, self.hosts["node1"].banned = False, [{**BAN, "ip": "198.51.100.9"}]
        self.round()
        self.assertEqual(self.records(), [], "what it banned before is not new")

    def test_a_record_from_before_read_keeps_telling_new_bans(self):
        self.round()
        del self.seen["read"]
        self.hosts["login"].banned = [BAN, {**BAN, "ip": "198.51.100.9"}]
        self.round()
        self.assertIn("New bans\n1 address", self.logged())

    def test_a_deleted_list_is_posted_again(self):
        self.round()
        self.slack.messages.clear()
        self.round()
        self.assertEqual(len(self.lists()), 1)


class Services(unittest.TestCase):
    def test_the_bot_asks_for_the_services_the_roles_offer(self):
        from cluster_bot import data, increase

        used = {s["name"]: s for s in yaml.safe_load((ROOT / "roles/cluster_bot/vars/main.yml").read_text())[
            "_cluster_bot_services"]}  # fmt: skip
        for role, var, name in (("fail2ban", "_fail2ban_bot_service", bans.SERVICE),
                                ("shared_space", "_shared_space_bot_service", data.SERVICE),
                                ("disk_quota", "_disk_quota_bot_service", increase.SERVICE)):  # fmt: skip
            offered = yaml.safe_load((ROOT / "roles" / role / "vars/main.yml").read_text())[var]["name"]
            self.assertEqual(offered, name, role)
            # The deploy's check names the playbook that offers it: one that runs the role.
            playbook = ROOT / used[name]["playbook"]
            self.assertIn(f"role: {role}", playbook.read_text(), playbook)
        self.assertEqual(sorted(used), sorted([bans.SERVICE, data.SERVICE, increase.SERVICE]))

    def test_the_request_goes_as_the_service_and_its_quoted_words(self):
        done = mock.Mock(returncode=0, stdout='{"ok": 1}', stderr="")
        with mock.patch("subprocess.run", return_value=done) as run:
            out = remote.Remote("10.0.0.5", "/k", "bot", "/kh", "bans")("unban", "203.0.113.7", "two words")
        self.assertEqual(out, {"ok": 1})
        argv = run.call_args.args[0]
        self.assertEqual(argv[-2:], ["bot@10.0.0.5", "bans unban 203.0.113.7 'two words'"])
        self.assertIn("StrictHostKeyChecking=yes", argv)
        refused = mock.Mock(returncode=2, stdout="", stderr="cluster-bans: not banned 203.0.113.8\n")
        with mock.patch("subprocess.run", return_value=refused), self.assertRaises(requests.Failed) as e:
            remote.Remote("10.0.0.5", "/k", "bot", "/kh", "bans")("unban", "203.0.113.8")
        self.assertEqual(str(e.exception), "not banned 203.0.113.8")
        # A reply that is not JSON is that host's failure, never an exception past it.
        garbled = mock.Mock(returncode=0, stdout="Welcome!\n", stderr="")
        with mock.patch("subprocess.run", return_value=garbled), self.assertRaises(requests.Failed) as e:
            remote.Remote("10.0.0.5", "/k", "bot", "/kh", "bans")("unban", "203.0.113.9")
        self.assertIn("Welcome!", str(e.exception))

    def test_the_client_is_the_bots_own_never_the_sites_ssh_config(self):
        """The site's ssh_config turns on host-based authentication; inherited, the bot's
        ssh tried it first and its failure ("sign using hostkey ... failed") hid why."""
        argv = remote.Remote("10.0.0.5", "/k", "bot", "/kh", "bans").argv("bans list")
        self.assertEqual(argv[1:3], ["-F", "none"])
        for option in ("IdentitiesOnly=yes", "PreferredAuthentications=publickey", "BatchMode=yes",
                       "StrictHostKeyChecking=yes", "UserKnownHostsFile=/kh", "GlobalKnownHostsFile=none"):  # fmt: skip
            self.assertIn(option, argv)
        self.assertEqual(argv[argv.index("-i") + 1], "/k")


# What ssh said for each of the 9 hosts on 2026-11-25 (the owner's #admin paste).
DENIED = (
    "no reply\nsign using hostkey ssh-ed25519 SHA256:AAAA failed\n"
    "cluster-bot@192.0.2.10: Permission denied (publickey,password,hostbased).\n"
)


class Reasons(unittest.TestCase):
    def test_each_failure_is_one_short_line_with_what_to_do(self):
        cases = (
            (255, DENIED, "the bot's key is not accepted", "cluster-bot.yml"),
            (
                255,
                "Host key verification failed.\n",
                "the host key differs from the one the bot knows",
                "cluster-bot.yml",
            ),
            (
                255,
                "ssh: connect to host 192.0.2.10 port 22: Connection timed out\n",
                "cannot connect",
                "sshd",
            ),
            (
                2,
                "cluster-bot-serve: this host offers no 'bans'\n",
                "the host does not offer this service",
                "cluster-bot.yml",
            ),
            (2, "cluster-bans: not banned 203.0.113.8\n", "not banned 203.0.113.8", ""),
        )
        for code, stderr, reason, fix in cases:
            with self.subTest(reason):
                e = remote.failure(code, stderr)
                self.assertEqual(str(e), reason)
                self.assertNotIn("\n", str(e))
                self.assertIn(fix, e.fix)

    def test_a_host_that_is_off_fails_no_round_unless_all_are(self):
        """Three nodes without power failed every ban round of the cluster, and its alert
        said the bans had stopped while the hosts that were up got every one."""
        off = remote.failure(255, "ssh: connect to host 192.0.2.10 port 22: No route to host\n")
        down = remote.failure(255, "ssh: connect to host 192.0.2.10 port 22: Connection refused\n")
        cfg = {"bans": {"hosts": {"a": "1", "b": "2"}, "seen": "/s"}, "command": "/c", "channels": {"admin": "#a"},
               "ssh": {"key": "/k", "user": "u", "known_hosts": "/h"}}  # fmt: skip
        for errors, failures in (
            ({}, []),
            ({"b": off}, []),
            ({"b": down}, ["b: cannot connect"]),
            ({"a": off, "b": off}, ["a: cannot connect", "b: cannot connect"]),
        ):
            with self.subTest(errors), mock.patch.object(bans, "round_", lambda *a, _e=errors: _e), \
                    mock.patch("sys.stderr", io.StringIO()) as said:  # fmt: skip
                self.assertEqual(rounds.bans_round(cfg, None), failures)
                self.assertEqual("its bans wait" in said.getvalue(), bool(errors) and not failures)

    def test_the_hosts_of_one_reason_are_one_line(self):
        names = [f"gpu{i}" for i in range(1, 9)] + ["master"]
        errors = {h: remote.failure(255, DENIED) for h in names}
        errors["login"] = remote.failure(255, "Connection refused")
        self.assertEqual(
            bans.bans_blocks.by_reason(errors),
            "gpu[1-8],master: the bot's key is not accepted; login: cannot connect",
        )

    def test_the_list_of_no_host_read_says_so_once(self):
        """2026-11-25: "현재 차단된 주소 0개", then "없음", then nine raw SSH errors."""
        errors = {h: remote.failure(255, DENIED) for h in [f"gpu{i}" for i in range(1, 9)] + ["master"]}
        (text, blocks), _ = bans.bans_blocks.ban_list([], errors, "/example", read=False)
        shown = str(blocks)
        self.assertEqual(text, "Banned addresses: unread")
        self.assertNotIn("none", shown)
        self.assertNotIn(": 0", rich.read(blocks))
        self.assertNotIn("Permission denied", shown)
        self.assertEqual(shown.count("gpu[1-8],master"), 1)
        self.assertIn("cluster-bot.yml", shown)
        (text, blocks), _ = bans.bans_blocks.ban_list([], {}, "/example")
        self.assertEqual(text, "Banned addresses: none")
        self.assertEqual([b["type"] for b in blocks], ["header", "rich_text", "context"])
        self.assertEqual(rich.read(blocks[:2]), "Banned addresses\nNone", "a name, then how many")


if __name__ == "__main__":
    unittest.main()
