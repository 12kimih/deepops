"""The owner's restyle of the bot's earlier messages to today's look, after a dry run:

    python -m cluster_bot.restyle CONFIG --dry-run   what it would change, by kind, and each
    python -m cluster_bot.restyle CONFIG             the same, and the edits made

A message keeps the look and the words of the code that posted it. RULES bring the bot's
earlier messages to today's, each a dated change of the code's own output: the marks
(EARLIER_MARKS: the small diamond, triangle and heavy check of 2026-11-28 to 2026-11-30,
alerts' attachments too), the sections (a divider before each part, a blank line before
each group within one: cluster_tools.cards), and the words (WORDING: each earlier phrase
the code wrote and what it writes now) and the parts (DROPPED: each part the code no
longer writes, gone from the earlier messages too). The words are rewritten in the Markdown the
message was written in (cluster_tools.rich.markdown, the inverse of rich.blocks), so a
phrase is found whole whatever styles split it; a table whose header changed is drawn
again (TABLE_HEADERS), and a fact the code now says in another block moves there (the
day message's time, a limit's start, the fold's hour). A later change of the code's words
or look adds its rule here, so no message is left behind: every renderer that posts in a
channel has its earlier outputs as fixtures (tests/cluster-bot/restyle_fixtures.py), each
of which, restyled, must be today's.

Each run reads the channels the bot posts in (slack_channels): every message there and
every reply in every thread, the threads of a deleted message too, and edits each of the
bot's that a rule changes, in place (KINDS: a message, a page of what it keeps up to date,
a record). A look is no record: a rule changes how a message reads, and a part the owner
had the code stop writing goes from every message (an earlier message
reads as today's, whole), so
a record (an hour of the GPU day message, an alert's first notice, an earlier version, a
log's entry) takes today's look too, with its facts and its mark, and no copy of the
earlier look is kept (the thread shows the facts once, in today's
look). The copies of an earlier look that the first restyle put in threads (COPY: each
copied a message that stands, every fact in it) are deleted, the delete logged. A
message another app or an incoming webhook posted is not the bot's to edit: it is counted
by poster, never tried; an admin deletes it in the Slack client (cluster_bot.tidy).
"""

import argparse
import functools
import json
import re
import sys
import time
from collections import Counter, namedtuple
from datetime import datetime, timedelta
from pathlib import Path

from cluster_tools import cards, dates, emoji, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    FOLD_TEXT,
    Error,
    Slack,
    channel_id,
    delete,
    history,
    is_own,
    is_page,
    kept_about,
    key_of,
    own,
    pages,
    recorded,
    replies,
    shows_alike,
    table,
)
from cluster_tools import (
    alert_notices,
    disk_report,
    earlier_titles,
    io_report,
    rules,
    usage_report,
)  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.render import span, width  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.vocab import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    IO_OVER,
    IO_SHARE,
)
from cluster_tools.disk_report import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    CLEANUP_COLUMNS,
    OTHERS_TITLE,
)
from cluster_tools.disk_report import (
    TITLE as DISK_TITLE,
)  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.usage_report import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    DAY_TITLE,
    IDLE_JOB,
)

from . import bans_blocks, remove, scopes, status_english
from . import blocks as shared
from .sender import tells

KOREAN = status_english.TITLES  # the lists' names the rules of before 2026-12-24 write

# A rule's APPLY takes the message, or with CONTEXTUAL the message and the Context too.
Rule = namedtuple("Rule", "name since apply contextual", defaults=(False,))
# What some rules need beyond the message: HIDDEN, the places ("host:/filesystem") the
# disk report no longer shows (disk_report.shown), read once a run (context()); THREAD,
# the replies under the message itself, oldest first (restyle() gives each message its own).
# HOURS, (start, end) -> collect_hours rows of that window (usage_report), or None
# without Prometheus: the GPU status messages' top list is drawn from it; a site's
# (cluster_status_sources), every source's rows, each with its source. PARENT, a reply's
# message; SOURCES, a site's source names, whose pages its GPU messages' threads hold;
# DISKS, a time -> (card, thread) of a site's storage message as of then
# (usage_report.site_disks), or None without every source. STATUS, whether the message
# stands in the status channel, whose language is not the other places people read.
Context = namedtuple(
    "Context",
    "hidden thread hours shared parent sources disks status",
    defaults=((), (), None, (), None, (), None, False),
)

# The marks a message may carry, by the name Slack gives an emoji: the earlier ones and
# today's for each (cluster_tools.emoji).
EARLIER_MARKS = {
    "small_orange_diamond": emoji.STATE["warn"].strip(":"),
    "small_red_triangle": emoji.STATE["act"].strip(":"),
    "heavy_check_mark": emoji.ALERT["resolved"].strip(":"),
}
MARKS = frozenset(m.strip(":") for m in emoji.STATE.values() if m) | frozenset(EARLIER_MARKS)
_NAMES = "|".join(sorted(map(re.escape, MARKS)))
_MARK_LINE = re.compile(rf"(?m)^:(?:{_NAMES}): (?=\S)")
_EARLIER = re.compile(r":(" + "|".join(sorted(map(re.escape, EARLIER_MARKS))) + r"):")
# A section's or a group's name, alone on its line (cluster_tools.cards part and sub).
_HEAD = re.compile(r"^\*\*[^*\n]+\*\*(?: \([^\n]*\))?$")


def _status_titles():
    """[(pattern, replacement)] taking each status message's earlier title to the last
    Korean one (status_english.STATUS, one form, "<자원> 사용 현황"): where a title
    stands, first in a header, a fallback or a thread page's text, after the report's
    mark (an emoji's name, or the character as the code wrote it before 2026-11-27) or
    bold, and never inside today's (an earlier title may begin today's)."""
    out = []
    for report in cards.STATUS_MESSAGES:
        now, *earlier = earlier_titles.KOREAN[report]
        for old in earlier:
            rest = now[len(old) :] if now.startswith(old) else ""
            out.append(
                (
                    rf"^((?:\*\*)?(?:(?::[a-z_]+:|[^\w\s*]+) )?){re.escape(old)}(?= )"
                    + (f"(?!{re.escape(rest)})" if rest else ""),
                    rf"\g<1>{now}",
                )
            )
    return out


# What an answer to a request says before why it was refused or failed (cluster_bot.requests).
REFUSED = r"(?<=요청 불가: |처리 실패: )"

# Each earlier phrase the code wrote and what it writes now (noun
# phrases), as patterns on the Markdown of a message, in order.

# A ban as a record's line said it until 2026-12-26.
_BAN = r"- `([^`\n]+)` on (\S+) \(([^)\s]+)\) since (\d{4}-\d\d-\d\d [\d:]+)"


def _ban_table(m):
    """A record's lines of bans as today's table (bans_blocks.table_of)."""
    names = ("ip", "host", "jail", "since")
    return bans_blocks.table_of([dict(zip(names, found)) for found in re.findall(_BAN, m[0])])


