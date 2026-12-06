"""The owner's tidy of the channels the bot posts in: the messages today's code no longer
manages, deleted after a dry run. A survey comes first, so it is plain which integration
posted what:

    python -m cluster_bot.tidy CONFIG --dry-run   the survey, then each delete and why
    python -m cluster_bot.tidy CONFIG             the same, and the deletes done

The survey groups each channel's messages by who posted them (bot_id, app_id, user,
name, subtype): how many, from when to when, with how many replies, and whose they are,
an integration the config knows by its name (tidy.known: bot_id -> what it is). What
goes is what RULES name, one row each: the channel (by its role in slack_channels), what
the message is, a matcher, why it no longer belongs, and where what it said survives
(kept_in): a tidy never takes the only copy of a record. A message the bot keeps (a
key: each day's GPU and disk report, a day log, the ban list) is never a rule's; each
dated report is a message of its own, only the pin moving to today's. What the owner
ordered cleared is CLEARANCES, a table with the last day each covers and the owner's
word: nothing of a later day goes, and what goes is in the delete log, whole. In the
alert channel's threads, a notice that only repeated the one before it sooner than the
reminder interval goes too (REPEATED, cluster_bot.alerts.repeats).

What happens to a matched message is decided before anything is tried, in the dry run
as in the real one, by Slack's rule: chat.delete acts on the token's bot's own messages
alone (cluster_tools.slack is_own). The bot's are deleted, with its replies after them
(someone else's reply stays, under Slack's "deleted" mark). An integration's (an
incoming webhook of the app, another app) is "by hand": listed once per channel with a
link to each, for an admin to delete in the Slack client, and never attempted. A
person's is left. A delete Slack still refuses (cant_delete_message) is said, to delete
by hand. The deletes are paced to Slack's rate for chat.delete; a call it still limits
is sent again (cluster_tools.slack).

A notice an integration posted (a retired notice webhook's copy) is recorded as
announced in the notices round's record (cluster_bot.notices SEEN_PATH, under its lock)
when the round has none, with no ts: the round counts it as done ("missing" once the
copy is deleted by hand) and never posts or pins it again. The dry run records nothing.
"""

import argparse
import json
import re
import sys
import time
from collections import namedtuple
from pathlib import Path

from cluster_tools import cards, emoji, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.usage_report import DAY_TITLE  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    key_of,
    Error,
    Slack,
    channel_id,
    delete,
    history,
    is_own,
    own,
    own_user,
    replies,
    unmentioning,
)

from . import alerts, notices, remove, state

DELETE, BY_HAND, LEFT = "delete", "by hand", "left"

# Slack's chat.delete is a Tier 3 method (about 50 a minute): one call this often.
PAUSE = 1.2
# The deleted messages one entry of the delete log holds: its pages split it within
# Slack's limits, and the day log is read once an entry.
LOG_BATCH = 25
# Who the delete log names for what a tidy deleted (cluster_bot.remove).
TIDY = "the owner's tidy (cluster-bot tidy)"
REFUSED = ("cant_delete_message",)

# Alertmanager's own title for Slack ([FIRING:2] ...), before the footer was set.
ALERT_TITLE = re.compile(r"^\[(FIRING|RESOLVED)(:\d+)?\]")
# A ban notice of the old format: its list cut at LIST_MAX bans, "외 N개" (N more).
CUT_LIST = re.compile(r"외 \d+개")


def _alert_by_webhook(m, ctx):
    """An Alertmanager alert (its footer, or its default title) that the bot user did not
    post: posted through an incoming webhook, which Alertmanager never edits. With the bot
    user unknown, none (Alertmanager's own messages would look the same)."""
    alert = any(
        a.get("footer") == "Alertmanager" or ALERT_TITLE.match(a.get("title") or a.get("fallback") or "")
        for a in m.get("attachments") or []
    )
    return alert and bool(ctx.user) and m.get("user") != ctx.user


