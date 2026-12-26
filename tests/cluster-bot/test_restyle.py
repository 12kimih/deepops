"""cluster_bot.restyle: every message of the bot's, in a channel or a thread, records too,
takes on a later look that changed only its form, in place; the copies of an earlier look
the first restyle kept go, logged; integrations' messages are never touched."""

import json
import re
import sys
import tempfile
import unittest
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib"), str(Path(__file__).parent)]  # fmt: skip
import restyle_cases  # noqa: E402
from cluster_bot import data_blocks, remove, restyle  # noqa: E402
from cluster_tools import (  # noqa: E402
    alert_notices,
    cards,
    emoji,
    maintenance_window,
    person_alerts,
    rich,
    site_usage,
    slack,
    usage_report,
)
from fake_slack import FakeChannel  # noqa: E402

# A disk card part as cards.part wrote it before 2026-11-30: the mark before the name.
OLD = ":small_red_triangle: **master:/home**\n`bar` 21T\n- :small_red_triangle: alice: 21T, 한도를 넘었습니다"


# What the code posted at earlier commits, as it posted it (tests/cluster-bot/fixtures/restyle).
FIXTURES = Path(__file__).parent / "fixtures/restyle"


# The cases the status channel holds: the others are the administrators' and the help channel's.
STATUS_CASES = {"status", "hour", "hour-line", "hour-quiet", "hour-empty", "details", "day", "day-empty",
                "weekly", "weekly-empty", "disk"}  # fmt: skip


# What an earlier message never said, so its restyle cannot say it (fixture name pattern:
# why, the substitutions [(pattern, replacement)] that leave it out of today's message
# (on its JSON), whether the fallbacks compare, and the parts or groups (by name) left out
# of today's message). Every pattern a fixture matches applies.
# The rule on idle GPUs until 2026-12-17: a job was one when all its GPUs were idle. A
# record of that time keeps the rule it was judged by, and no count of the idle ones.
ALL_IDLE = [(r"any allocated GPU at ([^\n\"]*?) \(faulty GPUs aside\)", r"every allocated GPU at \1"),
            (r"\d+ of (\d+) GPUs idle", r"\1 GPUs"), (r"\b1 GPUs", "1 GPU")]  # fmt: skip


LACKING = {
    # The week was the 7 x 24 hours before its run until 2026-12-26, whole days since: an
    # earlier one's figures are of the time its header says.
    "weekly*-2026-11-28-c520866b.json": (
        "the period without its minutes (render_week wrote them from 2026-11-29)",
        [(r"1970-01-01 ~ 1970-01-07", "1970-01-01 ~ 1970-01-08")], True),
    **{f"weekly*-{day}-*.json": ("the period to the minute",
                                 [(r"1970-01-01 ~ 1970-01-07", "1970-01-01 14:00 ~ 1970-01-08 14:00")], True)
       for day in ("2026-11-29", "2026-11-30", "2026-12-*")},
    "details-*.json": (
        "the hour's line: the state's page had none, the line was a page of its own (hour-line); "
        "its fallback named the page; the rule on idle GPUs of its time", ALL_IDLE, False),
    **{f"hour-{day}-*.json": ("the rule on idle GPUs of its time", ALL_IDLE, True)
       for day in ("2026-11-*", "2026-12-0*", "2026-12-16")},
    "decided-2026-11-28-c520866b.json": (
        "who asked: the decided line took the request's place", [(r" \(asked by bob\)|\\nAsked by bob", "")], True),
}  # fmt: skip


# What an earlier message said in another measure, so its restyle keeps its own facts in
# today's wording (fixture name pattern: why, the substitutions [(pattern, replacement)]
# that leave the figures out of both, on the Markdown each block and the fallback show).
MEASURED = {
    "io-dm-2026-11-30-*.json": (
        "the byte measure: a node's share of the disk's throughput and its first jobs by bytes, "
        "where today says the person's I/O share (their share of the disk's time) and its sources",
        [(r"(?m)^(?:공유 스토리지 부하: )?(`/home` )[^\n]*$", r"\1<figures>"),
         (r"\n- 내 I/O 점유율: [^\n]*\n출처:", ""), (r"(- `n1` 잡 `101`): [^\n]*", r"\1: <share>"), (r"(잡별 몫: 그 노드의 공유 스토리지 I/O를 잡별 )[^\n]*", r"\1<split>")]),
}  # fmt: skip


def shown(messages, subs):
    """MESSAGES as their fallback and each block's Markdown (a header's text), SUBS applied."""
    out = []
    for m in messages:
        parts = [m["text"]] + [
            b["text"]["text"] if b["type"] == "header" else rich.markdown(b) for b in m["blocks"]
        ]
        joined = "\n---\n".join(parts)
        for pattern, new in subs:
            joined = re.sub(pattern, new, joined)
        out.append(joined)
    return out


def comparable(messages, subs=(), texts=True, expected=True):
    """MESSAGES as JSON to compare, each its text (when TEXTS) and blocks; SUBS applied to
    an EXPECTED (today's) message, the facts an earlier one lacked left out."""
    out = []
    for m in messages:
        shown = json.dumps(
            {"text": m["text"] if texts else "", "blocks": m["blocks"]}, ensure_ascii=False, indent=1
        )
        for pattern, new in subs if expected else ():
            shown = re.sub(pattern, new, shown)
        out.append(shown)
    return out


def restyled(text, blocks, attachments=(), ctx=restyle.Context()):
    return restyle.restyled({"text": text, "blocks": blocks, "attachments": list(attachments)}, ctx)


def in_status(**known):
    """The Context of a message in the status channel, of what restyle KNOWN there."""
    return restyle.Context(status=True, **known)


def old_title(name, when):
    """A status message's header as the code wrote it under an earlier title, which
    today's cards.status no longer builds."""
    return rich.header(f"{emoji.REPORT} {name}  {when}")


def old_part(label, *pieces):
    """A part as cards.part wrote it before the title rule (2026-12-03): its label as it
    was, a count or parentheses included, which today's cards.part refuses."""
    body = "\n\n".join(p for p in pieces if p)
    return [cards.DIVIDER, *rich.blocks(f"**{label}**\n{body}" if body else f"**{label}**")]


def setUpModule():
    """No order read from the host's rules file: each QoS by the word its name starts with."""
    patch = mock.patch.object(usage_report.order, "_rules", lambda path: {})
    patch.start()
    unittest.addModuleCleanup(patch.stop)


