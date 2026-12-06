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
delete takes nothing away unrecorded (owner 2026-11-29). Each copy carries where its
message was, so `cluster-bot restore` posts it back whole (cluster_bot.restore).
"""

import json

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
    copies,
    pages,
    replies,
)  # the cluster's library

from .commands import SHORTCUT  # noqa: F401 - the app registers its handler by it

NOT_ADMIN = "봇 메시지는 관리자 그룹만 삭제할 수 있습니다."
NO_GROUP = "관리자 그룹이 설정되지 않아 아무도 봇 메시지를 삭제할 수 없습니다."
KEPT_TEXT = "봇이 계속 갱신하는 메시지라 삭제하지 않았습니다. 삭제해도 다음 갱신 때 다시 올라옵니다."
GONE = "이미 삭제된 메시지입니다."
NO_LOG = "삭제 기록 채널이 설정되지 않아 삭제하지 않았습니다."
DONE = "삭제했습니다."
# The delete log's replies' metadata event_type (cluster_tools.slack.DailyLog).
LOGGED = "cluster_delete_logged"


def log_title(day, count):
    """The delete log's day message (English: the administrators' channel)."""
    return f"Deleted bot messages {day}: {count} (each in the thread)"


def log(channel):
    """The delete log in CHANNEL (cluster_tools.slack.DailyLog), None for no channel."""
    return DailyLog(channel, "delete-log", log_title, LOGGED) if channel else None


def log_entry(name, channel, deleted):
    """The log's replies [(text, blocks, extra)]: a line naming who (NAME, as text), where
    and how many, then each deleted message of DELETED [(message, [the bot's replies under
    it])] as it showed, each a reply of its own (cluster_tools.slack.copies), its legacy
    attachments too. Each copy carries where the message was (origin()), so
    cluster_bot.restore can post it back whole."""
    n, replies_n = len(deleted), sum(len(under) for _, under in deleted)
    what = "a bot message" if n == 1 else f"{n} bot messages"
    their = "its" if n == 1 else "their"
    head = f"**{escape(name)}** deleted {what} in <#{channel}>" + (
        f" with {replies_n} of {their} replies" if replies_n else ""
    )
    flat = [(m, top) for top, under in deleted for m in (top, *under)]
    shown = copies(head, [m for m, _ in flat])
    extras = [{}] + [origin(channel, m, top) for m, top in flat]
    return [(text, blocks, extra) for (text, blocks), extra in zip(shown, extras)]


def origin(channel, message, top):
    """What a copy of MESSAGE (deleted from CHANNEL, an ID; TOP the message it is a reply
    to, or itself) carries beyond what it shows: in its metadata, the channel, its ts, the
    ts it replied to ("" for a message), its own metadata (JSON, "" none), whether it had
    blocks, and whether the copy shows it whole ("whole": nothing quiet() changed, so it
    can be posted back as it was); its legacy attachments, quieted, shown with the copy."""
    blocks = [{k: v for k, v in b.items() if k != "block_id"} for b in message.get("blocks") or []]
    attachments = rich.quiet_attachments(message.get("attachments"))
    whole = (rich.quiet(blocks) == blocks and rich.quiet_text(message.get("text")) == (message.get("text") or "")
             and attachments == list(message.get("attachments") or []))  # fmt: skip
    meta = message.get("metadata")
    return {
        "origin": {
            "from_channel": channel,
            "from_ts": message.get("ts", ""),
            "from_thread": "" if message is top else top.get("ts", ""),
            "from_meta": json.dumps(meta, ensure_ascii=False, sort_keys=True) if meta else "",
            "from_blocks": bool(blocks),
            "whole": whole,
        },
        "attachments": attachments or None,
    }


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
        return f"봇이 삭제할 수 없는 메시지입니다 (작성: {whose(message, ids, known)}). Slack에서는 워크스페이스 관리자만 삭제할 수 있습니다."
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
                f"The delete of {ts} failed",
                rich.blocks(f"Slack refused the delete of {ts}: {escape(e)}; it stands"),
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
        return f"메시지를 읽지 못했습니다: {escape(e)}"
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
        return f"삭제하지 못했습니다: {escape(e)}"
    return DONE