WORDING = (
    *_status_titles(),
    # A BMC's event log as ipmitool wrote it on a host whose locale was Korean (until
    # 2026-12-24, cluster_tools.proc.LOCALE).
    (r"(\d{4})년 (\d\d)월 (\d\d)일 (\d\d)시 (\d\d)분 (\d\d)초", r"\1-\2-\3 \4:\5:\6"),
    # The disk card's advice of 2026-11-28 and 29, gone 2026-11-29 (owner: a card states
    # facts), before the phrases it ran into.
    (r"경고 수준을 넘으면 알려 드리기만 하고, 한도에 닿으면 바로 쓰기가 막힙니다\. ?", ""),
    (r"여유 공간이 부족한 곳은 가장 많이 쓰시는 분들께 DM으로 부탁드립니다\. ?", ""),
    (r"\*\*여유 공간 부족\*\* \((\d+)% 사용, 가장 많이 쓰는 분\)", r"**여유 공간 부족 (\1% 사용, 사용량 상위)**"),
    (r"가장 많이 쓰는 분", KOREAN["top_users"]),
    (r"한도\(([^()]*)\)에 닿았습니다", r"한도(\1) 도달"),
    (r"한도\(([^()]*)\)를 넘었습니다", r"한도(\1) 초과"),
    (r"경고 수준\(([^()]*)\)을 넘었습니다", r"경고 수준(\1) 초과"),
    (r"([^\n]*?)의 한도는 (\d{4}-\d{2}-\d{2})부터 적용됩니다\.", r"한도 적용 시작: \2 (\1)."),
    (r"최근 보고가 없어 예전 수치입니다: ", "예전 수치 (최근 보고 없음): "),
    (r"내 사용량은 (`[^`]+`)로 보실 수 있습니다\.", r"내 현황: \1"),
    (r"(`[^`]+`)로 내 현황을 보실 수 있습니다\.", r"내 현황: \1"),
    (r"(`[^`]+`)로 정리될 파일을 보실 수 있습니다\.", r"정리 예정 파일: \1"),
    (r" ?(?:사용자별|사람별) 사용량과 (?:정리 후보 폴더|정리하면 좋을 폴더)는 (?:이 메시지의 )?스레드에 있습니다\.",
     "\n사용자별 사용량, 정리 후보 폴더: 스레드."),
    (r"(\d\d:\d\d) 기준, 매시간 갱신됩니다\. 시간별 기록은 스레드에 있습니다\.", r"\1 기준, 매시간 갱신. 시간별 기록: 스레드."),
    (r"스레드의 시간별 기록 (\d+)건에서 셌습니다 \(1건 = 1시간\)\.", r"집계: 스레드의 시간별 기록 \1건 (1건 = 1시간)."),
    (r"이날의 기록이 없습니다\.", "기록 없음"),
    (r"GPU 유휴 시간: 잡이 할당받은 GPU의 사용률이 (.+?)였던 시간입니다 \(1분 단위로 셉니다\)\. 상위 (\d+)명까지, 1 GPU시간 이상인 분만 보입니다\.",
     r"GPU 유휴 시간: 할당 GPU 사용률 \1인 시간 (1분 단위 집계). 상위 \2명, 1 GPU시간 이상만 표시."),
    (r"GPU 잡이 없었습니다\.", "GPU 잡 없음"),
    (r"GPU 유휴 시간이 없었습니다\.", "GPU 유휴 시간 없음"),
    (r"모든 GPU의 사용률이 (.+?)로 (\S+)시간 넘게 이어진 잡", r"기준: 모든 GPU 사용률 \1, \2시간 넘게 지속"),
    (r"떠난 분의 계정입니다\.", "떠난 분의 계정"),
    (r"(\d+)일 넘게 쓰지 않은 폴더", r"\1일 넘게 미사용 폴더"),
    # 2026-11-30, later: clauses as nouns, 글 as 메시지 (owner).
    (r"최근 한 시간 동안 메시지가 (\d+)개를 넘어, (\S+)까지 올라오는 메시지는 이 스레드에 모읍니다\.",
     r"최근 1시간 메시지 \1개 초과: \2까지의 메시지는 이 스레드에."),
    (r"나머지 (\d+)건은 스레드에 있습니다\.", r"나머지 \1건: 스레드"),
    (r"GPU 유휴 (\S+)시간 넘은 잡", r"GPU 유휴 \1시간 초과 잡"),
    (r"(\d+)일 동안 읽거나 쓰지 않은 파일", r"\1일 미사용 파일"),
    (r"잡별 읽기, 쓰기 호출 양으로 나눈 추정치\)", "잡별 읽기, 쓰기 호출량 기준 추정)"),
    (r"내려받기 시작: (.+?)\. 끝나면 DM 알림\.", r"내려받기 시작: \1. 완료 시 DM 알림."),
    # The weekly GPU summary of 2026-11-28 and 29 (cluster_tools.usage_report.render_week).
    (r"\*\*GPU시간 상위\*\*", "**GPU 할당 시간 상위**"),
    (r": ([\d,]+) GPU시간 중 GPU 유휴 시간 ([\d,]+) \((\d+%)\)", r": GPU 할당 \1 GPU시간, GPU 유휴 시간 \2 GPU시간 (\3)"),
    (r"쓰지 않는 GPU는 `scancel <JOBID>`로 반납해 주세요\. ", ""),
    # 2026-12-03 (owner): GPU-hours as hours under a label naming the measure, no floor.
    (r" 상위 \d+명, 1 GPU시간 이상만 표시\.", ""),
    # 2026-12-03, later (owner): every status message's top list has one title, naming
    # the people listed; the message's own title says what is measured (KOREAN["top_users"]).
    (r"\*\*(?:사용량 상위|GPU 시간 상위)\*\*", f"**{KOREAN['top_users']}**"),
    (r"(\d[\d,.]*) GPU시간", r"\1시간"),
    (r"GPU 유휴 시간 (\d[\d,.]*시간 \()", r"GPU 유휴 \1"),
    # The GPU day message of 2026-11-28 and 29 (cluster_tools.usage_report: status_card,
    # hour_line, details, day_summary), each fixture under tests/cluster-bot/fixtures/restyle.
    (r"(\d\d:\d\d) 기준이며 매시간 (?:고칩니다|갱신됩니다)\. 시간별 (?:기록과 지금의 자세한 내용\([^()]*\)은 이 메시지의 스레드에 있습니다"
     r"|기록은 이 메시지의 스레드에 있습니다|자세한 기록은 스레드에서 볼 수 있습니다)\.", r"\1 기준, 매시간 갱신. 시간별 기록: 스레드."),
    (r"내 잡의 GPU 사용은 (`[^`]+`)로 봅니다\.", r"내 현황: \1"),
    (r", I/O 과다 ", ", 공유 스토리지 부하 "),
    (r"사람별 실행 중인 GPU 잡", KOREAN["running_jobs"]),
    (r"GPU 유휴 시간 \((?:사람별|사용자별)\)", f"{IDLE_JOB}의 GPU시간 (사용자별)"),
    (r"(\d+)번의 시간별 기록에서 셌습니다 \(GPU 유휴 시간은 1시간 단위\)\. 시간별 기록은 이 메시지의 스레드에 있습니다\.",
     r"집계: 스레드의 시간별 기록 \1건 (1건 = 1시간)."),
    (r"시간별 기록 (\d+)건으로 셌습니다 \(기록 1건마다 GPU 유휴 잡의 GPU를 1시간으로 계산\)\. 시간별 기록은 이 메시지의 스레드에 있습니다\.",
     r"집계: 스레드의 시간별 기록 \1건 (1건 = 1시간)."),
    # The disk card of 2026-11-28 to 30 (cluster_tools.disk_report.render): the day's
    # change, a limit's start said once in the note (_announced), a project a bullet, the
    # rows' marks (none from 2026-11-30 10:39 to 14:43).
    (r"(\(크기 [^()\n]*\)), 하루 사이 ", r"\1, 어제보다 "),
    (r"\d{4}-\d\d-\d\d부터 적용되는 (한도\([^()]*\) 초과)", r"\1"),
    (r"(경고 수준\([^()]*\) 초과(?: \(한도 [^()]*\))?)\. 한도는 \d{4}-\d\d-\d\d부터 적용됩니다", r"\1"),
    (r"(?m)^((?::[a-z_]+: )?)\*\*([^*\n]+)\*\* ([^\s()]+:[^\s()]+)에서: ", r"- \1\2 (\3): "),
    (r"(?m)^(?:- )?((?::[a-z_]+: )?)\*\*([^*\n]+)\*\* \(([^\s()]+:[^\s()]+)\): ", r"- \1\2 (\3): "),
    (r"(?m)^- (?!:)([^\n]+, 한도\([^()]*\) (?:초과|도달))$", rf"- {emoji.STATE['act']} \1"),
    (r"(?m)^- (?!:)([^\n]+, 경고 수준\([^()]*\) 초과(?: \(한도 [^()]*\))?)$", rf"- {emoji.STATE['warn']} \1"),
    (r"명부에 없는 계정", KOREAN["other_accounts"]),
    # The I/O DM of the byte measure (cluster_tools.io_report.dm_text until 2026-12-01: a
    # node over the disk's throughput, its first jobs by bytes), in the wording of the
    # disk-time DM, its facts kept: the mount and its figures first, each job a bullet.
    (r"공유 스토리지 부하: `([^`]+)` 노드, 최근 (\d+)분 `([^`]+)` (읽기|쓰기) 평균 ([^ (]+) \(`[^`]+` 디스크 처리량의 (\d+%)\)\.\n"
     r"그 노드 \4 (\d+)위 잡: `([^`]+)` \(약 ([^,]+), 잡별 읽기, 쓰기 호출량 기준 추정\)\.",
     r"공유 스토리지 부하: `\3` \4 평균 \5, 디스크 처리량의 \6 (최근 \2분 평균, `\1` 노드).\n"
     r"- `\1` 잡 `\8`: 약 \9 (그 노드 \4 \7위)\n잡별 몫: 그 노드의 공유 스토리지 I/O를 잡별 읽기, 쓰기 바이트로 나눈 추정."),
    (r"잡별 읽기, 쓰기 호출량 비율로 나눈 추정\.", "잡별 읽기, 쓰기 호출의 횟수와 바이트로 나눈 추정."),
    # The DM log's day message of 2026-11-25 as the look of 2026-11-28 (cards.EARLIER_DAY_LOGS).
    (r":\w+: Notices sent to people by DM on (\d{4}-\d\d-\d\d): (\d+) \(each in the thread\)",
     r"DM log \1: \2 sent to people (each in the thread)"),
    # 2026-12-03 (owner): one title rule, "[qualifier] [subject]", no count, unit or
    # parentheses (cluster_tools.cards.TITLES); the accounts the roster does not name are
    # 시스템 및 기타 계정 (the total moves to the table's note: _others_total).
    (r"(\*\*[^*\n]* 사용자별 사용량) \((?:\d+명|계정 \d+개)\)\*\*", r"\1**"),
    (r"경고 수준 초과 사용량", KOREAN["past_users"]),
    (r"(?m)^(\*{1,2})자동 취소(\*{1,2})$", rf"\1{KOREAN['cancelled']}\2"),
    (r"중단 노드 \(drain, down\)", KOREAN["down_nodes"]),
    (r"대기 중인 잡 \(최대\)", KOREAN["peak_pending_jobs"]),
    (r"사용자별 GPU 잡 \(실행 중\)", KOREAN["running_jobs"]),
    (r"(?m)^\*\*프로젝트\*\*$", f"**{KOREAN['per_project']}**"),
    (r"명부 외 계정", KOREAN["other_accounts"]),
    (r"(\*\*)?잡 알림(\*\*)? \d+건", r"\1잡 알림\2"),
    # 2026-12-03, later (owner, every proposal of the wording review): one Korean word for
    # each Slurm word, one duration form, a figure's name before it, no title said again.
    (r"평균 사용률", "평균 GPU 사용률"),
    (r"(\d+) / (\d+)장", r"\1/\2장"),
    (r"자동 취소 (\d+)개", rf"{KOREAN['cancelled']} \1개"),
    # 2026-12-05: the list holds the login node's processes the I/O rule ended too, so its
    # title names both; the records of before said the jobs alone.
    (r"자동 취소 잡(?!과 프로세스)", KOREAN["cancelled"]),
    (r"공유 스토리지 부하 (`?[^`\s()]+`?) \(([^()]*)\)", lambda m: f"{m[1]} " + ", ".join(
        f"{IO_SHARE} {x}" if re.fullmatch(r"\S+ \d+%", x) else x for x in m[2].split(", "))),
    (r"설정자", "설정한 사람"),
    (r"^(?:(\d+)-)?(\d+):(\d\d):(\d\d)$", lambda m: span(_clock(m))),
    (r"^(\d+):(\d\d)$", lambda m: span(int(m[1]) * 60 + int(m[2]))),
    (r"모든 GPU 사용률 (\S+ 이하), (\S+)시간 넘게 지속", r"할당 GPU 모두 사용률 \1로 \2시간 넘게"),
    (r"(?m)^(\s*- `[^`]+`)  (\S+ \d+장), (\S+)  ((?:\d+-)?\d+:\d\d(?::\d\d)?) 실행 중$",
     lambda m: f"{m[1]}: {m[2]}, {m[3]}, {span(_clock_text(m[4]))}째 실행 중"),
    (r"(?m)^(- `[^`]+`) \(GPU (\d+)장, ((?:\d+-)?\d+:\d\d(?::\d\d)?) (실행 중|실행 후 취소)\)$",
     lambda m: f"{m[1]}: GPU {m[2]}장, {span(_clock_text(m[3]))}{'째 실행 중' if m[4] == '실행 중' else ' 실행 후 취소'}"),
    (r"집계: 스레드의 시간별 기록 (\d+)건 \(1건 = 1시간\)\.", r"집계: 시간별 기록 \1건, 1시간 단위."),
    (r"GPU 유휴 시간: 할당 GPU 사용률 (.+?)인 시간 \(1분 단위 집계\)\.", r"GPU 유휴 시간: 할당받은 GPU의 사용률이 \1였던 시간, 1분 단위 집계."),
    (r"(?m)^(- [^:\n]+: )([\d,.]+시간 \(유휴 )", r"\1GPU \2"),
    # The disk card and DM: a figure's level without brackets around it, a row's state in
    # brackets after its amount, the remaining space named first.
    (r"`([^`]+)` (\S+) 남음 \(크기 ([^()]+)\)", r"`\1` 남은 공간 \2 (전체 \3)"),
    (r"(?m)^(- (?::\w+: )?[^:(\n]+): ([^,\n]+), (한도\([^()]*\) (?:초과|도달)|경고 수준\([^()]*\) 초과(?: \(한도 [^()]*\))?)$",
     r"\1: \2 (\3)"),
    (r"\(경고 수준\(([^()]*)\) 초과 \(한도 ([^()]*)\)\)", r"(경고 수준 \1 초과, 한도 \2)"),
    (r"경고 수준\(([^()]*)\) 초과 \(한도 ([^()]*)\)", r"경고 수준 \1 초과, 한도 \2"),
    (r"경고 수준\(([^()]*)\) 초과", r"경고 수준 \1 초과"),
    (r"한도\(([^()]*)\) (초과|도달)", r"한도 \1 \2"),
    (r"(한도 적용 시작: \S+(?: \d\d:\d\d)? \([^()]*\))\. ", "\\1\n"),
    (r"(한도 적용 시작: \S+(?: \d\d:\d\d)? \([^()]*\))\.$", r"\1"),
    (r"예전 수치 \(최근 보고 없음\): (.*?)\. ", "최근 보고 없음: \\1\n"),
    (r"예전 수치 \(최근 보고 없음\): (.*?)\.$", r"최근 보고 없음: \1"),
    (r"\(마지막 (\d\d-\d\d \d\d:\d\d)\)", r"(마지막 보고 \1)"),
    (r"(사용자별 사용량, \S+ \S+ \S+): 스레드\.", r"\1: 스레드"),
    # The I/O DM: its figure named and first, how a job's part is estimated left to the docs.
    (r"공유 스토리지 부하: (`[^`]+`) 디스크 시간의 (\d+%) \(최근 (\d+)분 평균, 기준 (\d+%)\)\.",
     rf"\1 {IO_SHARE}: \2 (최근 \3분, 알림 기준 \4)"),
    (r"\n잡별 몫: [^\n]*", ""),
    (r"(?m)^공유 스토리지 부하: (`[^`]+` (?:읽기|쓰기) 평균 )", r"\1"),
    # 2026-12-05 (owner): the I/O rule is named by what it counts, 과다 점유 (IO_OVER);
    # its DM leads with that, then the share and the slow nodes as bullets, then where
    # it came from (cluster_tools.io_report.dm_text, until the DM went on 2026-12-14). An
    # earlier DM counted no time.
    (r"^공유 스토리지 부하$", rules.BY_ID["io-heavy"].title),
    (r"(?m)^(`[^`]+`) " + re.escape(IO_SHARE) + r": (\d+%) \(최근 \d+분, 알림 기준 (\d+%)\)"
     r"(?:\n같은 시각 `[^`]+` 응답 지연: 노드 (\d+)대)?$",
     lambda m: "\n".join([f"{m[1]} {IO_OVER}", f"- 내 {IO_SHARE}: {m[2]} (기준 {m[3]})",
                          *([f"- 응답 지연 노드: {m[4]}대"] if m[4] else []), "출처:"])),
    # A node's logins are its login processes, named one by one where they can be ended.
    (r"(?m)^(- `[^`]+`) 로그인 세션: ", rf"\1 {io_report.LOGINS}: "),
    # 2026-12-05 (owner): the disk DM states its figures as bullets under where the
    # person stands (cluster_tools.disk_report.dm_text). An earlier DM's two facts take
    # their places there; the amounts it did not state are not made up.
    # Only under a DM's first line: the card's note says the day too, for its places.
    (r"(?m)^(`[^`\n]+` 사용량 [^\n]+)\n한도 적용 시작: (\d{4}-\d\d-\d\d)$", r"\1\n- 한도 적용 시작: \2"),
    (r"(?m)^(`[^`\n]+` 사용량 [^\n]+)\n새 잡 제출: 보류 중 \(한도 아래로 내려가면 해제\)$",
     rf"\1\n- 현재: {disk_report.consequences(True)}"),
    (r"(?m)^(\s*- running now: 1) jobs$", r"\1 job"),
    (r"\b1 shared entries removed", "1 shared entry removed"),
    # 2026-12-07 (owner): a title is a name, how many the first line below it
    # (cluster_tools.cards.counted); the headers themselves: COUNTED_TITLES.
    (r"(?m)^\*\*(New|Lifted) bans: (\d+)\*\*$",
     lambda m: f"**{m[1]} bans**\n{bans_blocks.addresses(int(m[2]))}"),
    # 2026-12-26 (owner): the bans of a record in the list's own table, since when first.
    (rf"(?m)^{_BAN}(?:\n{_BAN})*$", _ban_table),
    (r"^Idle GPU use (\d+) weeks running: (.+)$",
     lambda m: f"{usage_report.REPEATERS_TITLE}: {m[2]}, {usage_report.repeat_weeks(int(m[1]))}"),
    (r"(\*\*)?The bot's token lacks (\d+) scopes(\*\*)?\n",
     lambda m: f"{m[1] or ''}{scopes.MISSING_TITLE}{m[3] or ''}\n{cards.counted(int(m[2]), 'scope', 'scopes')}\n"),
    # 2026-12-07 (owner): a rule is said directly, with no case where nothing happens and
    # no edge of its implementation: the DM log's copies of three DMs.
    (r"\(같은 주소로 연속 [\d,.]+번, 그 뒤 (\S+ [\d,.]+번) 초과\)", r"(같은 주소로 \1 초과)"),
    (r"\((\d+)일 동안 읽기 없음, 알림 후 \d+일 동안도 읽기 없음\)", r"(\1일 넘게 읽기 없음)"),
    (r"\n점검 전 시간 제한 종료 잡: 취소 없음\n- [^\n]*", ""),
    (r"점검 뒤 시작 시 옛 경로 없음", "점검 뒤에는 옛 경로 없음"),
    # 2026-12-08 (owner): the space people use is 스토리지, 디스크 the hardware.
    (r"디스크 (한도|사용량|사용 현황|수치 없음)", r"스토리지 \1"),
    (r"\busage disk\b", "usage storage"),
    # 2026-12-14 (owner): the outbound limit covers every port but the web's, SSH among
    # them (rules outbound-connections).
    (r"외부 SSH 새 접속 거부 중", "외부 새 접속 거부 중"),
    (r"외부 SSH 접속 빈도", "외부 새 접속 빈도"),
    # 2026-12-16: translated and clipped phrases as a native writer says them.
    (r"할당 GPU 모두 사용률 (\S+(?: 이하)?)로 (\S+)시간 넘게", r"할당된 모든 GPU의 사용률이 \2시간 넘게 \1"),
    (r"배정 중지(?=(?: 중)? \()", "할당 중지"),
    (r"(최근 1시간 메시지 \d+개 초과): ([^\n]+?까지)의 메시지는 이 스레드에\.", r"\1, \2 이 스레드에 게시"),
    (r"떠난 분의 계정", "종료된 계정"),
    (r"프로젝트: 한도 하나를 함께 쓰는 디렉터리", "프로젝트: 한도를 공유하는 디렉터리"),
    (r"(\d+)일 넘게 미사용 폴더", r"미사용 기간 \1일 초과 폴더"),
    # The DMs' copies: what a login node ended, and the maintenance window's three.
    (r"로그인 (전체 )?(메모리 한도(?: \S+)?) 도달로 프로세스 ",
     lambda m: f"{'전체 사용자 ' if m[1] else ''}{m[2]} 도달로 로그인 프로세스 "),
    (r"로그인 종료된 계정의 프로세스", "종료된 계정의 프로세스"),
    (r"오래 멈춘\(Ctrl-Z\) 프로세스", "장시간 정지된 프로세스(Ctrl-Z)"),
    (r"접속 없는 에디터 서버", "접속이 끊긴 에디터 서버"),
    (r"오래 접속 없는 tmux/screen 세션", "장시간 미접속 tmux/screen 세션"),
    (r"부모가 회수하지 않은 좀비 프로세스", "부모 프로세스가 회수하지 않은 좀비 프로세스"),
    (r"점검으로 취소될 잡", "점검에 따른 잡 취소 예정"),
    (r"점검으로 취소된 잡", "점검에 따른 잡 취소"),
    (r"점검으로 경로가 바뀔 잡", "점검에 따른 경로 변경"),
    (r"(?m)^취소한 잡: ", "취소된 잡: "),
    (r"(?m)^옛 경로: ", "기존 경로: "),
    (r"점검 시작 시 실행 중인 경우 취소, 점검 뒤에는 옛 경로 없음", "점검 시작 시 실행 중인 경우 취소, 점검 후 기존 경로 사용 불가"),
    # The answers to a request in the help channel: why one was refused, with its subject
    # after a colon, no particle pair ("은(는)") a template cannot choose.
    *((REFUSED + old, new) for old, new in (
        (r"아이디로 쓸 수 없는 이름입니다: ", "사용할 수 없는 아이디입니다: "),
        (r"(\S+)은\(는\) 이미 있는 아이디입니다", r"이미 사용 중인 아이디입니다: \1"),
        (r"(\S+) 팀이 없습니다", r"없는 팀입니다: \1"),
        (r"(\S+)은\(는\) 명부에 없습니다", r"명부에 없는 아이디입니다: \1"),
        (r"(\S+)은\(는\) 이미 정리된 계정입니다", r"이미 정리된 계정입니다: \1"),
        (r"IP 주소 아님: ", "IP 주소 형식이 아닙니다: "),
        (r"차단되지 않은 주소: ", "차단되지 않은 IP 주소입니다: "),
        (r"(\S+)은\(는\) 이미 있습니다 \(요청: ", r"이미 있는 공유 데이터입니다: \1 (신청자: "),
        (r"공유 데이터 예산이 모자랍니다 ", "공유 데이터 용량이 부족합니다 "),
        (r"(\S+) 공동작업 폴더가 없습니다", r"없는 공동작업 폴더입니다: \1"),
        (r"(\S+)은\(는\) 명부의 활성 사용자가 아닙니다", r"명부의 활성 사용자가 아닙니다: \1"),
        (r"(이름은 영문 소문자로 시작하고 영문 소문자, 숫자, -) 만 쓸 수 있습니다 \(2자에서 27자\)",
         r"\1만 쓸 수 있습니다 (2~27자)"),
        (r"(\S+) 공동작업 폴더가 이미 있습니다", r"이미 있는 공동작업 폴더입니다: \1"),
        (r"이미 (\S+)의 (소유자|멤버|열람자)입니다", r"이미 참여 중인 공동작업 폴더입니다: \1 (역할: \2)"),
        (r"(\S+)에 속해 있지 않습니다", r"참여 중인 공동작업 폴더가 아닙니다: \1"),
        (r"(\S+)의 소유자만 할 수 있습니다", r"소유자만 할 수 있는 작업입니다: \1"),
        (r"(개인키입니다\. 개인키는 절대 보내지 마세요): 새로 만들고\(ssh-keygen\) \.pub 파일 내용만 붙여 넣어 주세요",
         r"\1. ssh-keygen으로 새 키를 만들고 .pub 파일의 내용만 붙여 넣으세요"),
        (r"받지 않는 키 종류입니다 ", "지원하지 않는 키 종류입니다 "),
        (r"RSA 키가 (\d+)비트입니다: RSA 키는 (\d+)비트 이상이어야 합니다 \(ed25519 키도 됩니다\)",
         r"RSA 키는 \2비트 이상이어야 합니다 (현재 \1비트). ed25519 키도 사용할 수 있습니다"),
    )),
    (r"(\S+)을\(를\) (소유자|멤버|열람자)로", r"\1 역할 지정 (\2)"),
    (r"(\S+)을\(를\) 없음으로", r"\1 제외"),
    (r"(\S+) 설명 바꾸기", r"\1 설명 변경"),
    (r"\(예산 (\S+ 중 \S+ 사용\))", r"(공유 데이터 용량 \1"),
    (r", 선언된 차단 목록\)", ", 관리자 지정 차단 목록)"),
    (r": 목적 없음", ": 용도 미기재"),
)  # fmt: skip