class Rules(unittest.TestCase):
    def test_the_mark_before_a_sections_name_goes_a_rows_stays(self):
        m, applied = restyled(rich.message(OLD)["text"], rich.blocks(OLD))
        self.assertIn("no mark before a section's name", applied)
        shown = rich.read(m["blocks"])
        self.assertTrue(shown.startswith("master:/home"), shown)
        self.assertTrue(m["text"].startswith("master:/home"), m["text"])
        self.assertIn(":red_circle: alice", shown, "a row keeps its mark, as today's")

    def test_the_earlier_marks_become_todays_in_an_alerts_attachment_too(self):
        """The circles and the white check back."""
        m, applied = restyled(rich.message(OLD)["text"], rich.blocks(OLD))
        self.assertIn("today's marks", applied)
        self.assertNotIn("small_red_triangle", str(m))
        alert = [
            {"title": ":heavy_check_mark: Resolved: HostDown on n1", "color": "good", "text": "~n1 is down~"}
        ]
        m, applied = restyled("", [], alert)
        self.assertEqual(m["attachments"][0]["title"], ":white_check_mark: Resolved: HostDown on n1")

    def test_an_old_disk_card_reads_as_todays(self):
        """The 2026-11-30 09:00 card: the words, a divider before each filesystem, a blank
        line before each group and no fuller-filesystem group, as cluster_tools.disk_report
        writes it now."""
        old_part = ("**master:/home**\n`█████████░  90%` 21.1T 남음 (크기 203T), 어제보다 +1.82T\n"
                    "**경고 수준 초과 사용량**\n- user1: 21.6T, 한도(10T)를 넘었습니다\n"
                    "- user2: 9.86T, 경고 수준(9T)을 넘었습니다 (한도 10T)\n"
                    "**여유 공간 부족** (90% 사용, 가장 많이 쓰는 분)\n- user1: 21.6T")  # fmt: skip
        blocks = [old_title("디스크 사용량", "2026-11-30"), *rich.blocks(old_part),
                  rich.context("master:/home, gpu8:/scratch의 한도는 2026-12-09부터 적용됩니다."),
                  *rich.blocks("내 사용량은 `usage disk`로 보실 수 있습니다. 사용자별 사용량과 정리 후보 폴더는 스레드에 있습니다.")]  # fmt: skip
        m, applied = restyled("디스크 사용량 2026-11-30: master:/home 90%", blocks, ctx=in_status())
        self.assertEqual(applied, ["today's words", "the thread's lists in the note", "sections divided",
                                   "no step line", "parts dropped",
                                   "the status channel in English", "no small print"])  # fmt: skip
        self.assertEqual(m["blocks"][1]["type"], "rich_text", "the first filesystem right under the title")
        shown = rich.read(m["blocks"])
        for now in ("user1: 21.6T (over the limit 10T)", "user2: 9.86T (over the warning level 9T, limit 10T)",
                    f"+1.82T in a day\n\n{cards.TITLES['past_users']}", f"{cards.TITLES['limits_ahead']}\n- master:/home, gpu8:/scratch from 2026-12-09"):  # fmt: skip
            self.assertIn(now, shown)
        # A public record names no one's next step; the DM keeps it.
        self.assertNotIn("내 현황", shown)
        self.assertNotIn("usage disk", shown)
        # The fuller filesystem's group goes from the earlier cards too.
        self.assertNotIn("여유 공간 부족", shown)
        self.assertNotIn("가장 많이 쓰는 분", shown)
        self.assertEqual(
            restyled(m["text"], m["blocks"], ctx=in_status())[1], [], "today's look: nothing more"
        )

    def test_a_shared_place_loses_its_host_where_the_nodes_mount_it(self):
        """ "/home" is the same on every node; an earlier card or DM that
        said "m1:/home" says "/home" once Prometheus shows the nodes mount it, and a node's
        own disk ("m1:/") keeps its host."""
        blocks = [old_title("디스크 사용량", "2026-11-30"),
                  *rich.blocks("**m1:/home**\n- bob: 12T (한도 10T 초과)\n**m1:/**\n- bob: 3G")]  # fmt: skip
        old = {"text": "디스크 사용량 2026-11-30: m1:/home 90%, m1:/ 10%", "blocks": blocks}
        m, names = restyle.restyled(old, in_status(shared=("m1:/home",)))
        self.assertIn("shared places by their path", names)
        self.assertEqual(m["text"], "Daily storage usage 2026-11-30: /home 90%, m1:/ 10%")
        shown = rich.read(m["blocks"])
        self.assertIn("\n/home\n", shown)
        self.assertIn("\nm1:/\n", shown)
        self.assertEqual(restyle.restyled(m, in_status(shared=("m1:/home",)))[1], [], "once")

    def test_an_old_days_summary_takes_the_day_messages_title(self):
        """ "일간" read as an old message; the summary keeps the title."""
        blocks = [
            old_title("일간 GPU 사용", "2026-11-29"),
            rich.context("스레드의 시간별 기록 24건에서 셌습니다 (1건 = 1시간)."),
        ]
        m, applied = restyled(
            "일간 GPU 사용 2026-11-29: GPU 최대 59/59장, 평균 59장 할당, 평균 GPU 사용률 80%",
            blocks,
            ctx=in_status(),
        )
        self.assertEqual(
            m["text"],
            "Daily GPU usage 2026-11-29: Peak GPUs allocated 59/59, Average GPUs allocated 59, Average GPU utilization 80%",
        )
        self.assertIn("Daily GPU usage  2026-11-29", rich.read(m["blocks"]))
        self.assertEqual([b["type"] for b in m["blocks"]], ["header"], "a whole day lacks nothing")

    def test_an_earlier_table_header_is_drawn_again_aligned(self):
        """ "주인" and "안 쓴 기간" as nouns; the table is drawn again so
        its columns line up under the new header, the cells as they were."""
        from cluster_tools import disk_report

        old = "**x 정리 후보 폴더**\n" + slack.table(
            ("폴더", "주인", "크기", "안 쓴 기간"), [("/home/a_b*c", "kim", "1G", "70일")]
        )
        m, applied = restyled("x", rich.blocks(old))
        self.assertIn("today's words", applied)
        now = cards.grid(disk_report.CLEANUP_COLUMNS, [("/home/a_b*c", "kim", "1G", "70d")])
        self.assertIn(rich.read(rich.blocks(now)), rich.read(m["blocks"]))
        self.assertEqual(restyled(m["text"], m["blocks"])[1], [], "today's look: nothing more")

    def test_an_earlier_korean_table_reads_as_todays(self):
        """Its header, Slurm's words, the figures' units, a gauge with a gap within it."""
        for header, rows, columns, now in (
            (("노드", "상태", "시작 시각", "설정한 사람", "사유"), [("n1", "할당 중지 (drain)", "12-01 09:00", "root", "disk full")],
             ("node", "state", "since", "by", "reason"), [("n1", "drained", "12-01 09:00", "root", "disk full")]),
            (("사용자", "잡", "GPU", "최장 대기", "사유"), [("kim", 5, 8, "3일 2시간", "우선순위 (4), 자원 부족 (1)")],
             ("user", "jobs", "gpus", "wait", "reason"), [("kim", 5, 8, "3 d 2 h", "Priority (4), Resources (1)")]),
            (("사용자", "GPU", "잡", "유휴", "사용률"), [("kim", "3장 (4.5%)", 1, "2장", slack.bar(5)), ("lee", "1장 (1.5%)", 1, "-", slack.bar(40))],
             ("user", "gpus", "jobs", "idle", "util"), [("kim", "3 (4.5%)", 1, "2", slack.bar(5)), ("lee", "1 (1.5%)", 1, "-", slack.bar(40))]),
            (("계정", "사용량", "하루"), [("root", "160G", "신규")], ("account", "used", "day"), [("root", "160G", "new")]),
        ):  # fmt: skip
            with self.subTest(header):
                m, _ = restyled("x", rich.blocks("**x**\n" + slack.table(header, rows)))
                self.assertIn(rich.read(rich.blocks(cards.grid(columns, now))), rich.read(m["blocks"]))
                self.assertEqual(restyled(m["text"], m["blocks"])[1], [], "nothing more")

    def test_a_fold_notice_reads_as_todays(self):
        old = "최근 한 시간 동안 메시지가 20개를 넘어, 22:00까지 올라오는 메시지는 이 스레드에 모읍니다."
        m, _ = restyled(old, rich.blocks(old))
        self.assertEqual(rich.read(m["blocks"]), slack.FOLD_TEXT["ko"].format(n=20, until="22:00"))

    def test_every_message_the_code_posted_reads_as_todays_whole(self):
        """An earlier message reads as today's, whole, no part the code
        dropped left. Each fixture is what one renderer posted in a channel at a commit,
        made by that commit's own code from restyle_cases' data (restyle_fixtures.py);
        restyled, it is what today's code posts for the same data, every message, block
        and fallback, but for what the earlier message never said (LACKING)."""
        from cluster_tools import site

        cases = sorted({restyle_cases.case_of(p) for p in FIXTURES.glob("*.json")})
        self.assertGreaterEqual(set(cases), {"status", "hour", "day", "weekly", "disk", "fold", "bans"})
        with mock.patch.object(site, "info", lambda path=None: {}), \
                mock.patch.object(usage_report, "load", usage_report.load):  # fmt: skip
            pkg = restyle_cases.Package("cluster_tools")
            today = {case: restyle_cases.posted(case, pkg) for case in cases}
            # The places today's disk report leaves out and the GPU-hours of any window, as
            # restyle reads them from Prometheus (the same rows today's renderers drew from).
            ctx = restyle.Context(
                hidden=restyle_cases.hidden(pkg), hours=lambda start, end: restyle_cases.WEEK
            )
            # A week without a GPU job had no hours.
            empty = ctx._replace(hours=lambda start, end: [])
        for path in sorted(FIXTURES.glob("*.json")):
            old = json.loads(path.read_text())
            with self.subTest(path.name):
                # Each message with its own thread: a disk card's pages are in its fixture;
                # each posted at the moment every case stands at (its ts dates a date
                # written without its year).
                msgs = [
                    {**m, "ts": m.get("ts") or f"{restyle_cases.NOW}.000000"}
                    for m in old.get("messages") or [old]
                ]
                thread = tuple(m for m in msgs if m.get("thread"))
                case = restyle_cases.case_of(path)
                ctx_ = (empty if case == "weekly-empty" else ctx)._replace(status=case in STATUS_CASES)
                got = [
                    restyle.restyled(m, ctx_ if m.get("thread") else ctx_._replace(thread=thread))[0]
                    for m in msgs
                ]
                measured = next((v for k, v in MEASURED.items() if fnmatch(path.name, k)), None)
                if measured:
                    today_ = today[restyle_cases.case_of(path)]
                    self.assertEqual(shown(got, measured[1]), shown(today_, measured[1]))
                    self.assertEqual([[b["type"] for b in m["blocks"]] for m in got],
                                     [[b["type"] for b in m["blocks"]] for m in today_])  # fmt: skip
                    self.assertEqual([restyle.restyled(m, ctx)[1] for m in got], [[]] * len(got))
                    continue
                matched = [v for k, v in LACKING.items() if fnmatch(path.name, k)]
                subs = [s for v in matched for s in v[1]]
                texts = all(v[2] for v in matched)
                parts = [p for v in matched for p in (v[3] if len(v) > 3 else ())]
                expected = [restyle._dropped(m, parts) for m in today[restyle_cases.case_of(path)]]
                self.assertEqual(comparable(got, subs, texts, expected=False),
                                 comparable(expected, subs, texts))  # fmt: skip
                again = [
                    restyle.restyled(g, ctx_ if m.get("thread") else ctx_._replace(thread=thread))[1]
                    for g, m in zip(got, msgs)
                ]
                self.assertEqual(again, [[]] * len(got), "today's look: nothing more")

    def test_an_io_dm_of_the_byte_measure_keeps_its_facts_in_todays_wording(self):
        """An earlier I/O DM's copy in the DM log reads as today's, with
        the figures it had (a node's bytes against the disk's throughput), never today's
        measure it did not have."""
        old = json.loads((FIXTURES / "io-dm-2026-11-30-80faa59d.json").read_text())
        m, names = restyle.restyled(old)
        self.assertEqual(names, ["today's words", "no step line"])
        # The line naming a command goes from the earlier DMs' copies too.
        self.assertEqual(
            m["text"],
            "`/home` 쓰기 평균 400M/s, 디스크 처리량의 50% (최근 15분 평균, `n1` 노드).\n"
            "- `n1` 잡 `101`: 약 300M/s (그 노드 쓰기 1위)",
        )
        self.assertEqual([b["type"] for b in m["blocks"]], ["header", "rich_text"], "no step block left")
        self.assertEqual(rich.markdown(m["blocks"][1]), m["text"], "the blocks say it too")

    def test_an_io_dm_of_the_share_takes_todays_name_and_bullets(self):
        """The rule is 과다 점유; an earlier DM's copy (the share on its
        first line, the slow nodes on the next, the rule titled 공유 스토리지 부하) reads as
        today's: the name first, the two measures as bullets, the sources under 출처."""
        text = ("`/home` I/O 점유율: 71% (최근 15분, 알림 기준 40%)\n같은 시각 `/home` 응답 지연: 노드 2대\n"
                "- `n1` 잡 `101`: 14%\n- `srv` 로그인 세션: 3%")  # fmt: skip
        old = {"text": text, "blocks": [cards.title("공유 스토리지 부하"), *rich.blocks(text)]}
        m, names = restyle.restyled(old)
        self.assertEqual(names, ["today's words"])
        self.assertEqual(
            m["text"],
            "`/home` I/O 과다 점유\n- 내 I/O 점유율: 71% (기준 40%)\n- 응답 지연 노드: 2대\n출처:\n"
            "- `n1` 잡 `101`: 14%\n- `srv` 로그인 노드 프로세스: 3%",
        )
        self.assertEqual(m["blocks"][0]["text"]["text"], "공유 스토리지 I/O 과다 점유")
        self.assertEqual(rich.markdown(m["blocks"][1]), m["text"], "the blocks say it too")
        self.assertEqual(rich.problems(m), [], "shown as written")
        self.assertEqual(restyle.restyled(m)[1], [], "once")

    def test_the_list_of_what_a_rule_ended_takes_its_title_of_both_kinds(self):
        """2026-12-05: the list holds a login node's processes too (the I/O rule), so its
        title names both; an earlier record takes it, once."""
        title = restyle.KOREAN["cancelled"]
        for old, new in (
            ("**14:00** GPU 10/16장 할당 (63%), 평균 GPU 사용률 40%, 대기 중인 잡 3개, 자동 취소 잡 1개 (alice)",
             f"**14:00** GPU 10/16장 할당 (63%), 평균 GPU 사용률 40%, 대기 중인 잡 3개, {title} 1개 (alice)"),
            ("**자동 취소 잡**\n- alice: `101`", f"**{title}**\n- alice: `101`"),
        ):  # fmt: skip
            m, names = restyle.restyled({"text": old, "blocks": rich.blocks(old)})
            shown = "\n".join(filter(None, (rich.markdown(b) for b in m["blocks"])))
            self.assertEqual(shown, new)
            self.assertEqual(restyle.restyled(m)[1], [], "once")

    def test_a_disk_dm_takes_todays_bullets_with_the_facts_it_had(self):
        """The disk DM states its figures as bullets under where the
        person stands. An earlier DM's copy in the DM log takes that frame with the two
        facts it had; an amount it never stated is not made up, and the card's note,
        which says the day for its places, is left."""
        for old, new in (
            ("`/home` 사용량 12T: 한도 10T 초과\n한도 적용 시작: 2026-12-09",
             "`/home` 사용량 12T: 한도 10T 초과\n- 한도 적용 시작: 2026-12-09"),
            ("`/home` 사용량 10T: 한도 10T 도달\n새 잡 제출: 보류 중 (한도 아래로 내려가면 해제)",
             "`/home` 사용량 10T: 한도 10T 도달\n- 현재: 쓰기 거부, 새 잡 제출 보류 (한도 아래로 내려가면 해제)"),
        ):  # fmt: skip
            m, names = restyle.restyled(
                {"text": old, "blocks": [cards.title("디스크 한도"), *rich.blocks(old)]}
            )
            self.assertEqual((names, m["text"]), (["today's words"], new))
            self.assertEqual(rich.markdown(m["blocks"][1]), new, "the blocks say it too")
            self.assertEqual(restyle.restyled(m)[1], [], "once")
        note = "한도 적용 시작: 2026-12-09"
        self.assertEqual(restyle.restyled({"text": note, "blocks": rich.blocks(note)})[1], [])

    def test_a_dms_copy_says_the_rule_directly_as_todays(self):
        """No case where nothing happens, no edge of the implementation."""
        start = maintenance_window.when("2026-12-09T02:00")
        moved = maintenance_window.move_text(
            start, start + 3600, [("/a", "/b")], {"cancel": ["1"], "pending": ["3"]}
        )
        earlier = moved.replace("기존 경로:", "옛 경로:").replace(
            "대기 중인 잡: 점검 시작 시 실행 중인 경우 취소, 점검 후 기존 경로 사용 불가",
            "점검 전 시간 제한 종료 잡: 취소 없음\n- `2`, `4`\n"
            "대기 중인 잡: 점검 시작 시 실행 중인 경우 취소, 점검 뒤 시작 시 옛 경로 없음")  # fmt: skip
        self.assertNotEqual(earlier, moved)
        for old, new in (
            ("`n2` 외부 SSH 새 접속 거부 중 (같은 주소로 연속 30번, 그 뒤 분당 20번 초과)",
             "`n2` 외부 새 접속 거부 중 (같은 주소로 분당 20번 초과)"),
            ("`n2` 외부 SSH 접속 빈도 초과, 새 접속 거부 중", "`n2` 외부 새 접속 빈도 초과, 새 접속 거부 중"),
            ("공유 데이터 정리 완료: /d/x (60일 동안 읽기 없음, 알림 후 14일 동안도 읽기 없음).",
             data_blocks.removed("/d/x", 60, 14)),
            (earlier, moved),
        ):  # fmt: skip
            with self.subTest(old=old):
                m, names = restyle.restyled({"text": old, "blocks": rich.blocks(old)})
                shown = "\n".join(filter(None, (rich.markdown(b) for b in m["blocks"])))
                self.assertEqual((names, m["text"], shown), (["today's words"], new, new))
                self.assertEqual(restyle.restyled(m)[1], [], "once")

    def test_the_phrases_of_before_2026_12_16_read_as_the_code_writes_them(self):
        """Each phrase that changed that day, in a DM's copy, a record or the help channel's
        answer, becomes what the code writes, whatever a person typed around it."""
        start = maintenance_window.when("2026-12-09T02:00")
        cancelled = maintenance_window.cancelled_text(start, ["1", "2"])
        login = {person_alerts.OUTCOME: person_alerts.ENDED}
        for old, new in (
            ("**기준**\n- GPU 유휴: 할당 GPU 모두 사용률 5% 이하로 2시간 넘게",
             "**기준**\n- GPU 유휴: 할당된 모든 GPU의 사용률이 2시간 넘게 5% 이하"),
            ("할당 GPU 모두 사용률 0%로 2.5시간 넘게",
             "할당된 모든 GPU의 사용률이 2.5시간 넘게 0%"),
            (cancelled.replace("취소된 잡:", "취소한 잡:"), cancelled),
            ("점검으로 취소될 잡", maintenance_window.NOTICE_TITLE),
            ("점검으로 취소된 잡", maintenance_window.CANCELLED_TITLE),
            ("점검으로 경로가 바뀔 잡", maintenance_window.MOVE_TITLE),
            ("`n1` 로그인 메모리 한도 32G 도달로 프로세스 자동 종료",
             "`n1` " + person_alerts._login({**login, person_alerts.LOGIN_MAX: 32 * 1024**3})),
            ("`n1` 로그인 전체 메모리 한도 471G 도달로 프로세스 자동 종료",
             "`n1` " + person_alerts._login({**login, person_alerts.PEOPLE_MAX: 471 * 1024**3})),
            ("`n1` 로그인 메모리 한도 도달로 프로세스 자동 종료", "`n1` " + person_alerts._login(login)),
            *((f"`n1` {was} `p` 자동 종료", f"`n1` {person_alerts.leftover_kind(kind)} `p` 자동 종료") for kind, was in (
                ("former", "로그인 종료된 계정의 프로세스"),
                ("stopped", "오래 멈춘(Ctrl-Z) 프로세스"),
                ("ide", "접속 없는 에디터 서버"),
                ("multiplexer", "오래 접속 없는 tmux/screen 세션"),
                ("zombie", "부모가 회수하지 않은 좀비 프로세스"))),
            ("kim: 새 계정 kim (lab): 요청 불가: kim은(는) 이미 있는 아이디입니다",
             "kim: 새 계정 kim (lab): 요청 불가: 이미 사용 중인 아이디입니다: kim"),
            ("kim: 새 계정 kim (lab): 요청 불가: RSA 키가 1024비트입니다: RSA 키는 3072비트 이상이어야 합니다 (ed25519 키도 됩니다)",
             "kim: 새 계정 kim (lab): 요청 불가: RSA 키는 3072비트 이상이어야 합니다 (현재 1024비트). ed25519 키도 사용할 수 있습니다"),
            ("kim: 공유 데이터 datasets/a_b (1G, https://x.example/a): 목적 없음: 요청 불가: /d/a_b은(는) 이미 있습니다 (요청: lee)",
             "kim: 공유 데이터 datasets/a_b (1G, https://x.example/a): 용도 미기재: 요청 불가: 이미 있는 공유 데이터입니다: /d/a_b (신청자: lee)"),
            ("kim: IP 203.0.113.7 차단 해제 (사유 없음): 요청 불가: 차단되지 않은 주소: 203.0.113.7",
             "kim: IP 203.0.113.7 차단 해제 (사유 없음): 요청 불가: 차단되지 않은 IP 주소입니다: 203.0.113.7"),
            ("kim: vision 참여 (멤버): 요청 불가: 이미 vision의 열람자입니다",
             "kim: vision 참여 (멤버): 요청 불가: 이미 참여 중인 공동작업 폴더입니다: vision (역할: 열람자)"),
            ("kim: vision: lee을(를) 멤버로: 승인 대기", "kim: vision: lee 역할 지정 (멤버): 승인 대기"),
            ("kim: vision: lee을(를) 없음으로: 승인 대기", "kim: vision: lee 제외: 승인 대기"),
            ("kim: vision 설명 바꾸기: 승인 대기", "kim: vision 설명 변경: 승인 대기"),
            ("승인 대기 (관리자): 공유 데이터 d/x (예산 10T 중 3T 사용)",
             "승인 대기 (관리자): 공유 데이터 d/x (공유 데이터 용량 10T 중 3T 사용)"),
        ):  # fmt: skip
            with self.subTest(old=old):
                m, names = restyle.restyled(
                    {"text": old, "blocks": rich.blocks(slack.escape(old) if old.startswith("kim") else old)}
                )
                self.assertEqual((names, m["text"]), (["today's words"], new))
                today = rich.blocks(slack.escape(new) if old.startswith("kim") else new)
                self.assertEqual(rich.read(m["blocks"]), rich.read(today), "the blocks say it too")
                self.assertEqual(restyle.restyled(m)[1], [], "once")
        # What a person typed is theirs: the phrase alone, outside the bot's answer, stays.
        said = "kim: IP 203.0.113.7 차단 해제 (연구실 팀이 없습니다): 승인 대기"
        self.assertEqual(restyle.restyled({"text": said, "blocks": rich.blocks(said)})[1], [])

    def test_a_place_the_disk_report_no_longer_shows_goes_from_its_earlier_cards(self):
        """A filesystem only counted (a login node's own disk) left the
        disk report; its part goes from the earlier cards, its tables and their small print
        from the thread's pages, its figure from the card's fallback, and nothing else."""
        from cluster_tools import disk_report

        ctx = in_status(hidden=("m1:/",))
        blocks = rich.dividers(
            [
                cards.status("disk", "2026-12-01"),
                *cards.part("m1:/", "`bar` 10G free of 20G"),
                *cards.part("m1:/home", "`bar` 1T free of 2T"),
                cards.note("Limits start 2026-12-09"),
            ]
        )  # fmt: skip (as posted)
        m, applied = restyle.restyled(
            {"text": f"{disk_report.TITLE} 2026-12-01: m1:/ 12%, m1:/home 90%", "blocks": blocks}, ctx
        )
        # The first part gone, the next one's divider would sit under the title.
        self.assertEqual(applied, ["places not shown", "dividers only between parts"])
        self.assertEqual(m["text"], f"{disk_report.TITLE} 2026-12-01: m1:/home 90%")
        self.assertEqual(
            m["blocks"],
            rich.dividers([blocks[0], *cards.part("m1:/home", "`bar` 1T free of 2T"), blocks[-1]]),
        )
        page = [*old_part("m1:/ 사용자별 사용량 (2명)", "```\na\n```"),
                *old_part(f"m1:/ {restyle.KOREAN['other_accounts']} (1개, 합계 1G)", "```\nroot\n```"),
                cards.note(f"{restyle.KOREAN['other_accounts']}: root, 서비스 계정, 종료된 계정"),
                *cards.part(cards.titled("per_user", "m1:/home"), "```\nb\n```"),
                cards.note(f"{disk_report.OTHERS_TITLE}: root, services, ended accounts")]  # fmt: skip
        m, _ = restyle.restyled({"text": f"{disk_report.TITLE} details", "blocks": page}, ctx)
        self.assertEqual(
            m["blocks"], page[-2:], "the other place's table and its note stay, no divider first"
        )
        m, applied = restyle.restyled({"text": f"{disk_report.TITLE} details", "blocks": page[:5]}, ctx)
        self.assertEqual(m["blocks"], [], "a page of the place alone: nothing left")
        card = {"text": f"{disk_report.TITLE} 2026-12-01: m1:/ 12%", "blocks": blocks}
        self.assertEqual(restyle.restyled(card, in_status())[1], [], "no place known: nothing taken out")
        self.assertEqual(restyle.restyled({**card, "text": "GPU usage"}, ctx)[1], [], "a disk report only")

    def test_a_line_naming_a_command_goes_from_every_earlier_message(self):
        """No message ends with "내 현황: `usage ...`"; an earlier DM's
        copy in the DM log, a record and a card's small print lose the line, and the I/O
        DM's pointer to the docs with it, each in its blocks and its fallback alike."""
        dm = {"text": "`n1:/home` 사용량 9.5T: 경고 수준 9T 초과\n내 현황: `usage storage`",
              "blocks": [cards.title("스토리지 한도"), *rich.blocks("`n1:/home` 사용량 9.5T: 경고 수준 9T 초과"),
                         *rich.blocks("내 현황: `usage storage`")]}  # fmt: skip
        m, applied = restyle.restyled(dm)
        self.assertEqual(applied, ["no step line"])
        self.assertEqual(m["text"], "`n1:/home` 사용량 9.5T: 경고 수준 9T 초과")
        self.assertEqual(m["blocks"], dm["blocks"][:2], "the step's own block is gone")
        io = "`/home` I/O 점유율: 71%\n- `n1` 잡 `101`: 14%\n점유율 계산 방법: [문서](https://docs.example.org/x)\n내 현황: `usage io`"
        m, applied = restyle.restyled(
            {"text": rich.plain(io), "blocks": [cards.title("공유 스토리지 I/O"), *rich.blocks(io)]}
        )
        self.assertEqual(applied, ["no step line"])
        self.assertEqual(rich.markdown(m["blocks"][1]), "`/home` I/O 점유율: 71%\n- `n1` 잡 `101`: 14%")
        self.assertNotIn("내 현황", m["text"])
        self.assertNotIn("점유율 계산 방법", m["text"])
        noted = {
            "text": "스토리지 사용량",
            "blocks": [cards.title("스토리지 사용량"), cards.note("내 현황: `usage storage`")],
        }
        self.assertEqual(
            restyle.restyled(noted)[0]["blocks"], noted["blocks"][:1], "small print that was the step alone"
        )
        facts = {"text": "내 현황 요약", "blocks": rich.blocks("내 현황 요약: 잡 3개")}
        self.assertEqual(restyle.restyled(facts)[1], [], "a line that only starts alike is a fact: it stays")

    def test_an_earlier_disk_card_gets_its_largest_users_from_its_thread(self):
        """An earlier message reads as today's, what today adds too. Each
        place's largest users go after its gauge, before who is past a level, from the
        thread's table of the same people; a second run adds nothing; without the table
        (no thread, or another place's) nothing is added."""
        from cluster_tools import disk_report

        card = [cards.status("disk", "2026-12-01"),
                *cards.part("m1:/home", "`bar` 1T free of 2T", cards.sub(disk_report.PAST_TITLE, "- bob: 12T, 한도(10T) 초과")),
                *cards.part("m2:/scratch", "`bar` 9T free of 9T")]  # fmt: skip
        table = slack.table(("사용자", "사용량", "하루", "경고", "한도"),
                            [(f"u_{i}", f"{20 - i}T", "0", "9T", "10T") for i in range(cards.TOP + 2)])  # fmt: skip
        page = {"text": f"{disk_report.TITLE} 자세히",
                "blocks": old_part(f"m1:/home {restyle.KOREAN['per_user']} ({cards.TOP + 2}명)", table)}  # fmt: skip
        ctx = in_status(thread=(page,))
        m, applied = restyle.restyled(
            {"text": f"{disk_report.TITLE} 2026-12-01: m1:/home 90%", "blocks": card}, ctx
        )
        self.assertIn("top users from the thread", applied)
        home = rich.read(m["blocks"]).split("m2:/scratch")[0]
        want = disk_report.top_group((f"u_{i}", f"{20 - i}T") for i in range(cards.TOP))
        self.assertIn(f"1T free of 2T\n\n{rich.read(rich.blocks(want))}\n\n{disk_report.PAST_TITLE}", home)
        self.assertNotIn(f"u_{cards.TOP}", home, "the first cards.TOP")
        self.assertNotIn(cards.TOP_TITLE, rich.read(m["blocks"]).split("m2:/scratch")[1], "no table, nothing")
        self.assertNotIn(
            "top users from the thread", restyle.restyled(m, ctx)[1], "a second run adds nothing"
        )
        self.assertNotIn(
            "top users from the thread",
            restyle.restyled({"text": "x", "blocks": card}, in_status())[1],
            "no thread",
        )

    def test_a_sites_storage_message_and_its_page_are_redrawn_once(self):
        """The page is one part, whose divider posting takes away: drawn again it is the same."""
        disks = [
            {"source": s, "mount": "/", "kind": "SSD", "size": 4e12, "used": used}
            for s, used in (("one", 1e12), ("two", 2e12))
        ]
        sources = site_usage.load([{"name": n, "url": f"http://{n}:9090"} for n in ("one", "two")], "c.json")
        drawn = site_usage.disk_message(1796000000, sources, disks, {("one", "/"): [("alice", 5e11)]})
        earlier = site_usage.disk_message(1796000000, sources[:1], disks[:1], {("one", "/"): [("bob", 1e11)]})
        ctx = in_status(disks=lambda at: drawn)
        card = {"text": "x", "blocks": earlier[0][1], "ts": "1796000000.000100"}
        page = {"text": "x", "blocks": rich.dividers(earlier[1][0][1]), "ts": "1796000001.000100"}
        for message, ctx_ in ((card, ctx), (page, ctx._replace(parent=card))):
            m, applied = restyle.restyled(message, ctx_)
            self.assertIn("a site's disks from Prometheus", applied)
            self.assertEqual(restyle.restyled(m, ctx_)[1], [], "a second run changes nothing")

    def test_every_earlier_gpu_message_gets_todays_gpu_hours_over_its_window(self):
        """The day message, a day's summary and a week each show "GPU 시간
        상위", drawn from Prometheus over the window its header names (the day, the day
        so far, the week ending when it was posted), in place of an earlier list; without
        Prometheus a message stays as it is; a second run changes nothing."""
        from datetime import datetime

        asked = []
        rows = [{"user": "alice", "held": 16.0, "idle": 4.0}, {"user": "bob", "held": 2.0, "idle": 0.0}]

        def hours(start, end):
            asked.append((start, end))
            return rows

        ctx = in_status(hours=hours)
        sample = {"t": 0, "alloc": 1, "total": 8, "util": 1.0, "pending": 0, "idle_jobs": [], "cancelled": []}
        _, summary = usage_report.day_summary("2026-11-30", [sample])
        old_list = cards.part("GPU 할당 시간 상위", "- alice: 16 GPU시간")
        earlier = [*summary[:2], *old_list, *summary[2:]]
        m, applied = restyle.restyled({"text": "x", "blocks": earlier}, ctx)
        self.assertIn("GPU-hours from Prometheus", applied)
        self.assertEqual(m["blocks"], usage_report.day_summary("2026-11-30", [sample], hours=rows)[1])
        self.assertEqual(asked[-1], usage_report.day_window("2026-11-30"), "the summary's day")
        self.assertEqual(restyle.restyled(m, ctx)[1], [], "a second run changes nothing")
        live = [cards.status("usage", "2026-11-30 10:00"), *summary[1:]]
        restyle.restyled({"text": "x", "blocks": live}, ctx)
        self.assertEqual(asked[-1], (usage_report.day_window("2026-11-30")[0],
                                     datetime(2026, 11, 30, 10, 0).timestamp()), "the day so far")  # fmt: skip
        _, week = usage_report.render_week(rows, 5, now=1796000000)
        week_old = [b for b in week if restyle._part_name(b) != cards.TOP_TITLE]
        restyle.restyled({"text": "x", "blocks": week_old, "ts": "1796000000.000100"}, ctx)
        self.assertEqual(asked[-1], usage_report.last_week(1796000000), "the days its title says")
        to_the_minute = [
            cards.status("weekly", usage_report.dates.period(1796000000 - 7 * 86400, 1796000000)),
            *week_old[1:],
        ]
        restyle.restyled({"text": "x", "blocks": to_the_minute, "ts": "1796000000.000100"}, ctx)
        self.assertEqual(asked[-1], (1796000000.0001 - 7 * 86400, 1796000000.0001),
                         "until 2026-12-26 the 7 x 24 hours to its post")  # fmt: skip
        no_prometheus = restyle.restyled({"text": "x", "blocks": earlier}, in_status())[0]
        self.assertIn(
            "GPU 할당 시간 상위", rich.read(no_prometheus["blocks"]), "no Prometheus: the list stays"
        )
        unchanged = restyle.restyled({"text": "x", "blocks": earlier}, in_status(hours=lambda s, e: None))[0]
        self.assertIn(
            "GPU 할당 시간 상위", rich.read(unchanged["blocks"]), "Prometheus silent: the list stays"
        )

    def test_a_sources_page_in_a_site_thread_gets_its_own_hours(self):
        """2026-12-22: a site's GPU messages (cluster_status_sources) keep a page a source
        in their thread; each shows today's parts of its own rows over the window of the
        message it replies to, so an earlier page's "-" QoS goes too. A page of a source
        the site no longer has, a reply to no GPU message and today's are left."""
        rows = [{"user": "alice", "gpu_type": "t", "qos": "high", "held": 16.0, "idle": 4.0, "source": "one"},
                {"user": "bob", "gpu_type": "t", "qos": "low", "held": 2.0, "idle": 0.0, "source": "two"}]  # fmt: skip
        asked = []

        def hours(start, end):
            asked.append((start, end))
            return rows

        sample = {"t": 0, "alloc": 1, "total": 8, "util": 1.0, "pending": 0, "idle_jobs": [], "cancelled": []}
        _, summary = usage_report.day_summary("2026-11-30", [sample])
        parent = {"ts": "1796000000.000100", "blocks": summary}
        ctx = in_status(hours=hours, sources=("one", "two"), parent=parent)
        _, today = usage_report.source_page("one", [rows[0]], None)
        dash = [{**rows[0], "qos": ""}]
        _, earlier = usage_report.source_page("one", dash, None)
        m, applied = restyle.restyled({"text": "x", "blocks": earlier}, ctx)
        self.assertIn("a source's GPU-hours from Prometheus", applied)
        self.assertEqual(m["blocks"], today)
        self.assertEqual(asked[-1], usage_report.day_window("2026-11-30"), "its message's day")
        self.assertEqual(restyle.restyled(m, ctx)[1], [], "a second run changes nothing")
        for other in (ctx._replace(sources=("two",)), ctx._replace(parent=None),
                      ctx._replace(parent={"ts": "1", "blocks": [cards.status("usage", f"{datetime.now():%Y-%m-%d} 06:00 기준")]})):  # fmt: skip
            self.assertNotIn(
                "a source's GPU-hours from Prometheus",
                restyle.restyled({"text": "x", "blocks": earlier}, other)[1],
            )

    def test_a_list_is_judged_by_what_it_says_not_its_title(self):
        """2026-12-03: an earlier rule renamed a day summary's list to "상위 사용자" while it
        still held the earlier figures, and the GPU-hours rule, seeing the title, left it.
        A list in that place is replaced whenever it differs from what today's code draws
        for the message's window; today's day message is left to its hourly run."""
        from datetime import datetime

        rows = [{"user": "alice", "held": 16.0, "idle": 4.0}]
        ctx = in_status(hours=lambda start, end: rows)
        sample = {"t": 0, "alloc": 1, "total": 8, "util": 1.0, "pending": 0, "idle_jobs": [], "cancelled": []}
        _, summary = usage_report.day_summary("2026-11-30", [sample])
        renamed = [*summary[:2], *cards.part(cards.TOP_TITLE, "- alice: 3h"), *summary[2:]]
        m, applied = restyle.restyled({"text": "x", "blocks": renamed}, ctx)
        self.assertIn("GPU-hours from Prometheus", applied)
        self.assertEqual(m["blocks"], usage_report.day_summary("2026-11-30", [sample], hours=rows)[1])
        self.assertEqual(restyle.restyled(m, ctx)[1], [], "a second run changes nothing")
        today = f"{datetime.now():%Y-%m-%d}"
        live = [cards.status("usage", f"{today} 06:00"), *renamed[1:]]
        applied = restyle.restyled({"text": "x", "blocks": live}, ctx)[1]
        self.assertNotIn("GPU-hours from Prometheus", applied, "today's: its own run")

    def test_the_first_line_says_the_cards_facts_whatever_it_said(self):
        """One form on every cluster (usage_report.first_line), whichever facts a card has:
        a cluster's and a site's messages began with other words for the same figures."""
        for facts, line in (
            ([("GPUs allocated", "4/12 (33%)", ""), ("Average GPU utilization", "50%", ""),
              (usage_report.IDLE_TITLE, "2", "warn"), (cards.TITLES["pending_jobs"], "1", "")],
             f"GPUs allocated 4/12 (33%), Average GPU utilization 50%, {usage_report.IDLE_TITLE} 2"),
            ([("GPUs allocated", "4/12 (33%)", ""), (usage_report.OUTSIDE_GPUS, "3", ""),
              ("Average GPU utilization", "50%", "")],
             f"GPUs allocated 4/12 (33%), {usage_report.OUTSIDE_GPUS} 3 outside Slurm, Average GPU utilization 50%"),
        ):  # fmt: skip
            blocks = [cards.status("usage", "2026-12-24 15:00"), cards.facts(facts)]
            old = {"text": "GPU usage 2026-12-24 15:00: 4/12 GPUs allocated (33%)", "blocks": blocks}
            m, _ = restyle.restyled(old, in_status())
            self.assertEqual(m["text"], f"Daily GPU usage 2026-12-24 15:00: {line}")
            self.assertEqual(restyle.restyled(m, in_status())[1], [], "once")

    def test_a_list_drawn_again_matches_slacks_stored_copy(self):
        """2026-12-03: after a real restyle the next dry run still listed the GPU-hours and
        the disk top rules: Slack stores blocks with its own block_id and splits rich text
        elements its way, and the rules compared JSON. Read back as Slack holds it, a
        restyled message changes no more."""

        def stored(blocks):
            """BLOCKS as Slack returns them: a block_id on each, a text element split in two."""
            out = []
            for i, b in enumerate(blocks):
                b = json.loads(json.dumps(b))
                b["block_id"] = f"B{i}"
                for s in b.get("elements") or []:
                    els = s.get("elements") or []
                    for j, e in enumerate(els):
                        if e.get("type") == "text" and len(e.get("text", "")) > 1 and not e.get("style"):
                            els[j : j + 1] = [{**e, "text": e["text"][:1]}, {**e, "text": e["text"][1:]}]
                            break
                out.append(b)
            return out

        rows = [{"user": "alice", "held": 16.0, "idle": 4.0}]
        ctx = in_status(hours=lambda start, end: rows)
        sample = {"t": 0, "alloc": 1, "total": 8, "util": 1.0, "pending": 0, "idle_jobs": [], "cancelled": []}
        _, summary = usage_report.day_summary("2026-11-30", [sample])
        m, applied = restyle.restyled({"text": "x", "blocks": summary}, ctx)
        self.assertIn("GPU-hours from Prometheus", applied)
        self.assertEqual(restyle.restyled({**m, "blocks": stored(m["blocks"])}, ctx)[1], [])
        page = {
            "text": "x",
            "blocks": [*cards.part("m1:/home 사용자별 사용량", "```\n사용자  사용량\nalice   3T\n```")],
        }
        card = {"text": "디스크 사용량 x", "blocks": [old_title("디스크 사용량", "2026-12-01"),
                                                  *cards.part("m1:/home", "`bar` 1T 남음")]}  # fmt: skip
        dctx = in_status(thread=(page,))
        d, applied = restyle.restyled(card, dctx)
        self.assertIn("top users from the thread", applied)
        self.assertEqual(restyle.restyled({**d, "blocks": stored(d["blocks"])}, dctx)[1], [])

    def test_the_places_come_from_prometheus_or_none_are_taken_out(self):
        said = []
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(restyle.context(said.append, rules_path=f"{d}/missing.json"), restyle.Context())
        self.assertTrue(said and "none is taken out" in said[0], said)

    def test_a_sites_gpu_messages_are_drawn_from_every_source(self):
        """A site's GPU-hours are of every source (cluster_status_sources), as its report
        reads them (usage_report.site_hours, its config): restyle draws them the same way,
        one query a window, and keeps the lists while a source does not answer or the
        report's config is not readable."""
        from types import SimpleNamespace

        from cluster_tools import site

        said, asked, missing = [], [], []
        rows = [{"user": "a", "gpu_type": "t", "qos": "high", "held": 1.0, "idle": 0.0, "source": "one"}]
        report = {"sources": [SimpleNamespace(name="one"), SimpleNamespace(name="two")]}

        def site_hours(cfg, start, end, failures, timeout=None):
            asked.append((cfg, start, end))
            failures += missing
            return rows

        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/u.json").write_text(
                json.dumps({"prometheus_url": "", "gpu_idle": {"idle_util_threshold": 5}})
            )
            with (
                mock.patch.object(site, "info", lambda: {"status_site": True}),
                mock.patch.object(usage_report, "load_config", lambda path: report),
                mock.patch.object(usage_report, "site_hours", site_hours),
            ):
                ctx = restyle.context(said.append, rules_path=f"{d}/u.json")
                self.assertEqual(ctx.sources, ("one", "two"))
                self.assertEqual((ctx.hours(0, 60), ctx.hours(0, 60)), (rows, rows))
                self.assertEqual(asked, [(report, 0, 60)], "one query a window")
                missing.append("two: timed out")
                self.assertIsNone(ctx.hours(0, 120), "a source silent: the lists stay")
            with mock.patch.object(site, "info", lambda: {"status_site": True}):
                with mock.patch.object(
                    usage_report, "load_config", mock.Mock(side_effect=OSError("no file"))
                ):
                    self.assertIsNone(restyle.context(said.append, rules_path=f"{d}/u.json").hours)
        self.assertTrue(any("not all known" in s for s in said), said)
        self.assertTrue(any("sources are not known" in s for s in said), said)

    def test_a_job_notice_title_loses_its_count(self):
        """No count in a title; how many jobs the bullets show
        (cluster_tools.job_notice.render)."""
        from cluster_tools import job_notice

        old = "**잡 알림** 3건\n- `1` 끝남\n- `2` 끝남\n- `3` 끝남"
        m, applied = restyled("잡 알림 3건", rich.blocks(old))
        self.assertIn("today's words", applied)
        self.assertEqual(
            rich.read(m["blocks"]),
            rich.read(rich.blocks(job_notice.render(["`1` 끝남", "`2` 끝남", "`3` 끝남"]))),
        )
        self.assertEqual(m["text"], "잡 알림")
        self.assertEqual(restyled(m["text"], m["blocks"])[1], [], "today's look: nothing more")

    def test_todays_look_is_left(self):
        part = rich.dividers(cards.part("master:/home", "`bar` 21T"))  # as posted
        self.assertEqual(restyled("x", part)[1], [])

    def test_the_pinned_list_of_open_alerts_keeps_its_marks(self):
        # 2026-12-24: each row starts with its mark and a bold name, as an earlier
        # section's head did, whose mark a rule takes away.
        channel = FakeChannel()
        group = {"labels": {"alertname": "PeerDown"}, "receiver": {"name": alert_notices.RECEIVER},
                 "alerts": [{"labels": {"alertname": "PeerDown"}, "startsAt": "2026-12-23T18:48:10.123Z"}]}  # fmt: skip
        card = alert_notices.open_card([group])
        slack.keep(channel, "CADMIN", alert_notices.OPEN_KEY, card, None, None, pin=True)
        [message] = channel.messages
        self.assertEqual(restyle.restyled(message)[1], [])
        self.assertTrue(restyle.restyled({**message, "metadata": None})[1], "the rule it is kept from")


