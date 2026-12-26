"""alert_notices: Alertmanager's notices in the alert channel, every one kept, and what is
open now in one pinned message.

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
and turn green all the same. A copy that only repeats the one before it
`cluster-bot tidy` deletes (repeats()).

An alert is said once, when it starts, and never as a reminder (roles/alertmanager
alertmanager_repeat_hours), so what is still open scrolls away: the channel's pinned
message lists it (open_card(): every group Alertmanager holds for this channel, none
acknowledged or explained by another), edited in place as that changes, which notifies
no one.

Alertmanager turns a message green only when it sends that its group resolved, and some
groups it never does: an alert acknowledged or explained by another (it only stops
sending), one that ended while Alertmanager restarted (resolved alerts are only in its
memory), a group posted anew by the host that took over. Their messages would warn for
good, so what has carried no open group for SETTLE is closed (close_ended()): its title
says Closed and its text why; Alertmanager still edits it if the group comes back. A
message that names its cluster (a channel clusters share) is left to Alertmanager.

Where every host of a cluster runs an Alertmanager, one host at a time runs this
(roles/failover_lease); the next takes the message over by its mark.

roles/alertmanager runs it beside Alertmanager whenever Alertmanager edits its notices
(alertmanager_slack_bot), with the same bot token and nothing else of the cluster bot:
a cluster whose Slack app only posts alerts keeps every first notice too (the review of
2026-12-10: run inside the cluster bot alone, a cluster without the bot lost them).

CONFIG holds channel (slack_alert_channel: an ID, C..., or a #name, looked up),
token_file (the bot token's file, which only root reads) and, for the list, Alertmanager's
alertmanager_url with its auth_file and ca_file (cluster_tools.alert_acknowledged; no url,
no list). The token needs chat:write, pins:write,
channels:history and groups:history (the channel's messages and threads), users:read
(bots.info: which messages are the token's own) and, for a #name only, channels:read
and groups:read (cluster_bot.commands SHAPES: posts). Python 3.9 or newer, standard
library only.
"""

import re
import sys
import time
from collections import Counter
from pathlib import Path

from . import alert_acknowledged, cards, config, dates, emoji, order, rich
from .cli import run_main
from .exits import CANNOT_RUN, OK, UNKNOWN
from .slack import (
    Slack,
    append,
    channel_id,
    escape,
    history,
    is_own,
    keep,
    message,
    own,
    recorded,
    replies,
    unmentioning,
)

USAGE = "usage: alert-notices CONFIG.json [once]"
CONFIG_KEYS = {"channel": str, "token_file": str}
CONFIG_OPTIONAL = {"alertmanager_url": str, "auth_file": str, "ca_file": str}
# The footer roles/alertmanager gives each notice, "Alertmanager: NodeDown": what tells its
# messages from the bot's own, and which alert each is about, as the title says it in plain
# words (tests/slack-text/test_records.py keeps the two equal).
FOOTER = "Alertmanager"
# How far back a round reads: a notice older than this is long edited or kept.
WINDOW = 3600
# How often a round runs: well within Alertmanager's group_interval, the soonest it edits
# a group's message (two rounds fit in every route's: tests/monitoring).
EVERY = 60
# What a copy is recorded as, with the notice's ts.
KEY = "alert-first"
# What the pinned list is kept as (cluster_tools.slack.keep), and how much it shows: rows,
# and the hosts of one.
OPEN_KEY = "alerts-open"
OPEN_ROWS, OPEN_HOSTS = 40, 8
# The receivers roles/alertmanager posts to the channel with begin so; the others' alerts
# are the heartbeat and what a person is told.
RECEIVER = "slack"
# How far back the messages still open are looked for when the service starts, and how long
# one carries no open group before it is closed: longer than a restarted Prometheus or
# Alertmanager needs to say again what fires, and than a group_interval.
LOOKBACK = 30 * 86400
SETTLE = 900
# The word each severity is said as, after its mark, and the title of a notice that still
# says its alert is open (roles/alertmanager files/slack.tmpl slack.title).
WORDS = {"critical": "Critical", "warning": "Warning", "info": "Notice"}
OPEN_TITLE = re.compile(
    "^(?:%s): (?=\\S)" % "|".join(f"(?P<{s}>{re.escape(emoji.ALERT[s])} {word})" for s, word in WORDS.items())
)
# What Slack adds to an attachment it holds, which a post may not carry.
ASSIGNED = ("id",)


