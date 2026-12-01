"""The owner's restore of deleted bot messages: each delete is logged whole in the delete
log first (cluster_bot.remove: the shortcut's and the tidy's), and a copy carries where
its message was (remove.origin), so a message deleted by mistake is posted back, by the
bot, in its channel, with its metadata (a kept message keeps its key) and its replies
under it, after a dry run:

    python -m cluster_bot.restore CONFIG --day DAY --dry-run   what would be posted back
    python -m cluster_bot.restore CONFIG --day DAY [--ts TS]   post it back

DAY (YYYY-MM-DD, repeatable) is the day of the delete log the copies are under; TS
(repeatable) names the messages by the ts they had, all of the day's when none. A
restored message is a new one, at the end of its channel: Slack gives no way to post at
an earlier time. Refused, said and left: a copy logged before copies carried their
origin (before 2026-12-01: where it was, what it replied to and its metadata are not in
the log), a copy that is not whole (a mention the copy turned into text), a kept
message whose key its feature already keeps again (it would stand twice), a reply whose
message is neither restored nor still there. A message restored once is not again: each
restore is logged in the delete log, naming the ts it had and the ts it has now.
"""

import argparse
import json
import sys
import time
from pathlib import Path

from cluster_tools import rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    KEPT,
    POST_BUDGET,
    Slack,
    channel_id,
    find,
    history,
    is_own,
    message,
    own,
    replies,
)

from . import remove

# Who the delete log names for a restore.
RESTORE = "the owner's restore (cluster-bot restore)"
# A copy logged before it carried where its message was.
NO_ORIGIN = "logged before copies carried their origin (2026-12-01): where it was and what it replied to are not in the log"


def day_start(day):
    return time.mktime(time.strptime(day, "%Y-%m-%d"))


def logs(slack, cid, oldest):
    """{day: the delete log's day message ts} in CID since OLDEST (a Unix time)."""
    out = {}
    for m in history(slack, cid, oldest):
        key = ((m.get("metadata") or {}).get("event_payload") or {}).get("key") or ""
        if (m.get("metadata") or {}).get("event_type") == KEPT and key.startswith("delete-log "):
            out.setdefault(key.split(" ", 1)[1], m["ts"])
    return out


def logged(slack, cid, ts):
    """The delete log entries' replies under the day message TS: [(payload, message)]."""
    out = []
    for r in replies(slack, cid, ts):
        meta = r.get("metadata") or {}
        if meta.get("event_type") == remove.LOGGED:
            out.append((meta.get("event_payload") or {}, r))
    return out


def restored(entries):
    """{ts it had: ts it has now} of every message a restore already posted back."""
    out = {}
    for payload, _ in entries:
        for pair in (payload.get("restored") or "").split(","):
            if ">" in pair:
                old, new = pair.split(">", 1)
                out[old] = new
    return out


def plan(entries, only=None, done=None):
    """What a restore of ENTRIES (one day's log, logged()) would post: [{"top": copy or
    None (its message stands), "parent", "channel", "replies": [copy]}] and [(ts, why)]
    refused. ONLY (a set of the ts the messages had) narrows it; DONE (restored()) are
    left. A copy is {"payload", "message"}."""
    done = done or {}
    copies = [{"payload": p, "message": m} for p, m in entries if p.get("part")]
    groups, refused = {}, []
    for c in copies:
        p = c["payload"]
        if "from_ts" not in p:
            refused.append(("?", NO_ORIGIN))
            continue
        ts = p["from_ts"]
        top = p["from_thread"] or ts
        if only and ts not in only and top not in only:
            continue
        if ts in done:
            refused.append((ts, f"restored already, as {done[ts]}"))
            continue
        if not p.get("whole"):
            refused.append((ts, "its copy is not whole (a mention turned into text): post it by hand"))
            continue
        g = groups.setdefault(top, {"top": None, "parent": top, "channel": p["from_channel"], "replies": []})
        if p["from_thread"]:
            g["replies"].append(c)
        else:
            g["top"] = c
    return [groups[k] for k in sorted(groups, key=float)], refused


def shown(copy):
    """(text, blocks or None, metadata, attachments) to post COPY's message back as it was."""
    p, m = copy["payload"], copy["message"]
    meta = json.loads(p["from_meta"]) if p.get("from_meta") else None
    return (
        m.get("text") or "",
        (m.get("blocks") or None) if p.get("from_blocks") else None,
        meta,
        m.get("attachments"),
    )