def _old_ban_notice(m, ctx):
    """A new-bans notice whose list was cut in the message ("외 N개"), with no thread; its
    text after the admin mention (cluster_tools.slack.mentioning) names it."""
    text = unmentioning(m.get("text"))[1]
    shown = json.dumps(m.get("blocks") or [], ensure_ascii=False)
    return text.startswith("새로 차단된 주소") and bool(CUT_LIST.search(shown)) and not m.get("metadata")


def _integration_notice(m, ctx):
    """A notice post (cluster_bot.notices.identify) that the bot did not post: the round
    leaves those as another's ("foreign"), and keeps its own."""
    return ctx.notice(m) is not None and not is_own(m, ctx.ids)


# A report's mark before its title: emoji.REPORT, or the character itself as the code
# wrote it before 2026-11-27 ("\U0001f4ca").
_REPORT_MARK = re.compile(rf"^(?:{re.escape(emoji.REPORT)}|\U0001f4ca) ")
# The hourly GPU report's title before the day's one message (decision 12): today's word,
# and the English of before 2026-11-25; the stamp follows two spaces (cards.title).
HOURLY_TITLES = re.compile(rf"(?:{re.escape(DAY_TITLE)}|GPU usage)  ")


def _report_title(m):
    """M's title with the usage reports' mark before it left out (cluster_tools.cards)."""
    return _REPORT_MARK.sub("", title(m))


def _hourly_gpu_report(m, ctx):
    """A GPU report of the hourly posts before the day's one message (decision 12,
    2026-11-28): titled as the day message, or in English before 2026-11-25, but not the
    kept one (no key)."""
    return bool(HOURLY_TITLES.match(_report_title(m))) and key_of(m) is None


# The daily disk report's title as the code wrote it until 2026-11-27, posted with no key:
# in English until 2026-11-25, then in Korean, the day after one space
# (tests/cluster-bot/fixtures/tidy: each look from its commit's own code); in Korean as
# the title was then or as cluster_bot.restyle renamed it since (cards.status_titles).
OLD_DISK_TITLE = re.compile(
    "(?:Disk usage|" + "|".join(map(re.escape, cards.status_titles("disk"))) + r") \d{4}-\d{2}-\d{2}"
)


def _old_disk_report(m, ctx):
    """A daily disk report of the look before its key (2026-11-30), no key."""
    return bool(OLD_DISK_TITLE.fullmatch(_report_title(m))) and key_of(m) is None


# The weekly summary's first look, in English, before the status channel spoke Korean
# (2026-11-23); no key.
FIRST_WEEKLY_TITLE = re.compile(r"GPU usage, last 7 days: .*")


def _first_weekly(m, ctx):
    """The weekly summary of its first look (English, 2026-11-23), no key."""
    return bool(FIRST_WEEKLY_TITLE.fullmatch(_report_title(m))) and key_of(m) is None


Rule = namedtuple("Rule", "channel what match why kept_in")
# What each rule deletes, and where its facts survive (KEPT_IN): a tidy never takes the only
# copy of a record away. A message the bot keeps (key_of: a dated report, a day log, the
# ban list) is never a rule's (plan()): each day's GPU and disk report and each week's
# summary is a message of its own, kept, only the pin moving to today's (owner
# 2026-12-01: c5d372cc's rule deleting earlier days' disk reports was never the owner's,
# and took three days' reports away).
RULES = (
    Rule("admin", "an alert", _alert_by_webhook,
         "posted through an incoming webhook, never edited when it resolved; "
         "Alertmanager now posts with the bot and edits its message in place",
         "by hand only (an integration's): the admin who deletes it decides"),
    Rule("admin", "a ban notice", _old_ban_notice,
         "the old format, its list cut; the kept ban list and its thread hold every ban",
         "the kept ban list and its thread (cluster_bot.bans)"),
    Rule("announce", "a notice", _integration_notice,
         "posted by an integration, not the bot; the notices round keeps the bot's own posts",
         "the notice page on the docs site and its git history"),
)  # fmt: skip

