"""The Slack forms and messages of account requests (cluster_bot.accounts): what a person
sees in Korean, what the administrators' channel holds in English."""

from datetime import date, timedelta

from cluster_tools import rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import escape

from .blocks import button, field

# The two ways to give an account up (the leave form's choice): its request kinds.
LEAVE, REMOVE = "leave", "remove"
STOP = "account.stop"


def _choice(options, first=None):
    """A menu of OPTIONS ([(value, text)]), FIRST chosen at the start."""
    shown = [{"text": {"type": "plain_text", "text": text}, "value": value} for value, text in options]
    chosen = [o for o in shown if o["value"] == first]
    return {
        "type": "static_select",
        "options": shown,
        **({"initial_option": chosen[0]} if chosen else {}),
    }


def join_form(members, teams, for_others=False):
    """The new-account form: login, name, SSH public key, and what the site asks besides:
    the kind of member (MEMBERS: {kind: {label}}) and the team (TEAMS). FOR_OTHERS, for an
    administrator: whose account it is."""
    blocks = [
        rich.context("내 컴퓨터에서 `ssh-keygen -t ed25519`로 키를 만들고 `~/.ssh/id_ed25519.pub`의 내용을 붙여 넣으세요. "
            "개인키(.pub가 없는 파일)는 절대 보내지 마세요."),
        field("login", "아이디 (영문자, 숫자, . _ -; 32자 이내)", {"type": "plain_text_input"}),
        field("name", "이름", {"type": "plain_text_input"}),
    ]  # fmt: skip
    if members:
        kinds = [(kind, (of or {}).get("label") or kind) for kind, of in members.items()]
        blocks.append(field("member", "구성원 종류", _choice(kinds)))
    if teams:
        blocks.append(field("team", "팀", _choice([(t, t) for t in teams])))
    blocks.append(field("key", "SSH 공개키", {"type": "plain_text_input", "multiline": True}))
    if for_others:
        blocks.append(
            field(
                "slack",
                "계정을 쓸 사람 (Slack 계정이 없으면 비워 두기)",
                {"type": "users_select"},
                optional=True,
            )
        )
    return {
        "type": "modal", "callback_id": "join.submit",
        "title": {"type": "plain_text", "text": "계정 신청"},
        "submit": {"type": "plain_text", "text": "신청"},
        "blocks": blocks,
    }  # fmt: skip


def leave_form(login, may_choose, today, grace_days=None, keep_days=None, hold_days=None):
    """The leave form: how the account goes, the last day, and whose account (an
    administrator may name anyone). GRACE_DAYS, KEEP_DAYS (people_leave_grace_days,
    people_leave_keep_days): how long the login and the files stay after the last day,
    named when known; HOLD_DAYS: how long a removed account's files stay."""
    grace = f"종료일로부터 {grace_days}일 뒤" if grace_days else "유예 기간이 지나면"
    keep = f"종료일로부터 {keep_days}일 동안" if keep_days else "보관 기간 동안"
    held = f"{hold_days}일 뒤" if hold_days else "바로"
    ways = [(LEAVE, "종료일까지 쓰고 정리"), (REMOVE, "지금 계정과 모든 파일 삭제")]
    blocks = [
        rich.section(f"**종료일까지 쓰고 정리**: 종료일 다음 날부터 새 잡을 제출할 수 없고, {grace} 로그인이 차단됩니다. "
            f"파일은 {keep} 보관됩니다.\n"
            f"**지금 계정과 모든 파일 삭제**: 관리자가 승인해 적용하면 바로 로그인이 차단되고, {held} 클러스터의 모든 파일이 "
            "삭제됩니다. 삭제된 파일은 되돌릴 수 없으니 필요한 파일을 먼저 옮기세요."),
        field("how", "정리 방법", _choice(ways, LEAVE)),
        field("ends", "종료일 (종료일까지 쓰고 정리할 때)", {"type": "datepicker", "initial_date": today}),
    ]  # fmt: skip
    if may_choose:
        blocks.append(
            field(
                "login",
                "정리 대상 계정 아이디",
                {"type": "plain_text_input", **({"initial_value": login} if login else {})},
            )
        )
    return {
        "type": "modal", "callback_id": "leave.submit", "private_metadata": login or "",
        "title": {"type": "plain_text", "text": "계정 정리 신청"},
        "submit": {"type": "plain_text", "text": "신청"},
        "blocks": blocks,
    }  # fmt: skip


def stop(key):
    """The button that ends the request KEY while it still can be: before it is applied, and
    before a removed account's files go."""
    return {
        "type": "actions",
        "elements": [button("Stop this request", STOP, key, style="danger")],
    }


ON_THE_WAY = {"applying": "Being applied.", "removing": "The files are being deleted."}
DONE = {"join": "The account is there.", LEAVE: "The last day is set.", REMOVE: "The files are gone."}


def state_line(record):
    """(text, blocks) of a request's new state, for the administrators (cluster_bot.accounts
    tell): one held can still be stopped, by the button under it."""
    form, state, detail = record["form"], record["state"], escape(record.get("detail", ""))
    if state == "held":
        said = (f"The account is locked. Its files go at the first `people.py requests --apply` from {detail} on; "
                "stopped before that, they stay and the account stays locked.")  # fmt: skip
    elif state == "done":
        said = DONE[form["kind"]]
    elif state == "failed":
        said = f"Failed: {detail}"
    elif state == "stopped":
        said = f"Stopped by {detail}."
    else:
        said = ON_THE_WAY[state]
    text = f"{escape(form['login'])}: {said}"
    return text, [rich.section(text)] + ([stop(record["key"])] if state == "held" else [])


def files_go(record):
    """What the person of a removed account is told of their files, "" at every other step."""
    if record["form"]["kind"] != REMOVE:
        return ""
    login = record["form"]["login"]
    if record["state"] == "held":
        return f"계정 {login} 잠금 완료\n- 모든 파일 삭제: {record['detail']}부터\n- 삭제를 멈추려면 그 전에 관리자에게 요청"
    return f"계정 {login}의 모든 파일 삭제 완료" if record["state"] == "done" else ""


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
    """The DM once someone's new jobs are held, the day after their last (a DM of what was done). (text, blocks)"""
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
