#!/usr/bin/env python3
"""The Python's side of what the judge asks of this crate's library (rust/judge/judge.py, Case.driver).

    driver.py LIBRARY PROGRAM     calls on standard input, answers on standard output

A call is a line of JSON, `["name", argument, ...]`, its answer a line: {"ok": value}, or why
there is none. The functions and their arguments are those src/bin/ct-notify-driver has under
the same names. One client of Slack ("client") serves the calls after it, so what a client
keeps between calls is judged too. Standard library only.
"""

import base64
import json
import os
import sys
import time

sys.path.insert(0, sys.argv[1])
from cluster_tools import actions, cards, dates, emoji, mail, notices, rich, site, slack  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402

site.PATH = os.environ["CLUSTER_TOOLS_SITE"]


class Held:
    """What the calls of one run share."""

    client, cache, record, told, missed = None, {}, None, {}, {}


def client(options):
    log, counts, ledger = (options.get(k) for k in ("log", "counts", "ledger"))
    Held.client = slack.Slack(
        options.get("token", "xoxb-judge"),
        dry_run=options.get("dry_run", False),
        timeout=options.get("timeout", slack.TIMEOUT),
        dm_log=slack.DmLog(log) if log else None,
        counts=slack.DmCounts(*counts) if counts else None,
        places=options.get("places"),
        budget=options.get("budget"),
        # Left out where the call leaves it out: what a client does by default is judged too.
        **({"tells": options["tells"]} if "tells" in options else {}),
        ledger=actions.Ledger(*ledger) if ledger else None,
        admins=options.get("admins", ""),
    )


def mrkdwn(text):
    lost = []
    return [rich.mrkdwn(text), rich.mrkdwn(text, lost), lost]


def dm(member, text, blocks, kind, login, log, thread_ts, events):
    return Held.client.dm(
        member, text, blocks, kind=kind, login=login, log=log, thread_ts=thread_ts, events=events or ()
    )


def post(channel, text, blocks, thread_ts, metadata, cls, key, attachments):
    return Held.client.post(
        channel, text, blocks, thread_ts, metadata, cls=cls, key=key, attachments=attachments
    )


def keep(channel, key, text, blocks, thread, record, ending, pin, about):
    """slack.keep; RECORD "last" is what the last one returned, ENDING what the text of a
    message from before the marks ends with."""
    Held.record = slack.keep(
        Held.client,
        channel,
        key,
        (text, blocks),
        thread,
        Held.record if record == "last" else record,
        legacy=(lambda m: (m.get("text") or "").endswith(ending)) if ending else None,
        pin=pin,
        about=about,
    )
    return Held.record


def member(user, user_map, domain):
    return [slack.member(Held.client, user, user_map, domain, Held.cache), Held.cache]


def attempt(key, now, outcome, token, delivered):
    """notices.attempt on the marks the calls share; OUTCOME: None, or [what is raised, its code]."""

    def send():
        if outcome:
            raise slack.Error(outcome[0], code=outcome[1])

    error = notices.attempt([(Held.told, key, Held.missed)], now, send, token, delivered)
    return [None if error is None else str(error), Held.told, Held.missed]


def due(current, told, now, clear, seen):
    return [notices.due(current, told, now, clear, seen), told]


def built(subject, sender, recipients, text, page, attachments, message_id=""):
    files = [(name, kind, sub, base64.b64decode(data)) for name, kind, sub, data in attachments]
    return mail.build(subject, sender, recipients, text, page, files, message_id)


def mail_send(smtp, *args):
    """Whom the server refused, and what is said of it."""
    refused = mail.send(smtp, built(*args)) or {}
    each = {who: [code, said.decode("latin-1")] for who, (code, said) in refused.items()}
    return [each, str(mail.Refused(refused)) if refused else ""]


