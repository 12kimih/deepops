"""The owner's restyle of the bot's earlier messages to today's look, after a dry run:

    python -m cluster_bot.restyle CONFIG --dry-run   each message it would change, and by which rule
    python -m cluster_bot.restyle CONFIG             the same, and the edits made
    python -m cluster_bot.restyle CONFIG --show TS   a message and its replies as Slack holds them

A message keeps the look and the words of the code that posted it. A change of either that
the earlier messages are to take on adds a row to RULES, a dated change of the code's own
output, and takes it out again once `cluster-bot restyle` has run on every cluster: a rule
that has run knows only messages that are no more. reworded() is what a rule of words is made
of: the change stands in the Markdown a message was written in (cluster_tools.rich.markdown,
the inverse of rich.blocks), so a phrase is found whole whatever styles split it.

Each run reads the channels the bot posts in (slack_channels): every message there and
every reply in every thread, the threads of a deleted message too, and edits each of the
bot's that a rule changes, in place (KINDS: a message, a page of what it keeps up to date,
a record). A look is no record: a rule changes how a message reads, never its facts, and its
mark stays, by which it is found again. The pinned list of open alerts is written anew by its
own service and left alone. A message another app or an incoming webhook posted is not the
bot's to edit: it is counted by poster, never tried; an admin deletes it in the Slack client
(cluster_bot.tidy).
"""

import argparse
import json
import sys
import time
from collections import Counter, namedtuple
from pathlib import Path

from cluster_tools import alert_notices, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    Error,
    Slack,
    channel_id,
    history,
    is_own,
    is_page,
    key_of,
    own,
    replies,
)

from . import remove
from .sender import tells

# APPLY takes a message {"text", "blocks", "attachments", "metadata", "ts"} and gives it as
# today's code writes it, the same where it says nothing the change is about. SINCE: the day of
# the change (YYYY-MM-DD).
Rule = namedtuple("Rule", "name since apply")
RULES = ()

# What an attachment says (Alertmanager writes its alerts in one).
ATTACHMENT_TEXTS = frozenset({"title", "pretext", "text", "fallback"})


def reworded(m, change):
    """M with CHANGE(text) applied where a message says something: each rich text block's
    Markdown, a header's, a note's and a field's text, the fallback, and an alert's
    attachments (ATTACHMENT_TEXTS)."""
    out = []
    for block in m["blocks"]:
        kind = block.get("type")
        if kind == "rich_text":
            md = rich.markdown(block)
            new = change(md)
            out += rich.blocks(new) if new != md else [block]
        elif kind == "header":
            out.append({**block, "text": {**block["text"], "text": change(block["text"]["text"])}})
        elif kind == "context":
            out.append({**block, "elements": [{**e, "text": change(e["text"])} if isinstance(e.get("text"), str) else e
                                              for e in block.get("elements") or []]})  # fmt: skip
        elif kind == "section":  # a card's facts (cluster_tools.cards.facts): each field's text
            new = (
                {**block, "fields": [{**f, "text": change(f["text"])} for f in block["fields"]]}
                if block.get("fields")
                else block
            )
            if isinstance((new.get("text") or {}).get("text"), str):
                new = {**new, "text": {**new["text"], "text": change(new["text"]["text"])}}
            out.append(new)
        else:
            out.append(block)
    said = [{k: change(v) if k in ATTACHMENT_TEXTS and isinstance(v, str) else v for k, v in a.items()}
            for a in m.get("attachments") or []]  # fmt: skip
    return {**m, "text": change(m["text"]), "blocks": out, "attachments": said}


def restyled(message, rules=None):
    """(MESSAGE under RULES, [the names of those that changed it])."""
    m = {"text": message.get("text") or "", "blocks": message.get("blocks") or [],
         "attachments": message.get("attachments") or [], "metadata": message.get("metadata"),
         "ts": message.get("ts")}  # fmt: skip
    applied = []
    if key_of(message) == alert_notices.OPEN_KEY:
        return m, applied
    for rule in RULES if rules is None else rules:
        new = rule.apply(m)
        if new != m:
            applied.append(rule.name)
            m = new
    return m, applied


# What each message found is (kind()): the bot's message in the channel, a page of what it
# keeps up to date, or a record in a thread; OTHERS, a message the bot did not post.
MESSAGE, PAGE, RECORD, OTHERS = "message", "page", "record", "others'"
KINDS = (MESSAGE, PAGE, RECORD)
# Slack's chat.update is a Tier 3 method (about 50 a minute): one call this often.
PAUSE = 1.2


