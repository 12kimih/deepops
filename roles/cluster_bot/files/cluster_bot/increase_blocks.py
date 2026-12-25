"""The Slack forms, answers and list of temporary larger disk limits (cluster_bot.increase):
the forms and what a person is told in Korean, the list in the status channel in English."""

from cluster_tools import cards, dates, disk_increase, rich  # the cluster's library (PYTHONPATH)
from cluster_tools.render import size
from cluster_tools.slack import escape, pages

from .blocks import field

DAY = disk_increase.DAY
WHY = {
    disk_increase.MAX: "최대 기간",
    disk_increase.HANDOVER: "다음 대기자에게 양보",
    disk_increase.FULL: "스토리지 사용률 기준 초과",
}
WHY_EN = {
    disk_increase.MAX: "longest time reached",
    disk_increase.HANDOVER: "handed over to the next in line",
    disk_increase.FULL: "the filesystem is too full",
}


def _view(callback, submit, blocks):
    return {
        "type": "modal", "callback_id": callback,
        "title": {"type": "plain_text", "text": "스토리지 임시 증량"},
        "submit": {"type": "plain_text", "text": submit},
        "close": {"type": "plain_text", "text": "취소"},
        "blocks": blocks,
    }  # fmt: skip


def ask_form(filesystem, now, longest):
    """The request, with the rule NOW (disk_increase.listing) and who has one."""
    rule = now["rule"]
    text = "\n".join([
        f"- 승인 없이 {filesystem} 한도가 {size(rule['amount'])} 늘어납니다. 동시에 {rule['places']}명까지 쓸 수 있습니다 "
        f"(지금 사용 {len(now['running'])}명, 대기 {len(now['waiting'])}명).",
        f"- 자리나 {filesystem}의 여유가 부족하면 대기했다가 자동으로 시작합니다. 최근 1년 동안 적게 쓴 사람이 먼저입니다.",
        f"- {rule['guaranteed_days']}일은 보장되고 최장 {rule['max_days']}일입니다. "
        f"끝나기 {rule['notice_days']}일 전에 DM으로 알려 드립니다.",
        "- 사유는 현황 채널에 공개됩니다.",
    ])  # fmt: skip
    return _view("increase.ask", "신청", [
        *rich.blocks(text),
        field("reason", "사유", {"type": "plain_text_input", "max_length": longest}),
    ])  # fmt: skip


def back_form(filesystem, row):
    """What the person has, and giving it back."""
    if not row["started"]:
        text = f"{filesystem} 임시 증량을 기다리는 중입니다 ({dates.day(row['asked'])} 신청)."
    elif row["ends"]:
        text = f"{filesystem} 임시 증량을 쓰는 중이고 {dates.minute(row['ends'])}에 끝납니다."
    else:
        text = f"{filesystem} 임시 증량을 쓰는 중입니다 ({dates.day(row['started'])} 시작)."
    kept = (f"반납하면 한도가 바로 {size(row['limit'])}로 돌아갑니다. "
            "그보다 많이 쓰고 있으면 줄일 때까지 새로 쓸 수 없습니다.")  # fmt: skip
    return _view("increase.back", "반납", rich.blocks(text + ("\n" + kept if row["started"] else "")))


def started(filesystem, row, rule):
    start = row["started"]
    return (f"{filesystem} 임시 증량 시작: 한도 {size(row['limit'])} → {size(row['limit'] + row['amount'])}, "
            f"{dates.day(start + rule['guaranteed_days'] * DAY)}까지 보장, "
            f"최장 {dates.day(start + rule['max_days'] * DAY)}. 종료 {rule['notice_days']}일 전 DM 알림.")  # fmt: skip


def waiting(filesystem, place):
    return f"{filesystem} 임시 증량 대기: {place}번째. 시작 시 DM 알림."


def event(filesystem, e, now):
    """What the person of the event E (disk_increase) is told."""
    if e["kind"] == disk_increase.STARTED:
        return started(filesystem, e, now["rule"])
    if e["kind"] == disk_increase.WAITING:
        place = next((i for i, r in enumerate(now["waiting"], 1) if r["user"] == e["user"]), 1)
        return waiting(filesystem, place)
    if e["kind"] == disk_increase.ENDING:
        return (f"{filesystem} 임시 증량 종료 예정: {dates.minute(e['ends'])} ({WHY.get(e['why'], '반납')}). "
                f"종료 후 한도 {size(e['limit'])}, 초과분은 정리 전까지 새 쓰기 실패.")  # fmt: skip
    return f"{filesystem} 임시 증량 종료: 한도 {size(e['limit'])}."


def _line(row, rule):
    if not row["started"]:
        what = f"waiting since {dates.day(row['asked'])}"
    elif row["ends"]:
        what = f"until {dates.minute(row['ends'])} ({WHY_EN.get(row['why'], 'given back')})"
    else:
        what = f"since {dates.day(row['started'])}, until {dates.day(row['started'] + rule['max_days'] * DAY)} at the latest"
    return f"- {escape(row['user'])}: {what}: {escape(row['reason'])}"


def card(filesystem, now):
    """The list: (text, blocks)."""
    rule, name = now["rule"], "Temporary disk limits"
    facts = (
        f"{filesystem}, +{size(rule['amount'])} each: {len(now['running'])} of {rule['places']} places in use"
    )
    parts = [facts, *(
        cards.sub(label, "\n".join(_line(r, rule) for r in now[key]))
        for label, key in (("In use", "running"), ("Waiting", "waiting")) if now[key]
    )]  # fmt: skip
    return f"{name}: {facts}", [cards.title(name), *rich.blocks("\n\n".join(parts))]


def changes(before, now):
    """What changed from the rows BEFORE to NOW ({key: row with "state"}): the replies."""
    words = {"waiting": "asked, waiting", "running": "started", "ending": "told its end"}
    lines = [f"- {escape(r['user'])}: {words[r['state']]}: {escape(r['reason'])}"
             for k, r in now.items() if (before.get(k) or {}).get("state") != r["state"]]  # fmt: skip
    lines += [f"- {escape(r['user'])}: {'ended' if r['started'] else 'withdrew the request'}"
              for k, r in before.items() if k not in now]  # fmt: skip
    return pages("Changes", rich.blocks("\n".join(lines))) if lines else []