def _clock_text(text):
    """Slurm's elapsed form ([D-]H:MM:SS or M:SS) in seconds."""
    days, _, rest = text.rpartition("-")
    fields = [int(f) for f in rest.split(":")]
    return (int(days) if days else 0) * 86400 + sum(f * 60**i for i, f in enumerate(reversed(fields)))


def _clock(m):
    return _clock_text(m[0])


# Each part's or group's name the code no longer writes, and since when: it goes from every
# earlier message, a part with its divider, a group (cards.sub) with its lines. A name
# matches whole or with its figures after it in parentheses ("여유 공간 부족 (90% 사용,
# 사용량 상위)"). The weekly summary ranks no one by idle hours; the disk
# card's fuller-filesystem group told the same people their own levels did.
DROPPED = {
    "GPU 유휴 시간 상위": "2026-12-01",
    "여유 공간 부족": "2026-12-01",
    "GPU 할당 상위": "2026-12-03",
    f"{IDLE_JOB}의 GPU시간 (사용자별)": "2026-12-03",
}
# Each earlier header of a table the code writes, and its columns today (cards.COLUMNS):
# the table is drawn again, so its columns line up. Korean until 2026-12-23.
_NODES = ("node", "state", "since", "by", "reason")
TABLE_COLUMNS = {
    ("폴더", "주인", "크기", "안 쓴 기간"): CLEANUP_COLUMNS,
    ("폴더", "소유자", "크기", "미사용 기간"): CLEANUP_COLUMNS,
    ("노드", "상태", "언제부터", "누가", "사유"): _NODES,
    ("노드", "상태", "시작 시각", "설정한 사람", "사유"): _NODES,
    ("사용자", "잡", "GPU", "최장 대기", "사유"): ("user", "jobs", "gpus", "wait", "reason"),
    ("사용자", "GPU", "잡", "유휴", "사용률"): ("user", "gpus", "jobs", "idle", "util"),
    ("사용자", "사용량", "하루", "경고", "한도"): ("user", "used", "day", "warn", "limit"),
    ("계정", "사용량", "하루"): ("account", "used", "day"),
    ("프로젝트", "위치", "사용량", "하루", "경고", "한도"): (
        "project",
        "place",
        "used",
        "day",
        "warn",
        "limit",
    ),
    ("서버", "마운트", "종류", "사용량", "크기", "사용률"): (
        "server",
        "mount",
        "kind",
        "used",
        "size",
        "full",
    ),
}
# What a cell of those said, in Slurm's words and the tables' units.
_SLURM = {
    "다운 (down)": "down", "장애 (fail)": "fail", "할당 중지 중 (draining)": "draining", "할당 중지 (drain)": "drained",
    "우선순위": "Priority", "자원 부족": "Resources", "선행 잡 대기": "Dependency", "시작 시각 대기": "BeginTime",
    "사용자 보류": "JobHeldUser", "관리자 보류": "JobHeldAdmin", "요청 노드 사용 불가": "ReqNodeNotAvail",
    "예약 대기": "Reservation", "파티션 중지": "PartitionDown", "QoS GPU 총량 도달": "QOSGrpGRES",
    "QoS 사용자별 GPU 한도 도달": "QOSMaxGRESPerUser", "계정 GPU 총량 도달": "AssocGrpGRES", "실행 불가": "BadConstraints",
}  # fmt: skip
CELLS = (
    (rf"^({'|'.join(map(re.escape, _SLURM))})$", lambda m: _SLURM[m[1]]),
    (rf"(?:(?<=, )|^)({'|'.join(map(re.escape, _SLURM))}) (?=\(\d+\))", lambda m: f"{_SLURM[m[1]]} "),
    (r"^(?:신규|새로)$", "new"),
    (r"^(\d+)장(?= \(|$)", r"\1"),
    (r"^([\d,]+)일$", r"\1d"),
    (r"^(?:([\d,]+)일 ?)?(?:(\d+)시간 ?)?(?:(\d+)분)?$",
     lambda m: " ".join(f"{n} {u}" for n, u in zip(m.groups(), ("d", "h", "min")) if n)),
)  # fmt: skip
_CODE = re.compile(r"```\n(.*?)\n```", re.S)
_CELLS = re.compile(r" {2,}")


