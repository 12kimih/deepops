"""alert_notices: Alertmanager's notices in the alert channel, every one kept (owner
2026-11-29).

    alert-notices CONFIG.json          a round every EVERY seconds, for good (its service)
    alert-notices CONFIG.json once     one round; exit 3 when it failed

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
(tests/monitoring/test_alertmanager_config.py keeps them so); a message edited before a
round reached it (the service down meanwhile) is said once, as nothing can bring its
first text back. Delivering the alerts stays Alertmanager's own: this down, they arrive
and turn green all the same. A copy that only repeats the one before it, sooner than
today's reminder interval, `cluster-bot tidy` deletes (repeats()).

roles/alertmanager runs it beside Alertmanager whenever Alertmanager edits its notices
(alertmanager_slack_bot), with the same bot token and nothing else of the cluster bot:
a cluster whose Slack app only posts alerts keeps every first notice too (the review of
2026-12-10: run inside the cluster bot alone, a cluster without the bot lost them).

CONFIG holds channel (slack_alert_channel: an ID, C..., or a #name, looked up) and
token_file (the bot token's file, which only root reads). The token needs chat:write,
channels:history and groups:history (the channel's messages and threads), users:read
(bots.info: which messages are the token's own) and, for a #name only, channels:read
and groups:read (cluster_bot.commands ALERT_SCOPES). Python 3.9 or newer, standard
library only.
"""

import sys
import time
from pathlib import Path

from . import config, rich
from .cli import run_main
from .exits import CANNOT_RUN, OK, UNKNOWN
from .slack import Slack, append, channel_id, history, is_own, own, recorded, replies, unmentioning

USAGE = "usage: alert-notices CONFIG.json [once]"
CONFIG_KEYS = {"channel": str, "token_file": str}
# The footer roles/alertmanager gives each notice: what tells its messages from the bot's
# own (tests/slack-text/test_records.py keeps the two equal).
FOOTER = "Alertmanager"
# How far back a round reads: a notice older than this is long edited or kept.
WINDOW = 3600
# How often a round runs: well within Alertmanager's group_interval, the soonest it edits
# a group's message (two rounds fit in every route's: tests/monitoring).
EVERY = 60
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


def load_config(path):
    """The config roles/alertmanager writes: the channel and the token's file."""
    cfg = config.require(path, CONFIG_KEYS)
    if not cfg["channel"].strip():
        raise config.ConfigError(f"{path}: channel is empty")
    return cfg


def say(line):
    print(f"alert-notices: {line}", file=sys.stderr)


def main(argv=None, client=Slack, sleep=time.sleep, clock=time.time, rounds=None):
    """CLIENT (a Slack class taking the token), SLEEP, CLOCK and ROUNDS (how many before
    it returns; None: for good) are the tests' to replace."""
    args = (sys.argv if argv is None else argv)[1:]
    if len(args) not in (1, 2) or args[1:] not in ([], ["once"]):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN
    if args[1:] == ["once"]:
        rounds = 1

    def body():
        cfg = load_config(args[0])
        try:
            token = Path(cfg["token_file"]).read_text().strip()
        except OSError as e:
            raise config.ConfigError(f"{args[0]}: token_file cannot be read: {e.strerror}") from None
        if not token:
            raise config.ConfigError(f"{args[0]}: token_file {cfg['token_file']} is empty")
        slack, done, n, status = client(token), set(), 0, OK
        while rounds is None or n < rounds:
            now = clock()
            try:
                round_(slack, cfg["channel"], now, done, say)
                status = OK
                # A notice older than a round reads is never read again: forgotten.
                done.difference_update([ts for ts in done if float(ts) < now - WINDOW])
            except Exception as e:  # noqa: BLE001 - one failed round must not stop the next
                say(f"a round failed: {e}")
                status = UNKNOWN
            n += 1
            if rounds is None or n < rounds:
                sleep(EVERY)
        return status

    return run_main("alert-notices", body)


if __name__ == "__main__":
    sys.exit(main())