def kept_again(slack, channel, copy):
    """The ts its feature keeps COPY's key under again, or None (not a kept message, or none)."""
    meta = shown(copy)[2] or {}
    payload = meta.get("event_payload") or {}
    if meta.get("event_type") != KEPT or payload.get("part"):
        return None
    found = find(slack, channel, payload.get("key"))
    return found[0] if found else None


def spent(slack, cid):
    """How many top-level messages the bot posted in CID within the hour (Slack.post's
    budget: a post past POST_BUDGET is folded into a thread, and a restored message must
    stand in its channel)."""
    ids, since = own(slack), time.time() - 3600
    return sum(
        1 for m in history(slack, cid, since) if is_own(m, ids) and m.get("thread_ts", m["ts"]) == m["ts"]
    )


def restore(slack, admin, days, log, deletes, only=None, dry_run=True):
    """Post back the messages logged under the delete log of DAYS in the channel ADMIN,
    each line to LOG; DRY_RUN changes nothing. Each restore is logged in DELETES
    (remove.log()). Returns how many messages were posted back."""
    cid = channel_id(slack, admin)
    days_logs = logs(slack, cid, day_start(min(days)))
    every = [e for ts in days_logs.values() for e in logged(slack, cid, ts)]
    done, posted = restored(every), 0
    for day in sorted(days):
        if day not in days_logs:
            log(f"{day}: no delete log")
            continue
        groups, refused = plan(logged(slack, cid, days_logs[day]), only, done)
        for ts, why in refused:
            log(f"{day}: refused {ts}: {why}")
        for g in groups:
            target = channel_id(slack, g["channel"])
            what = f"{g['parent']} in <#{g['channel']}> with {len(g['replies'])} replies"
            if g["top"] is None:
                if message(slack, target, g["parent"]) is None:
                    log(
                        f"{day}: refused the replies of {g['parent']}: their message is neither restored nor there"
                    )
                    continue
            else:
                again = kept_again(slack, target, g["top"])
                if again:
                    log(f"{day}: refused {g['parent']}: its key is kept again, as {again}")
                    continue
            if dry_run:
                posted += (g["top"] is not None) + len(g["replies"])
                log(f"{day}: would post back {what}")
                continue
            if g["top"] is not None and spent(slack, target) >= POST_BUDGET:
                log(
                    f"{day}: stopped at {g['parent']}: the channel's posts this hour reached {POST_BUDGET}; run it again after the hour"
                )
                return posted
            pairs = []
            parent = g["parent"]
            if g["top"] is not None:
                text, blocks, meta, attachments = shown(g["top"])
                parent = slack.post(
                    target, text, blocks, metadata=meta, cls="restored", attachments=attachments
                )
                pairs.append((g["parent"], parent))
            for c in sorted(g["replies"], key=lambda c: float(c["payload"]["from_ts"])):
                text, blocks, meta, attachments = shown(c)
                pairs.append((c["payload"]["from_ts"],
                              slack.post(target, text, blocks, thread_ts=parent, metadata=meta, attachments=attachments)))  # fmt: skip
            head = f"**{RESTORE}** restored {len(pairs)} messages in <#{g['channel']}> from the delete log of {day}"
            restored_now = ",".join(f"{a}>{b}" for a, b in pairs)
            deletes.record(
                slack, [(rich.plain(head), rich.blocks(head), {"origin": {"restored": restored_now}})]
            )
            for old, new in pairs:
                done[old] = new
            posted += len(pairs)
            log(f"{day}: posted back {what}, now {parent}")
    return posted


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cluster_bot.restore", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("config", help="the bot's config.json")
    parser.add_argument("--day", action="append", required=True, help="the delete log's day, YYYY-MM-DD")
    parser.add_argument(
        "--ts", action="append", help="a deleted message by the ts it had (all of the day's: none)"
    )
    parser.add_argument("--dry-run", action="store_true", help="what would be posted back; change nothing")
    args = parser.parse_args(argv)
    for day in args.day:
        try:
            day_start(day)
        except ValueError:
            parser.error(f"--day {day}: not YYYY-MM-DD")
    cfg = json.loads(Path(args.config).read_text())
    slack = Slack(Path(cfg["bot_token_file"]).read_text().strip())
    log = lambda line: print(f"restore: {line}")  # noqa: E731
    admin = cfg["channels"]["admin"]
    n = restore(slack, admin, args.day, log, remove.log(admin), set(args.ts or ()), args.dry_run)
    log(f"would post back {n} messages; nothing changed" if args.dry_run else f"posted back {n} messages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
