"""The message shortcut that deletes one of the bot's messages (SHORTCUT): Slack lets a
member delete only their own messages, and an app's only a workspace owner or admin, so
the cluster's administrators had no way to remove what the bot posted.

Only a member of the administrators' user group (admin_group_id, read live from Slack
each time) may use it. What it may delete is what Slack lets the bot's token delete,
the rule `cluster-bot tidy` decides by (cluster_tools.slack is_own): the bot's own
message, with the bot's replies under it. An integration's or a person's message is
refused, saying who posted it. A message a feature keeps up to date (marked KEPT: the
ban list, the DM log's day message) is refused too: the feature would post it again,
so it is changed through the feature. A notice post may go: the notices round holds
its notice as announced (cluster_bot.notices SEEN_PATH) and, the post gone, says
"missing" and never posts or pins it again. Every delete is logged for the
administrators like the DMs (cluster_tools.slack.DailyLog, log()): one message a day in
their channel, each delete in its thread, in English, naming who as text (no mention),
where, and every message it deleted (the bot's replies under it too) as it was: a
delete takes nothing away unrecorded (owner 2026-11-29).
"""

from cluster_tools import rich  # the cluster's library (PYTHONPATH)
from cluster_tools.slack import (
    KEPT,
    DailyLog,
    Error,
    delete,
    escape,
    is_own,
    message,
    own,
    pages,
    replies,
)  # the cluster's library

from .commands import SHORTCUT  # noqa: F401 - the app registers its handler by it

NOT_ADMIN = "관리자 그룹의 사람만 봇의 글을 지울 수 있습니다."
NO_GROUP = "관리자 그룹이 정해지지 않아 아무도 봇의 글을 지울 수 없습니다."
KEPT_TEXT = "봇이 계속 갱신하는 글이라 지우지 않았습니다. 지워도 다음 갱신 때 다시 올라옵니다."
GONE = "이 글은 이미 없습니다."
NO_LOG = "삭제 기록을 남길 채널이 정해지지 않아 지우지 않았습니다."
DONE = "지웠습니다."
# The delete log's replies' metadata event_type (cluster_tools.slack.DailyLog).
LOGGED = "cluster_delete_logged"


def log_title(day, count):
    """The delete log's day message (English: the administrators' channel)."""
    return f"Deleted bot messages {day}: {count} (each in the thread)"


def log(channel):
    """The delete log in CHANNEL (cluster_tools.slack.DailyLog), None for no channel."""
    return DailyLog(channel, "delete-log", log_title, LOGGED) if channel else None


def log_entry(name, channel, deleted):
    """The log's replies [(text, blocks)]: a line naming who (NAME, as text), where and how
    many, then each deleted message of DELETED [(message, [the bot's replies under it])]
    whole, as it showed (a copy: rich.quiet), a divider before each; as many replies as
    Slack's limits need (pages)."""
    n, replies_n = len(deleted), sum(len(under) for _, under in deleted)
    what = "a bot message" if n == 1 else f"{n} bot messages"
    their = "its" if n == 1 else "their"
    head = f"**{escape(name)}** deleted {what} in <#{channel}>" + (
        f" with {replies_n} of {their} replies" if replies_n else ""
    )
    shown = []
    for top, under in deleted:
        shown.append({"type": "divider"})
        for m in (top, *under):
            shown += rich.quiet(list(m.get("blocks") or rich.blocks(escape(m.get("text") or "(empty)"))))
    return pages(rich.plain(head), rich.blocks(head) + shown)


def whose(message, ids, known):
    """Who posted MESSAGE, in words, for a refusal: a known integration by its name."""
    if message.get("bot_id") in known:
        return known[message["bot_id"]]
    if message.get("bot_id"):
        return "봇이 아닌 연동 (웹훅 등)" if ids[1] and message.get("app_id") == ids[1] else "다른 앱"
    return "사람"


def decide(message, ids, known):
    """None when the bot may delete MESSAGE, else why not (to say to the person)."""
    if not is_own(message, ids):
        return f"이 글은 봇이 지울 수 없습니다 (작성: {whose(message, ids, known)}). Slack에서는 워크스페이스 관리자만 지울 수 있습니다."
    if (message.get("metadata") or {}).get("event_type") == KEPT:
        return KEPT_TEXT
    return None


def admin(slack, group_id, user):
    """USER is a member of the administrators' user group, as Slack says now."""
    if not group_id:
        return False
    return user in (slack.call("usergroups.users.list", usergroup=group_id).get("users") or [])


def delete_logged(slack, channel, found, ids, name, deletes):
    """Delete the bot's message FOUND (as Slack holds it) in CHANNEL (an ID) with the
    bot's replies under it, logged whole first in DELETES (log()) as done by NAME: the one
    way the bot deletes a message that is not its own page (owner 2026-11-29: a delete
    takes nothing away unlogged). A log that fails deletes nothing; a delete Slack
    refuses is logged as refused and raised."""
    ts = found["ts"]
    under = []
    if found.get("thread_ts") in (None, ts):  # a message, not a reply: the bot's replies go with it
        under = [r for r in replies(slack, channel, ts) if is_own(r, ids)]
    deletes.record(slack, log_entry(name, channel, [(found, under)]))
    try:
        delete(slack, channel, ts, ids)
    except Error as e:
        deletes.record(
            slack,
            pages(
                f"The delete of {ts} failed", rich.blocks(f"Slack refused the delete of {ts}: {e}; it stands")
            ),
        )
        raise


def run(slack, *, user, name, channel, ts, thread_ts, group_id, known, deletes):
    """What the shortcut USER (NAME: their login, as the log names them) used on the
    message TS in CHANNEL comes to: the text to tell them (only they see it). Deletes,
    logged whole first in DELETES (log(); with none, deletes nothing), when allowed."""
    if not group_id:
        return NO_GROUP
    if not admin(slack, group_id, user):
        return NOT_ADMIN
    ids = own(slack)
    try:
        found = message(slack, channel, ts, thread_ts)
    except Error as e:
        return f"이 글을 읽지 못했습니다: {e}"
    if found is None:
        return GONE
    why = decide(found, ids, known)
    if why:
        return why
    if deletes is None:
        return NO_LOG
    try:
        delete_logged(slack, channel, found, ids, name, deletes)
    except (Error, OSError) as e:
        return f"지우지 못했습니다: {e}"
    return DONE
