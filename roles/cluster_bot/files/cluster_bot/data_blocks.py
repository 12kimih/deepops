"""The Slack form and messages of shared data requests (cluster_bot.data). A path, a
file name and an error are the home server's answer: each escaped into the text
(cluster_tools.slack.escape)."""

from cluster_tools import dates, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.render import files, size
from cluster_tools.slack import UNTOLD, escape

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
            rich.context("관리자가 승인하면 공개 https 주소에서 한 번만 내려받아 모든 사용자가 읽을 수 있게 보관합니다. "
                "압축 파일은 풀지 않고 그대로 보관합니다."),
            field("category", "종류", {"type": "static_select", "options": [_option(k) for k in kinds]}),
            field("name", "이름 (폴더 이름: 영문 소문자, 숫자, . _ -)", {"type": "plain_text_input", "max_length": 64}),
            field("url", "공개 https 주소", text),
            field("size", "크기 (예: 120G, 1.5T)", text),
            field("sha256", "sha256 (있으면)", text, optional=True),
            field("purpose", "용도", {"type": "plain_text_input", "multiline": True}),
        ],
    }  # fmt: skip


def ended(state, path, entry):
    """The requester's DM when a download ended, or what they had was moved here (adopt)."""
    if state == "done" and entry.get("files"):
        return (f"공유 데이터로 이동 완료: {escape(path)} ({files(entry['files'])}, {size(entry.get('bytes', 0))}), "
                "모든 사용자 읽기 가능.")  # fmt: skip
    if state == "done":
        return (f"내려받기 완료: {escape(path)} ({escape(entry.get('file'))}, {size(entry.get('bytes', 0))}), "
                "모든 사용자 읽기 가능.")  # fmt: skip
    return f"내려받기 실패: {escape(path)} ({escape(entry.get('error') or '알 수 없는 이유')})."


def _date(ts):
    return dates.day(ts)


def notice_dm(path, stale_days, removal):
    """The requester's notice of a removal: (text, blocks). Use is read from the files
    themselves, so there is nothing to press: using it keeps it, and asking again brings
    it back. A cleanup on report tells nobody (cluster_bot.data watch)."""
    text = f"공유 데이터 정리 예정: {escape(path)}, {_date(removal)} ({stale_days}일 동안 읽기 없음)."
    return text, [rich.section(text)]


def would_remove_admin(path, stale_days, grace_days):
    """The data removal preview's line on an entry the cleanup on report would have
    removed (English)."""
    return (f"Would remove {escape(path)} (report: nothing removed): no file read in {stale_days} days, "
            f"nor within {grace_days} days of the notice")  # fmt: skip


# The administrators' day log of the removed entries, the data removal log
# (cluster_tools.slack.DailyLog, titled by cluster_tools.cards.DAY_LOGS): its key and its
# replies' event_type. A record, not a notice: nobody has to act on it.
LOG, LOGGED = "data-log", "cluster_data_logged"
# The day log of the entries a cleanup on report would have removed, the data removal
# preview: its own message, so the removal log never counts one that stayed.
WOULD_LOG, WOULD_LOGGED = "data-would-log", "cluster_data_would_logged"


def removed_admin(path, stale_days, grace_days, untold=False):
    """The data removal log's line on a removed entry (English); UNTOLD: the notice before
    it reached no one."""
    return (f"Removed {escape(path)}: no file read in {stale_days} days, nor within {grace_days} days of the notice"
            + (f" ({UNTOLD})" if untold else ""))  # fmt: skip


def kept_untold_admin(path, stale_days, grace_days):
    """The data removal log's line on an entry kept past its grace because no notice of
    its removal reached its requester (English): it goes only after one does."""
    return (f"Kept {escape(path)}: no file read in {stale_days} days, and no notice of its removal "
            f"reached its requester in {grace_days} days of trying")  # fmt: skip


def failed_removal_admin(path, error):
    """The administrators' notice of an entry that could not be removed (English)."""
    return f"Shared data not removed: {escape(path)}: {escape(error)}"


def removed(path, stale_days, grace_days):
    return f"공유 데이터 정리 완료: {escape(path)} ({stale_days}일 넘게 읽기 없음)."
