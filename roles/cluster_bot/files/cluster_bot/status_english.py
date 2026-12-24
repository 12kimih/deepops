"""The status channel's messages of before 2026-12-24 in English, its one language since
(cluster_tools.slack.LANGUAGE): what cluster_bot.restyle writes over each of them.

TITLES are the Korean names cluster_tools.cards.TITLES had last. The older rules of restyle
bring a message to them (WORDING); WORDS then takes the whole message to what the code
writes now. A list or a table of figures is drawn again from Prometheus where that can be
(restyle's contextual rules); WORDS says it in English where it cannot."""

import re

from cluster_tools import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    cards,
    dates,
    earlier_titles,
    i18n,
    io_report,
    usage_report,
    vocab,
)
from cluster_tools.render import span  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import FOLD_TEXT  # the cluster's library (PYTHONPATH, roles/cluster_bot)

# {report: its last Korean title} and {cards.TITLES' key: its Korean name}.
STATUS = {report: names[0] for report, names in earlier_titles.STATUS.items()}
TITLES = {
    "top_users": "상위 사용자",  # cards.TOP_TITLE
    "past_users": "경고 수준 초과 사용자",
    "past_projects": "경고 수준 초과 프로젝트",
    "per_user": "사용자별 사용량",
    "per_project": "프로젝트별 사용량",
    "other_accounts": "시스템 및 기타 계정",
    "cleanup": "정리 후보 폴더",
    "idle_jobs": "GPU 유휴 잡",
    "cancelled": "자동 취소 잡과 프로세스",
    "down_nodes": "중단 노드",
    "pending_jobs": "대기 중인 잡",
    "peak_pending_jobs": "최대 대기 중인 잡",
    "running_jobs": "사용자별 실행 중인 GPU 잡",
    "by_kind": "GPU 종류별 QoS별 사용량",
}
# A site's table of every mount, one page for all its servers.
MOUNTS_TITLE = "서버별 마운트별 사용량"
MOUNTS_ENGLISH = "Usage by server and mount"
# A place led its list's title ("master:/home 사용자별 사용량").
_PLACE = r"(?P<place>[^\s*:]*:?/[^\s*]*) "


def _counted(one, many):
    return lambda m: cards.counted(int(m[1]), one, many) + m[0][m.end(1) - m.start() :].partition("개")[2]


def _span(m):
    """A Korean duration (render.span) in English."""
    days, hours, minutes = (int((g or "0").replace(",", "")) for g in m.groups())
    with i18n.language(i18n.EN_LANG):
        return span(days * 86400 + hours * 3600 + minutes * 60)


def _facts():
    """A card's facts: their names, and their figures without a unit the name says."""
    outside = "outside_slurm"
    names = {
        "GPU 할당 시간": "GPU hours",
        "GPU 유휴 시간": "Idle GPU hours",
        "GPU 잡 사용자": "GPU job users",
        f"{outside} GPU 시간": usage_report.OUTSIDE_HOURS,
        f"{outside} GPU": usage_report.OUTSIDE_GPUS,
        "최대 GPU 할당": "Peak GPUs allocated",
        "평균 GPU 할당": "Average GPUs allocated",
        "평균 GPU 사용률": "Average GPU utilization",
        "GPU 할당": "GPUs allocated",
    }
    return [(rf"(?m)^\*{re.escape(old)}\*$", f"*{new}*") for old, new in names.items()]


def _titles():
    """Each title: a report's where it stands first, a list's wherever it is said, its place
    after it (cards.titled), the longer names first."""
    out = [
        (
            rf"^((?:\*\*)?(?:(?::[a-z_]+:|[^\w\s*]+) )?){re.escape(old)}(?= )",
            rf"\g<1>{cards.status_title(report)}",
        )
        for report, old in STATUS.items()
    ]
    for key, old in sorted(TITLES.items(), key=lambda item: -len(item[1])):
        new = cards.TITLES.get(key, cards.TOP_TITLE)
        out += [(_PLACE + re.escape(old), rf"{new}: \g<place>"), (re.escape(old), new)]
    return out