class StatusTitles(unittest.TestCase):
    """Every status message is titled in one form, "<자원> 사용 현황"
    (a week's "주간 <자원> 사용 현황"), built in one place (cluster_tools.cards.status_title);
    an earlier title is renamed in place, once, and what finds a message by its title
    finds it under either."""

    # Each case of a status message (restyle_cases), by the report whose message it is.
    STATUS_CASES = {"status": "usage", "day": "usage", "day-empty": "usage", "weekly": "weekly",
                    "weekly-empty": "weekly", "disk": "disk"}  # fmt: skip

    def test_each_title_is_a_resource_and_the_status_word(self):
        self.assertEqual({r: cards.status_title(r) for r in cards.STATUS_MESSAGES},
                         {"usage": "Daily GPU usage", "weekly": "Weekly GPU usage", "monthly": "Monthly GPU usage",
                          "disk": "Daily storage usage"})  # fmt: skip
        for report in cards.STATUS_MESSAGES:
            self.assertTrue(cards.status_title(report).endswith(f" {cards.STATUS}"), report)
        self.assertLessEqual(set(cards.earlier_titles.STATUS), set(cards.STATUS_MESSAGES))

    def test_every_status_message_is_titled_by_cards(self):
        """Each status message today's code posts has the header cards.status builds and a
        fallback (and, the disk report's, each thread page) that starts with its title;
        no other message carries the report's mark, so none is titled by hand."""
        from cluster_tools import site

        with mock.patch.object(site, "info", lambda path=None: {}), \
                mock.patch.object(usage_report, "load", usage_report.load):  # fmt: skip
            pkg = restyle_cases.Package("cluster_tools")
            out = {case: restyle_cases.posted(case, pkg) for case in restyle_cases.CASES}
        for case, messages in out.items():
            report = self.STATUS_CASES.get(case)
            for m in messages:
                heads = [b["text"]["text"] for b in m["blocks"] if b["type"] == "header"]
                with self.subTest(case=case, text=m["text"][:40]):
                    if report is None:
                        self.assertFalse(
                            any(h.startswith(emoji.REPORT) for h in heads), "not a status message"
                        )
                        continue
                    title = cards.status_title(report)
                    self.assertTrue(m["text"].startswith(f"{title} "), m["text"])
                    if not m.get("thread"):
                        self.assertEqual(len(heads), 1)
                        when = heads[0].removeprefix(f"{emoji.REPORT} {title}  ")
                        self.assertEqual(cards.status(report, when)["text"]["text"], heads[0])

    def test_the_source_writes_a_status_title_nowhere_but_cards(self):
        """No module but cards writes a status title (today's or an earlier one, as a
        string of its own or before a space) or the report's mark in a header: a title
        written by hand elsewhere fails here; an amount ("스토리지 사용량: ...") is no title."""
        words = [*(t for r in cards.STATUS_MESSAGES for t in cards.status_titles(r))]
        written = re.compile("[\"'](?:" + "|".join(map(re.escape, words)) + ")[\"' ]")
        from repo_scan import tracked

        for path in tracked("roles/*/files/*.py"):
            if path.name in ("cards.py", "earlier_titles.py", "status_english.py"):
                continue
            text = path.read_text()
            with self.subTest(path.relative_to(ROOT).as_posix()):
                self.assertIsNone(written.search(text))
                self.assertNotRegex(text, r"header\([^)]*emoji\.REPORT")

    def test_an_earlier_title_is_renamed_once_wherever_a_title_stands(self):
        """The header (the report's mark first, or the character the code wrote before
        2026-11-27), the fallback and a thread page; never inside today's, and a word
        that only starts alike (an amount) stays."""
        for old, new, report in (("주간 GPU 사용", "Weekly GPU usage", "weekly"),
                                 ("디스크 사용량", "Daily storage usage", "disk"),
                                 ("디스크 사용 현황", "Daily storage usage", "disk"),
                                 ("일간 GPU 사용", "Daily GPU usage", "usage")):  # fmt: skip
            for head in (f"{emoji.REPORT} {old}  01-01", f"\U0001f4ca {old}  01-01", f"{old} 01-01"):
                msg = {"text": f"{old} 01-01: x", "blocks": [rich.header(head), *rich.blocks("본문")]}
                m, applied = restyle.restyled(msg, in_status())
                with self.subTest(head=head):
                    self.assertIn("today's words", applied)
                    self.assertEqual(m["text"], f"{new} 01-01: x")
                    self.assertEqual(m["blocks"][0]["text"]["text"], head.replace(old, new))
                    self.assertEqual(restyle.restyled(m, in_status())[1], [], "once")
            page, _ = restyle.restyled(
                {"text": f"{old} 자세히 (1/2)", "blocks": rich.blocks("x")}, in_status()
            )
            self.assertEqual(page["text"], f"{new} details (1/2)")
            self.assertIn(new, cards.status_titles(report))
        for kept in (
            "스토리지 사용량: 파일을 만든 사람 기준.",
            "`/home` 스토리지 사용량 3T",
            "스토리지 사용량",
        ):
            self.assertEqual(restyle.restyled({"text": kept, "blocks": rich.blocks(kept)})[1], [], kept)

    def test_the_space_people_use_is_storage_in_every_earlier_message(self):
        old = "디스크 한도\n`/home` 디스크 사용량 3T, `usage disk`"
        m, _ = restyle.restyled({"text": old, "blocks": rich.blocks(old)})
        self.assertEqual(m["text"], "스토리지 한도\n`/home` 스토리지 사용량 3T, `usage storage`")

    def test_what_finds_a_status_message_by_its_title_finds_both(self):
        """The GPU-hours rule's window, the disk card's places and top users read the title
        after today's words renamed it: an earlier weekly gets its week, an earlier disk
        card its thread's people."""

        rows = [{"user": "alice", "gpu_type": "t1", "qos": "low", "held": 16.0, "idle": 4.0}]
        asked = []
        ctx = in_status(hours=lambda start, end: asked.append((start, end)) or rows)
        _, week = usage_report.render_week(rows, 5, now=1796000000)
        self.assertEqual([b["type"] for b in week],
                         ["header", "section", "divider", "rich_text", "divider", "rich_text"])  # fmt: skip
        old_week = [old_title("주간 GPU 사용", week[0]["text"]["text"].split("  ", 1)[1]), week[1], week[-1]]
        m, applied = restyle.restyled(
            {"text": "주간 GPU 사용 x", "blocks": old_week, "ts": "1796000000.0"}, ctx
        )
        self.assertIn("GPU-hours from Prometheus", applied)
        self.assertEqual(asked[-1], usage_report.last_week(1796000000))
        self.assertEqual(m["blocks"], week)
        table = slack.table(("사용자", "사용량"), [("bob", "2T")])
        page = {
            "text": "디스크 사용량 자세히",
            "blocks": old_part("m1:/home 사용자별 사용량", table),
        }
        card = {"text": "디스크 사용량 2026-12-01: m1:/home 90%",
                "blocks": [old_title("디스크 사용량", "2026-12-01"), *cards.part("m1:/home", "`bar` 1T 남음")]}  # fmt: skip
        m, applied = restyle.restyled(card, in_status(thread=(page,), hidden=("m9:/",)))
        self.assertIn("top users from the thread", applied)
        self.assertEqual(m["blocks"][0], cards.status("disk", "2026-12-01"))