# What the owner ordered cleared, one row each: the channel, what, how it is recognized,
# the last day it covers (THROUGH, inclusive: a message of a later day is never cleared,
# whatever it looks like) and the owner's word with its date. Nothing else deletes a
# record, and a clearance only what is dated on or before its day; what it deletes
# survives in the delete log, whole (cluster_bot.remove), from where `cluster-bot
# restore` posts it back.
Clearance = namedtuple("Clearance", "channel what match through word")
CLEARED_KEPT_IN = "the delete log, whole (cluster-bot restore posts it back)"
CLEARANCES = (
    Clearance("status", "an hourly GPU report", _hourly_gpu_report, "2026-11-28",
              "the hourly posts of before the day's one message (decision 12): owner 2026-11-30, "
              "confirmed 2026-12-01"),
    Clearance("status", "a disk report of the old look", _old_disk_report, "2026-11-26",
              "the disk reports of 2026-11-26 and before, for a tidy channel: owner 2026-12-01; "
              "those of 2026-11-27 on are kept"),
    Clearance("status", "the weekly summary's first look", _first_weekly, "2026-11-23",
              "the first weekly summary, in English and of no GPU-hours, which no restyle reads: "
              "owner 2026-12-03"),
)  # fmt: skip


def rule_of(role, m, ctx):
    """The Rule that takes M in the channel of ROLE, or None: a RULES row for a message the
    bot does not keep, else a CLEARANCES row whose day M is on or before."""
    if key_of(m) is None:
        rule = next((r for r in RULES if r.channel == role and r.match(m, ctx)), None)
        if rule is not None:
            return rule
    for c in CLEARANCES:
        if c.channel == role and day(m["ts"]) <= c.through and c.match(m, ctx):
            return Rule(c.channel, c.what, c.match, c.word, CLEARED_KEPT_IN)
    return None


# What an alert thread's repeated notice is (alerts.repeats), as a rule row says it; its
# channel is the alert channel (Context.alerts), its matcher reads a thread, not a message.
REPEATED = Rule(None, "a repeated alert notice", alerts.repeats,
                "the same as the notice before it, sent again sooner than the reminder interval "
                "(slack_alert_repeat_hours; owner 2026-12-02: once a day, not every hour)",
                "the notice before it in the same thread, word for word")  # fmt: skip


class Context:
    """What the matchers read: the bot's IDS (own()) and USER (own_user()), the KNOWN
    integrations ({bot_id: what it is}), the notices (notices.notices_of) with the
    round's record SEEN, kept at SEEN_PATH, TODAY (YYYY-MM-DD, the run's day) and ALERTS,
    the alert channel and its reminder interval in seconds ((channel, repeat), the bot's
    config "alerts"; None: no alert thread is read)."""

    def __init__(self, ids, user, known=None, notes=None, seen=None, seen_path=None, today=None, alerts=None):
        self.ids, self.user, self.known, self.alerts = ids, user, dict(known or {}), alerts
        self.today = today or time.strftime("%Y-%m-%d")  # the day the run's dates compare with
        self.notes, self.seen, self.seen_path = notes or {}, seen or {}, seen_path
        self._recorded = {e["ts"]: nid for nid, e in self.seen.items() if isinstance(e, dict) and e.get("ts")}
        self._sites = {n[: n.index("/news/") + len("/news/")] for n in self.notes if "/news/" in n}

    def ours(self, m):
        """M is the bot's own: the only messages the token may delete."""
        return is_own(m, self.ids)

    def fate(self, m):
        """What becomes of M when a rule matches it: DELETE (the bot's), BY_HAND (an
        integration's: Slack lets only an admin in its client delete it), LEFT (a
        person's)."""
        if self.ours(m):
            return DELETE
        return BY_HAND if m.get("bot_id") else LEFT

    def whose(self, m):
        """Who M is, in words: the bot, a known integration by its name, the app's other
        integration (an incoming webhook), another app, a person."""
        if self.ours(m):
            return "the bot's"
        if m.get("bot_id") in self.known:
            return self.known[m["bot_id"]]
        if m.get("bot_id"):
            return (
                "the app's, not its bot"
                if self.ids[1] and m.get("app_id") == self.ids[1]
                else "another app's"
            )
        return "a person's"

    def notice(self, m):
        return notices.identify(m, self.notes, self._recorded, self._sites)[0]