def _bold(element):
    return element.get("type") == "text" and (element.get("style") or {}).get("bold")


def _unmark_section(section):
    els = section.get("elements") or []
    head = (section.get("type") == "rich_text_section" and len(els) >= 3 and els[0].get("type") == "emoji"
            and els[0].get("name") in MARKS and els[1] == {"type": "text", "text": " "} and _bold(els[2]))  # fmt: skip
    return {**section, "elements": els[2:]} if head else section


def _unmarked_heads(m):
    """No state mark before a section's name: a rich text section that starts with a mark,
    a space and bold text (cluster_tools.cards.part before 2026-11-30), and the fallback
    line that starts with one; a row (a list item: a mark then plain text) keeps its mark."""
    out = []
    for block in m["blocks"]:
        if block.get("type") == "rich_text":
            block = {**block, "elements": [_unmark_section(e) for e in block.get("elements") or []]}
        out.append(block)
    return {**m, "text": _MARK_LINE.sub("", m["text"]), "blocks": out}


def _today(node):
    """NODE (blocks or attachments, any depth) with each earlier mark as today's."""
    if isinstance(node, list):
        return [_today(n) for n in node]
    if isinstance(node, dict):
        if node.get("type") == "emoji" and node.get("name") in EARLIER_MARKS:
            return {**node, "name": EARLIER_MARKS[node["name"]]}
        return {k: _today(v) for k, v in node.items()}
    if isinstance(node, str):
        return _EARLIER.sub(lambda x: f":{EARLIER_MARKS[x[1]]}:", node)
    return node


def _todays_marks(m):
    """Each earlier mark as today's (cluster_tools.emoji: the circles and the white check
    came back 2026-11-30), in the blocks, the fallback and an alert's attachments."""
    return {
        **m,
        "text": _today(m["text"]),
        "blocks": _today(m["blocks"]),
        "attachments": _today(m["attachments"]),
    }


def _shown(line):
    """LINE of a table as Slack shows it: its escapes (cluster_tools.slack.escape) undone."""
    line = re.sub(r"\\([\\*_`\[\]:])", r"\1", line)
    return line.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _columns(lines):
    """The cells of a table slack.table drew (LINES, as shown), cut at its gutters: the
    runs of two or more display columns (a Korean character takes two) blank in every
    line, whichever edge a column's cells stand against; None when a cell still holds
    such a run (not such a table)."""
    grid = []
    for line in lines:
        cols = []
        for ch in line:
            cols += [ch] + [""] * (width(ch) - 1)
        grid.append(cols)
    end = max(map(len, grid))
    used = [any(at < len(row) and row[at] != " " for row in grid) for at in range(end)]
    cuts, at = [], 0
    while at < end:
        if used[at]:
            stop = next((i for i in range(at, end) if not any(used[i : i + 2])), end)
            headed = any(ch.strip() for ch in grid[0][at:stop])
            if headed or not cuts:
                cuts.append((at, stop))
            else:  # a gap within a gauge ("███░░   5%"): no column goes without a header
                cuts[-1] = (cuts[-1][0], stop)
            at = stop
        else:
            at += 1
    out = [["".join(row[a:b]).strip() for a, b in cuts] for row in grid]
    return None if any("  " in c and not set("█░") & set(c) for row in out for c in row) else out


def _cut(table):
    """The cells of TABLE, a code block's text: at its gutters, or, of one whose columns a
    changed cell left out of line, at every run of two blanks where each line has as many."""
    lines = [_shown(line.rstrip()) for line in table.split("\n")]
    if cells := _columns(lines):
        return cells
    split = [_CELLS.split(line) for line in lines]
    return split if len(split[0]) > 1 and len({len(row) for row in split}) == 1 else None


def _retable(match):
    """A code block (MATCH) that is a table whose header or cells the code words otherwise
    now (TABLE_COLUMNS, or a cell's WORDING: a Slurm state, a duration), drawn again with
    today's: the columns line up under it. One headed as an earlier table of the status
    messages gets that table's columns today and their words (TABLE_COLUMNS, CELLS)."""
    cells = _cut(match[1])
    if not cells:
        return match[0]
    header, *rows = cells
    new = tuple(_words(c) for c in header)
    cells_now = [tuple(_words(c) for c in r) for r in rows]
    if columns := TABLE_COLUMNS.get(tuple(header)) or TABLE_COLUMNS.get(new):
        return cards.grid(columns, [tuple(_cell(c) for c in r) for r in cells_now])
    same = tuple(new) == tuple(header) and cells_now == [tuple(r) for r in rows]
    return match[0] if same else table(new, cells_now)


def _cell(text):
    for old, new in CELLS:
        text = re.sub(old, new, text)
    return text


def _words(text):
    for old, new in WORDING:
        text = re.sub(old, new, text)
    return text


def _reword(text):
    return _words(_CODE.sub(_retable, text))


def _cells_english(match):
    """A code block (MATCH) that is a table, its header and cells in English, drawn again."""
    cells = _cut(match[1])
    now = [tuple(map(status_english.words, row)) for row in cells or ()]
    return match[0] if not cells or now == [tuple(row) for row in cells] else table(now[0], now[1:])


def _in_english(m, ctx):
    """A message of the status channel (CTX.status) in its one language since 2026-12-24."""
    if not ctx.status:
        return m
    return _texts_changed(m, lambda text: status_english.words(_CODE.sub(_cells_english, text)))


# What an attachment says (Alertmanager writes its alerts in one).
ATTACHMENT_TEXTS = frozenset({"title", "pretext", "text", "fallback"})


def _texts_changed(m, change):
    """M with CHANGE(text) applied where a message says something: each rich text block's
    Markdown, a header's, a note's and a field's text, the fallback, and an alert's
    attachments (ATTACHMENT_TEXTS)."""
    out = []
    for block in m["blocks"]:
        kind = block.get("type")
        if kind == "rich_text":
            md = rich.markdown(block)
            new = change(md)
            out += rich.blocks(new) if new != md else [block]
        elif kind == "header":
            out.append({**block, "text": {**block["text"], "text": change(block["text"]["text"])}})
        elif kind == "context":
            out.append({**block, "elements": [{**e, "text": change(e["text"])} if isinstance(e.get("text"), str) else e
                                              for e in block.get("elements") or []]})  # fmt: skip
        elif kind == "section":  # a card's facts (cluster_tools.cards.facts): each field's text
            new = (
                {**block, "fields": [{**f, "text": change(f["text"])} for f in block["fields"]]}
                if block.get("fields")
                else block
            )
            if isinstance((new.get("text") or {}).get("text"), str):
                new = {**new, "text": {**new["text"], "text": change(new["text"]["text"])}}
            out.append(new)
        else:
            out.append(block)
    said = [{k: change(v) if k in ATTACHMENT_TEXTS and isinstance(v, str) else v for k, v in a.items()}
            for a in m.get("attachments") or []]  # fmt: skip
    return {**m, "text": change(m["text"]), "blocks": out, "attachments": said}


def _todays_words(m):
    """Each earlier phrase as the code writes it now (WORDING), wherever M says it."""
    return _texts_changed(m, _reword)


def _shared_by_path(m, ctx):
    """A shared filesystem named by its path alone (disk_report.where):
    each "host:/path" the nodes mount over NFS (CTX.shared, from Prometheus) as "/path"
    wherever M says it; a node's own disk keeps its host. Without Prometheus it stays."""
    if not ctx.shared:
        return m
    named = re.compile(r"(?<![\w.-])(" + "|".join(map(re.escape, ctx.shared)) + r")(?![\w/.-])")
    return _texts_changed(m, lambda text: named.sub(lambda found: found[1].split(":", 1)[1], text))


def _is_part(block):
    """BLOCK is a part of a card (cluster_tools.cards.part): rich text whose first line is
    a name alone, in bold."""
    return block.get("type") == "rich_text" and bool(_HEAD.match(rich.markdown(block).split("\n", 1)[0]))


# Bold names that start a block but name no part (cards.part), so no divider: the ban
# list's records (cluster_bot.bans_blocks), the scopes notice.
NOT_PARTS = re.compile(
    "|".join(map(re.escape, (bans_blocks.NEW_TITLE, bans_blocks.LIFTED_TITLE, scopes.MISSING_TITLE)))
)


def _sections(m):
    """A divider before each part and a blank line before each group within one
    (cluster_tools.cards, 2026-11-30: one section ran into the next)."""
    out = []
    for block in m["blocks"]:
        if _is_part(block) and not NOT_PARTS.fullmatch(_part_name(block)):
            if not out or out[-1].get("type") != "divider":
                out.append({"type": "divider"})
            first, *rest = rich.markdown(block).split("\n")
            lines = [first]
            for line in rest:
                if _HEAD.match(line) and lines[-1] != "":
                    lines.append("")
                lines.append(line)
            new = "\n".join(lines)
            out += rich.blocks(new) if new != rich.markdown(block) else [block]
        else:
            out.append(block)
    return {**m, "blocks": rich.dividers(out)}


def _part_name(block):
    """The name of a card's part (cluster_tools.cards.part), or None for another block."""
    if not _is_part(block):
        return None
    return re.match(r"\*\*([^*\n]+)\*\*", rich.markdown(block))[1]


def _group_name(group):
    """The name a group of a part's Markdown (cards.sub) starts with, or None."""
    first = group.split("\n", 1)[0]
    return re.match(r"\*\*([^*\n]+)\*\*", first)[1] if _HEAD.match(first) else None


def _is_dropped(name, names=DROPPED):
    """NAME (a part's or a group's) is one of NAMES, whole or with its figures after it."""
    return any(name == d or name.startswith(f"{d} (") for d in names)


def _dropped(m, names=DROPPED):
    """Each part named in NAMES (DROPPED) gone, with the divider above it; each group
    within a part (a bold name after a blank line, cards.sub) gone with its lines."""
    out = []
    for block in m["blocks"]:
        name = _part_name(block)
        if name is not None and _is_dropped(name, names):
            if out and out[-1].get("type") == "divider":
                out.pop()
            continue
        if name is not None:
            groups = rich.markdown(block).split("\n\n")
            kept = [groups[0]] + [g for g in groups[1:] if not _is_dropped(_group_name(g) or "", names)]
            if len(kept) != len(groups):
                out += rich.blocks("\n\n".join(kept))
                continue
        out.append(block)
    return {**m, "blocks": out}


# The small print under a table of a disk report's thread place by place (disk_report.render).
_PLACE_NOTES = re.compile(rf"{re.escape(OTHERS_TITLE)}: .+|Folders unused for over \d+ days.+", re.S)


def _of_place(name, places):
    """NAME (a part's) is one of PLACES, or a table of one ("Usage by user: node1:/")."""
    return any(name == p or name.endswith(f": {p}") for p in places)


def _unshown_places(m, ctx):
    """A disk report's card and thread pages without the places it no longer shows
    (CTX.hidden, disk_report.shown: a filesystem only counted is the operators'): each such part gone with the divider above it and a table's small print
    below it, and the place's figure gone from the card's fallback line."""
    if not ctx.hidden or not m["text"].startswith(DISK_TITLE):
        return m
    out, gone = [], False
    for block in m["blocks"]:
        name = _part_name(block)
        if name is not None and _of_place(name, ctx.hidden):
            if out and out[-1].get("type") == "divider":
                out.pop()
            gone = True
            continue
        if (
            gone
            and block.get("type") == "context"
            and all(_PLACE_NOTES.fullmatch(e.get("text") or "") for e in block.get("elements") or [])
        ):
            continue
        gone = False
        out.append(block)
    head, sep, figures = m["text"].partition(": ")
    kept = [
        f
        for f in figures.split(", ")
        if not re.fullmatch(r"(\S+) \d+%", f) or f.rsplit(" ", 1)[0] not in ctx.hidden
    ]
    return {**m, "text": head + sep + ", ".join(kept), "blocks": out}