def alert_name(attachment):
    """The alert the ATTACHMENT of a notice is about, by its footer; None for any other
    attachment. A notice from before 2026-12-26 has the footer alone and its alert's name
    first in its title."""
    footer = attachment.get("footer") or ""
    if footer == FOOTER:
        found = OPEN_TITLE.match(attachment.get("title") or "")
        return attachment["title"][found.end() :].split()[0] if found else ""
    return footer[len(FOOTER) + 2 :] if footer.startswith(f"{FOOTER}: ") else None


def by_alertmanager(message):
    """MESSAGE carries a notice of Alertmanager's, whoever posted it: its footer says so."""
    return any(alert_name(a) is not None for a in message.get("attachments") or [])


def is_alert(message, ids):
    """MESSAGE is a notice of Alertmanager's through the bot's token (IDS, own()), or the
    bot's copy of one."""
    return is_own(message, ids) and by_alertmanager(message)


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


def repeats(thread, ids):
    """The notices of THREAD (an alert group's replies, oldest first) that only repeat the
    one kept before them (shown() alike): what Alertmanager sent while it still reminded.
    A copy that says anything new, the bot's
    record of the first notice and anything not of Alertmanager's are kept."""
    out, last = [], None
    for r in thread:
        if not is_alert(r, ids):
            continue
        said = shown(r)
        if recorded(r) is None and said == last:
            out.append(r)
        else:
            last = said
    return out


# The label that says where an alert is, the first it has: the node it is about before the
# host that saw it.
WHERE = ("node", "target", "peer", "client", "host")


def _row(group):
    """GROUP's line in the list: its worst severity's mark, what is wrong in the words of its
    message's title (the title annotation), on which hosts, since when (its oldest alert)."""
    alerts = group["alerts"]
    labels = [a.get("labels") or {} for a in alerts]
    said = {x.get("severity") for x in labels}
    severity = next((s for s in WORDS if s in said), "warning")
    hosts = sorted({next((x[k] for k in WHERE if x.get(k)), "") for x in labels} - {""}, key=order.host)
    named = ", ".join(escape(h) for h in hosts[:OPEN_HOSTS])
    if len(hosts) > OPEN_HOSTS:
        named += f" and {len(hosts) - OPEN_HOSTS} more"
    titles = ((a.get("annotations") or {}).get("title") for a in alerts)
    name = escape(next(filter(None, titles), None) or (group.get("labels") or {}).get("alertname") or "?")
    since = dates.minute(min(alert_acknowledged.unix(a["startsAt"]) for a in alerts))
    return (
        list(WORDS).index(severity),
        name,
        [order.host(h) for h in hosts],
        f"{emoji.ALERT[severity]} **{name}**"
        + (f" ({len(alerts)})" if len(alerts) > 1 else "")
        + (f" on {named}" if named else "")
        + f", since {since}",
    )


def here(groups):
    """Those of GROUPS (Alertmanager.groups()) that it posts to the channel."""
    return [
        g
        for g in groups
        if g.get("alerts") and ((g.get("receiver") or {}).get("name") or "").startswith(RECEIVER)
    ]


def open_card(groups):
    """(text, blocks) of the pinned list: what GROUPS (Alertmanager.groups()) holds for the
    channel, the worst first, then by name; nothing in it changes but with the alerts."""
    rows = sorted(_row(g) for g in here(groups))
    lines = [line for *_, line in rows[:OPEN_ROWS]]
    if len(rows) > OPEN_ROWS:
        lines.append(f"{len(rows) - OPEN_ROWS} more are open.")
    head = cards.titled("open_alerts")
    return f"{head}: {len(rows)}", [cards.title(head), *rich.blocks("\n".join(lines) or "No open alerts")]


def says_open(notice):
    """(alert name, critical) of a NOTICE whose title says the alert is open, else None:
    what a group's message and the group itself (group_key) are matched by."""
    for a in notice.get("attachments") or []:
        found = OPEN_TITLE.match(a.get("title") or "")
        if found and alert_name(a):
            return alert_name(a), bool(found["critical"])
    return None


def group_key(group):
    """says_open's answer for the message of GROUP: critical when each of its alerts is."""
    alerts = group["alerts"]
    critical = all((a.get("labels") or {}).get("severity") == "critical" for a in alerts)
    return escape((group.get("labels") or {}).get("alertname") or "?"), critical


