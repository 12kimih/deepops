"""Alertmanager's notices in the alert channel, every one kept (owner 2026-11-29).

Alertmanager posts an alert group's first notice as its message and edits that message
into each later one, posting a copy of each later one in its thread (roles/alertmanager:
update_message, post_updates_to_thread), so the message always shows the group as it
stands and turns green once it resolved. The first notice it posts nowhere else: the
edit would take it away. Each round (round_()) reads the channel's recent messages and
copies every notice Alertmanager posted there and has not edited yet into its own thread,
as it was (its attachment: color, title, text; a mention it carried left out, so no one
is notified twice), marked a record (cluster_tools.slack.append): never edited or deleted
after, found again by its key, so a round copies each once whatever restarted. The
rounds run well within Alertmanager's group_interval, the soonest it edits a message
(tests/slack-text/test_records.py keeps them so); a message edited before a round reached
it (the bot down meanwhile) is said once, as nothing can bring its first text back.
Delivering the alerts stays Alertmanager's own: the bot down, they arrive and turn green
all the same. A copy that only repeats the one before it, sooner than today's reminder
interval, `cluster-bot tidy` deletes (repeats()).
"""

from cluster_tools import rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    append,
    channel_id,
    history,
    is_own,
    own,
    recorded,
    replies,
    unmentioning,
)

# The footer roles/alertmanager gives each notice: what tells its messages from the bot's
# own (tests/slack-text/test_records.py keeps the two equal).
FOOTER = "Alertmanager"
# How far back a round reads: a notice older than this is long edited or kept.
WINDOW = 3600
# What a copy is recorded as, with the notice's ts.
KEY = "alert-first"
# What Slack adds to an attachment it holds, which a post may not carry.
ASSIGNED = ("id",)


def is_alert(message, ids):
    """MESSAGE is a notice of Alertmanager's through the bot's token (IDS, own()), or the
    bot's copy of one: the bot's, with Alertmanager's footer."""
    return is_own(message, ids) and any(a.get("footer") == FOOTER for a in message.get("attachments") or [])


def is_notice(message, ids):
    """MESSAGE is an alert group's message (is_alert, not a reply)."""
    return message.get("thread_ts") in (None, message.get("ts")) and is_alert(message, ids)


def shown(message):
    """MESSAGE's attachments as they show: what Slack assigned and any mention (unmentioning)
    left out, so two notices that say the same compare equal."""
    kept = []
    for a in message.get("attachments") or []:
        a = {k: v for k, v in a.items() if k not in ASSIGNED}
        if isinstance(a.get("text"), str):
            a["text"] = unmentioning(a["text"])[1]
        kept.append(a)
    return kept


def first_copy(message):
    """The record of MESSAGE's first notice: (text, blocks, attachments), its attachments
    as they showed (shown()), any mention left in them as its text (rich.quiet_attachments):
    a copy notifies no one, wherever the template put the mention, and a reply that
    mentions a group is refused (cluster_tools.slack.Slack.post)."""
    head = "First notice, as posted"
    return head, rich.blocks(f"_{head}_"), rich.quiet_attachments(shown(message))


def repeats(thread, ids, repeat):
    """The notices of THREAD (an alert group's replies, oldest first) that only repeat the
    one kept before them (shown() alike), sooner than REPEAT seconds after it: what
    Alertmanager sent while its repeat interval was shorter than today's
    (slack_alert_repeat_hours; owner 2026-12-02). A copy that says anything new, the bot's
    record of the first notice and anything not of Alertmanager's are kept."""
    out, last = [], None
    for r in thread:
        if not is_alert(r, ids):
            continue
        said = shown(r)
        if last and recorded(r) is None and said == last[1] and float(r["ts"]) - float(last[0]) < repeat:
            out.append(r)
        else:
            last = (r["ts"], said)
    return out


def round_(slack, channel, now, done, log):
    """One round in CHANNEL through SLACK (cluster_tools.slack.Slack): each recent notice
    of Alertmanager's (is_notice) not edited yet gets its first notice copied into its
    thread, once. DONE (a set the caller keeps across rounds) holds the notices settled,
    so each is read once; LOG(line) says a notice edited before it was copied."""
    cid, ids = channel_id(slack, channel), own(slack)
    for m in history(slack, cid, oldest=now - WINDOW):
        ts = m.get("ts")
        if ts in done or not is_notice(m, ids):
            continue
        key = f"{KEY} {ts}"
        if m.get("reply_count") and any(recorded(r) == key for r in replies(slack, cid, ts)):
            done.add(ts)
            continue
        if m.get("edited"):
            log(
                f"the notice {ts} was edited before its first notice was kept; its thread holds the later ones"
            )
        else:
            append(slack, cid, ts, [first_copy(m)], key)
        done.add(ts)
