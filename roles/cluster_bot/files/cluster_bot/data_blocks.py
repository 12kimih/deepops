"""The Slack form and messages of shared data requests (cluster_bot.data)."""

import time

from cluster_tools import rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.render import size

from .blocks import field

KIND_NAMES = {"datasets": "데이터셋", "models": "모델 가중치", "containers": "컨테이너 이미지"}


def _option(value):
    return {
        "text": {"type": "plain_text", "text": f"{KIND_NAMES.get(value, value)} ({value})"},
        "value": value,
    }


def form(kinds):
    """The request: what, from where, how large, why."""
    text = {"type": "plain_text_input"}
    return {
        "type": "modal", "callback_id": "data.submit",
        "title": {"type": "plain_text", "text": "공유 데이터 신청"},
        "submit": {"type": "plain_text", "text": "신청"},
        "close": {"type": "plain_text", "text": "취소"},
        "blocks": [
            rich.context("관리자가 승인하면 공개된 https 주소에서 한 번 내려받아, 누구나 읽을 수 있게 둡니다. "
                "압축 파일은 풀지 않고 받은 그대로 둡니다."),
            field("category", "종류", {"type": "static_select", "options": [_option(k) for k in kinds]}),
            field("name", "이름 (폴더 이름: 영문 소문자, 숫자, . _ -)", {"type": "plain_text_input", "max_length": 64}),
            field("url", "공개 https 주소", text),
            field("size", "크기 (예: 120G, 1.5T)", text),
            field("sha256", "sha256 (출처가 알려 주면)", text, optional=True),
            field("purpose", "용도", {"type": "plain_text_input", "multiline": True}),
        ],
    }  # fmt: skip


def ended(state, path, entry):
    """The requester's DM when a download ended."""
    if state == "done":
        return f"{path}에 받아 두었습니다 ({entry.get('file')}, {size(entry.get('bytes', 0))}). 모두 읽을 수 있습니다."
    return f"{path}을(를) 받지 못했습니다: {entry.get('error') or '알 수 없는 이유'}."


def _date(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def notice_dm(path, stale_days, removal):
    """The requester's notice: (text, blocks). Use is read from the files themselves, so
    there is nothing to press: using it keeps it, and asking again brings it back."""
    text = f"공유 데이터 {path}을(를) {stale_days}일 동안 아무도 읽지 않아 {_date(removal)}에 정리합니다."
    return text, [rich.section(text)]


# The administrators' day log of the removed entries (cluster_tools.slack.DailyLog): its
# key and its replies' event_type. A record, not a notice: nobody has to act on it.
LOG, LOGGED = "data-log", "cluster_data_logged"


def log_title(day, count):
    """The data log's day message (English: the administrators' channel)."""
    return f"Data log {day}: {count} shared entries removed (each in the thread)"


def removed_admin(path, stale_days, grace_days):
    """The data log's line on a removed entry (English)."""
    return f"Removed {path}: no file read in {stale_days} days, nor within {grace_days} days of the notice"


def failed_removal_admin(path, error):
    """The administrators' notice of an entry that could not be removed (English)."""
    return f"Shared data not removed: {path}: {error}"


def removed(path, stale_days, grace_days):
    return (f"{path}을(를) 정리했습니다: {stale_days}일 동안 아무도 읽지 않았고, "
            f"알림 뒤 {grace_days}일 안에도 읽지 않았습니다.")  # fmt: skip