_TABLE = re.compile(r"(?s)(.+?)\n```\n(.*?)\n```")
_PLACE = re.compile(r"\S+:/\S*")


def _tables(replies):
    """[(name, [cells of each row, the header left out])] of every table in REPLIES (a
    part named in bold above a code block: cards.part with slack.table), in order."""
    out = []
    for r in replies:
        for block in r.get("blocks") or []:
            for name, body in _TABLE.findall(rich.read([block])):
                rows = [_CELLS.split(line.strip()) for line in body.splitlines()[1:] if line.strip()]
                out.append((name.strip().splitlines()[-1], rows))
    return out


def _disk_tops(m, ctx):
    """Each place on an earlier disk card shows its largest users (disk_report.top_group) as today's card writes them: from the thread's table of the same
    people, the same figures the card was drawn from, largest first. A group in that place
    is judged by what it says, as the GPU list is (_gpu_hours), and replaced when it differs."""
    head = next((b for b in m["blocks"] if b.get("type") == "header"), None)
    if not head or DISK_TITLE not in head["text"]["text"] or not ctx.thread:
        return m
    tables = dict(_tables(ctx.thread))
    out = []
    for block in m["blocks"]:
        name = _part_name(block)
        groups = rich.markdown(block).split("\n\n") if name else []
        # The thread's table titled as today's, or with its count as before 2026-12-03.
        title = cards.titled("per_user", name)
        rows = (
            next((r for t, r in tables.items() if t == title or t.startswith(f"{title} (")), None)
            if name
            else None
        )
        if name is None or not _PLACE.fullmatch(name) or not rows:
            out.append(block)
            continue
        top = disk_report.top_group((r[0], r[1]) for r in rows if len(r) >= 2)
        rest = [g for g in groups[1:] if _group_name(g) != cards.TOP_TITLE]
        out += rich.blocks("\n\n".join([groups[0], top, *rest]))
    return m if shows_alike(out, m["blocks"]) else {**m, "blocks": out}


# The GPU status messages' headers: a day's summary, the day message as it stood, the
# week (posted at its period's end, which its header names to the minute from 2026-11-29).
_DAY_HEAD = re.compile(rf".*{DAY_TITLE}  (\d{{4}}-\d\d-\d\d)(?: (\d\d:\d\d))?")
_WEEK_HEAD = re.compile(
    rf".*{usage_report.WEEK_TITLE}  (?:\d{{4}}-)?\d\d-\d\d(?: \d\d:\d\d)? ~ ((?:\d{{4}}-)?\d\d-\d\d)(?: (\d\d:\d\d))?"
)
_WHOLE_DAYS = re.compile(r"(\d{4}-\d\d-\d\d) ~ (\d{4}-\d\d-\d\d)$")
# The lists of GPU-hours before 2026-12-03 (a day's figures summed from its thread, no
# idle share), each drawn again as today's. The list of 2026-12-03 ("GPU 시간 상위") has
# today's figures: the words rename it.
EARLIER_HOURS = ("GPU 할당 시간 상위",)


def _window(header, ts):
    """(start, end) a GPU status message's HEADER stands for, or None for another."""
    day = _DAY_HEAD.fullmatch(header)
    if day:
        start, end = usage_report.day_window(day[1])
        if day[2]:
            end = datetime.strptime(f"{day[1]} {day[2]}", "%Y-%m-%d %H:%M").timestamp()
        return start, end
    week = _WEEK_HEAD.fullmatch(header)
    if not week:
        return None
    days = _WHOLE_DAYS.search(header)
    if days:
        first, last = (datetime.strptime(d, "%Y-%m-%d") for d in days.groups())
        if (last - first).days == usage_report.WEEK_DAYS - 1:  # whole days, since 2026-12-26
            return first.timestamp(), (last + timedelta(days=1)).timestamp()
    if ts:  # posted when its week ended, to the second
        end = float(ts)
    elif len(week[1]) > len("01-01"):  # its header's end, its year said (cluster_tools.dates)
        end = datetime.strptime(f"{week[1]} {week[2] or '00:00'}", "%Y-%m-%d %H:%M").timestamp()
    else:  # its header's end, in the year that puts it last
        today = datetime.now()
        when = datetime.strptime(f"{today.year}-{week[1]} {week[2] or '00:00'}", "%Y-%m-%d %H:%M")
        end = (when if when <= today + timedelta(days=1) else when.replace(year=when.year - 1)).timestamp()
    return end - usage_report.WEEK_DAYS * 86400, end


def _gpu_hours(m, ctx):
    """An earlier GPU status message (the day message, a day's summary, the week) shows
    today's top list and hours by GPU type and QoS (usage_report.usage_parts: cards.TOP_TITLE,
    usage_report.KINDS_TITLE, the latter since 2026-12-17) after its figures, drawn from
    Prometheus over the window its header names (CTX.hours): any list it had in that place
    (an earlier one, or one an earlier rule only renamed, 2026-12-03) is replaced by what
    today's code draws, so the part is judged by what it says, not its title. Today's day
    message is left to its hourly run. Without Prometheus it stays."""
    head = next((b for b in m["blocks"] if b.get("type") == "header"), None)
    text = head["text"]["text"] if head else ""
    window = _window(text, m.get("ts")) if head else None
    if window is None or ctx.hours is None or dates.day(datetime.now()) in text:
        return m
    rows = ctx.hours(*window)
    return m if rows is None else _with_parts(m, rows)


def _source_hours(m, ctx):
    """A source's page in a site's GPU status message's thread (usage_report.source_page:
    its name, its facts, its hours by person, type and QoS) shows today's parts of its
    rows, over the window its message's header names, as _gpu_hours draws the message."""
    head = next((b for b in (ctx.parent or {}).get("blocks") or [] if b.get("type") == "header"), None)
    first = next(iter(m["blocks"]), None)
    name = rich.markdown(first).strip().strip("*") if first and first.get("type") == "rich_text" else ""
    window = _window(head["text"]["text"], ctx.parent.get("ts")) if head else None
    if (name not in ctx.sources or window is None or ctx.hours is None
            or dates.day(datetime.now()) in head["text"]["text"]):  # fmt: skip
        return m
    rows = ctx.hours(*window)
    return m if rows is None else _with_parts(m, [r for r in rows if r.get("source") == name])


def _site_disks(m, ctx):
    """A site's earlier storage message (cluster_status_sources), and the table in its
    thread, as today's code draws them (site_usage.disk_message: each server's every mount
    with its largest users, the servers in the sources' order), from what Prometheus
    held at the time it was drawn as of (its own metadata's at), else when it was posted."""
    if ctx.disks is None:
        return m
    top = ctx.parent or m
    head = next((b for b in top.get("blocks") or [] if b.get("type") == "header"), None)
    if not head or DISK_TITLE not in head["text"]["text"] or not top.get("ts"):
        return m
    drawn = ctx.disks(float(kept_about(top).get("at") or top["ts"]))
    if drawn is None:
        return m
    (text, blocks), thread = drawn
    if ctx.parent:
        # A page a server; one page held every server's until 2026-12-24.
        names = {_part_name(b) for b in m["blocks"]}
        whole = status_english.MOUNTS_ENGLISH in names
        mine = [(t, b) for t, b in thread if whole or names & {_part_name(x) for x in b}]
        if not mine:
            return m
        text, blocks = mine[0][0], [x for _, b in mine for x in b]
    # As posting lays them out (_dividers), or a part's own divider reads as a change for ever.
    blocks = rich.dividers(blocks)
    return m if shows_alike(blocks, m["blocks"]) else {**m, "text": text, "blocks": blocks}


def _said(note):
    return " ".join(e.get("text") or "" for e in note.get("elements") or [])


def _with_parts(m, rows):
    """M with its hours parts (cards.TOP_TITLE, usage_report.KINDS_TITLE, an earlier list)
    drawn again from ROWS after its facts, as today's code draws them, and no word that they
    are missing."""
    out = []
    for block in m["blocks"]:
        if _part_name(block) in (
            cards.TOP_TITLE,
            usage_report.KINDS_TITLE,
            usage_report.TYPES_TITLE,
            *EARLIER_HOURS,
        ):
            if out and out[-1].get("type") == "divider":
                out.pop()
            continue
        if _part_name(block) == cards.TITLES["missing"]:
            lines = rich.markdown(block).split("\n")[1:]
            left = [line.removeprefix("- ") for line in lines if line != f"- {usage_report.NO_HOURS}"]
            if len(left) != len(lines):
                out = [*(out[:-1] if out and out[-1].get("type") == "divider" else out), *cards.missing(left)]
                continue
        if block.get("type") == "context" and _said(block) == earlier_titles.OUTSIDE_NOTE:
            continue
        out.append(block)
    at = next((i for i, b in enumerate(out) if b.get("type") == "section" and b.get("fields")), None)
    if at is None:
        return m
    new = {**m, "blocks": [*out[: at + 1], *usage_report.usage_parts(rows), *out[at + 1 :]]}
    return m if shows_alike(new["blocks"], m["blocks"]) else new


# A disk thread's table of the accounts the roster does not name, as titled before
# 2026-12-03: its count and total in the title (disk_report.render).
_OTHERS_COUNTED = re.compile(
    r"\*\*([^*\n]* " + re.escape(KOREAN["other_accounts"]) + r") \(\d+개, 합계 ([^()\n]+)\)\*\*"
)


def _others_total(m):
    """The table of the accounts the roster does not name titled as today's (no count or unit in a title), its total moved to the note under it, as
    disk_report.render writes it ("시스템 및 기타 계정: root, ... 합계 1.2T")."""
    out, total = [], None
    for block in m["blocks"]:
        if block.get("type") == "rich_text":
            md = rich.markdown(block)
            found = _OTHERS_COUNTED.search(md)
            if found:
                total = found[2]
                out += rich.blocks(md[: found.start()] + f"**{found[1]}**" + md[found.end() :])
                continue
        if total and block.get("type") == "context":
            out.append({**block, "elements": [
                {**e, "text": f"{e['text']}. 합계 {total}"}
                if (e.get("text") or "").startswith(f"{KOREAN['other_accounts']}:") and "합계" not in e["text"] else e
                for e in block.get("elements") or []]})  # fmt: skip
            total = None
            continue
        total = None if block.get("type") != "divider" else total
        out.append(block)
    return {**m, "blocks": out}


_STAND = re.compile(r"(\d\d:\d\d) 기준, (매시간 갱신\..*)", re.S)


def _time_in_header(m):
    """The time the GPU day message stands for in its header, not its note
    (cluster_tools.usage_report.status_card; small print went unseen)."""
    head = next((b for b in m["blocks"] if b.get("type") == "header"), None)
    note = next((e for b in m["blocks"] if b.get("type") == "context" for e in b.get("elements") or []
                 if _STAND.fullmatch(e.get("text") or "")), None)  # fmt: skip
    if (
        not head
        or not note
        or not re.fullmatch(rf".*{status_english.STATUS['usage']}  \d{{4}}-\d\d-\d\d", head["text"]["text"])
    ):
        return m
    at, rest = _STAND.fullmatch(note["text"]).groups()

    def moved(b):
        if b is head:
            return {**b, "text": {**b["text"], "text": f"{b['text']['text']} {at} 기준"}}
        if b.get("type") == "context" and any(e is note for e in b.get("elements") or []):
            return {**b, "elements": [{**e, "text": rest} if e is note else e for e in b["elements"]]}
        return b

    return {**m, "blocks": [moved(b) for b in m["blocks"]]}


_UNTIL = re.compile(r"아직 적용되지 않은 한도는 (\d{4}-\d\d-\d\d)부터 적용되니, 그전에 공간을 비워 주세요\.")


def _notes(m, change):
    """M with CHANGE(text) applied to each note's (context element's) text."""

    def note(b):
        if b.get("type") != "context":
            return b
        return {**b, "elements": [{**e, "text": change(e["text"])} if isinstance(e.get("text"), str) else e
                                  for e in b.get("elements") or []]}  # fmt: skip

    return {**m, "blocks": [note(b) for b in m["blocks"]]}


