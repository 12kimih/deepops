"""The owner's restyle of the bot's earlier messages to today's look, after a dry run:

    python -m cluster_bot.restyle CONFIG --dry-run   each message it would change, and how
    python -m cluster_bot.restyle CONFIG             the same, and the edits made

A message keeps the look of the code that posted it. What a later look changed only in
its form, with every fact kept, is one of RULES: a change to a message's blocks (and its
fallback text) found by its shape alone, never by what it says. Each run reads the
channels the bot posts in (slack_channels) and edits every message of the bot's that a
rule changes: the messages themselves and the pages of what it keeps up to date, never a
record (cluster_tools.slack.append, a day log's entry), which stays as posted. An edit
goes through cluster_tools.slack.revise, so the message's thread keeps what it showed
before (owner 2026-11-29). What a round keeps up to date (the ban list, today's GPU
message) its own round re-renders after a deploy: run this after one, and those show
nothing left to change. An integration's message (an incoming webhook's) is not the
bot's to edit and is never tried. What the code said differently in words, not form, is
no rule: the facts behind an old message are gone, and a message is not rewritten from
guesses.
"""

import argparse
import json
import re
import sys
from collections import namedtuple
from pathlib import Path

from cluster_tools import disk_report, emoji  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    Error,
    Slack,
    channel_id,
    history,
    is_own,
    is_page,
    own,
    replies,
    revise,
)

Rule = namedtuple("Rule", "name since apply")

# The state marks (cluster_tools.emoji.STATE), by the name Slack gives an emoji element.
MARKS = frozenset(m.strip(":") for m in emoji.STATE.values() if m)
_NAMES = "|".join(sorted(map(re.escape, MARKS)))
_MARK_LINE = re.compile(rf"(?m)^:(?:{_NAMES}): (?=\S)")
_MARK_ANY = re.compile(rf":(?:{_NAMES}): ?")
_DISK_HEADER = re.compile(rf"^(?:{re.escape(emoji.REPORT)} )?{re.escape(disk_report.TITLE)}(?:\s|$)")


def _bold(element):
    return element.get("type") == "text" and (element.get("style") or {}).get("bold")


def _unmark_section(section):
    els = section.get("elements") or []
    head = (section.get("type") == "rich_text_section" and len(els) >= 3 and els[0].get("type") == "emoji"
            and els[0].get("name") in MARKS and els[1] == {"type": "text", "text": " "} and _bold(els[2]))  # fmt: skip
    return {**section, "elements": els[2:]} if head else section


def _unmarked_heads(text, blocks):
    """No state mark before a section's name: a rich text section that starts with a mark,
    a space and bold text (cluster_tools.cards.part before 2026-11-30), and the fallback
    line that starts with one; a row (a list item: a mark then plain text) keeps its mark."""
    out = []
    for block in blocks:
        if block.get("type") == "rich_text":
            block = {**block, "elements": [_unmark_section(e) for e in block.get("elements") or []]}
        out.append(block)
    return _MARK_LINE.sub("", text), out


def _drop_marks(node):
    """NODE (rich text, any depth) with no state mark element, and no space one left
    leading the text after it."""
    if isinstance(node, dict):
        return {k: _drop_marks(v) for k, v in node.items()}
    if not isinstance(node, list):
        return node
    out, after_mark = [], False
    for n in node:
        if isinstance(n, dict) and n.get("type") == "emoji" and n.get("name") in MARKS:
            after_mark = True
            continue
        if (
            after_mark
            and isinstance(n, dict)
            and n.get("type") == "text"
            and n.get("text", "").startswith(" ")
        ):
            n = {**n, "text": n["text"][1:]}
        after_mark = False
        if not (isinstance(n, dict) and n.get("type") == "text" and n.get("text") == ""):
            out.append(_drop_marks(n))
    return out


def _disk_card(blocks):
    return any(b.get("type") == "header" and _DISK_HEADER.match((b.get("text") or {}).get("text", ""))
               for b in blocks)  # fmt: skip


def _unmarked_disk_card(text, blocks):
    """No state mark anywhere on the disk report's card (cluster_tools.disk_report, known
    by its header, TITLE): its people and projects lost theirs 2026-11-30."""
    if not _disk_card(blocks):
        return text, blocks
    return _MARK_ANY.sub("", text), _drop_marks(blocks)


# What a later look changed in form only, oldest first: (name, since, apply(text, blocks)).
RULES = (
    Rule("no mark before a section's name", "2026-11-30", _unmarked_heads),
    Rule("no state mark on the disk card", "2026-11-30", _unmarked_disk_card),
)


def restyled(message):
    """(text, blocks, [rule names]) of MESSAGE under RULES; no names when none applies."""
    text, blocks, applied = message.get("text") or "", message.get("blocks") or [], []
    for rule in RULES:
        new_text, new_blocks = rule.apply(text, blocks)
        if (new_text, new_blocks) != (text, blocks):
            applied.append(rule.name)
            text, blocks = new_text, new_blocks
    return text, blocks, applied


def candidates(slack, cid, ids):
    """[(message, parent ts or None)]: the bot's messages in channel CID and the pages
    under them, never a record."""
    out = []
    for m in history(slack, cid):
        if not is_own(m, ids):
            continue
        out.append((m, None))
        if m.get("reply_count"):
            out += [(r, m["ts"]) for r in replies(slack, cid, m["ts"]) if is_own(r, ids) and is_page(r)]
    return out


def restyle(slack, channels, log, dry_run=True):
    """Restyle the bot's messages in CHANNELS ({role: name or ID}); each line to LOG;
    DRY_RUN changes nothing. The number of messages a rule changes (changed, or to change)."""
    ids, done, n = own(slack), set(), 0
    for role, name in sorted(channels.items()):
        if not name:
            continue
        cid = channel_id(slack, name)
        if cid in done:  # two roles may name one channel
            continue
        done.add(cid)
        try:
            found = candidates(slack, cid, ids)
        except Error as e:
            if "missing_scope" not in str(e):
                raise
            log(f"{name}: the history is not readable ({e}): import the app manifest")
            continue
        for m, parent in found:
            text, blocks, applied = restyled(m)
            if not applied:
                continue
            n += 1
            where = f"{name} {m['ts']}" + (f" (a page under {parent})" if parent else "")
            log(f"{'would restyle' if dry_run else 'restyled'} {where}: {', '.join(applied)}")
            if not dry_run:
                # Its own mark kept: what finds it again (keep(), the notices round) reads it.
                revise(slack, cid, m["ts"], text, blocks, m.get("metadata"), key=f"restyle {m['ts']}",
                       thread_ts=parent)  # fmt: skip
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cluster_bot.restyle", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("config", help="the bot's config.json")
    parser.add_argument("--dry-run", action="store_true", help="each message it would change; change nothing")
    args = parser.parse_args(argv)
    cfg = json.loads(Path(args.config).read_text())
    channels = (cfg.get("tidy") or {}).get("channels") or {}
    if not channels:
        parser.error(f"{args.config}: no channels (tidy.channels)")
    slack = Slack(Path(cfg["bot_token_file"]).read_text().strip(),
                  places={name: role for role, name in channels.items() if name})  # fmt: skip
    n = restyle(slack, channels, lambda line: print(f"restyle: {line}"), dry_run=args.dry_run)
    print(f"restyle: {'would change' if args.dry_run else 'changed'} {n} messages"
          + ("; nothing changed" if args.dry_run else ""))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