_N = r"(\d[\d,]*)"
_HOURS = r"(\d[\d,.]*)시간"
_LEVEL = r"(\S+?(?: files)?)"
IDLE = re.escape(TITLES["idle_jobs"])
CANCELLED = re.escape(TITLES["cancelled"])
PENDING = re.escape(TITLES["pending_jobs"])
_WINDOW = r"(?=[^\n]* (?:시작|연장|취소|종료): )"  # a maintenance window's line, its title first
WORDS = (
    # A maintenance window's lines (cluster_tools.maintenance_window).
    (rf"(?m)^GPU 노드 점검{_WINDOW}", "GPU node maintenance"),
    (rf"(?m)^(`[^`]+`) 점검{_WINDOW}", r"\1 maintenance"),
    (rf"(?m)^점검{_WINDOW}", "Maintenance"),
    (r"(?<=aintenance) 시작: (.+?), 종료 예정 ", r" started: \1, expected to end "),
    (r"(?<=aintenance) 연장: 종료 예정 ", " extended: expected to end "),
    (r"(?<=aintenance) 연장: 종료 시각 미정", " extended: no end time yet"),
    (r"(?<=aintenance) 취소: 진행하지 않음, 클러스터 사용 가능", " cancelled: nothing was done, the cluster is open"),
    (r"(?<=aintenance) 종료: (.+?), 클러스터 사용 가능", r" ended: \1, the cluster is open"),
    # The day of a date.
    (rf"(?<=\d-\d\d\()([{''.join(dates.WEEKDAYS)}])(?=\))", lambda m: dates.WEEKDAYS_EN[dates.WEEKDAYS.index(m[1])]),
    # What outside_slurm was called before 2026-12-21.
    (r"Slurm 잡 밖 GPU(?= )", "outside_slurm GPU"),
    (re.escape(MOUNTS_TITLE), MOUNTS_ENGLISH),
    # A column's header alone in its cell: a mount's figures, the hours by type and QoS.
    *((rf"(?m)^{old}$", cards.COLUMNS[key][0])
      for old, key in (("사용량", "used"), ("GPU 종류", "gpu"), ("GPU 시간", "hours"), ("유휴", "idle"))),
    (rf"파일 {_N}개", r"\1 files"),
    # The fallbacks and the hour's line.
    (r"GPU (\d+)/(\d+)장 할당 \((\d+%)\), 평균 GPU 사용률 ", r"GPUs allocated \1/\2 (\3), Average GPU utilization "),
    (r"(\d+/\d+) GPUs allocated \((\d+%)\), average utilization ", r"GPUs allocated \1 (\2), Average GPU utilization "),
    (r"GPU (\d+/\d+)장 \((\d+%)\) 할당", r"GPUs allocated \1 (\2)"),
    (r"GPU 알 수 없음 할당", "GPUs allocated unknown"),
    (r"outside_slurm GPU (\d+)장", rf"{usage_report.OUTSIDE_GPUS} \1"),
    (rf"outside_slurm GPU 시간 {_HOURS} \((\d+%)\)", rf"{usage_report.OUTSIDE_HOURS} \1h (\2 idle)"),
    (r"GPU 최대 (\d+/\d+)장, 평균 (\d+)장 할당, 평균 GPU 사용률 ", r"Peak GPUs allocated \1, Average GPUs allocated \2, Average GPU utilization "),
    (rf"GPU 할당 {_HOURS}, GPU 유휴 {_HOURS} \((\d+%)\)", r"GPU hours \1h, idle \2h (\3)"),
    (rf"(?m)^((?:- )?[^\s:]+): GPU {_HOURS}(?= \(유휴|$)", r"\1: \2h"),
    (r", 평균 GPU 사용률 ", ", Average GPU utilization "),
    (rf"{PENDING} {_N}개", _counted("pending job", "pending jobs")),
    (rf"{IDLE} {_N}개", _counted("idle GPU job", "idle GPU jobs")),
    (rf"{CANCELLED} (\d+)개", r"\1 auto-cancelled"),
    (rf"{io_report.IO_SHARE} (?=\S+ \d+%)", f"{i18n.EN[io_report.IO_SHARE]} "),
    (r"디스크 사용률 (?=\d+%)", "disk busy "),
    (r", 경고 수준 초과 (\d+)건", r", \1 over the warning level"),
    (r"스토리지 수치 없음|수치 없음", "no figures"),
    # The notes.
    (r"매시간 갱신\. 시간별 기록: 스레드\.", "Updated hourly. Hourly records in the thread."),
    (r"매시간 갱신\. 서버별: 스레드\.", "Updated hourly. Each server in the thread."),
    (rf"집계: 시간별 기록 {_N}건, 1시간 단위\.",
     lambda m: f"From {cards.counted(int(m[1]), 'hourly record', 'hourly records')}."),
    (r"GPU 유휴 시간: 할당받은 GPU의 사용률이 (.+?)였던 시간, 1분 단위 집계\.",
     r"Idle: an allocated GPU at \1 utilization, counted by the minute."),
    (r"(\d[\d.]*%) 이하", r"\1 or less"),
    (r"응답 없음: ", "No answer: "),
    (r"최근 보고 없음: ", "No recent report: "),
    (r"\(마지막 보고 ", "(last "),
    (r"한도 적용 시작: ", "Limits start "),
    (r"서버별, 마운트별 사용량: 스레드\.", f"{cards.TITLES['per_user']} in the thread."),
    (rf"{TITLES['per_user']}, {TITLES['cleanup']}: 스레드",
     f"{cards.TITLES['per_user']} and {cards.TITLES['cleanup'].lower()} in the thread."),
    (r"root, 서비스 계정, 종료된 계정", "root, services, ended accounts"),
    (r"(?<=ended accounts\. )합계 ", "Total "),
    (r"프로젝트: 한도를 공유하는 디렉터리", "Project: a directory whose people share one limit."),
    (r"미사용 기간 (\d+)일 초과 폴더, 크고 오래된 순",
     r"Folders unused for over \1 days, the largest and longest unused first."),
    (r"(?m)^기록 없음$", "No records."),
    (r"(?<=: )기록 없음$", "no records"),
    (r"(?m)^GPU 잡 없음$", "No GPU jobs"),
    # A disk's line, a level's row.
    (r"남은 공간 (\S+) \(전체 ([^()]+)\)", r"\1 free of \2"),
    (r", 어제보다 ([+-]?[^\s,]+)", r", \1 in a day"),
    (rf"경고 수준 {_LEVEL} 초과, 한도 {_LEVEL}(?=\)|$)", r"over the warning level \1, limit \2"),
    (rf"경고 수준 {_LEVEL} 초과", r"over the warning level \1"),
    (rf"한도 {_LEVEL} 초과", r"over the limit \1"),
    (rf"한도 {_LEVEL} 도달", r"at the limit \1"),
    # The idle jobs and who runs what.
    (r"_기준: 할당된 GPU 중 하나라도 사용률이 (\S+)시간 넘게 (\S+(?: or less)?) \(이상 감지 GPU 제외\)_",
     r"_Rule: any allocated GPU at \2 for over \1 h (faulty GPUs aside)_"),
    (r"_기준: 할당된 모든 GPU의 사용률이 (\S+)시간 넘게 (\S+(?: or less)?)_",
     r"_Rule: every allocated GPU at \2 for over \1 h_"),
    (r"기준: 모든 GPU 사용률 (\S+(?: or less)?), (\S+)시간 넘게 지속", r"Rule: every allocated GPU at \1 for over \2 h"),
    (r"(?m)^(- [^:\n]+): 잡 (\d+)개, GPU (\d+)장$",
     lambda m: f"{m[1]}: {cards.counted(int(m[2]), 'job', 'jobs')}, {cards.counted(int(m[3]), 'GPU', 'GPUs')}"),
    (r"(?m)^(- \S+)  잡 (\d+)개$", lambda m: f"{m[1]}: {cards.counted(int(m[2]), 'job', 'jobs')}"),
    (r"(?m)^(\s*- `[^`]+`: )(?:GPU|(\S+)) (\d+)장 중 (\d+)장 유휴, (.+?), (.+?)째 실행 중$",
     lambda m: f"{m[1]}{m[2] + ', ' if m[2] else ''}{m[4]} of {m[3]} GPUs idle, {m[5]}, running for {m[6]}"),
    (r"(?m)^(\s*- `[^`]+`: )(?:GPU|(\S+)) (\d+)장, (.+?), (.+?)째 실행 중$",
     lambda m: f"{m[1]}{m[2] + ', ' if m[2] else ''}{cards.counted(int(m[3]), 'GPU', 'GPUs')}, {m[4]}, running for {m[5]}"),
    (r"`프로세스 ([^`]+)`", r"`process \1`"),
    *_facts(),
    *_titles(),
    # A fact's figure alone on its line, its unit in its name.
    (r"(?m)^((?::[a-z_]+: )?\d+)개, GPU (\d+)장$", lambda m: f"{m[1]} ({cards.counted(int(m[2]), 'GPU', 'GPUs')})"),
    (r"(?m)^((?::[a-z_]+: )?\d+(?:/\d+)?)(?:장|개|대|명)(?= \(|$)", r"\1"),
    (rf"(?m)^(\*{re.escape(usage_report.OUTSIDE_HOURS)}\*\n){_HOURS} \((\d+%)\)$", r"\1\2h (\3 idle)"),
    (rf"{_HOURS}(?= \((?:유휴 )?\d+%)", r"\1h"),
    (rf"(?m)(?:(?<=^)|(?<=, )){_HOURS}(?=$|,)", r"\1h"),
    (r"\(유휴 (\d+%)\)", r"(\1 idle)"),
    (r"알 수 없음", usage_report.UNKNOWN),
    # A header's day or moment.
    (r"(?<=\d\d:\d\d) 기준(?=\)?$)", ""),
    (r" 자세히(?= \(|$)", " details"),
    # What is left of a duration, and the use outside Slurm in a table.
    (r"(?<![\w.])(?:(\d[\d,]*)일 ?)?(?:(\d+)시간 ?)?(?:(\d+)분)?(?<=[일간분])(?=[\s,)`]|$)", _span),
    (r"\boutside\\?_slurm\b", vocab.OUTSIDE_SLURM),  # escaped in Markdown
    (FOLD_TEXT["ko"].format(n=r"(\d+)", until="(.+?)"), FOLD_TEXT["en"].format(n=r"\1", until=r"\2")),
)  # fmt: skip


def words(text):
    """TEXT, a status message's or a cell's of its tables, in English."""
    for old, new in WORDS:
        text = re.sub(old, new, text)
    return text