def _announced(m):
    """A limit's start said once, in the disk card's note, with the filesystems whose rows
    gave it (cluster_tools.disk_report.announced_note, 2026-11-29: the rows said it each).
    A filesystem the card showed no row of had its start unsaid: it cannot be named."""
    texts = [rich.markdown(b) for b in m["blocks"] if _is_part(b)]

    def said(match):
        day = match[1]
        places = [re.match(r"\*\*([^*\n]+)\*\*", t)[1] for t in texts
                  if f"{day}부터 적용되는 한도" in t or f"한도는 {day}부터 적용됩니다" in t]  # fmt: skip
        return f"한도 적용 시작: {day}" + (f" ({', '.join(places)})." if places else ".")

    return _notes(m, lambda text: _UNTIL.sub(said, text))


# Each line a card's step once ended with that today's note ends with (cluster_tools.
# disk_report, 2026-11-30: where the thread's lists are is small print).
TO_NOTE = ("사용자별 사용량, 정리 후보 폴더: 스레드.", "사용자별 사용량, 정리 후보 폴더: 스레드")


def _pointer_in_note(m):
    """Each TO_NOTE line moved from the step after a note to that note's end."""
    out = list(m["blocks"])
    for i, block in enumerate(out):
        if i == 0 or block.get("type") != "rich_text" or out[i - 1].get("type") != "context":
            continue
        lines = rich.markdown(block).split("\n")
        moved = [line for line in lines[1:] if line in TO_NOTE]
        if not moved:
            continue
        note = out[i - 1]
        *keep, last = note["elements"]
        # A line each (disk_report's notes, 2026-12-03), the last without its period.
        moved = [line.rstrip(".") for line in moved]
        out[i - 1] = {
            **note,
            "elements": [*keep, {**last, "text": "\n".join([last["text"].rstrip(), *moved])}],
        }
        out[i : i + 1] = rich.blocks(
            "\n".join([lines[0], *(line for line in lines[1:] if line not in moved)])
        )
    return {**m, "blocks": out}


# The lines a message ended with until 2026-12-04, each naming a command or a page to look
# at: the step ("내 현황: `usage ...`", a record's until 2026-12-03, a DM's until
# 2026-12-04) and the I/O DM's pointer to the docs. In Markdown (a block) and as the
# fallback shows them.
_STEP_LINES = (
    re.compile(r"내 현황: `?[^`\n]+`?"),
    re.compile(r"점유율 계산 방법: .+"),
)


def _is_pointer(line):
    return any(p.fullmatch(line.strip()) for p in _STEP_LINES)


def _step_dropped(m):
    """A message states facts and names no command or page to look at (the line was read
    by no one): each such line (_STEP_LINES) goes from a message's text blocks, its small print and its
    fallback; the Home tab and the docs' page of the rule show where a person stands."""
    out = []
    for block in m["blocks"]:
        if block.get("type") == "rich_text":
            lines = rich.markdown(block).split("\n")
            kept = [line for line in lines if not _is_pointer(line)]
            if len(kept) != len(lines):
                if any(line.strip() for line in kept):
                    out += rich.blocks("\n".join(kept).strip("\n"))
                continue
        elif block.get("type") == "context":
            elements = block.get("elements") or []
            kept = [e for e in elements if not _is_pointer(e.get("text") or "")]
            if len(kept) != len(elements):
                if kept:
                    out.append({**block, "elements": kept})
                continue
        out.append(block)
    text = "\n".join(line for line in m["text"].split("\n") if not _is_pointer(line))
    return {**m, "text": text, "blocks": out}


# A held request's line once decided, in its place (cluster_bot.blocks.decided_admin,
# 2026-11-28 to 29): who, what was asked, how it went.
_DECIDED = re.compile(r"(Approved|Denied) by (\S+): (.+?)(?:\. (Done\.|Failed: .*))?")


def _request_kept(m):
    """A decided request reads as the request, its line below (cluster_bot.blocks.decided,
    2026-11-29: an edit never takes a record away). Who asked was no longer in it: it
    cannot be said again."""
    rt = [b for b in m["blocks"] if b.get("type") == "rich_text"]
    found = _DECIDED.fullmatch(rich.markdown(rt[0])) if len(rt) == 1 == len(m["blocks"]) else None
    if not found:
        return m
    verb, by, what, how = found.groups()
    line = f"{verb} by {by}." + (f" {how}" if how else "")
    return {**m, "text": f"Approval needed: {what}\n{line}",
            "blocks": [rich.section(f"**Approval needed**: {what}"), rich.section(line)]}  # fmt: skip


def _approval_headline(m):
    """A held request under the headline every message of the administrators' channel has
    (cluster_bot.blocks.held_admin): its first line held both until 2026-12-26."""
    out = []
    for block in m["blocks"]:
        said = rich.markdown(block) if block.get("type") == "rich_text" else ""
        if said.startswith(f"**{shared.APPROVAL}**: "):
            out += [cards.title(shared.APPROVAL), rich.section(said.split(": ", 1)[1])]
        else:
            out.append(block)
    return {**m, "blocks": out}


# The fold notice before it named the hour's end (slack.FOLD_TEXT, 2026-11-28), by
# language: the hour is its key's (slack.marked: "fold YYYY-MM-DD HH").
EARLIER_FOLDS = {
    "ko": r"한 시간에 메시지가 (\d+)개를 넘어, 이번 시간의 나머지는 이 스레드에 있습니다\.",
    "en": r"More than (\d+) messages within the hour: the rest of this hour's are in this thread\.",
}


def _fold_until(m):
    """A fold notice naming the hour's end (slack.FOLD_TEXT), from its key's hour."""
    key = key_of(m) or ""
    if not key.startswith("fold "):
        return m
    for language, earlier in EARLIER_FOLDS.items():
        found = re.fullmatch(earlier, m["text"])
        if found:
            until = f"{(int(key[-2:]) + 1) % 24:02d}:00"
            return {**m, **rich.message(FOLD_TEXT[language].format(n=found[1], until=until))}
    return m


# The dates a message wrote without their year until 2026-12-07 (owner: one form for
# every date a message shows, cluster_tools.dates): the weekly status message's period
# after its title, and the disk card's last report of a host. The year is the one the
# message was posted in (its ts), or its header's date; a month and day past that moment
# are the year before.
_NO_YEAR_PERIOD = re.compile(
    rf"({re.escape(status_english.STATUS['weekly'])} {{1,2}})(\d\d-\d\d)((?: \d\d:\d\d)?) ~ (\d\d-\d\d)((?: \d\d:\d\d)?)"
)
_NO_YEAR_REPORT = re.compile(r"\(마지막 보고 (\d\d-\d\d) (\d\d:\d\d)\)")
_DATED = re.compile(r"\d{4}-\d\d-\d\d")


def _years(m):
    """Each date M wrote without its year (_NO_YEAR_PERIOD, _NO_YEAR_REPORT) with it, as
    cluster_tools.dates writes it today; without a ts or a dated header it stays."""
    head = next((b["text"]["text"] for b in m["blocks"] if b.get("type") == "header"), "")
    dated = _DATED.search(head)
    if m.get("ts"):
        at = datetime.fromtimestamp(float(m["ts"]))
    elif dated:
        at = datetime.strptime(dated[0], "%Y-%m-%d")
    else:
        return m

    def year(month_day):
        return f"{at.year - (month_day > f'{at.month:02d}-{at.day:02d}')}-{month_day}"

    def change(text):
        text = _NO_YEAR_PERIOD.sub(lambda f: f"{f[1]}{year(f[2])}{f[3]} ~ {year(f[4])}{f[5]}", text)
        return _NO_YEAR_REPORT.sub(lambda f: f"(마지막 보고 {year(f[1])} {f[2]})", text)

    return _texts_changed(m, change)


# A time to come written as a clock alone until 2026-12-07 (owner: a moment on another
# day than the message's says its date, cluster_tools.dates.moment): an idle job's
# cancel, the I/O cancel, a refused login's end, the fold's end and a maintenance
# window's end. Each (pattern with the clock as "c", whether the date is written with
# its weekday, as the maintenance notices write a day).
def _fold_end(language):
    before, after = FOLD_TEXT[language].split("{until}")
    return (
        re.escape(before).replace(re.escape("{n}"), r"\d+") + r"(?P<c>\d\d:\d\d)(?=" + re.escape(after) + ")"
    )


FUTURE_CLOCKS = (
    (r"자동 취소 예정: (?P<c>\d\d:\d\d)(?= \(유휴 지속 시\))", False),
    (r"\(지속 시 (?P<c>\d\d:\d\d)\)", False),
    (r"(?P<c>\d\d:\d\d)까지 새 접속 거부", False),
    (r"새 SSH 접속 차단: (?P<c>\d\d:\d\d)까지", False),
    (_fold_end("en"), False),
    (_fold_end("ko"), False),
    (r"종료 예정 (?P<c>\d\d:\d\d)(?![\d(])", True),
)


def _next_day_clocks(m):
    """Each time to come of FUTURE_CLOCKS that a clock alone set before the message's own
    moment (its ts): the next day's, its date said as cluster_tools.dates.moment says it.
    Without a ts it stays."""
    if not m.get("ts"):
        return m
    posted = datetime.fromtimestamp(float(m["ts"]))

    def dated(found, weekday):
        if re.search(r"(?:\d{4}-\d\d-\d\d|\(\S\)) $", found.string[: found.start("c")]):
            return found[0]  # its day said already
        hour, minute = map(int, found["c"].split(":"))
        at = posted.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at >= posted.replace(second=0, microsecond=0):
            return found[0]
        shown = dates.moment(at + timedelta(days=1), posted, weekday=weekday)
        return (
            found[0][: found.start("c") - found.start()] + shown + found[0][found.end("c") - found.start() :]
        )

    def change(text):
        for pattern, weekday in FUTURE_CLOCKS:
            text = re.sub(pattern, lambda f, w=weekday: dated(f, w), text)
        return text

    return _texts_changed(m, change)


# Each header of the administrators' messages that held a count until 2026-12-07 (owner:
# a title is a name, how many the first line below it): (pattern, match -> (today's
# name, the line)).
COUNTED_TITLES = (
    (r"Idle GPU use (\d+) weeks running",
     lambda m: (usage_report.REPEATERS_TITLE, usage_report.repeat_weeks(int(m[1])))),
)  # fmt: skip


def _count_below_title(m):
    """A header that held its count (COUNTED_TITLES) as today's: the name alone, the count
    the line right below it."""
    out = []
    for block in m["blocks"]:
        text = block["text"]["text"] if block.get("type") == "header" else None
        found = next(
            ((re.fullmatch(p, text), f) for p, f in COUNTED_TITLES if text and re.fullmatch(p, text)), None
        )
        if found:
            name, line = found[1](found[0])
            out += [cards.title(name), *rich.blocks(line)]
        else:
            out.append(block)
    return {**m, "blocks": out}


def _day_log(m):
    """A day log's day message of an earlier look, its count in its title or its name
    another (cluster_tools.cards.EARLIER_DAY_LOGS), as cards.day_log writes it today: its
    name and day the header, how many the first line."""
    for key, patterns in cards.EARLIER_DAY_LOGS.items():
        for pattern in patterns:
            found = re.fullmatch(pattern, m["text"])
            if found:
                text, blocks = cards.day_log(key, found["day"], int(found["count"]))
                return {**m, "text": text, "blocks": blocks}
    return m


def _dividers(m):
    """A divider only between two parts (cluster_tools.rich.dividers), as every message
    is posted since 2026-12-09: none under the title, first, last or twice."""
    return {**m, "blocks": rich.dividers(m["blocks"])}


_FACT = re.compile(r"\*(?P<name>[^*\n]+)\*\n(?::\w+: )?(?P<value>.+)")


def _first_line(m):
    """A GPU usage message of a day whose first line says its card's facts
    (usage_report.first_line, one form on every cluster since 2026-12-24): earlier ones
    said some of them, in words of their own."""
    head = next((b["text"]["text"] for b in m["blocks"] if b.get("type") == "header"), "")
    day = _DAY_HEAD.fullmatch(head)
    fields = next((b["fields"] for b in m["blocks"] if b.get("type") == "section" and b.get("fields")), [])
    facts = [_FACT.fullmatch(f["text"]) for f in fields]
    if not day or not facts or not all(facts) or "GPUs allocated" not in facts[0]["name"]:
        return m
    when = " ".join(filter(None, day.groups()))
    return {**m, "text": usage_report.first_line(when, [(f["name"], f["value"]) for f in facts])}


