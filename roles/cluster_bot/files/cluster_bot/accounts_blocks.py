"""The Slack forms of account requests (cluster_bot.accounts)."""

from datetime import date, timedelta

from cluster_tools import rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)

from .blocks import field


def join_form(teams):
    """The new-account form: login, name, team, SSH public key."""
    return {
        "type": "modal", "callback_id": "join.submit",
        "title": {"type": "plain_text", "text": "계정 신청"},
        "submit": {"type": "plain_text", "text": "신청"},
        "blocks": [
            rich.context("공개키는 내 컴퓨터에서 `ssh-keygen -t ed25519`로 만든 `~/.ssh/id_ed25519.pub`의 내용입니다. "
                "개인키(.pub가 없는 파일)는 절대 보내지 마세요."),
            field("login", "아이디 (영문자, 숫자, . _ -; 32자 이내)", {"type": "plain_text_input"}),
            field("name", "이름", {"type": "plain_text_input"}),
            field("team", "팀", {"type": "static_select",
                   "options": [{"text": {"type": "plain_text", "text": t}, "value": t} for t in teams]}),
            field("key", "SSH 공개키", {"type": "plain_text_input", "multiline": True}),
        ],
    }  # fmt: skip


def leave_form(login, may_choose, today, grace_days=None, keep_days=None):
    """The leave form: the last day, and whose account (an administrator may name anyone).
    GRACE_DAYS, KEEP_DAYS (people_leave_grace_days, people_leave_keep_days): how long the
    login and the files stay after the last day, named when known."""
    grace = f"종료일로부터 {grace_days}일 뒤" if grace_days else "유예 기간이 지나면"
    keep = f"종료일로부터 {keep_days}일 동안" if keep_days else "보관 기간 동안"
    blocks = [
        rich.section(f"종료일 다음 날부터 새 잡을 제출할 수 없고, {grace} 로그인이 막힙니다. 파일은 {keep} "
            "보관됩니다."),
        field("ends", "종료일 (마지막 사용일)", {"type": "datepicker", "initial_date": today}),
    ]  # fmt: skip
    if may_choose:
        blocks.append(
            field("login", "정리 대상 계정 아이디", {"type": "plain_text_input", "initial_value": login})
        )
    return {
        "type": "modal", "callback_id": "leave.submit", "private_metadata": login,
        "title": {"type": "plain_text", "text": "계정 정리 신청"},
        "submit": {"type": "plain_text", "text": "신청"},
        "blocks": blocks,
    }  # fmt: skip


def leave_reminder(person, days_left):
    """The DM before someone's last day: what stops when, and to move their files away
    while they still can log in. (text, blocks)"""
    when = "내일" if days_left <= 1 else f"{days_left}일 뒤"
    held = date.fromisoformat(person["ends"]) + timedelta(days=1)
    text = (
        f"클러스터 사용 종료일: {person['ends']} ({when})\n"
        f"- 새 잡 제출 중단: {held}부터\n- 로그인 차단: {person['login_expires']}부터"
    )
    return "클러스터 사용 종료 안내", [rich.section(text)]


def leave_held(person):
    """The DM once someone's new jobs are held, the day after their last (owner
    2026-12-14: a DM of what was done). (text, blocks)"""
    held = date.fromisoformat(person["ends"]) + timedelta(days=1)
    text = (
        f"클러스터 사용 종료: {person['ends']}\n"
        f"- 새 잡 제출 중단: {held}부터\n- 로그인 차단: {person['login_expires']}부터"
    )
    return "클러스터 사용 종료", [rich.section(text)]


def leave_login_stopped(person):
    """The DM once someone's login stopped. (text, blocks)"""
    text = f"클러스터 사용 종료: {person['ends']}\n- 로그인 차단: {person['login_expires']}부터"
    return "클러스터 사용 종료", [rich.section(text)]