class EnglishWithoutFigures(unittest.TestCase):
    """2026-12-24: a table is drawn again only from every server's figures, and with two
    servers off a site's earlier tables would have stayed Korean. The words change alone,
    and again nothing is left to say once they have."""

    HANGUL = re.compile("[가-힣]")

    def english(self, blocks, text="", **known):
        m, _ = restyled(text, blocks, ctx=in_status(**known))
        said = m["text"] + "\n" + rich.read(m["blocks"])
        self.assertIsNone(self.HANGUL.search(said), said)
        self.assertEqual(restyled(m["text"], m["blocks"], ctx=in_status(**known))[1], [], said)
        return said

    def test_a_table_of_mounts(self):
        table = "서버  마운트  종류  사용량  크기   사용률\ns1    /       SSD   1.15T   1.76T  65%"
        said = self.english(
            rich.blocks(f"**서버별 마운트별 사용량**\n```\n{table}\n```"), "서버별 마운트별 사용량 2026-12-23"
        )
        self.assertRegex(said, r"Server +Mount +Type +Used +Size +Use%")
        self.assertIn("Usage by server and mount", said)
        # Once every server answers it is found by its new name too, and drawn again.
        parent = {"ts": "1797984122.4", "text": "", "blocks": [old_title("스토리지 사용 현황", "2026-12-23")]}
        drawn = ("", []), [("s1", rich.blocks("**Usage by user: s1**\nnew"))]
        for blocks in (
            rich.blocks(f"**서버별 마운트별 사용량**\n```\n{table}\n```"),
            rich.blocks("**Usage by server and mount**\nx"),
        ):
            m, _ = restyled("", blocks, ctx=in_status(parent=parent, disks=lambda at: drawn))
            self.assertIn("Usage by user: s1", rich.read(m["blocks"]))

    def test_the_largest_users_and_the_hours_by_type(self):
        self.assertRegex(
            self.english(rich.blocks("```\n/      사용량  /disk  사용량\nuser1  236G    user2  2.16T\n```")),
            r"/ +Used +/disk +Used",
        )
        said = self.english(rich.blocks(
            "**GPU 종류별 QoS별 사용량**\n```\nGPU 종류  QoS            GPU 시간  유휴\nt1        outside_slurm  91시간    14%\n```"))  # fmt: skip
        self.assertRegex(said, r"GPU +QoS +Hours +Idle\nt1 +unmanaged +91h +14%")

    def test_a_maintenance_windows_lines(self):
        """As cluster_tools.maintenance_window writes them now, whatever the window's name."""
        a, b = (maintenance_window.when(f"2026-12-09T{at}") for at in ("02:00", "10:00"))
        for old, new in (
            ("점검 시작: 2026-12-09(수) 02:00, 종료 예정 10:00",
             maintenance_window.line_start("Maintenance", a, b)),
            ("GPU 노드 점검 종료: 2026-12-09(수) 02:00, 클러스터 사용 가능",
             maintenance_window.line_end("GPU node maintenance", a)),
            ("`/disk` 점검 연장: 종료 예정 2026-12-09(수) 10:00",
             maintenance_window.line_extended("`/disk` maintenance", b)),
            ("점검 연장: 종료 시각 미정", maintenance_window.line_held("Maintenance")),
            ("점검 취소: 진행하지 않음, 클러스터 사용 가능", maintenance_window.line_called_off("Maintenance")),
        ):  # fmt: skip
            with self.subTest(old):
                self.assertEqual(self.english(rich.blocks(old), old), f"{new}\n{new}")

    def test_a_bmcs_dates_in_an_alert(self):
        old = "BMC event log: 01 2026년 12월 10일 15시 18분 44초 KST Unknown #0xff, Asserted"
        m, applied = restyled(old, rich.blocks(old))
        new = "BMC event log: 01 2026-12-10 15:18:44 KST Unknown #0xff, Asserted"
        self.assertEqual(m["text"], new)
        self.assertTrue(applied)
        alert = {"id": 1, "color": "daa038", "text": old, "title_link": "https://example.org/"}
        m, applied = restyle.restyled({"text": "", "blocks": [], "attachments": [alert]})
        self.assertEqual((m["attachments"], bool(applied)), ([{**alert, "text": new}], True))
        self.assertEqual(restyle.restyled(m)[1], [])

    def test_the_use_outside_slurm_by_each_of_its_names(self):
        said = self.english(
            [{"type": "section", "fields": [{"type": "mrkdwn", "text": "*Slurm 잡 밖 GPU 시간*\n422시간 (6%)"}]}],
            "GPU 사용 현황 2026-12-20: GPU 할당 601시간, GPU 유휴 57시간 (9%), Slurm 잡 밖 GPU 시간 422시간 (6%)")  # fmt: skip
        self.assertIn(f"{usage_report.OUTSIDE_HOURS} 422h outside Slurm (6% idle)", said)
        said = self.english(
            rich.blocks("- user1: GPU 71시간 (유휴 16%)\n  - t1 outside\\_slurm: 71시간 (유휴 16%)")
        )
        self.assertIn("t1 unmanaged: 71h (16% idle)", said)

    def test_a_table_whose_columns_no_longer_line_up(self):
        table = (
            "프로젝트     위치          사용량  하루  경고  한도\nshared-data  /home  4K      0     18T   20T"
        )
        said = self.english(rich.blocks(f"```\n{table}\n```"))
        self.assertRegex(
            said, r"Project +Location +Used +1 day +Warn +Limit\nshared-data +/home +4K +0 +18T +20T"
        )

    def test_files_past_a_level_the_earlier_rule_and_a_moment_in_brackets(self):
        said = self.english(
            rich.blocks(
                "- user1: 파일 47,703,954개 (경고 수준 파일 45,000,000개 초과, 한도 파일 50,000,000개)"
            )
        )
        self.assertIn(
            "47,703,954 files (over the warning level 45,000,000 files, limit 50,000,000 files)", said
        )
        said = self.english(rich.blocks("_기준: 모든 GPU 사용률 0%, 2시간 넘게 지속_"))
        self.assertIn("Rule: every allocated GPU at 0% for over 2 h", said)
        self.assertIn("(20:00)", self.english(rich.blocks("x"), "GPU 사용 현황 자세히 (20:00 기준)"))