# The small print of the status channel's messages until 2026-12-26, a line each, in the
# English every earlier one has by now: what goes for good, and what today's message says in
# a part of its own (_no_small_print).
_GONE_PRINT = re.compile(
    r"Idle: an allocated GPU .+|Usage by user(?: and cleanup candidates)? in the thread\."
    r"|Project: a directory whose people share one limit\.|" + re.escape(earlier_titles.OUTSIDE_NOTE)
)
_RUN_PRINT = re.compile(
    r"(?:Updated hourly\. (?:Hourly records|Each server) in the thread\.|From (?P<hours>\d+) hourly records?\.)"
    r"(?: No answer: (?P<silent>.+)\.)?(?: <(?P<url>[^|>]+)\|Grafana>)?"
)
_SILENT_PRINT = re.compile(r"No answer: (.+)\.")
_STALE_PRINT = re.compile(r"No recent report: (.+)")
_LIMITS_PRINT = re.compile(r"Limits start (.+?) \((.+)\)")
_OTHERS_PRINT = re.compile(rf"{re.escape(OTHERS_TITLE)}: root, services, ended accounts\. Total (\S+)")
_FOLDERS_PRINT = re.compile(r"Folders unused for over (\d+) days, the largest and longest unused first\.")
_WEEKS_PRINT = re.compile(r"Thresholds: (\S+) idle GPU-hours and (\S+) of the hours held, each week\.")
_WEEKS = re.compile(r"\d+ weeks? running")


def _in_last(blocks, change):
    """BLOCKS with CHANGE(its Markdown) as the last of them, a table's part."""
    if not blocks or blocks[-1].get("type") != "rich_text":
        return blocks
    return [*blocks[:-1], *rich.blocks(change(rich.markdown(blocks[-1])))]


def _with_total(total):
    """A change of a part's table of accounts: TOTAL as its last row (disk_report.render)."""

    def change(md):
        label, body = _TABLE.fullmatch(md).groups()
        rows = [(*_CELLS.split(line.strip()), "")[:3] for line in body.split("\n")[1:]]
        return f"{label}\n{cards.grid(('account', 'used', 'day'), [*rows, ('Total', total, '')])}"

    return change


def _no_small_print(m):
    """A status message without the small print it ended on: an explanation goes, what the
    message lacks and a limit to come are parts of their own, a table's own note is in the
    table or above it, the Grafana link is the Dashboard line (cluster_tools.cards missing,
    dashboard)."""
    out, lacks, ahead, url, found = [], [], [], "", False
    for block in m["blocks"]:
        if block.get("type") != "context":
            out.append(block)
            continue
        left, lines = [], _said(block).split("\n")
        for line in lines:
            run, others = _RUN_PRINT.fullmatch(line), _OTHERS_PRINT.fullmatch(line)
            silent, stale = _SILENT_PRINT.fullmatch(line), _STALE_PRINT.fullmatch(line)
            limits, folders = _LIMITS_PRINT.fullmatch(line), _FOLDERS_PRINT.fullmatch(line)
            weeks = _WEEKS_PRINT.fullmatch(line)
            if run:
                url = run["url"] or url
                short = usage_report.DAY_HOURS - int(run["hours"] or usage_report.DAY_HOURS)
                if short > 0:
                    lacks.append(f"{cards.counted(short, 'hour', 'hours')} of the day without a record")
                lacks += [f"{name}: no answer" for name in (run["silent"] or "").split(", ") if name]
            elif line == "No records.":
                lacks.append("The whole day: no hourly record")
            elif silent:
                lacks += [f"{name}: no answer" for name in silent[1].split(", ")]
            elif stale:
                lacks += [
                    re.sub(r"(\S+) \(last (.+)\)", r"\1: last figures \2", x) for x in stale[1].split(", ")
                ]
            elif limits:
                ahead.append(f"- {limits[2]} from {limits[1]}")
            elif others:
                out = _in_last(out, _with_total(others[1]))
            elif folders:
                said = f"Folders nobody has used for over {folders[1]} days"
                out = _in_last(out, lambda md, said=said: md.replace("**\n", f"**\n{said}\n\n", 1))
            elif weeks:
                since = f", each with over {weeks[1]} idle GPU-hours and {weeks[2]} of the hours held"
                out = [
                    rich.blocks(rich.markdown(b) + since)[0]
                    if b.get("type") == "rich_text" and _WEEKS.fullmatch(rich.markdown(b))
                    else b
                    for b in out
                ]
            elif not _GONE_PRINT.fullmatch(line):
                left.append(line)
        found = found or left != lines
        if left == lines:
            out.append(block)
        elif left:
            out.append({**block, "elements": [{**block["elements"][0], "text": "\n".join(left)}]})
    if not found:
        return m
    if ahead:
        out += cards.part(cards.TITLES["limits_ahead"], "\n".join(ahead))
    return {**m, "blocks": [*out, *cards.missing(lacks), *cards.dashboard(url)]}


# The words of the administrators' notice of repeated idle GPU use until 2026-12-26.
_REPEATERS = (
    (r"(?m)^\*\*What to do\*\*$", "**To do**"),
    (r"(?<=` \()(?!1 )(\d+) GPU(?=\))", r"\1 GPUs"),
    (r"- Message them with these numbers and ask what the jobs wait on\.",
     "- Send them these numbers and ask what the jobs wait for."),
    (r"- Check their jobs \(`sq`, the Grafana job panels\) for GPUs held while the work runs on CPU or "
     r"waits for input; suggest splitting CPU and GPU stages \(--dependency\) or fewer GPUs\.",
     "- See with `sq` and the dashboard whether the GPUs are held while the work runs on the CPU or waits "
     "for input. Suggest a job of its own for each stage (`--dependency`), or fewer GPUs."),
    (r"- If it goes on, agree a limit with them \(their QoS\) or cancel the jobs that hold GPUs idle\.",
     "- If it goes on, agree on a limit with them or cancel the jobs that leave GPUs idle."),
)  # fmt: skip


def _repeaters(m):
    """The notice of repeated idle GPU use in today's words (usage_report.render_repeaters)."""
    head = next((b["text"]["text"] for b in m["blocks"] if b.get("type") == "header"), "")
    if head != usage_report.REPEATERS_TITLE:
        return m
    blocks = []
    for b in m["blocks"]:
        md = said = rich.markdown(b) if b.get("type") == "rich_text" else ""
        for old, new in _REPEATERS:
            md = re.sub(old, lambda f, new=new: f.expand(new) if "\\1" in new else new, md)
        blocks += rich.blocks(md) if md != said else [b]
    return {**m, "blocks": blocks}


_UNDATED = re.compile(
    rf"^((?:\*\*)?(?::[a-z_]+: )?)({'|'.join(map(re.escape, earlier_titles.UNDATED.values()))})(?= )"
)
_OUTSIDE = r"(?! outside Slurm)"
_OUTSIDE_FACT = re.compile(rf"^(\*Unmanaged GPU(?: hours|s)\*\n[\d,.]+h?)(?![\d,.h]){_OUTSIDE}")
_OUTSIDE_SAID = re.compile(
    rf"(Unmanaged GPU(?: hours|s) [\d,.]*\d\h?)(?=[ ,]|$){_OUTSIDE}".replace(r"\h", "h")
)


def _dated_status(m):
    """A status message's title with its period's word (cards.DAILY), and its figures outside
    Slurm saying so."""

    def titled(text):
        text = _UNDATED.sub(lambda t: f"{t[1]}{cards.DAILY} {t[2]}", text or "")
        return _OUTSIDE_SAID.sub(r"\1 outside Slurm", text)

    blocks = []
    for b in m["blocks"]:
        if b.get("type") == "header":
            b = {**b, "text": {**b["text"], "text": titled(b["text"]["text"])}}
        elif b.get("fields"):
            fields = [{**f, "text": _OUTSIDE_FACT.sub(r"\1 outside Slurm", f["text"])} for f in b["fields"]]
            b = {**b, "fields": fields}
        blocks.append(b)
    return {**m, "text": titled(m["text"]), "blocks": blocks}


# What a later look changed, oldest first: (name, since, apply(message) -> message), a
# message {"text", "blocks", "attachments", "metadata"} (the metadata only read).
RULES = (
    Rule("no mark before a section's name", "2026-11-30", _unmarked_heads),
    Rule("today's marks", "2026-11-30", _todays_marks),
    Rule("the fold's hour", "2026-11-29", _fold_until),
    Rule("a limit's start in the note", "2026-11-29", _announced),
    Rule("a decided request kept", "2026-11-29", _request_kept),
    Rule("a request's headline", "2026-12-26", _approval_headline),
    Rule("today's words", "2026-11-30", _todays_words),
    Rule("a day log titled by its name", "2026-12-07", _day_log),
    Rule("a count below its title", "2026-12-07", _count_below_title),
    Rule("each date with its year", "2026-12-07", _years),
    Rule("a time to come on its day", "2026-12-07", _next_day_clocks),
    Rule("the accounts' total in the note", "2026-12-03", _others_total),
    Rule("the time in the header", "2026-11-30", _time_in_header),
    Rule("the thread's lists in the note", "2026-11-30", _pointer_in_note),
    Rule("sections divided", "2026-11-30", _sections),
    Rule("no step line", "2026-12-04", _step_dropped),
    Rule("parts dropped", min(DROPPED.values()), _dropped),
    Rule("the status channel in English", "2026-12-24", _in_english, contextual=True),
    Rule("the period in the title", "2026-12-26", _dated_status),
    Rule("no small print", "2026-12-26", _no_small_print),
    Rule("the words of repeated idle use", "2026-12-26", _repeaters),
    Rule("the first line from the card's facts", "2026-12-24", _first_line),
    Rule("places not shown", "2026-12-02", _unshown_places, contextual=True),
    Rule("top users from the thread", "2026-12-02", _disk_tops, contextual=True),
    Rule("GPU-hours from Prometheus", "2026-12-03", _gpu_hours, contextual=True),
    Rule("a source's GPU-hours from Prometheus", "2026-12-22", _source_hours, contextual=True),
    Rule("a site's disks from Prometheus", "2026-12-22", _site_disks, contextual=True),
    Rule("shared places by their path", "2026-12-03", _shared_by_path, contextual=True),
    # Last: whatever the rules above added or took, a divider only between two parts.
    Rule("dividers only between parts", "2026-12-09", _dividers),
)


def _said_now(message, ctx):
    """MESSAGE in today's words alone (the rules that need no figures of the cluster's)."""
    m = {**message, "text": message.get("text") or "", "blocks": message.get("blocks") or [],
         "attachments": message.get("attachments") or []}  # fmt: skip
    for change in (_todays_words, _time_in_header):
        m = change(m)
    return _in_english(m, ctx)


def restyled(message, ctx=Context()):
    """(message {"text", "blocks", "attachments", "metadata", "ts"}, [rule names]) of
    MESSAGE under RULES, CTX what the cluster stands at (context()); no names when none
    applies. Its ts dates a header that names no year (the week's). The pinned list of open
    alerts is no earlier message: its service writes it anew whenever it changes."""
    m = {"text": message.get("text") or "", "blocks": message.get("blocks") or [],
         "attachments": message.get("attachments") or [], "metadata": message.get("metadata"),
         "ts": message.get("ts")}  # fmt: skip
    if key_of(message) == alert_notices.OPEN_KEY:
        return m, []
    if ctx.status:  # what the message is judged by, in the words the rules below know
        ctx = ctx._replace(parent=ctx.parent and _said_now(ctx.parent, ctx),
                           thread=tuple(_said_now(r, ctx) for r in ctx.thread))  # fmt: skip
    applied = []
    for rule in RULES:
        new = rule.apply(m, ctx) if rule.contextual else rule.apply(m)
        if new != m:
            applied.append(rule.name)
            m = new
    return m, applied


