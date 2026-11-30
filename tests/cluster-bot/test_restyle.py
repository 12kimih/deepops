"""cluster_bot.restyle: every message of the bot's, in a channel or a thread, records too,
takes on a later look that changed only its form, in place; the copies of an earlier look
the first restyle kept go, logged; integrations' messages are never touched (owner
2026-11-30)."""

import contextlib
import json
import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib")]  # fmt: skip
from cluster_bot import remove, restyle  # noqa: E402
from cluster_tools import cards, rich, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402

# A disk card part as cards.part wrote it before 2026-11-30: the mark before the name.
OLD = ":small_red_triangle: **master:/home**\n`bar` 21T\n- :small_red_triangle: alice: 21T, 한도를 넘었습니다"


# What the code posted at earlier commits, as it posted it (tests/cluster-bot/fixtures/restyle).
FIXTURES = Path(__file__).parent / "fixtures/restyle"


@contextlib.contextmanager
def kst():
    """The time zone the fixtures were written in (a card's period is local time)."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("TZ")
        else:
            os.environ["TZ"] = before
        time.tzset()


def restyled(text, blocks, attachments=()):
    return restyle.restyled({"text": text, "blocks": blocks, "attachments": list(attachments)})


class Rules(unittest.TestCase):
    def test_the_mark_before_a_sections_name_goes_a_rows_stays(self):
        m, applied = restyled(rich.message(OLD)["text"], rich.blocks(OLD))
        self.assertIn("no mark before a section's name", applied)
        shown = rich.read(m["blocks"])
        self.assertTrue(shown.startswith("master:/home"), shown)
        self.assertTrue(m["text"].startswith("master:/home"), m["text"])
        self.assertIn(":red_circle: alice", shown, "a row keeps its mark, as today's")

    def test_the_earlier_marks_become_todays_in_an_alerts_attachment_too(self):
        """Owner 2026-11-30: the circles and the white check back."""
        m, applied = restyled(rich.message(OLD)["text"], rich.blocks(OLD))
        self.assertIn("today's marks", applied)
        self.assertNotIn("small_red_triangle", str(m))
        alert = [
            {"title": ":heavy_check_mark: Resolved: HostDown on n1", "color": "good", "text": "~n1 is down~"}
        ]
        m, applied = restyled("", [], alert)
        self.assertEqual(m["attachments"][0]["title"], ":white_check_mark: Resolved: HostDown on n1")

    def test_an_old_disk_card_reads_as_todays(self):
        """The 2026-11-30 09:00 card: the words, a divider before each filesystem and a blank
        line before each group, as cluster_tools.disk_report writes it now."""
        old_part = ("**master:/home**\n`█████████░  90%` 21.1T 남음 (크기 203T), 어제보다 +1.82T\n"
                    "**경고 수준 초과 사용량**\n- user1: 21.6T, 한도(10T)를 넘었습니다\n"
                    "- user2: 9.86T, 경고 수준(9T)을 넘었습니다 (한도 10T)\n"
                    "**여유 공간 부족** (90% 사용, 가장 많이 쓰는 분)\n- user1: 21.6T")  # fmt: skip
        blocks = [cards.title("디스크 사용량", "2026-11-30", report=True), *rich.blocks(old_part),
                  rich.context("master:/home, gpu8:/scratch의 한도는 2026-12-09부터 적용됩니다."),
                  *rich.blocks("내 사용량은 `usage disk`로 보실 수 있습니다. 사용자별 사용량과 정리 후보 폴더는 스레드에 있습니다.")]  # fmt: skip
        m, applied = restyled("디스크 사용량 2026-11-30: master:/home 90%", blocks)
        self.assertEqual(applied, ["today's words", "sections divided"])
        self.assertEqual(m["blocks"][1], cards.DIVIDER, "a divider before the filesystem")
        shown = rich.read(m["blocks"])
        for now in ("한도(10T) 초과", "경고 수준(9T) 초과 (한도 10T)", "+1.82T\n\n경고 수준 초과 사용량",
                    "\n\n여유 공간 부족 (90% 사용, 사용량 상위)", "한도 적용 시작: 2026-12-09 (master:/home, gpu8:/scratch).",
                    "내 현황: `usage disk`"):  # fmt: skip
            self.assertIn(now, shown)
        self.assertNotIn("가장 많이 쓰는 분", shown)
        self.assertEqual(restyled(m["text"], m["blocks"])[1], [], "today's look: nothing more")

    def test_an_old_days_summary_takes_the_day_messages_title(self):
        """Owner 2026-11-30: "일간" read as an old message; the summary keeps the title."""
        blocks = [
            cards.title("일간 GPU 사용", "2026-11-29", report=True),
            rich.context("스레드의 시간별 기록 24건에서 셌습니다 (1건 = 1시간)."),
        ]
        m, applied = restyled("일간 GPU 사용 2026-11-29: GPU 최대 59/59장", blocks)
        self.assertTrue(m["text"].startswith("GPU 사용 현황 2026-11-29"))
        self.assertIn("GPU 사용 현황  2026-11-29", rich.read(m["blocks"]))
        self.assertIn("집계: 스레드의 시간별 기록 24건 (1건 = 1시간).", rich.read(m["blocks"]))

    def test_an_earlier_table_header_is_drawn_again_aligned(self):
        """Owner 2026-11-30: "주인" and "안 쓴 기간" as nouns; the table is drawn again so
        its columns line up under the new header, the cells as they were."""
        from cluster_tools import disk_report

        old = "**x 정리 후보 폴더**\n" + slack.table(
            ("폴더", "주인", "크기", "안 쓴 기간"), [("/home/a_b*c", "kim", "1G", "70일")]
        )
        m, applied = restyled("x", rich.blocks(old))
        self.assertIn("today's words", applied)
        now = slack.table(disk_report.CLEANUP_HEADER, [("/home/a_b*c", "kim", "1G", "70일")])
        self.assertIn(rich.read(rich.blocks(now)), rich.read(m["blocks"]))
        self.assertEqual(restyled(m["text"], m["blocks"])[1], [], "today's look: nothing more")

    def test_a_fold_notice_reads_as_todays(self):
        old = "최근 한 시간 동안 메시지가 20개를 넘어, 22:00까지 올라오는 메시지는 이 스레드에 모읍니다."
        m, _ = restyled(old, rich.blocks(old))
        self.assertEqual(rich.read(m["blocks"]), slack.FOLD_TEXT["ko"].format(n=20, until="22:00"))

    def test_every_weekly_summary_the_code_posted_reads_as_todays_whole(self):
        """Owner 2026-12-01: the list ranked by idle hours goes from the earlier weekly
        summaries too. Each fixture is what render_week wrote at that commit, for the rows
        below (generated from the commit's own code); restyled, it is today's card for the
        same rows, every block and the fallback."""
        from cluster_tools import usage_report

        rows = [{"user": "bob", "held": 120.0, "idle": 90.0}, {"user": "alice", "held": 100.0, "idle": 40.0},
                {"user": "carol", "held": 30.0, "idle": 0.0}]  # fmt: skip
        with kst():
            text, blocks = usage_report.render_week(rows, 5, top=2, now=7 * 86400)
        fixtures = sorted(FIXTURES.glob("weekly-*.json"))
        self.assertGreaterEqual(len(fixtures), 3)
        for path in fixtures:
            old = json.loads(path.read_text())
            with self.subTest(path.name):
                m, applied = restyled(old["text"], old["blocks"])
                self.assertIn("parts dropped", applied)
                # The period is what the card said (to the minute from 2026-11-29): a fact,
                # never restyled; everything after it is today's.
                self.assertEqual(
                    m["blocks"][0]["text"]["text"].split("  ")[0], blocks[0]["text"]["text"].split("  ")[0]
                )
                self.assertEqual(m["blocks"][1:], blocks[1:])
                self.assertEqual(m["text"].split(": ", 1)[1], text.split(": ", 1)[1])
                self.assertEqual(restyled(m["text"], m["blocks"])[1], [], "today's look: nothing more")

    def test_todays_look_is_left(self):
        part = cards.part("master:/home", "`bar` 21T")
        self.assertEqual(restyled("x", part)[1], [])


class Markdown(unittest.TestCase):
    def test_every_card_the_code_writes_reads_back_as_itself(self):
        """restyle rewrites words in the Markdown a message was written in: rich.markdown
        must be rich.blocks' exact inverse on what the code writes."""

        texts = [OLD, "**12:00** GPU 1/8장 할당 (12%), 대기 중인 잡 2개\n- `1_2` a*b_c 2:30 [d](https://d/)",
                 "```\nUSER  GPU\na     1\n```\n> 인용\n  - 하위"]  # fmt: skip
        for text in texts:
            for b in rich.blocks(text):
                self.assertEqual(rich.blocks(rich.markdown(b)), [b], text)


class Run(unittest.TestCase):
    def setUp(self):
        self.ch, self.said = FakeChannel(), []
        self.ch.places = {"CSTATUS": "status"}
        self.deletes = remove.log("#admin")

    def run_restyle(self, dry_run):
        return restyle.restyle(self.ch, {"status": "#status"}, self.said.append, self.deletes,
                               dry_run=dry_run, pause=lambda s: None)  # fmt: skip

    def old(self, ts):
        return rich.read(self.ch.at(ts)["blocks"]).startswith(":small_red_triangle:")

    def test_every_message_of_the_bots_in_every_thread_takes_todays_look(self):
        """Owner 2026-11-30: thread replies in an earlier look stood; a look is no record,
        so a record takes it too, its facts and its mark kept, under a deleted message
        too; an integration's message is counted, never tried."""
        card = self.ch.add(
            "x", "#status", blocks=rich.blocks(OLD), metadata=slack.marked("gpu-day 2026-11-28")
        )
        page = self.ch.add("p", "#status", thread_ts=card, blocks=rich.blocks(OLD),
                           metadata=slack.marked("gpu-day 2026-11-28", 1))  # fmt: skip
        mark = {"event_type": slack.RECORD, "event_payload": {"key": "gpu-day 2026-11-28 12:00", "part": 0}}
        record = self.ch.add("r", "#status", thread_ts=card, blocks=rich.blocks(OLD), metadata=mark)
        gone = self.ch.add("g", "#status", blocks=rich.blocks(OLD))
        orphan = self.ch.add("o", "#status", thread_ts=gone, blocks=rich.blocks(OLD), metadata=mark)
        self.ch.messages = [m for m in self.ch.messages if m["ts"] != gone]  # deleted, its thread stands
        webhook = self.ch.add("w", "#status", bot=("B9", "A9"), blocks=rich.blocks(OLD))
        self.assertEqual(self.run_restyle(dry_run=True), 4)
        self.assertEqual(self.ch.did("update", "post", "chat.delete"), [], "a dry run changes nothing")
        self.assertEqual(self.run_restyle(dry_run=False), 4)
        for ts in (card, page, record, orphan):
            self.assertFalse(self.old(ts), ts)
            self.assertIn(":red_circle: alice", rich.read(self.ch.at(ts)["blocks"]), "a row keeps its mark")
        self.assertEqual(self.ch.at(card)["metadata"]["event_type"], slack.KEPT, "its mark kept")
        self.assertEqual(self.ch.at(record)["metadata"], mark, "a record stays a record")
        self.assertEqual(self.ch.thread(card), [self.ch.at(page), self.ch.at(record)], "no copy of a look")
        self.assertTrue(self.old(webhook))
        self.assertTrue(any("1 in an earlier look posted by" in line for line in self.said), self.said)
        self.assertEqual(self.run_restyle(dry_run=False), 0, "nothing left the second time")

    def test_the_copies_of_an_earlier_look_go_logged(self):
        """The first restyle (2026-11-30) kept each earlier look in the thread: a copy of
        a message that stands, deleted, the delete logged first."""
        card = self.ch.add(
            "x", "#status", blocks=cards.part("a", "b"), metadata=slack.marked("disk-day 2026-11-30")
        )
        version = f"restyle {card} {card}"
        copies = slack.append(self.ch, "CSTATUS", card, slack.copies("_이전 내용_", [{"blocks": rich.blocks(OLD)}]),
                              version)  # fmt: skip
        self.assertEqual(self.run_restyle(dry_run=True), 2)
        self.assertEqual(len(self.ch.thread(card)), 2, "a dry run deletes nothing")
        self.assertEqual(self.run_restyle(dry_run=False), 2)
        self.assertEqual(self.ch.thread(card), [])
        log = [m for m in self.ch.messages if m["channel"] == "CADMIN" and m["ts"] != m["thread_ts"]]
        self.assertIn("deleted 2 copies of an earlier look in <#CSTATUS>", log[0]["text"])
        self.assertTrue(all(ts in json.dumps(log, ensure_ascii=False) for ts in copies))
        kinds = [e[0] for e in self.ch.log]
        self.assertLess(
            max(i for i, k in enumerate(kinds) if k == "post"), kinds.index("chat.delete"), "logged first"
        )


if __name__ == "__main__":
    unittest.main()