class AdminTitles(unittest.TestCase):
    """Every administrators' day log is titled by one builder
    (cluster_tools.cards.day_log: its name and day the header, how many the first line),
    each log its own name; a title of theirs is a name, its count the line below
    (cards.counted). An earlier message is brought to that look in place, once."""

    def test_each_day_log_has_a_name_of_its_own_and_no_count(self):
        names = [name for name, _, _ in cards.DAY_LOGS.values()]
        self.assertEqual(len(set(names)), len(names), "one name per log")
        self.assertNotEqual(cards.DAY_LOGS["data-log"][0], cards.DAY_LOGS["data-would-log"][0])
        self.assertEqual(set(cards.EARLIER_DAY_LOGS), set(cards.DAY_LOGS))
        for key, (name, _, _) in cards.DAY_LOGS.items():
            text, blocks = cards.day_log(key, "2026-12-07", 3)
            with self.subTest(key):
                self.assertEqual(blocks[0], cards.title(name, "2026-12-07"))
                self.assertEqual(rich.read(blocks[1:]).split(",")[0].split()[0], "3")
                self.assertTrue(text.startswith(f"{name} 2026-12-07: 3 "), text)
        self.assertIn("1 notice,", cards.day_log("dm-log", "2026-12-07", 1)[0])
        with self.assertRaises(ValueError):
            cards.title("New bans: 3")

    def test_an_earlier_day_log_takes_todays_look_once_and_nothing_else_does(self):
        earlier = {
            "dm-log": "DM log 2026-12-06: 3 sent to people (each in the thread)",
            "delete-log": "Deleted bot messages 2026-12-06: 1 (each in the thread)",
            "data-log": "Data log 2026-12-06: 2 shared entries removed (each in the thread)",
            "data-would-log": "Data log 2026-12-06: 1 shared entry the cleanup would remove "
            "(report: nothing removed; each in the thread)",
        }
        for key, text in earlier.items():
            with self.subTest(key):
                m, applied = restyled(text, rich.blocks(text))
                self.assertIn("a day log titled by its name", applied)
                n = int(re.search(r": (\d+) ", text)[1])
                self.assertEqual((m["text"], m["blocks"]), cards.day_log(key, "2026-12-06", n))
                self.assertEqual(restyle.restyled(m)[1], [], "once")
        # The notices' log under its name until 2026-12-13, a header above its count.
        m, _ = restyled("DM log 2026-12-12: 3 DMs sent, each in the thread",
                        [cards.title("DM log", "2026-12-12"), *rich.blocks("3 DMs sent, each in the thread")])  # fmt: skip
        self.assertEqual((m["text"], m["blocks"]), cards.day_log("dm-log", "2026-12-12", 3))
        self.assertEqual(restyle.restyled(m)[1], [], "once")
        for kept in (
            "DM log 2026-12-06: something else",
            "Data log",
            "Removed /data/x: no file read in 90 days",
        ):
            self.assertEqual(restyled(kept, rich.blocks(kept))[1], [], kept)

    def test_a_count_in_a_title_moves_below_it_once(self):
        from cluster_bot import bans_blocks

        for old, name, line in (("Banned addresses: 3", bans_blocks.LIST_TITLE, "3 addresses"),
                                ("Banned addresses: unread", bans_blocks.LIST_TITLE, "Unread"),
                                ("Idle GPU use 2 weeks running", usage_report.REPEATERS_TITLE, "2 weeks running")):  # fmt: skip
            with self.subTest(old):
                m, applied = restyled("x", [rich.header(old), *rich.blocks("body")])
                self.assertEqual(applied, ["a count below its title"])
                self.assertEqual(m["blocks"], [cards.title(name), *rich.blocks(line), *rich.blocks("body")])
                self.assertEqual(restyle.restyled(m)[1], [], "once")
        today = [cards.title(bans_blocks.LIST_TITLE), *rich.blocks("3 addresses")]
        self.assertEqual(restyled("x", today)[1], [], "today's header stays")
        m, _ = restyled("New bans: 2", rich.blocks("**New bans: 2**\n- a\n- b"))
        self.assertEqual(rich.markdown(m["blocks"][0]), "**New bans**\n2 addresses\n- a\n- b")

    def test_the_source_writes_a_day_log_title_nowhere_but_cards(self):
        """No module but cards writes a day log's name, today's or an earlier one's start,
        as a string of its own or before a space or a placeholder; restyle quotes the
        earlier looks it rewrites."""
        from repo_scan import tracked

        words = [n for n, _, _ in cards.DAY_LOGS.values()] + ["Deleted bot messages", "Data log"]
        written = re.compile("[\"'](?:" + "|".join(map(re.escape, words)) + ")[\"' {]")
        for path in tracked("roles/*/files/*.py"):
            if path.name in ("cards.py", "restyle.py"):
                continue
            with self.subTest(path.relative_to(ROOT).as_posix()):
                self.assertIsNone(written.search(path.read_text()))