def closed(notice, why):
    """The attachments of NOTICE closed: its title says so, its text as it was and WHY."""
    out = rich.quiet_attachments(shown(notice))
    for a in out:
        found = OPEN_TITLE.match(a.get("title") or "")
        if found:
            a["title"] = f"{emoji.ALERT['resolved']} Closed: {a['title'][found.end() :]}"
            a["fallback"] = a["title"]
            a["color"] = "good"
            a["text"] = f"{(a.get('text') or '').rstrip()}\n_Closed: {why}._"
    return out


def close_ended(slack, channel, now, messages, standing, groups, held):
    """Close the messages in CHANNEL that say an alert is open while Alertmanager holds no
    open group for them (GROUPS: Alertmanager.groups()), since SETTLE. MESSAGES: those read
    since the last call; STANDING ({ts: [says_open(), since when it carries none]}, the
    caller's across rounds) the ones known. Of the messages of one alert and severity the
    newest carry its open groups, one each. HELD(): the names of every alert Alertmanager
    holds, the acknowledged and the explained too, asked only to say why."""
    cid, ids = channel_id(slack, channel), own(slack)
    for m in messages:
        key = says_open(m) if is_notice(m, ids) else None
        if key:
            standing.setdefault(m["ts"], [key, None])
        else:
            standing.pop(m["ts"], None)
    left = Counter(group_key(g) for g in here(groups))
    names = {name for name, _ in left}
    for ts in sorted(standing, key=float, reverse=True):
        key, since = standing[ts]
        if left[key] > 0:
            left[key] -= 1
            standing[ts][1] = None
        elif since is None:
            standing[ts][1] = now
        elif now - since >= SETTLE:
            m = message(slack, cid, ts)
            if m and says_open(m):
                if key[0] in names:
                    why = "a later message carries this alert"
                elif key[0] in held():
                    why = "acknowledged, or another open alert explains it"
                else:
                    why = "the alert has ended"
                slack.update(cid, ts, m.get("text") or "", m.get("blocks"), attachments=closed(m, why))
            del standing[ts]


def round_(slack, channel, now, done, log):
    """One round in CHANNEL through SLACK (cluster_tools.slack.Slack): each recent notice
    of Alertmanager's (is_notice) not edited yet gets its first notice copied into its
    thread, once. DONE (a set the caller keeps across rounds) holds the notices settled,
    so each is read once; LOG(line) says a notice edited before it was copied. The
    messages it read."""
    cid, ids = channel_id(slack, channel), own(slack)
    read = history(slack, cid, oldest=now - WINDOW)
    for m in read:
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
    return read


def load_config(path):
    """The config roles/alertmanager writes: the channel and the token's file."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if not cfg["channel"].strip():
        raise config.ConfigError(f"{path}: channel is empty")
    return cfg


def say(line):
    print(f"alert-notices: {line}", file=sys.stderr)


def main(argv=None, client=Slack, sleep=time.sleep, clock=time.time, rounds=None,
         api=alert_acknowledged.Alertmanager):  # fmt: skip
    """CLIENT (a Slack class taking the token), SLEEP, CLOCK, ROUNDS (how many before
    it returns; None: for good) and API (Alertmanager's) are the tests' to replace."""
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
        slack, done, n, status, listed = client(token), set(), 0, OK, None
        standing = None  # the messages that say an alert is open; None: not read yet
        while rounds is None or n < rounds:
            now = clock()
            try:
                read = round_(slack, cfg["channel"], now, done, say)
                status = OK
                # A notice older than a round reads is never read again: forgotten.
                done.difference_update([ts for ts in done if float(ts) < now - WINDOW])
                if cfg.get("alertmanager_url"):
                    auth = alert_acknowledged.read_auth(cfg.get("auth_file"))
                    am = api(cfg["alertmanager_url"], auth=auth, ca=cfg.get("ca_file"))
                    groups = am.groups()
                    listed = keep(slack, cfg["channel"], OPEN_KEY, open_card(groups), None, listed, pin=True)
                    if standing is None:
                        read = history(slack, channel_id(slack, cfg["channel"]), oldest=now - LOOKBACK)
                        standing = {}
                    close_ended(slack, cfg["channel"], now, read, standing, groups, am.names)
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