FUNCTIONS = {
    "client": client,
    "wait": time.sleep,
    # rich
    "blocks": rich.blocks,
    "plain": rich.plain,
    "mrkdwn": mrkdwn,
    "message": rich.message,
    "dividers": rich.dividers,
    "header": rich.header,
    "context": lambda texts: rich.context(*texts),
    "fields": lambda texts: rich.fields(*texts),
    "section": rich.section,
    "quiet": rich.quiet,
    "quiet_text": rich.quiet_text,
    "quiet_attachments": rich.quiet_attachments,
    "markdown": rich.markdown,
    "read": rich.read,
    "problems": lambda message, where: rich.problems(message, where),
    "problems_of_pair": lambda text, blocks: rich.problems((text, blocks)),
    # slack, what asks nothing of it
    "escape": slack.escape,
    "bar": lambda pct, width: slack.bar(pct, width),
    "table": slack.table,
    "mentioning": slack.mentioning,
    "mentioning_closing": slack.mentioning_closing,
    "unmentioning": slack.unmentioning,
    "said": slack.said,
    "shows_alike": slack.shows_alike,
    "sections": slack.sections,
    "pages": slack.pages,
    "mentions": slack.mentions,
    "copies": slack.copies,
    "dm_log_entry": slack.dm_log_entry,
    "reaches_person": slack.reaches_person,
    "marked": lambda key, part, about: slack.marked(key, part, **about),
    "kept_about": slack.kept_about,
    "key_of": slack.key_of,
    "recorded": slack.recorded,
    "is_page": slack.is_page,
    "fold_text": slack.fold_text,
    # slack, its client
    "call": lambda method, params: Held.client.call(method, **params),
    "granted_scopes": lambda: sorted(Held.client.granted_scopes()),
    "post": post,
    "dm": dm,
    "record": lambda kind, login, text, blocks: Held.client.record(kind, login, text, blocks),
    "dm_channel": lambda who: Held.client.dm_channel(who),
    "update": lambda *args: Held.client.update(*args),
    "update_look": lambda channel, old, *args: Held.client.update(channel, old["ts"], *args, old=old),
    "language": lambda channel: Held.client.language(channel),
    "member": member,
    "ran": lambda now: Held.client.counts.ran(now),
    "log_failed": lambda kind: Held.client.counts.add(kind, "log_failed"),
    "daily": lambda channel, key, logged, entry, now: slack.DailyLog(channel, key, logged).record(
        Held.client, entry, now
    ),
    "keep": keep,
    "append": lambda channel, ts, entry, key: slack.append(Held.client, channel, ts, entry, key),
    "revise": lambda channel, ts, text, blocks, metadata, key, thread_ts, attachments: slack.revise(
        Held.client,
        channel,
        ts,
        text,
        blocks,
        metadata,
        key=key,
        thread_ts=thread_ts,
        attachments=attachments,
    ),
    "message_at": lambda channel, ts, thread_ts: slack.message(Held.client, channel, ts, thread_ts),
    "find": lambda channel, key, oldest: slack.find(Held.client, channel, key, oldest=oldest),
    "lacking": lambda channel, oldest: slack.lacking(Held.client, channel, oldest),
    "delete": lambda channel, ts, replies, records: slack.delete(
        Held.client, channel, ts, slack.own(Held.client) if replies else None, records=records
    ),
    "pin_newest": lambda channel, kinds, oldest: slack.pin_newest(
        Held.client, channel, {k[0]: k[1] for k in kinds}, oldest, {k[0]: k[2] for k in kinds}
    ),
    "unpin": lambda channel, ts: slack.unpin_message(Held.client, channel, ts),
    "own_user": lambda: slack.own_user(Held.client),
    "channels": lambda: list(slack.channels(Held.client)),
    "channel_id": lambda channel: slack.channel_id(Held.client, channel),
    "history": lambda channel, oldest: slack.history(Held.client, channel, oldest),
    "replies": lambda channel, ts: slack.replies(Held.client, channel, ts),
    # emoji and cards
    "mark": emoji.mark,
    "title": cards.title,
    "announcement": cards.announcement,
    "status": cards.status,
    "status_titles": cards.status_titles,
    "titled": cards.titled,
    "day_log": cards.day_log,
    "by_person": cards.by_person,
    "counted": cards.counted,
    "part": lambda label, pieces: cards.part(label, *pieces),
    "sub": cards.sub,
    "facts": cards.facts,
    "grid": lambda columns, rows: cards.grid(
        [cards.Name(c[1:]) if c.startswith("=") else c for c in columns], rows
    ),
    "top": cards.top,
    "note": cards.note,
    "notice": cards.notice,
    "said_call": cards.call,
    "missing": cards.missing,
    "dashboard": cards.dashboard,
    "pinned_reports": lambda: list(cards.PINNED_REPORTS),
    "days": dates.days,
    "notices": cards.notices,
    # notices
    "medium": lambda value, where: notices.channel(value, where=where),
    "tells": notices.tells,
    "made": notices.made,
    "kind": notices.KINDS.get,
    "due": due,
    "attempt": attempt,
    "told_at": notices.told_at,
    # actions
    "ledger_add": lambda ledger, login, events, now: actions.Ledger(*ledger).add(login, events, now),
    "ledger_publish": lambda ledger, now: actions.Ledger(*ledger).publish(now),
    "ledger_of": lambda cfg: (found := actions.ledger_of(cfg)) and [found.path, found.textfile, found.window],
    # mail
    "mail_check": mail.check,
    "mail_sender": mail.sender,
    "mail_build": lambda *args: built(*args).as_bytes().decode("latin-1"),
    "mail_send": mail_send,
}


def answer(line):
    name, *arguments = json.loads(line)
    try:
        return {"ok": FUNCTIONS[name](*arguments)}
    except slack.Error as e:
        return {"no": str(e), "kind": type(e).__name__, "code": e.code}
    except (ConfigError, ValueError, OSError) as e:
        return {"no": str(e)}


if __name__ == "__main__":
    for line in sys.stdin:
        print(json.dumps(answer(line)), flush=True)