# What each message found is (kind()): the bot's message in the channel, a page of what it
# keeps up to date, a record in a thread, or a copy of an earlier look the first restyle
# posted; OTHERS, a message the bot did not post.
MESSAGE, PAGE, RECORD, COPY, OTHERS = "message", "page", "record", "earlier-look copy", "others'"
# A reply a rule leaves with no block: every part of it one the code no longer writes.
EMPTIED = "emptied reply"
KINDS = (MESSAGE, PAGE, RECORD, COPY)
# The key the first restyle (2026-11-30) recorded its copies under (slack.revise): its
# own, then the ts of the message it edited.
COPY_KEY = "restyle "
# Slack's chat.update and chat.delete are Tier 3 methods (about 50 a minute): one call this often.
PAUSE = 1.2
# Who the delete log names for the copies a restyle deleted (cluster_bot.remove).
RESTYLE = "the owner's restyle (cluster-bot restyle)"


def kind(m, parent, ids):
    """What M is (KINDS, or OTHERS): PARENT the ts of the message it replies to, or None."""
    if not is_own(m, ids):
        return OTHERS
    if parent is None:
        return MESSAGE
    if (recorded(m) or "").startswith(COPY_KEY):
        return COPY
    return PAGE if is_page(m) else RECORD


def found(slack, cid):
    """[(message, parent ts or None)]: every message in channel CID, and every reply under
    each with a thread, a deleted message's (Slack's tombstone) too: the bot's replies
    stand under whoever began the thread."""
    out = []
    for m in history(slack, cid):
        out.append((m, None))
        if m.get("reply_count"):
            out += [(r, m["ts"]) for r in replies(slack, cid, m["ts"])]
    return out


def _delete_log(cid, copies):
    """The delete log's entry for the earlier-look COPIES deleted in channel CID: one line
    each, which message it copied (that message stands, restyled, every fact in it)."""
    head = (f"**{RESTYLE}** deleted {len(copies)} copies of an earlier look in <#{cid}>: "
            "each copied a message that stands, restyled, with every fact in it")  # fmt: skip
    lines = "\n".join(f"- `{m['ts']}`, of `{(recorded(m) or '').split()[1]}`" for m in copies)
    return pages(rich.plain(head), rich.blocks(f"{head}\n{lines}"))


def _emptied_log(cid, emptied):
    """The delete log's entry for the replies EMPTIED in channel CID: each held only parts
    the code no longer writes, gone from every message alike (DROPPED, Context.hidden)."""
    head = (f"**{RESTYLE}** deleted {len(emptied)} replies left with no block in <#{cid}>: "
            "each held only parts the code no longer writes")  # fmt: skip
    lines = "\n".join(f"- `{m['ts']}`, under `{m.get('thread_ts')}`" for m in emptied)
    return pages(rich.plain(head), rich.blocks(f"{head}\n{lines}"))


def context(log, rules_path=None, now=None):
    """The Context of a run: the places the disk report no longer shows, from Prometheus
    as the report reads it (cluster_tools.rules' prometheus_url). Without it, LOG says so
    and no place is taken out."""
    from cluster_tools import disk_report, prometheus, rules, site

    try:
        cfg = rules.load_config(rules_path or rules.PATH)
        url = cfg.get("prometheus_url")
        prom = prometheus.Prometheus(url) if url else None
        data = disk_report.collect(prom, now or time.time()) if prom else None
    except Exception as e:  # noqa: BLE001 - restyle the rest; say why the places stay
        log(f"the disk report's places are not known ({rules.reason(e)}): none is taken out")
        return Context()
    threshold = (cfg.get("gpu_idle") or {}).get("idle_util_threshold")
    report, sources = None, ()
    if site.info().get("status_site"):  # of every source, as the report reads them
        try:
            report = usage_report.load_config(usage_report.CONFIG)
            sources = tuple(s.name for s in report["sources"])
        except Exception as e:  # noqa: BLE001 - restyle the rest; say why the lists stay
            log(f"the site's sources are not known ({rules.reason(e)}): the GPU messages keep their lists")
    elif prom is None or threshold is None:
        log("the GPU-hours are not known (no Prometheus or GPU rule): the GPU messages keep their lists")

    @functools.lru_cache(maxsize=None)  # a message and its thread's pages: one window
    def hours(start, end):
        try:
            if report is None:
                return usage_report.collect_hours(prom, float(threshold), start, end)
            missing = []
            rows = usage_report.site_hours(report, start, end, missing, usage_report.PERIOD_TIMEOUT)
            if not missing:
                return rows
            log(f"the GPU-hours of {dates.minute(start)} are not all known ({'; '.join(missing)})")
        except Exception as e:  # noqa: BLE001 - that message keeps its list; say why
            log(f"the GPU-hours of {dates.minute(start)} are not known ({rules.reason(e)})")
        return None

    @functools.lru_cache(maxsize=None)  # a message and its thread's table: one time
    def disks(at):
        try:
            card, thread, about = usage_report.site_disks(report, at)
        except Exception as e:  # noqa: BLE001 - that message stays; say why
            log(f"the disks of {dates.minute(at)} are not known ({rules.reason(e)})")
            return None
        if about["lacks"]:
            log(f"the disks of {dates.minute(at)} are not all known (no answer: {', '.join(about['lacks'])})")
            return None
        return card, thread

    known = report is not None or (prom is not None and threshold is not None)
    return Context(hidden=tuple(disk_report.where(*k) for k in (data or {}).get("hidden", [])),
                   hours=hours if known else None, sources=sources, disks=disks if sources else None,
                   shared=tuple(disk_report.where(*k) for k in (data or {}).get("shared", [])))  # fmt: skip


def explained(m, ctx, applied):
    """One line on what restyle saw of M, a message of the bot's in a channel (--explain):
    its header, the start of its fallback, its parts, how many replies its thread gave and
    what CTX held, with the rules that applied: why a rule that needs the cluster's state
    (places, GPU-hours, the thread's tables) changed it or not, read from Slack as it is."""
    head = next((b["text"]["text"] for b in m.get("blocks") or [] if b.get("type") == "header"), "")
    parts = [n for n in map(_part_name, m.get("blocks") or []) if n is not None]
    return (f"saw {m['ts']}: header {head!r}, text {(m.get('text') or '')[:40]!r}, parts {parts}, "
            f"thread {len(ctx.thread)}, hidden {list(ctx.hidden)}, shared {list(ctx.shared)}, hours {'yes' if ctx.hours else 'no'}; "
            f"rules {applied or 'none'}")  # fmt: skip


def restyle(
    slack,
    channels,
    log,
    deletes=None,
    dry_run=True,
    pause=time.sleep,
    known=None,
    ctx=Context(),
    explain=False,
):
    """Restyle the bot's messages in CHANNELS ({role: name or ID}) and delete the copies
    of an earlier look, each line to LOG, the deletes logged in DELETES first
    (remove.log(); with none, no copy is deleted); DRY_RUN changes nothing. KNOWN
    names the integrations ({bot_id: what it is}, tidy.known); CTX is context()'s. A reply
    a rule leaves with no block (a thread's page that held only a part the code no longer
    writes) is deleted as a copy is, logged first. The number of messages changed or
    deleted (to change, to delete)."""
    ids, done, n = own(slack), set(), 0
    status = channel_id(slack, channels["status"]) if channels.get("status") else None
    verb = (lambda now, later: later) if dry_run else (lambda now, later: now)
    for role, name in sorted(channels.items()):
        if not name:
            continue
        cid = channel_id(slack, name)
        if cid in done:  # two roles may name one channel
            continue
        done.add(cid)
        try:
            messages = found(slack, cid)
        except Error as e:
            if "missing_scope" not in str(e):
                raise
            log(f"{name}: the history is not readable ({e}): import the app manifest")
            continue
        seen, changed, others, copies, emptied = Counter(), Counter(), Counter(), [], []
        threads, by_ts = {}, {m["ts"]: m for m, parent in messages if not parent}
        for m, parent in messages:
            if parent:
                threads.setdefault(parent, []).append(m)
        here = ctx._replace(status=cid == status)
        for m, parent in messages:
            what = kind(m, parent, ids)
            seen[what] += 1
            where = f"{name} {m['ts']}" + (f" (a {what} under {parent})" if parent else "")
            if what == COPY:
                copies.append(m)
                continue
            seen_ctx = (here._replace(parent=by_ts.get(parent)) if parent
                        else here._replace(thread=tuple(threads.get(m["ts"], ()))))  # fmt: skip
            new, applied = restyled(m, seen_ctx)
            if explain and not parent and what != OTHERS:
                log(f"{name} {explained(m, seen_ctx, applied)}")
            if not applied:
                continue
            if what == OTHERS:
                others[remove.whose(m, ids, known or {})] += 1
                continue
            if parent and m.get("blocks") and not new["blocks"]:
                emptied.append(m)  # nothing of it is written any more: deleted, logged
                continue
            changed[what] += 1
            log(f"{verb('restyled', 'would restyle')} {where}: {', '.join(applied)}")
            if not dry_run:
                # Its own mark kept: what finds it again (keep(), a log's count) reads it.
                slack.update(cid, m["ts"], new["text"], new["blocks"], m.get("metadata"),
                             attachments=new["attachments"] if m.get("attachments") else None,
                             old=m)  # fmt: skip
                pause(PAUSE)
        gone = {COPY: (copies, _delete_log), EMPTIED: (emptied, _emptied_log)}
        for what, (ms, entry) in gone.items():
            if ms and not dry_run:
                if deletes is None:
                    log(f"{name}: no delete log (slack_channels admin): {len(ms)} {what}s left")
                    ms.clear()
                else:  # logged first, then deleted (cluster_bot.remove: no delete unlogged)
                    deletes.record(slack, entry(cid, ms))
                    for m in ms:
                        delete(slack, cid, m["ts"])
                        pause(PAUSE)
            for m in ms:
                log(
                    f"{verb('deleted', 'would delete')} {name} {m['ts']} (an {what} under {m.get('thread_ts')})"
                )
        n += sum(changed.values()) + len(copies) + len(emptied)
        log(f"{name}: read " + ", ".join(f"{k} {seen[k]}" for k in (*KINDS, OTHERS))
            + "; " + verb("restyled ", "to restyle ") + ", ".join(f"{k} {changed[k]}" for k in (MESSAGE, PAGE, RECORD))
            + "; " + verb("deleted ", "to delete ") + f"{COPY} {len(copies)}"
            + (f", {EMPTIED} {len(emptied)}" if emptied else ""))  # fmt: skip
        for poster, count in sorted(others.items()):
            log(f"{name}: {count} in an earlier look posted by {poster}: not the bot's to edit "
                "(cluster-bot tidy --by-hand lists them, for an admin to delete)")  # fmt: skip
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cluster_bot.restyle", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("config", help="the bot's config.json")
    parser.add_argument("--dry-run", action="store_true", help="each message it would change; change nothing")
    parser.add_argument("--show", nargs="+", metavar="TS", default=[],
                        help="print each message TS (a channel's message or a reply), and its replies, as Slack holds it; change nothing")  # fmt: skip
    parser.add_argument("--explain", action="store_true",
                        help="with --dry-run: what it saw of each of the bot's messages and which rules applied")  # fmt: skip
    args = parser.parse_args(argv)
    if args.explain and not args.dry_run:
        parser.error("--explain reads only: give it with --dry-run")
    cfg = json.loads(Path(args.config).read_text())
    channels = (cfg.get("tidy") or {}).get("channels") or {}
    if not channels:
        parser.error(f"{args.config}: no channels (tidy.channels)")
    slack = Slack(Path(cfg["bot_token_file"]).read_text().strip(),
                  places={name: role for role, name in channels.items() if name}, tells=tells(cfg))  # fmt: skip
    admin = (cfg.get("channels") or {}).get("admin")
    if args.show:
        for name in sorted({n for n in channels.values() if n}):
            for m, parent in found(slack, channel_id(slack, name)):
                if m.get("ts") in args.show or parent in args.show:
                    print(json.dumps({"channel": name, "parent": parent, **{k: m.get(k) for k in
                                      ("ts", "text", "blocks", "metadata")}}, ensure_ascii=False))  # fmt: skip
        return 0

    def log(line):
        print(f"restyle: {line}")

    n = restyle(
        slack,
        channels,
        log,
        remove.log(admin),
        dry_run=args.dry_run,
        known=(cfg.get("tidy") or {}).get("known"),
        ctx=context(log),
        explain=args.explain,
    )
    print(f"restyle: {'would change' if args.dry_run else 'changed'} {n} messages"
          + ("; nothing changed" if args.dry_run else ""))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
