"""The bot's temporary disk limits (cluster_bot.quota): the request goes to the quota
host's rule, everyone is told once, and the list keeps the reasons."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for path in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files"):
    sys.path.insert(0, str(ROOT / path))
from cluster_bot import quota, quota_blocks  # noqa: E402
from cluster_bot.requests import Engine, Failed  # noqa: E402
from cluster_tools import quota_increase as di  # noqa: E402
from cluster_tools.slack import Error, NotDelivered  # noqa: E402

T, DAY, NOW = 1024**4, 86400, 1_800_000_000
RULE = {"factor": 1.5, "places": 1, "guaranteed_days": 30, "max_days": 90, "notice_days": 3, "fill": 0.8}


class Host:
    """The quota host's service, on a document in memory."""

    def __init__(self):
        self.doc, self.now = di.empty(), NOW

    def __call__(self, op, *words):
        has = {"size": 100 * T, "used": 20 * T, "people": {}, "limits": {"ann": 10 * T, "bob": 10 * T}}
        if op == "ask":
            di.ask(self.doc, *words, self.now, has)
        elif op == "back":
            di.give_back(self.doc, *words, self.now)
        elif op == "told":
            di.told(self.doc, list(words))
        di.advance(self.doc, self.now, RULE, has)
        return di.listing(self.doc, self.now, RULE, has)


class Quota(unittest.TestCase):
    def setUp(self):
        self.host = Host()
        self.feature = quota.QuotaFeature(self.host, "/home")
        self.engine = Engine({"quota": self.feature}, "/nonexistent/pending.json")
        self.seen, self.said, self.cards, self.changes = {}, [], [], []

    def ask(self, user, op="ask"):
        return self.engine.submit({"kind": "quota", "op": op, "user": user, "reason": "a big dataset"})

    def round(self, say=None):
        def keep(slack, channel, key, card, thread, record):
            self.cards.append(str(card))
            return {"channel": "C1", "ts": "1"}

        def append(slack, channel, ts, entry, mark):
            self.changes.append(str(entry))

        with mock.patch.object(quota, "keep", keep), mock.patch.object(quota, "append", append):
            say = say or (lambda login, text: self.said.append((login, text)))
            return quota.round_(self.feature, None, "#status", self.seen, say, self.host.now)

    def test_the_answer_says_it_started_and_no_second_message_follows(self):
        out = self.ask("ann")
        self.assertEqual(out.status, "done")
        self.assertIn("한도 10T → 15T", out.text)
        self.assertEqual(self.round(), [])
        self.assertEqual(self.said, [])
        self.assertIn("a big dataset", self.cards[0])
        self.assertIn("ann: started", self.changes[0])

    def test_one_who_waits_is_told_when_it_starts(self):
        self.ask("ann")
        self.assertIn("1번째", self.ask("bob").text)
        self.host.now += 30 * DAY
        self.round()
        self.assertEqual([u for u, _ in self.said], ["ann"])
        self.assertIn("종료 예정", self.said[0][1])
        self.host.now += 3 * DAY
        self.round()
        self.assertEqual([u for u, _ in self.said[1:]], ["ann", "bob"])
        self.assertIn("시작", self.said[2][1])
        self.round()
        self.assertEqual(len(self.said), 3, "each is told once")

    def test_a_message_slack_did_not_take_is_sent_by_the_next_round(self):
        self.ask("ann")
        self.host.now += 87 * DAY

        def refuses(login, text):
            raise Error("ratelimited")

        self.assertEqual(len(self.round(refuses)), 1)
        self.round()
        self.assertEqual([u for u, _ in self.said], ["ann"])

        def unlinked(login, text):
            raise NotDelivered("no Slack member")

        self.host.now += 3 * DAY
        self.assertEqual(self.round(unlinked), [])
        self.assertEqual(self.host.doc["events"], [], "nobody to tell: not tried for ever")

    def test_every_event_is_told_once_however_many(self):
        """One request marked a hundred told, and the round left the rest: those were told
        again at the next one."""
        record = dict.fromkeys(("amount", "asked", "started", "ends"), NOW) | {"reason": "x", "why": ""}
        for n in range(230):
            di._event(self.host.doc, "ended", {**record, "user": f"u{n}"}, NOW)
        words = []
        serve = self.host.__call__

        def host(op, *ids):
            words.append(len(ids))
            return serve(op, *ids)

        self.feature.run = host
        self.assertEqual(self.round(), [])
        self.assertEqual(self.round(), [])
        self.assertEqual(sorted(u for u, _ in self.said), sorted(f"u{n}" for n in range(230)))
        self.assertLessEqual(max(words), di.MOST)

    def test_someone_without_a_limit_is_told_so(self):
        self.feature.run = lambda op, *words: (
            self.host("list") if op == "list" else self.fail_with("no limit")
        )
        out = self.ask("ann")
        self.assertEqual(out.status, "refused")
        self.assertIn("늘릴 개인 한도가 없습니다", out.text)

    def fail_with(self, why):
        raise Failed(why)

    def test_a_second_request_is_refused_and_giving_back_ends_it(self):
        self.ask("ann")
        self.assertEqual(self.ask("ann").status, "refused")
        self.assertEqual(self.ask("ann", "back").status, "done")
        self.assertEqual(self.ask("ann", "back").status, "refused")

    def test_the_forms_say_the_rule_and_what_a_person_has(self):
        now = self.host("list")
        self.assertIn("30일은 보장되고 최장 90일", str(quota_blocks.ask_form("/home", now, quota.REASON)))
        self.ask("ann")
        mine, _ = self.feature.of("ann")
        self.assertIn("쓰는 중", str(quota_blocks.back_form("/home", mine)))

    def test_no_list_while_nobody_asked(self):
        self.round()
        self.assertEqual(self.cards, [])


if __name__ == "__main__":
    unittest.main()