def kind(m, parent, ids):
    """What M is (KINDS, or OTHERS): PARENT the ts of the message it replies to, or None."""
    if not is_own(m, ids):
        return OTHERS
    if parent is None:
        return MESSAGE
    return PAGE if is_page(m) else RECORD


def found(slack, cid):
    """[(message, parent ts or None)]: every message in channel CID, and every reply under
    each with a thread, a deleted message's (Slack's tombstone) too: the bot's replies
    stand under whoever began the thread."""
    out = []
    for m in history(slack, cid):
        out.append((m, None))
        if m.get("reply_count"):
            out += [(r, m["ts"]) for r in replies(slack, cid, m["ts"])]
    return out


def restyle(slack, channels, log, dry_run=True, pause=time.sleep, known=None):
    """Restyle the bot's messages in CHANNELS ({role: name or ID}), each line to LOG; DRY_RUN
    changes nothing. KNOWN names the integrations ({bot_id: what it is}, tidy.known). The
    number of messages changed (to change)."""
    ids, done, n = own(slack), set(), 0
    for _, name in sorted(channels.items()):
        if not name:
            continue
        cid = channel_id(slack, name)
        if cid in done:  # two roles may name one channel
            continue
        done.add(cid)
        try:
            messages = found(slack, cid)
        except Error as e:
            if "missing_scope" not in str(e):
                raise
            log(f"{name}: the history is not readable ({e}): import the app manifest")
            continue
        seen, changed, others = Counter(), Counter(), Counter()
        for m, parent in messages:
            what = kind(m, parent, ids)
            seen[what] += 1
            new, applied = restyled(m)
            if not applied:
                continue
            if what == OTHERS:
                others[remove.whose(m, ids, known or {})] += 1
                continue
            changed[what] += 1
            where = f"{name} {m['ts']}" + (f" (a {what} under {parent})" if parent else "")
            log(f"{'would restyle' if dry_run else 'restyled'} {where}: {', '.join(applied)}")
            if not dry_run:
                # Its own mark kept: what finds it again (keep(), a log's count) reads it.
                slack.update(cid, m["ts"], new["text"], new["blocks"], m.get("metadata"),
                             attachments=new["attachments"] if m.get("attachments") else None,
                             old=m)  # fmt: skip
                pause(PAUSE)
        n += sum(changed.values())
        log(f"{name}: read " + ", ".join(f"{k} {seen[k]}" for k in (*KINDS, OTHERS))
            + ("; to restyle " if dry_run else "; restyled ") + ", ".join(f"{k} {changed[k]}" for k in KINDS))  # fmt: skip
        for poster, count in sorted(others.items()):
            log(f"{name}: {count} in an earlier look posted by {poster}: not the bot's to edit "
                "(cluster-bot tidy --by-hand lists them, for an admin to delete)")  # fmt: skip
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cluster_bot.restyle", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("config", help="the bot's config.json")
    parser.add_argument("--dry-run", action="store_true", help="each message it would change; change nothing")
    parser.add_argument("--show", nargs="+", metavar="TS", default=[],
                        help="print each message TS (a channel's message or a reply), and its replies, as Slack holds it; change nothing")  # fmt: skip
    args = parser.parse_args(argv)
    cfg = json.loads(Path(args.config).read_text())
    channels = (cfg.get("tidy") or {}).get("channels") or {}
    if not channels:
        parser.error(f"{args.config}: no channels (tidy.channels)")
    slack = Slack(Path(cfg["bot_token_file"]).read_text().strip(),
                  places={name: role for role, name in channels.items() if name}, tells=tells(cfg))  # fmt: skip
    if args.show:
        for name in sorted({n for n in channels.values() if n}):
            for m, parent in found(slack, channel_id(slack, name)):
                if m.get("ts") in args.show or parent in args.show:
                    print(json.dumps({"channel": name, "parent": parent, **{k: m.get(k) for k in
                                      ("ts", "text", "blocks", "metadata")}}, ensure_ascii=False))  # fmt: skip
        return 0
    if not RULES:
        print("restyle: no change of the look is under way (RULES); nothing to do")
        return 0
    known = (cfg.get("tidy") or {}).get("known")
    n = restyle(slack, channels, lambda line: print(f"restyle: {line}"), dry_run=args.dry_run, known=known)
    print(f"restyle: {'would change' if args.dry_run else 'changed'} {n} messages"
          + ("; nothing changed" if args.dry_run else ""))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