class LaterClocks(unittest.TestCase):
    """A time to come on another day than the message's says its date
    (cluster_tools.dates.moment); an earlier message that wrote such a clock alone takes
    the date from its own moment (ts), once; a clock later the same day stays."""

    def test_a_clock_before_the_messages_moment_is_the_next_days(self):
        late = f"{datetime(2026, 12, 7, 23, 0).timestamp()}"
        cases = (
            (
                "  - 자동 취소 예정: 01:00 (유휴 지속 시)",
                "  - 자동 취소 예정: 2026-12-08 01:00 (유휴 지속 시)",
            ),
            ("자동 취소: 누적 30분 (지속 시 00:30)", "자동 취소: 누적 30분 (지속 시 2026-12-08 00:30)"),
            ("`n1` 새 SSH 접속 차단: 00:10까지", "`n1` 새 SSH 접속 차단: 2026-12-08 00:10까지"),
            ("login1: 00:10까지 새 접속 거부", "login1: 2026-12-08 00:10까지 새 접속 거부"),
            (
                slack.FOLD_TEXT["en"].format(n=20, until="00:00"),
                slack.FOLD_TEXT["en"].format(n=20, until="2026-12-08 00:00"),
            ),
            (
                "점검 시작: 2026-12-07(월) 23:00, 종료 예정 03:00",
                "점검 시작: 2026-12-07(월) 23:00, 종료 예정 2026-12-08(화) 03:00",
            ),
        )
        for old, new in cases:
            with self.subTest(old):
                m, applied = restyle.restyled({"text": old, "blocks": rich.blocks(old), "ts": late})
                self.assertIn("a time to come on its day", applied)
                self.assertEqual(
                    (m["text"], rich.markdown(m["blocks"][0])), (new, new.replace("`n1`", "`n1`"))
                )
                self.assertEqual(restyle.restyled(m)[1], [], "once")
        for kept, ts in (
            ("  - 자동 취소 예정: 23:30 (유휴 지속 시)", late),
            ("  - 자동 취소 예정: 01:00 (유휴 지속 시)", None),
        ):
            with self.subTest(kept=kept, ts=ts):
                self.assertEqual(
                    restyle.restyled({"text": kept, "blocks": rich.blocks(kept), "ts": ts})[1], []
                )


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
        """Thread replies in an earlier look stood; a look is no record,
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

    def test_explain_says_what_it_saw_of_each_message_and_changes_nothing(self):
        """--explain (with --dry-run): a line per bot message, its header, parts, thread and
        context, with the rules that applied; the read of a real channel when a rule that
        needs the cluster's state did not apply (2026-12-03)."""
        from cluster_tools import disk_report

        card = self.ch.add(f"{disk_report.TITLE} 2026-12-01: m1:/ 1%", "#status",
                           blocks=rich.dividers(cards.part("m1:/", "a")),
                           metadata=slack.marked("disk-day 2026-12-01"))  # fmt: skip
        restyle.restyle(self.ch, {"status": "#status"}, self.said.append, self.deletes, dry_run=True,
                        pause=lambda s: None, ctx=restyle.Context(hidden=("m1:/",)), explain=True)  # fmt: skip
        [line] = [s for s in self.said if " saw " in s]
        self.assertIn(f"saw {card}: header '', text '{disk_report.TITLE} 2026-12-01: m1:/ 1%'", line)
        self.assertIn("parts ['m1:/']", line)
        self.assertIn("hidden ['m1:/'], shared [], hours no; rules ['places not shown']", line)
        self.assertEqual(self.ch.did("update", "chat.delete"), [], "it reads only")

    def test_a_page_left_with_no_block_goes_logged(self):
        """A thread's page that held only a place the disk report no longer shows is
        deleted, the delete logged first; the card stays, without it."""
        from cluster_tools import disk_report

        card = self.ch.add(f"{disk_report.TITLE} 2026-12-01: m1:/ 1%", "#status",
                           blocks=[*cards.part("m1:/", "a"), *cards.part("m1:/home", "b")],
                           metadata=slack.marked("disk-day 2026-12-01"))  # fmt: skip
        page = self.ch.add(f"{disk_report.TITLE} 자세히 (1/2)", "#status", thread_ts=card,
                           blocks=old_part("m1:/ 사용자별 사용량 (1명)", "x"),
                           metadata=slack.marked("disk-day 2026-12-01", 1))  # fmt: skip
        n = restyle.restyle(self.ch, {"status": "#status"}, self.said.append, self.deletes, dry_run=False,
                            pause=lambda s: None, ctx=restyle.Context(hidden=("m1:/",)))  # fmt: skip
        self.assertEqual(n, 2)
        self.assertEqual(self.ch.thread(card), [], "the emptied page deleted")
        self.assertEqual(rich.read(self.ch.at(card)["blocks"]), "m1:/home\nb")
        log = [m for m in self.ch.messages if m["channel"] == "CADMIN" and m["ts"] != m["thread_ts"]]
        self.assertIn("deleted 1 replies left with no block in <#CSTATUS>", log[0]["text"])
        self.assertIn(page, json.dumps(log))
        self.assertTrue(
            any(f"deleted #status {page} (an {restyle.EMPTIED}" in line for line in self.said), self.said
        )

    def test_each_message_reads_its_own_thread(self):
        """restyle gives each message the replies under it: a disk card's own page names
        its people; another card's thread is not its."""
        from cluster_tools import disk_report

        def card(date, users):
            ts = self.ch.add(f"{disk_report.TITLE} {date}: m1:/home 1%", "#status",
                             blocks=[cards.status("disk", date), *cards.part("m1:/home", "g")],
                             metadata=slack.marked(f"disk-day {date}"))  # fmt: skip
            table = slack.table(
                ("사용자", "사용량", "하루", "경고", "한도"), [(u, "1T", "0", "-", "-") for u in users]
            )
            self.ch.add(f"{disk_report.TITLE} 자세히", "#status", thread_ts=ts,
                        blocks=old_part(f"m1:/home {restyle.KOREAN['per_user']} (1명)", table),
                        metadata=slack.marked(f"disk-day {date}", 1))  # fmt: skip
            return ts

        one, two = card("2026-11-30", ["alice"]), card("2026-12-01", ["bob"])
        self.run_restyle(dry_run=False)
        self.assertIn("alice    1T", rich.read(self.ch.at(one)["blocks"]))
        self.assertNotIn("bob", rich.read(self.ch.at(one)["blocks"]))
        self.assertIn("bob     1T", rich.read(self.ch.at(two)["blocks"]))
        self.assertEqual(self.run_restyle(dry_run=False), 0, "nothing left the second time")

    def test_the_copies_of_an_earlier_look_go_logged(self):
        """The first restyle (2026-11-30) kept each earlier look in the thread: a copy of
        a message that stands, deleted, the delete logged first."""
        card = self.ch.add(
            "x",
            "#status",
            blocks=rich.dividers(cards.part("a", "b")),
            metadata=slack.marked("disk-day 2026-11-30"),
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