def poster(m):
    """Who posted M, as the survey groups it: (bot_id, app_id, user, name, subtype)."""
    name = m.get("username") or (m.get("bot_profile") or {}).get("name") or ""
    return tuple(m.get(k) or "" for k in ("bot_id", "app_id", "user")) + (name, m.get("subtype") or "")


def title(m):
    """What M says first, to name it: the first line of its blocks, else of an attachment's
    title, fallback or text (an incoming webhook's, Alertmanager's), else of its text; a
    leading mention left out. "" only for a message that shows nothing."""
    attachments = m.get("attachments") or []
    for said in (rich.read(m.get("blocks")), *(a.get(k) for k in ("title", "fallback", "text") for a in attachments),
                 m.get("text")):  # fmt: skip
        for line in (said or "").splitlines():
            line = unmentioning(line.strip())[1].strip()
            if line:
                return line
    return ""


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(float(ts)))


def survey(messages, ctx):
    """The channel's MESSAGES by poster(): [line], the most first, each ending with its
    newest message's title(), so an integration nobody knows can be told by what it says."""
    groups = {}
    for m in messages:
        g = groups.setdefault(poster(m), {"n": 0, "ts": [], "replies": 0, "whose": ctx.whose(m), "newest": m})
        g["n"] += 1
        g["ts"].append(float(m["ts"]))
        g["replies"] += m.get("reply_count") or 0
        if float(m["ts"]) > float(g["newest"]["ts"]):
            g["newest"] = m
    out = []
    for key, g in sorted(groups.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        who = " ".join(f"{k}={v}" for k, v in zip(("bot_id", "app_id", "user", "name", "subtype"), key) if v)
        out.append(f"{who or 'unknown'}: {g['n']} messages, {day(min(g['ts']))} to {day(max(g['ts']))}, "
                   f"{g['replies']} replies, {g['whose']}, newest: {title(g['newest'])[:80]!r}")  # fmt: skip
    return out


def plan(role, messages, ctx):
    """What RULES make of the posts in the channel of ROLE: [{"do", "ts", "what", "why",
    "by", "whose", "replies", "day", "text"}], oldest first, do as Context.fate says. A
    notice of an integration the round has no record of carries "record": its id, to
    record as announced (record_notices)."""
    out = []
    for m in sorted(messages, key=lambda m: float(m["ts"])):
        if m.get("thread_ts", m["ts"]) != m["ts"]:
            continue  # a reply goes with its parent
        rule = rule_of(role, m, ctx)
        if rule is None:
            continue
        a = {"do": ctx.fate(m), "ts": m["ts"], "what": rule.what, "why": rule.why, "by": poster(m),
             "whose": ctx.whose(m), "replies": m.get("reply_count") or 0, "day": day(m["ts"]),
             "text": title(m)[:80], "message": m}  # fmt: skip
        if a["do"] == BY_HAND:
            a["why"] += "; Slack lets only an admin delete it, in the Slack client"
        elif a["do"] == LEFT:
            a["why"] = "a person's: never touched"
        if rule.match is _integration_notice and ctx.notice(m) not in ctx.seen:
            a["record"] = ctx.notice(m)
        out.append(a)
    return out


def repeated(slack, cid, messages, ctx):
    """The actions for each alert thread's repeated notices in channel CID (REPEATED): none
    unless CID is the alert channel (ctx.alerts). Each is the bot's, deleted alone."""
    if not ctx.alerts or channel_id(slack, ctx.alerts[0]) != cid:
        return []
    out = []
    for m in sorted(messages, key=lambda m: float(m["ts"])):
        if not (alerts.is_notice(m, ctx.ids) and m.get("reply_count")):
            continue
        for r in REPEATED.match(replies(slack, cid, m["ts"]), ctx.ids, int(ctx.alerts[1])):
            out.append({"do": ctx.fate(r), "ts": r["ts"], "what": REPEATED.what, "why": REPEATED.why,
                        "by": poster(r), "whose": ctx.whose(r), "replies": 0, "day": day(r["ts"]),
                        "text": title(r)[:80], "message": r})  # fmt: skip
    return out


def describe(a, extra=""):
    by = "/".join(v for v in a["by"][:3] if v) or "?"
    return (f"{a['do']} {a['ts']} ({a['day']}, by {by}, {a['whose']}) {a['what']} {a['text']!r}: "
            f"{a['why']}{extra}")  # fmt: skip


def permalink(slack, channel, ts):
    """The link an admin opens to delete TS by hand; "" when Slack gives none."""
    try:
        return slack.call("chat.getPermalink", channel=channel, message_ts=ts).get("permalink", "")
    except Error:
        return ""


def record_notices(ctx, actions, log, dry_run):
    """Record each notice ACTIONS name (plan's "record") as announced in the round's
    record, under its lock, with no ts: the round never posts or pins it again."""
    todo = {}
    for a in actions:
        if a.get("record"):
            todo.setdefault(a["record"], a)  # the oldest copy names it
    for nid, a in sorted(todo.items()):
        n = ctx.notes.get(nid) or {}
        if dry_run or not ctx.seen_path:
            log(f"  would record {nid} as announced: an integration's copy stands ({a['ts']})")
            continue
        with state.locked(ctx.seen_path, {}) as seen:
            if nid not in seen:
                seen[nid] = {"date": n.get("date", a["day"]), "digest": n.get("digest", ""),
                             "copy": "an integration's copy, to delete by hand"}  # fmt: skip
                log(f"  recorded {nid} as announced: the notices round will not post it again")


def thread_of(slack, channel, a, ctx):
    """(the app's replies under A to delete, how many replies are someone else's)."""
    if not a["replies"]:
        return [], 0
    found = replies(slack, channel, a["ts"])
    mine = [r for r in found if ctx.ours(r)]
    return mine, len(found) - len(mine)


def drop(slack, channel, ts, log, pause, a):
    """Delete TS; a refusal is said and False."""
    try:
        delete(slack, channel, ts)
    except Error as e:
        if not any(code in str(e) for code in REFUSED):
            raise
        log(describe(a, f": Slack refused ({e}); delete it by hand"))
        return False
    finally:
        pause(PAUSE)
    return True


def _by_poster(actions):
    """ACTIONS grouped by who posted them, oldest first in each group."""
    out = {}
    for a in sorted(actions, key=lambda a: float(a["ts"])):
        out.setdefault(a["whose"], []).append(a)
    return out


def tidy(slack, channels, ctx, log, deletes, dry_run=True, pause=time.sleep, every_link=False):
    """Survey and tidy CHANNELS ({role: name or ID}), each line to LOG; DRY_RUN changes
    nothing. Each delete, with the bot's replies it takes, is logged whole in DELETES first
    (cluster_bot.remove.log_entry, LOG_BATCH messages an entry): a tidy takes nothing away
    unlogged. The messages only an admin may delete are counted by poster; EVERY_LINK
    lists each with its link. Returns the actions, "done" set on each delete carried out."""
    out, roles_of = [], {}
    for role, name in sorted(channels.items()):
        if name:  # two roles may name one channel: it is read once, with the rules of both
            roles_of.setdefault(channel_id(slack, name), []).append(role)
    for cid, roles in roles_of.items():
        name = channels[roles[0]]
        try:
            messages = history(slack, cid)
        except Error as e:
            if "missing_scope" not in str(e):
                raise
            log(f"{name}: the history is not readable ({e}): import the app manifest")
            continue
        log(f"{name} ({', '.join(roles)}): {len(messages)} messages")
        for line in survey(messages, ctx):
            log(f"  {line}")
        actions = [a for r in roles for a in plan(r, messages, ctx)] + repeated(slack, cid, messages, ctx)
        due = []  # (action, the bot's replies under it, what to say) of each delete, in order
        for a in actions:
            a["channel"] = name
            if a["do"] == BY_HAND:
                continue
            mine, theirs = thread_of(slack, cid, a, ctx) if a["do"] == DELETE else ([], 0)
            extra = f", with {len(mine)} replies of the bot" if mine else ""
            extra += f"; {theirs} replies of others stay" if theirs else ""
            if dry_run or a["do"] != DELETE:
                log(f"  {describe(a, extra)}")
                continue
            due.append((a, mine, extra))
        # Logged whole a batch at a time, then deleted: the record goes first, and the day
        # log is read once a batch, not once a message (2026-11-30: 250 deletes took minutes).
        for i in range(0, len(due), LOG_BATCH):
            batch = due[i : i + LOG_BATCH]
            deletes.record(slack, remove.log_entry(TIDY, cid, [(a["message"], mine) for a, mine, _ in batch]))
            for a, mine, extra in batch:
                if drop(slack, cid, a["ts"], log, pause, a):
                    for r in mine:
                        drop(slack, cid, r["ts"], log, pause, {**a, "ts": r["ts"], "what": "its reply"})
                    a["done"] = True
                    log(f"  {describe(a, extra).replace('delete', 'deleted', 1)}")
        by_hand = [a for a in actions if a["do"] == BY_HAND]
        if by_hand:
            log(f"  by hand in the Slack client (an admin), {len(by_hand)} messages"
                + ("" if every_link else " (each with its link: --by-hand)"))  # fmt: skip
            for poster, items in sorted(_by_poster(by_hand).items()):
                log(f"    {len(items)} by {poster}, {items[0]['day']} to {items[-1]['day']}")
            if every_link:
                for a in by_hand:
                    a["link"] = permalink(slack, cid, a["ts"])
                    log(f"    {a['link'] or a['ts']}  {describe(a)}")
        record_notices(ctx, actions, log, dry_run)
        out += actions
    return out


def context(slack, cfg, log, fetch=notices.fetch_json):
    """The Context of the bot's config CFG: its IDs, the known integrations, the notices."""
    docs = cfg.get("notices") or {}
    notes = {}
    if docs.get("url"):
        try:
            notes = notices.notices_of(fetch(docs["url"]), docs.get("mention", ""))
        except (OSError, ValueError) as e:
            log(f"notices.json not read ({e}): no notice post is deleted")
    seen = state.read(docs["seen"], {}) if docs.get("seen") else {}
    known = (cfg.get("tidy") or {}).get("known") or {}
    a = cfg.get("alerts") or {}
    told = (a["channel"], a["repeat"]) if a.get("channel") and a.get("repeat") else None
    return Context(own(slack), own_user(slack), known, notes, seen, docs.get("seen"), alerts=told)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cluster_bot.tidy", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("config", help="the bot's config.json")
    parser.add_argument("--dry-run", action="store_true", help="the survey and each delete; change nothing")
    parser.add_argument("--by-hand", action="store_true",
                        help="list each message only an admin can delete, with its link")  # fmt: skip
    args = parser.parse_args(argv)
    cfg = json.loads(Path(args.config).read_text())
    channels = (cfg.get("tidy") or {}).get("channels") or {}
    if not channels:
        parser.error(f"{args.config}: no tidy channels")
    slack = Slack(Path(cfg["bot_token_file"]).read_text().strip())
    log = lambda line: print(f"tidy: {line}")  # noqa: E731
    actions = tidy(slack, channels, context(slack, cfg, log), log, remove.log(cfg["channels"]["admin"]),
                   dry_run=args.dry_run, every_link=args.by_hand)  # fmt: skip
    log(summary(actions, args.dry_run))
    return 0


def summary(actions, dry_run):
    """The run's last line: what it would do, what it did, or that it changed nothing."""
    deletes = [a for a in actions if a["do"] == DELETE]
    hand = sum(1 for a in actions if a["do"] == BY_HAND)
    left = len(actions) - len(deletes) - hand
    rest = f"{hand} to delete by hand, {left} left"
    if dry_run:
        return f"would delete {len(deletes)} messages, {rest}; nothing changed"
    done = sum(1 for a in deletes if a.get("done"))
    if not done:
        return f"nothing deleted: {len(deletes)} to delete, {rest}"
    return f"deleted {done} of {len(deletes)} messages, {rest}"


if __name__ == "__main__":
    sys.exit(main())
