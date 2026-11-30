"""cluster_bot.restyle: the bot's earlier messages take on a later look that changed only
their form, each edit keeping the earlier look in the thread; records and integrations'
messages are never touched (owner 2026-11-30)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib")]  # fmt: skip
from cluster_bot import restyle  # noqa: E402
from cluster_tools import cards, rich, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402

# A disk card part as cards.part wrote it before 2026-11-30: the mark before the name.
OLD = ":small_red_triangle: **master:/home**\n`bar` 21T\n- :small_red_triangle: alice: 21T, 한도를 넘었습니다"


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

    def run_restyle(self, dry_run):
        return restyle.restyle(self.ch, {"status": "#status"}, self.said.append, dry_run=dry_run)

    def test_the_bots_messages_and_pages_change_records_and_others_stay(self):
        card = self.ch.add(
            "x", "#status", blocks=rich.blocks(OLD), metadata=slack.marked("gpu-day 2026-11-28")
        )
        page = self.ch.add("p", "#status", thread_ts=card, blocks=rich.blocks(OLD),
                           metadata=slack.marked("gpu-day 2026-11-28", 1))  # fmt: skip
        record = self.ch.add("r", "#status", thread_ts=card, blocks=rich.blocks(OLD),
                             metadata={"event_type": slack.RECORD, "event_payload": {"key": "k", "part": 0}})  # fmt: skip
        webhook = self.ch.add("w", "#status", bot=("B9", "A9"), blocks=rich.blocks(OLD))
        self.assertEqual(self.run_restyle(dry_run=True), 2)
        self.assertEqual(self.ch.did("update", "post"), [], "a dry run changes nothing")
        self.assertEqual(self.run_restyle(dry_run=False), 2)
        for ts in (card, page):
            self.assertFalse(rich.read(self.ch.at(ts)["blocks"]).startswith(":small_red_triangle:"))
            self.assertEqual(self.ch.at(ts)["metadata"]["event_type"], slack.KEPT, "its mark kept")
        for ts in (record, webhook):
            self.assertTrue(rich.read(self.ch.at(ts)["blocks"]).startswith(":small_red_triangle:"))
        earlier = [
            m for m in self.ch.thread(card) if slack.recorded(m) and slack.recorded(m).startswith("restyle ")
        ]
        self.assertEqual(len(earlier), 4, "the card's and the page's earlier look, each a label and a copy")
        self.assertIn(
            "까지의 이전 내용", rich.read(earlier[0]["blocks"]).splitlines()[0], "the status channel: Korean"
        )
        self.assertEqual(self.run_restyle(dry_run=False), 0, "nothing left the second time")


if __name__ == "__main__":
    unittest.main()
