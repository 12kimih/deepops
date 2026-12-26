"""slack: the one client for Slack's Web API, for every tool that tells people something.

    slack = Slack(token, dm_log=DmLog("#alerts"))  # dry_run=True prints instead
    slack.post("#infra-status", text, blocks=None, thread_ts=None) -> the message's ts
    slack.dm("U0123ABCD", text, kind="disk", login="kim")         -> (DM channel, ts) once
                                               Slack confirmed it; NotDelivered when it
                                               reached no one (no member, a dry run); without
                                               Slack(tells=True) the record alone
    slack.dm(..., events=[(rule, key)])     -> the same, the actions it is of kept for the
                                               person first, whatever came of it
                                               (Slack(ledger=...), cluster_tools.actions)
    slack.dm_channel("U0123ABCD")           -> a member's DM channel, for a preview
    slack.update(channel, ts, text, blocks=None)                  -> edits a message
    member(slack, user, user_map, email_domain, cache) -> a person's Slack member ID
    slack.call(method, **params)            -> any other method, parsed
    cursored(slack, method, key, **params)  -> every item of a list Slack pages, to its end
    sections(text), table(header, rows)     -> message blocks within Slack's limits
                                               (cluster_tools.rich: the Markdown every
                                               text is written in, sent as rich text)
    mentioning(who, text, blocks)           -> (text, blocks) that notify WHO first
    unmentioning(text)                      -> (who, text): its inverse, on a text read
    bar(percent)                            -> a text gauge for a code span or table
    pages(title, blocks)                    -> thread replies [(text, blocks)] holding
                                               every block, each within Slack's limits
    keep(slack, channel, key, card, thread, record) -> one message kept up to date, with
                                               its pages (below); the record to keep
    append(slack, channel, ts, entry, key)  -> ENTRY's replies under TS, posted once and
                                               never edited or deleted
    revise(slack, channel, ts, text, blocks, key=...) -> TS edited, what it said before
                                               appended to its thread first
    message(slack, channel, ts, thread_ts)  -> one message as Slack holds it
    find(slack, channel, key, legacy) -> the bot's own messages marked KEY, newest first
    pin_newest(slack, channel, kinds, oldest) -> the newest message of each kind (a key's
                                               first word) pinned, the bot's others of it not
    DailyLog(channel, key, title, logged).record(slack, entry) -> ENTRY's replies under
                                               the day's one message (DmLog: the DMs')

A message the bot keeps up to date (a list edited in place, a day's log) is marked with
Slack's message metadata (event_type KEPT, payload {"key", "part"}) and found in the
channel's history, never only through a ts the caller kept: a record lost, unreadable or
from before a restart posted a second copy beside the first (the ban list, 2026-11-26).
keep() reads the history before it posts and on its first round in a process, adopts
one copy (the recorded one, else the newest), deletes the others with their replies,
and keeps the full text in the thread, one reply per page, edited in place and the
extra ones deleted. Without the history scopes (the app manifest not imported yet) it
works from the record alone and says so. Its pages are the only replies it edits or
deletes: a reply marked otherwise (append(), a day log's entry) is a record, left as
posted whatever happens to the message.

The one rule of a message edited in place: its body shows the latest,
its thread every record before. A message whose state its own records tell (the GPU day
message's hours, the ban list's changes, an alert group's notices) appends those
(append()); one whose text is simply replaced (a docs notice) is edited with revise(),
which appends what it said first. A delete takes nothing away unlogged
(cluster_bot.remove.delete_logged). tests/slack-text/test_records.py reviews every edit
and delete.

Every message in a channel goes through post(), and a top-level one says what it is
(CLASSES): a message kept up to date (keep()), a day log's message (DailyLog), a
scheduled report, an administrators' action, or the answer to a person's request; a
reply is bounded by its parent and says nothing. A top-level post without a class is
refused, so no tool can open a new stream of channel messages unnoticed ("nothing may flood a channel"). A person is told only by DM: no channel post
may mention one, in any class; only an administrators' action may mention their group
(or everyone), and an action carries a key, so the same one is posted once, never as a
reminder (found in the channel's history: every sender alike)
(owner, decision 12, 2026-11-28). Each post is counted
(slack_posts_total{sender, channel_role, class, place}, with counts; place top, thread
or folded) for the budget alert (SlackChannelPostsHigh), and past POST_BUDGET top-level
posts of the bot in a channel within the hour (read from Slack, every sender alike) the
rest go in the thread of one message saying so (fold), so even a tool gone wrong posts
at most one more top-level message an hour. PLACES ({channel: role}, slack_channels)
names a channel's role, for the count and the fold's language (LANGUAGE).

Every message to a person goes through dm(), never post(), which refuses a member ID: so
each DM is in the journal (one "dm KIND LOGIN" line) and, unless sent with log=False,
logged for the administrators (DmLog: in a daily thread of their channel, no mention,
so the channel's alerts stay on top): they see what people were told, word for word,
and can help. The log entry is built from the very message dm() sent (dm_log_entry), so
the two never differ. The day's message, its count, whom it was about and its replies are
Slack's alone, read from the channel, so every sender on every host (the bot, the usage
reports) shares one day message and one count.

A cluster that tells no one (cluster_tools.notices: medium none) makes the same notices
through the same dm(), on a client with TELLS false: no DM goes, the log's entry is the
notice, word for word what a person would have read, and says it was not sent. One log, one look and one caller's code on every cluster.
A client tells nobody unless its maker says the cluster does (TELLS, from its medium), and
one that tells nobody cannot reach a person at all: call(), the one way to Slack, takes
only what is known to reach no person (reaches_person: REACHES_NOBODY, and a message whose
place is a channel and which mentions nobody: no person, no group, not everyone), whoever
asks. So a new tool that forgets the medium, and a method nobody has judged yet, are refused,
never heard. One mention passes: the administrators' own group (ADMINS) in their own channel,
or nobody would be called to what they must act on. What is sent to Slack past call() (the
bot's answer to a command, to an address Slack gave it) asks permit() first.

Every failure is an Error naming the method and Slack's reason; Error is a RuntimeError,
NoAnswer the Error of a call Slack gave no answer to (a timeout, a reset, HTTP 5xx).
Each call is bounded by TIMEOUT seconds. A call Slack rate-limits (HTTP 429) is sent
again once, after the Retry-After it names (at most RETRY_MAX seconds). A post with no
answer may still have been taken: every post carries a mark of its own (SENT_KEY in its
metadata payload), and it is sent again only when its channel or thread holds no
message with that mark, so a timeout loses no report and none is posted twice. A run with a
time of its own to keep gives the client a BUDGET (seconds, from the client's making):
once spent, every further call fails at once (code "over_budget"), and no wait or
timeout runs past it, so a Slack that hangs cannot hold a run past its unit's time. Interactive features (buttons, forms, Socket
Mode) are the cluster bot's (roles/cluster_bot); this module only sends and reads.
Python 3.9 or newer, standard library only.
"""

import hashlib
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime

from . import dates, emoji, rich
from .files import count_in_textfile
from .prom import key
from .render import printable, width

API = "https://slack.com/api/"
TIMEOUT = 30
# The longest Retry-After a rate-limited call waits before its one retry (seconds).
RETRY_MAX = 60
# A call that failed in transit (a reset, a timeout, an answer cut short: 2026-11-30, an
# IncompleteRead of conversations.list) or that Slack failed (5xx) is sent again, this many
# tries in all, after TRANSIENT_WAIT seconds, doubling, when sending it twice does nothing
# twice (REPEATABLE).
TRANSIENT_TRIES = 4
TRANSIENT_WAIT = 2
# The methods sent again after such a failure: every read, and the writes whose second
# sending changes nothing (the same edit, a delete or a pin Slack then answers as done:
# GONE, PINNED, UNPINNED). Never a post: Slack may have taken the first.
REPEATABLE = re.compile(
    r"[a-zA-Z.]+\.(?:list|history|replies|info|test|lookupByEmail|getPermalink)"
    r"|chat\.(?:update|delete)|pins\.(?:add|remove)|views\.publish|conversations\.open"
)
# A Slack member ID (users, and workspace-wide W... IDs).
MEMBER = re.compile(r"[UW][A-Z0-9]+")
# A mention mentioning() puts first: a member, a user group or a special one (<!here>).
MENTIONED = re.compile(r"(<(?:@[UW][A-Z0-9]+|!subteam\^[A-Z0-9]+|![a-z]+)(?:\|[^>]*)?>)(?: |$)")
# How long a looked-up member ID is trusted (seconds).
MEMBER_TTL = 86400
# The page size of a list read with a cursor: Slack recommends 100 to 200 (its pagination
# guide; conversations.list: "Must be an integer under 1000"). A page may hold fewer and
# still not be the last: only an empty next_cursor ends a list (cursored()).
PAGE = 200
MAX_BLOCKS = 45  # Slack allows 50 blocks per message
MAX_SECTION = 2900  # and 3000 characters per section text
# The characters of shown text one thread reply holds: Slack refuses a message far
# longer (msg_too_long), and a reply this size is still read at a glance.
MAX_PAGE = 12000
# The metadata event_type of a message kept up to date (keep()) and of its pages.
KEPT = "cluster_kept"
# The metadata event_type of a record appended under a message (append()): never edited
# or deleted once posted (an edit never takes a record away).
RECORD = "cluster_record"
# What Slack says of a message that is not there any more, or that it will not edit.
GONE = ("message_not_found", "thread_not_found", "cant_update_message")
BAR_WIDTH = 10
# The metadata event_type of a logged notice's replies (payload: part, and the first one's
# kind and login), which the day message's count and people are read from.
DM_LOGGED = "cluster_dm_logged"
# How often the count is read again after an edit, while another sender's edit races it.
DM_LOG_RECOUNT = 3
# What a top-level post in a channel is (post(cls=...)); a reply needs none.
CLASSES = {
    "kept": "a message kept up to date (keep())",
    "notice": "an announcement in the announcement channel (a docs notice): besides an action, the "
    "only post that may mention a group or everyone, as its channel's mention leads it",
    "log": "a day log's message (DailyLog)",
    "report": "a scheduled report (the GPU and disk reports)",
    "event": "what the cluster does at a moment people were told of (a maintenance window's start, "
    "extension and end): one plain line, mentioning no one",
    "action": "what an administrator must act on: the only post that may mention their group, "
    "sent once per its key",
    "answer": "the answer to a person's request (the cluster bot)",
    "restored": "a deleted message posted back from the delete log (cluster-bot restore)",
}
# The metadata event_type of a post that has no mark of its caller's, and the payload key
# of every post's own mark (_send): what finds a post Slack gave no answer to.
SENT = "cluster_sent"
SENT_KEY = "sent"
# How far before a post's sending its copy is looked for: Slack's clock against this
# host's (seconds).
SENT_SKEW = 120
# The metadata event_type of an administrators' action (post(cls="action")): its payload's
# key is what post() finds an earlier one by, this far back (seconds): what an action
# asks for is said once and never as a reminder, and one asked for anew has a new key.
ACTION = "cluster_action"
ACTION_KNOWN = 60 * 86400
# A mention of a person (no channel post may hold one: a person is told by DM) and of a
# group or everyone (only an administrators' action may), as text and as rich text.
MENTION = re.compile(r"<(@[UW][A-Z0-9]+|!subteam\^[A-Z0-9]*|!(?:here|channel|everyone)\b)")
# A place a channel's members read: its name or its ID. A member (U..., W...), a DM (D...)
# and a person by @name are none.
CHANNEL = re.compile(r"#.+|[CG][A-Z0-9]+")
# The Web API methods known to reach no person, of those the code calls: a read, or a change
# to a channel, a message in one or an app's settings. One is added here when code first
# calls it, once its page of Slack's list says so (https://docs.slack.dev/reference/methods,
# read 2026-12-26); until then a client that tells nobody refuses it. Not here, for they
# reach a person: conversations.open and .invite, views.*, chat.postEphemeral and
# .scheduleMessage, files.*, reminders.add, and more with each year. The posts and edits
# (POSTS) and the canvases (CANVASES) go by their place and what they say.
REACHES_NOBODY = frozenset({
    "apps.connectManager", "apps.manifest.export", "apps.manifest.update", "auth.test", "bookmarks.add",
    "bookmarks.edit", "bookmarks.list", "bookmarks.remove", "bots.info", "canvases.delete", "chat.delete",
    "chat.getPermalink", "conversations.history",
    "conversations.info", "conversations.list", "conversations.replies", "conversations.setPurpose",
    "conversations.setTopic", "pins.add", "pins.remove", "usergroups.list", "users.lookupByEmail",
})  # fmt: skip
POSTS = {"chat.postMessage", "chat.update"}
CANVASES = {"canvases.create", "canvases.edit", "conversations.canvases.create"}
# A mention in a canvas's Markdown of whom it is not a channel of (![](@U...); a channel is
# ![](#C...)), as the call's JSON holds it.
CANVAS_MENTION = re.compile(r"!\[[^\]]*\]\(@")
# What the client itself gives a post or an edit. Another parameter may make a name in the
# text a mention (link_names, parse) or carry a text of its own (markdown_text).
POST_PARAMS = {
    "channel", "ts", "text", "blocks", "attachments", "metadata", "thread_ts", "unfurl_links", "unfurl_media",
}  # fmt: skip
# The bot's top-level posts in one channel within an hour past which the rest are folded
# into one message's thread (post()); the budget alert fires at the same count.
POST_BUDGET = 20
# The language the cluster writes in each channel role (slack_channels) and in a DM: the
# administrators' and the status channel, whose messages are figures and tables, all
# English; where the cluster speaks to people (help, notices, DMs), Korean. A text copied into a log (a DM, a deleted message) stays as
# it was sent. The tests hold every message to its place's language.
LANGUAGE = {"admin": "en", "status": "en", "help": "ko", "announce": "ko", "dm": "ko"}
# The label of a message's earlier version in its thread (revise()), per language.
EARLIER_TEXT = {"en": "Earlier version, until {when}", "ko": "{when}까지의 이전 내용"}
FOLD_TEXT = {
    "en": "More than {n} messages within the hour: the rest until {until} are in this thread.",
    "ko": "최근 1시간 메시지 {n}개 초과, {until}까지 이 스레드에 게시",
}


def fold_text(language, now):
    """The fold's notice in LANGUAGE posted at NOW: the posts until the hour ends go in its
    thread (00:00 of the next day after 23:xx, its date said: dates.moment)."""
    until = dates.moment(datetime.fromtimestamp(now + 3600).replace(minute=0, second=0), now)
    return FOLD_TEXT[language].format(n=POST_BUDGET, until=until)


class Error(RuntimeError):
    """Slack refused or could not be reached; str() says which method and why. CODE is
    Slack's error when it answered and refused (ok false: invalid_auth, token_revoked),
    None when no answer came (a timeout, HTTP 5xx), which a later try may not meet."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class NoAnswer(Error):
    """Slack gave no answer (a timeout, a reset, an answer cut short, HTTP 5xx): the call
    may or may not have taken effect. CODE is None."""


def reaches_person(method, params, spared=frozenset()):
    """Whether the Web API call METHOD with PARAMS may reach a person rather than a channel:
    every one that is not known not to. A post or an edit reaches one unless its place is a
    channel and it mentions nobody but SPARED (a mention rings wherever it stands, a group's
    and everyone's as a person's; mentioned()); a canvas alike, and its access, where it is given to
    members by ID; any other, unless it is one of REACHES_NOBODY."""
    if method in POSTS:
        if not CHANNEL.fullmatch(params.get("channel") or "") or not POST_PARAMS.issuperset(params):
            return True
        try:
            said = {k: json.loads(params.get(k) or "[]") for k in ("blocks", "attachments")}
        except ValueError:
            return True
        return not mentioned({"text": params.get("text") or "", **said}) <= spared
    if method in CANVASES:
        written = f"{params.get('document_content') or ''}{params.get('changes') or ''}"
        placed = method == "canvases.edit" or CHANNEL.fullmatch(params.get("channel_id") or "")
        return not placed or bool(CANVAS_MENTION.search(written))
    if method == "canvases.access.set":
        return bool(params.get("user_ids"))
    return method not in REACHES_NOBODY


class NotDelivered(Error):
    """A DM that reached no one: the person is not linked to Slack (no member ID), or
    the run is a dry run (printed, never sent). Slack.dm raises it, the one place that
    can confirm a delivery, so no caller records a person as told on a DM nobody received
    (a measure that follows a notice goes by its attempt, cluster_tools.notices). CODE:
    "unlinked" or "dry_run"."""


class DailyLog:
    """A record the administrators open only when they want it: in CHANNEL, one message
    a day, the day log KEY's (cluster_tools.cards.day_log: its name and day the header,
    how many entries its first line), its count kept up to date, and under it each entry
    (a list of replies). Slack holds it all: the day's message is the bot's one marked
    "KEY DAY" (find()), the count is the replies marked LOGGED (event_type), so any number
    of senders, in any process on any host, share them. Two senders that start a day at
    once each post a day message, see both, and keep the older; a count one of them wrote
    over is read again and set right (DM_LOG_RECOUNT). No entry mentions anyone, so the
    channel's alerts stay on top. Needs the history scopes (cluster_bot.scopes reports
    them). The notices' log is one (DmLog), the bot's deletes another (cluster_bot.remove)."""

    def __init__(self, channel, key, logged):
        self.channel, self.key, self.logged = channel, key, logged
        self._cid = None

    def title(self, day, entries):
        """(text, blocks) of DAY's message with ENTRIES, the payload of each one's first
        reply (cards.day_log)."""
        from . import cards  # cards uses this module's escape(): imported when first used

        return cards.day_log(self.key, day, len(entries), self.summary(entries))

    def summary(self, entries):
        """The blocks below the count in the day's message: none, for most logs."""
        return []

    def record(self, slack, entry, now=None):
        """ENTRY ([(text, blocks)], or (text, blocks, extra) where EXTRA may hold "origin",
        payload fields this reply carries, and "attachments" it shows) under today's
        message, in order."""
        now = time.time() if now is None else now
        day = dates.day(now)
        if self._cid is None:
            self._cid = channel_id(slack, self.channel)
        cid, start = self._cid, _day_start(now)
        ts = self._day_message(slack, cid, day, start)
        for part, (text, blocks, *more) in enumerate(entry):
            extra = more[0] if more else {}
            meta = {"event_type": self.logged, "event_payload": {"part": part, **(extra.get("origin") or {})}}
            slack.post(cid, text, blocks, thread_ts=ts, metadata=meta, attachments=extra.get("attachments"))
        self._count(slack, cid, ts, day)

    def _day_message(self, slack, cid, day, start):
        """The ts of DAY's message: the bot's oldest marked for it, posted by this call
        when there is none. A second one posted meanwhile by another sender gives way to
        the older, deleted before any reply is under it."""
        key = f"{self.key} {day}"
        found = find(slack, cid, key, oldest=start)
        if found:
            return min(found, key=float)
        mine = slack.post(cid, *self.title(day, []), metadata=marked(key), cls="log")
        oldest = min(find(slack, cid, key, oldest=start) + [mine], key=float)
        if oldest != mine:
            delete(slack, cid, mine)
        return oldest

    def _count(self, slack, cid, ts, day):
        """Set the day message to the entries logged under it, read from Slack, and read
        them again after: a sender that counted earlier and wrote later is outdone."""
        written = None
        for _ in range(DM_LOG_RECOUNT):
            entries = [p for p in map(self._payload, replies(slack, cid, ts)) if p and p.get("part", 0) == 0]
            if entries == written:
                return
            slack.update(cid, ts, *self.title(day, entries))
            written = entries

    def _payload(self, message):
        """The payload of MESSAGE, a reply of a logged entry ("part": 0 its first), else
        None."""
        meta = message.get("metadata") or {}
        if meta.get("event_type") != self.logged:
            return None
        return meta.get("event_payload") or {"part": 0}


class DmLog(DailyLog):
    """The administrators' record of what people are told: each DM as the person got it, or,
    on a cluster that tells no one, the notice nobody was sent (dm_log_entry), under the
    day's message "dm-log DAY", which says whom the day's were about (cards.by_person)."""

    def __init__(self, channel):
        super().__init__(channel, "dm-log", DM_LOGGED)

    def summary(self, entries):
        from . import cards  # as in title()

        return cards.by_person([(e["login"], e["kind"]) for e in entries if e.get("login") and e.get("kind")])


def _day_start(now):
    """The Unix time of the local midnight that starts NOW's day."""
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def _say(line, file=None):
    """LINE in the journal (stdout, or FILE). Where it cannot be written (a pipe whose reader
    is gone, a full disk) nothing is raised: what it tells of has happened, a message sent
    among it, and a caller told that it failed would send that again."""
    try:
        print(line, file=file)
    except (OSError, ValueError):  # ValueError: the stream is closed
        pass


class DmCounts:
    """What a sender's DMs and posts came to, for Prometheus: the textfile PATH (every
    sender's in node_exporter_unprivileged_dir, root's and the service accounts' alike)
    holds slack_dm_messages_total{sender, kind, result} (result: sent, failed,
    log_failed; recorded: in the log alone, on a cluster that tells no one), slack_dm_unlinked_total{sender, kind, login} (a DM meant for a person
    not linked to Slack: SlackDmUnlinked names them), slack_posts_total{sender,
    channel_role, class, place} (Slack.post) and,
    for a sender that runs on a timer, slack_dm_last_success_timestamp_seconds{sender}: its last
    run, so a sender that stops shows (SlackDmSenderStale). A count that cannot be
    written is said on stderr and never stops the message."""

    RESULTS = ("sent", "failed", "log_failed", "recorded")

    def __init__(self, path, sender):
        self.path, self.sender = path, sender

    def add(self, kind, result):
        self._write(add={key("slack_dm_messages_total", sender=self.sender, kind=kind, result=result): 1})

    def unlinked(self, kind, login):
        self._write(add={key("slack_dm_unlinked_total", sender=self.sender, kind=kind, login=login): 1})

    def posted(self, role, cls, place):
        name = key("slack_posts_total", sender=self.sender, channel_role=role, **{"class": cls}, place=place)
        self._write(add={name: 1})

    def ran(self, now=None):
        self._write(
            put={
                key("slack_dm_last_success_timestamp_seconds", sender=self.sender): int(
                    time.time() if now is None else now
                )
            }
        )

    def _write(self, **changes):
        try:
            count_in_textfile(self.path, **changes)
        except OSError as e:
            _say(f"slack: the DM counts were not written to {self.path}: {e}", sys.stderr)


class Slack:
    def __init__(
        self, token, dry_run=False, timeout=TIMEOUT, dm_log=None, counts=None, places=None, budget=None,
        tells=False, ledger=None, admins="",
    ):  # fmt: skip
        self.token, self.dry_run, self.timeout, self.dm_log = token, dry_run, timeout, dm_log
        # Each person's actions, the ones dm() is told of (cluster_tools.actions.Ledger), or None.
        self.ledger = ledger
        # Whether people are told (cluster_tools.notices: tells(medium)): where not, dm() logs
        # the notice and sends none, and call() refuses whatever would reach a person.
        self.tells = tells
        # The mention of the administrators' group (<!subteam^S...>), or "": the one that
        # reaches somebody where nobody is told, in the administrators' channel alone (PLACES).
        self.admins = admins
        self.counts = counts  # DmCounts, or None
        self.places = dict(places or {})  # {channel name or ID: role (slack_channels' key)}
        # The monotonic time past which no call is made (BUDGET seconds from now), or None.
        self.deadline = None if budget is None else time.monotonic() + budget

    def _within(self, seconds, method):
        """SECONDS, or what is left of the budget when that is less; Error when it is spent."""
        if self.deadline is None:
            return seconds
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Error(f"Slack {method} not sent: this run's time for Slack is spent", code="over_budget")
        return min(seconds, left)

    def _pause(self, seconds, method):
        """Wait before METHOD is sent again. Only the budget cuts it short: a call's own TIMEOUT
        did, and a Retry-After past it was answered with a second call Slack refused again."""
        time.sleep(self._within(seconds, method))

    def permit(self, method, params=None):
        """Error (code "tells_no_one") when this client tells nobody and METHOD with PARAMS may
        reach a person: the one check, asked by call() and by whatever sends to Slack past it."""
        params = params or {}
        if self.tells or not reaches_person(method, params):
            return
        called = mentioned({"text": self.admins}) if self.admins.startswith("<!subteam^") else frozenset()
        if (
            not called
            or reaches_person(method, params, called)
            or self._role(params.get("channel") or "") != "admin"
        ):
            raise Error(f"Slack {method} not sent: this cluster tells no one", code="tells_no_one")

    def call(self, method, **params):
        self.permit(method, params)
        if self.dry_run and method != "users.lookupByEmail":
            self._print(method, params)
            return {"ok": True, "ts": "dry-run", "channel": {"id": "dry-run"}}
        data = urllib.parse.urlencode(params).encode()
        repeatable, limited, tries = bool(REPEATABLE.fullmatch(method)), False, 0
        while True:
            req = urllib.request.Request(
                API + method, data=data, headers={"Authorization": f"Bearer {self.token}"}
            )
            try:
                with urllib.request.urlopen(req, timeout=self._within(self.timeout, method)) as resp:
                    body = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                with e:
                    wait = _retry_after(e) if e.code == 429 and not limited else None
                    failed = e
                if wait is not None:
                    limited = True
                    self._pause(wait, method)
                    continue
                if e.code < 500:
                    raise Error(f"Slack {method} failed: {failed}") from None
            except (OSError, ValueError, http.client.HTTPException) as e:
                failed = e
            tries += 1
            if not repeatable or tries >= TRANSIENT_TRIES:
                raise NoAnswer(f"Slack {method} failed: {failed or type(failed).__name__}") from failed
            self._pause(TRANSIENT_WAIT * 2 ** (tries - 1), method)
        if not isinstance(body, dict):
            raise Error(f"Slack {method} failed: the answer is not a JSON object")
        if not body.get("ok") and body.get("error") != "users_not_found":
            raise Error(
                f"Slack {method} failed: {body.get('error')} {body.get('response_metadata', '')}",
                code=str(body.get("error")),
            )
        return body

    def granted_scopes(self):
        """The scopes Slack granted this token: auth.test's x-oauth-scopes header. The app's
        settings, not its manifest file, decide them, so a scope a feature needs can be
        missing until the owner imports the manifest again (cluster_bot.scopes)."""
        req = urllib.request.Request(
            API + "auth.test", data=b"", headers={"Authorization": f"Bearer {self.token}"}
        )
        try:
            with urllib.request.urlopen(req, timeout=self._within(self.timeout, "auth.test")) as resp:
                header, body = resp.headers.get("x-oauth-scopes"), json.load(resp)
        except urllib.error.HTTPError as e:
            with e:
                raise Error(f"Slack auth.test failed: {e}") from None
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Error(f"Slack auth.test failed: {e!r}") from e
        if not isinstance(body, dict) or not body.get("ok"):
            raise Error(f"Slack auth.test failed: {body.get('error') if isinstance(body, dict) else body}")
        if header is None:
            raise Error("Slack auth.test answered without the token's scopes (x-oauth-scopes)")
        return {scope.strip() for scope in header.split(",") if scope.strip()}

    @staticmethod
    def _print(method, params):
        print(f"--- {method} {params.get('channel', '')} thread={params.get('thread_ts', '')}")
        for b in json.loads(params.get("blocks", "[]")):
            print(rich.read([b]) or "-" * 40)
        if "blocks" not in params:
            print(params.get("text", ""))
        print()

    def post(
        self,
        channel,
        text,
        blocks=None,
        thread_ts=None,
        metadata=None,
        *,
        cls=None,
        key=None,
        attachments=None,
    ):
        """The message's ts. METADATA ({"event_type", "event_payload"}, Slack's message
        metadata) marks what the message is, so the bot finds it again exactly.
        ATTACHMENTS (Slack's legacy attachments) go as they are: only a copy of a message
        another sender posted with them (cluster_tools.alert_notices) carries any. A top-level
        post says what it is (CLS, one of CLASSES) and past POST_BUDGET in the channel this
        hour goes in the fold's thread; a reply (THREAD_TS) needs no class. No post mentions
        a person; only an action (cls "action", with its KEY) and an
        announcement (cls "notice", in the announce channel only) may mention a group or
        everyone, and an action whose KEY the bot posted in CHANNEL before (ACTION_KNOWN)
        is not posted again: its ts is returned."""
        if MEMBER.fullmatch(channel):
            raise Error(f"Slack chat.postMessage: {channel} is a person; a message to a person is a dm()")
        if not thread_ts and cls not in CLASSES:
            raise Error(
                f"Slack chat.postMessage to {channel}: a top-level post says what it is ({', '.join(CLASSES)})"
            )
        msg = {**rich.message(text, blocks or None), **({"attachments": attachments} if attachments else {})}
        person, group = mentions(msg)
        if person:
            raise Error(
                f"Slack chat.postMessage to {channel}: a person is told by DM, never mentioned in a channel"
            )
        if cls == "notice" and self._role(channel) != "announce":
            raise Error(f"Slack chat.postMessage to {channel}: an announcement goes to the announce channel")
        if group and cls not in ("action", "notice"):
            raise Error(
                f"Slack chat.postMessage to {channel}: only an administrators' action or an "
                "announcement mentions a group"
            )
        if cls == "action":
            if not key or metadata:
                raise Error(f"Slack chat.postMessage to {channel}: an action carries its key")
            earlier = self._acted(channel, key)
            if earlier:
                return earlier
            metadata = {"event_type": ACTION, "event_payload": {"key": key}}
        place = "thread" if thread_ts else "top"
        if not thread_ts and cls != "log":  # a day log's message is one a day already
            folded = self._fold(channel)
            if folded:
                thread_ts, place = folded, "folded"
        ts = self._send(channel, msg, thread_ts, metadata)
        if self.counts is not None and not self.dry_run:
            self.counts.posted(self._role(channel), cls or "reply", place)
        return ts

    def _acted(self, channel, key, now=None):
        """The ts of the bot's action KEY in CHANNEL within ACTION_KNOWN, or None (also
        when the history cannot be read: the action is posted rather than lost)."""
        if self.dry_run:
            return None
        now = time.time() if now is None else now
        try:
            ids = own(self)
            for m in history(self, channel_id(self, channel), oldest=now - ACTION_KNOWN):
                meta = m.get("metadata") or {}
                payload = meta.get("event_payload") or {}
                if is_own(m, ids) and meta.get("event_type") == ACTION and payload.get("key") == key:
                    return m["ts"]
        except Error as e:
            print(f"slack: {channel}: earlier actions not read: {e}", file=sys.stderr)
        return None

    def language(self, channel):
        """The language CHANNEL is written in (LANGUAGE, by its role; English unknown)."""
        return LANGUAGE.get(self._role(channel), "en")

    def _role(self, channel):
        """CHANNEL's role (PLACES), its ID looked up by the names once; "other" unknown."""
        if channel in self.places:
            return self.places[channel]
        if not channel.startswith("#") and any(c.startswith("#") for c in self.places):
            ids = self.__dict__.setdefault("_place_ids", {})
            if not ids:
                for name, role in self.places.items():
                    try:
                        ids[channel_id(self, name) if name.startswith("#") else name] = role
                    except Error:
                        continue
            return ids.get(channel, "other")
        return "other"

    def _fold(self, channel, now=None):
        """The ts of this hour's fold in CHANNEL when the bot posted POST_BUDGET top-level
        messages there within the hour (every sender: read from Slack), posted by this call
        when needed; None below the budget, or when the channel or its history cannot be
        read (the post goes on; the count and its alert still see it)."""
        if self.dry_run:
            return None
        now = time.time() if now is None else now
        try:
            cid = channel_id(self, channel)
            ids = own(self)
            recent = [m for m in history(self, cid, oldest=now - 3600)
                      if is_own(m, ids) and m.get("thread_ts", m.get("ts")) == m.get("ts")]  # fmt: skip
            if len(recent) < POST_BUDGET:
                return None
            key = f"fold {time.strftime('%Y-%m-%d %H', time.localtime(now))}"
            found = [m["ts"] for m in recent if _key(m) == (key, 0)]
            if found:
                return found[0]
            text = fold_text(self.language(channel), now)
            ts = self._send(cid, rich.message(text), None, marked(key))
        except Error as e:
            print(f"slack: {channel}: posts not folded: {e}", file=sys.stderr)
            return None
        if self.counts is not None:
            self.counts.posted(self._role(channel), "fold", "top")
        return ts

    def _send(self, channel, msg, thread_ts=None, metadata=None):
        """Post MSG (rich.message: {"text", "blocks"}, and "attachments" when it has any) as
        it is, METADATA (or SENT's) with its own mark; its ts. A post Slack gave no answer
        to is sent again, TRANSIENT_TRIES in all, only when no message in its channel or
        thread carries its mark (_landed); when that cannot be read the NoAnswer stands."""
        mark = uuid.uuid4().hex
        meta = metadata or {"event_type": SENT, "event_payload": {}}
        meta = {**meta, "event_payload": {**(meta.get("event_payload") or {}), SENT_KEY: mark}}
        params = {"channel": channel, "text": msg["text"], "blocks": json.dumps(msg["blocks"]),
                  "unfurl_links": "false", "unfurl_media": "false", "metadata": json.dumps(meta)}  # fmt: skip
        if msg.get("attachments"):
            params["attachments"] = json.dumps(msg["attachments"])
        if thread_ts:
            params["thread_ts"] = thread_ts
        tries, began = 0, time.time()
        while True:
            try:
                ts = self.call("chat.postMessage", **params).get("ts")
                break
            except NoAnswer as e:
                tries += 1
                if self.dry_run or tries >= TRANSIENT_TRIES:
                    raise
                self._pause(TRANSIENT_WAIT * 2 ** (tries - 1), "chat.postMessage")
                try:
                    ts = self._landed(channel, thread_ts, mark, began)
                except Error as unread:
                    print(f"slack: {channel}: a post with no answer not sent again: its copy not read: {unread}",
                          file=sys.stderr)  # fmt: skip
                    raise e from None
                if ts:
                    break
        if not ts:
            raise Error(f"Slack chat.postMessage to {channel}: answered ok without the message's ts")
        return ts

    def _landed(self, channel, thread_ts, mark, since):
        """The ts of the message in CHANNEL (under THREAD_TS) carrying the post mark MARK,
        posted SINCE (a Unix time) or after, or None."""
        cid = channel_id(self, channel)
        found = replies(self, cid, thread_ts) if thread_ts else history(self, cid, oldest=since - SENT_SKEW)
        for m in found:
            if ((m.get("metadata") or {}).get("event_payload") or {}).get(SENT_KEY) == mark:
                return m["ts"]
        return None

    def dm_channel(self, member):
        """MEMBER's DM channel: where dm() sends, and where an operator's own preview of
        a run goes (cluster_tools.usage_report --to), which tells no one anything."""
        return self.call("conversations.open", users=member)["channel"]["id"]

    def dm(self, member, text, blocks=None, *, kind, login, log=True, thread_ts=None, events=()):
        """_dm. On a client that tells no one (TELLS false) the log's entry is the notice
        (_record). EVENTS, the actions of rules on LOGIN this notice is of ((rule id,
        key) each; none for a notice no rule's action makes, a job's own), go to the
        ledger first, whatever comes of the message (cluster_tools.actions: the person's
        own record, which a failed write never stops the message for)."""
        if events and self.ledger is not None and not self.dry_run:
            try:
                self.ledger.add(login, events, time.time())
            except OSError as e:
                print(f"slack: the {kind} actions of {login} were not kept: {e}", file=sys.stderr)
        if not self.tells:
            return self._record(kind, login, rich.message(text, blocks or None), log)
        return self._dm(member, text, blocks, kind=kind, login=login, log=log, thread_ts=thread_ts)

    def record(self, kind, login, text, blocks=None):
        """TEXT (and BLOCKS) logged as a notice of KIND about LOGIN that nobody is sent,
        on any client: what a rule would have said of a thing it did nothing about (on
        report, or an end that failed; cluster_tools.notices). NotDelivered with no log."""
        return self._record(kind, login, rich.message(text, blocks or None), True)

    def _record(self, kind, login, msg, log):
        """MSG logged as the notice of KIND about LOGIN that nobody is sent; ("", ""), no
        message of theirs. The log is all there is of it, so a log that fails is an Error
        and the caller's next run tries again; with no log nothing was made (NotDelivered)."""
        if not log or self.dm_log is None:
            raise NotDelivered(f"this cluster tells no one: no {kind} notice to {login}", code="none")
        if self.dry_run:
            print(f"notice {kind} {login}: {msg['text']}")
            raise NotDelivered(f"dry run: the {kind} notice about {login} was printed", code="dry_run")
        try:
            self.dm_log.record(self, _logged(kind, login, dm_log_entry(kind, login, msg, sent=False)))
        except (Error, OSError) as e:
            self._count(kind, "log_failed")
            raise Error(f"the {kind} notice about {login} was not recorded: {e}") from e
        self._count(kind, "recorded")
        _say(f"notice {kind} {login} recorded")
        return "", ""

    def _log_dm(self, kind, login, msg, link):
        try:
            self.dm_log.record(self, _logged(kind, login, dm_log_entry(kind, login, msg, link)))
        except (Error, OSError) as e:
            self._count(kind, "log_failed")
            _say(
                f"slack: the DM to {login} ({kind}) was {'sent' if link else 'not sent'}; logging it failed: {e}",
                sys.stderr,
            )

    def _dm(self, member, text, blocks, *, kind, login, log, thread_ts):
        """A direct message to MEMBER (a member ID) about KIND for LOGIN, in the thread of
        an earlier one with THREAD_TS; (channel, ts), once Slack answered ok with both.
        It is delivered only then: with no MEMBER (LOGIN not linked to Slack: counted
        as unlinked, for the administrators' SlackDmUnlinked) or in a dry run (printed)
        it raises NotDelivered, so a caller records nobody as told.
        With log and a dm_log (DmLog), the log gets the message as sent, under a line
        naming the kind, the login and a link (dm_log_entry). The log failing is said on
        stderr, never undoes or repeats the sent DM. With counts (DmCounts), each DM counts
        as sent or failed, and a failed log as log_failed."""
        logged = log and self.dm_log is not None
        msg = rich.message(text, blocks or None)
        if not member:
            if self.counts is not None and not self.dry_run:
                self.counts.unlinked(kind, login)
            raise NotDelivered(
                f"{login} is not linked to Slack: the {kind} DM reached no one", code="unlinked"
            )
        try:
            channel = self.dm_channel(member)
            ts = self._send(channel, msg, thread_ts)
        except Error:
            self._count(kind, "failed")
            raise
        if self.dry_run:
            raise NotDelivered(f"dry run: the {kind} DM to {login} was printed, not sent", code="dry_run")
        self._count(kind, "sent")
        _say(f"dm {kind} {login} {channel} {ts}")
        if logged and not self.dry_run:
            try:
                link = self.call("chat.getPermalink", channel=channel, message_ts=ts).get("permalink", "")
            except (Error, OSError) as e:
                self._count(kind, "log_failed")
                _say(f"slack: the DM to {login} ({kind}) was sent; logging it failed: {e}", sys.stderr)
            else:
                self._log_dm(kind, login, msg, link)
        return channel, ts

    def _count(self, kind, result):
        if self.counts is not None and not self.dry_run:
            self.counts.add(kind, result)

    def update(self, channel, ts, text, blocks=None, metadata=None, attachments=None, old=None):
        """Edit the message TS in CHANNEL to TEXT and BLOCKS; METADATA its mark,
        ATTACHMENTS its legacy attachments (an alert's), each left as it is when None. OLD, the
        message as Slack holds it, when the edit puts only its look right (cluster_bot.restyle):
        it may keep whom the message mentions, and one it did not mention is refused."""
        msg = rich.message(text, blocks or None)
        if old is not None:
            new = mentioned({**msg, "attachments": attachments or []}) - mentioned(old)
            if new:
                raise Error(f"Slack chat.update to {channel}: {ts} did not mention {', '.join(sorted(new))}")
        params = {"channel": channel, "ts": ts, "text": msg["text"], "blocks": json.dumps(msg["blocks"])}
        if metadata:
            params["metadata"] = json.dumps(metadata)
        if attachments is not None:
            params["attachments"] = json.dumps(attachments)
        return self.call("chat.update", **params)


# The fields of an untyped object (the message's fallback text, a legacy attachment, an
# attachment's field) that Slack reads as mrkdwn, mentions written out included. A typed
# object is read only as mrkdwn (rich.MRKDWN): a rich text element shows its text as
# it is (a mention there is an element of its own: user, usergroup, broadcast), and so
# does plain_text, so what escape() kept literal ("<!here>") mentions no one.
READ = ("text", "value", *rich.ATTACHMENT_TEXT)


def mentions(msg):
    """(a person, a group or everyone) mentioned in MSG (mentioned())."""
    found = mentioned(msg)
    return any(m.startswith("@") for m in found), any(m.startswith("!") for m in found)


def mentioned(msg):
    """Whom MSG (rich.message: text and blocks, and attachments when it has any) mentions, each
    as Slack writes it between < and >: "@U...", "!subteam^S...", "!here". A mention is an
    element, or written out in a text Slack reads (READ); a value shown literally mentions no
    one, whatever it spells."""
    found = set()

    def read(text):
        found.update(MENTION.findall(text))

    def walk(node):
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            kind = node.get("type")
            if kind == "user":
                found.add(f"@{node.get('user_id', '')}")
            elif kind == "usergroup":
                found.add(f"!subteam^{node.get('usergroup_id', '')}")
            elif kind == "broadcast":
                found.add(f"!{node.get('range', '')}")
            for k in READ if kind is None else ("text",) if kind == rich.MRKDWN else ():
                if isinstance(node.get(k), str):
                    read(node[k])
            for v in node.values():
                if isinstance(v, (list, dict)):
                    walk(v)

    walk([{"text": msg.get("text") or ""}, msg.get("blocks") or [], msg.get("attachments") or []])
    return found


# What the administrators' records say of a removal whose notice reached no one.
UNTOLD = "notice before it not delivered"


# And of a notice on a cluster that tells no one.
NOT_SENT = "not sent"


def dm_log_line(kind, login, link="", sent=True):
    """The line heading one logged notice: what kind, to whom, a link to it; SENT false:
    the cluster tells no one, so it is about them and reached nobody."""
    if not sent:
        return f"`{escape(kind)}` about **{escape(login)}** ({NOT_SENT})"
    return f"`{escape(kind)}` to **{escape(login)}**" + (f"  <{link}|open>" if link else "")


def _logged(kind, login, entry):
    """ENTRY (dm_log_entry) for DmLog.record, its first reply carrying KIND and LOGIN: what
    the day's message says whom the notices were about by."""
    (text, blocks), *rest = entry
    return [(text, blocks, {"origin": {"kind": kind, "login": login}}), *rest]


def copies(head, messages):
    """A record's replies [(text, blocks)]: HEAD (Markdown) as its own, then a copy of each
    of MESSAGES ({"text", "blocks"}, as Slack holds or dm() sent it) as one of its own,
    through rich.quiet (no mention rings, no block_id). A copy is never merged with
    another or with HEAD: Slack took the original as it was, so it takes the copy, whatever
    its limits (2026-11-30: merged copies were msg_blocks_too_long)."""
    out = [(rich.plain(head), rich.blocks(head))]
    for m in messages:
        text = rich.quiet_text(m.get("text")) or rich.plain(head)
        out.append(
            (text, rich.quiet(list(m.get("blocks") or rich.blocks(escape(m.get("text") or "(empty)")))))
        )
    return out


def dm_log_entry(kind, login, msg, link="", sent=True):
    """The log's replies [(text, blocks)] for the notice MSG (rich.message, as dm() sent it
    or, SENT false, would have): dm_log_line, then the notice as it is (copies())."""
    return copies(dm_log_line(kind, login, link, sent), [msg])


def _retry_after(error):
    """The seconds a 429 asks to wait, within RETRY_MAX; None when it names none."""
    try:
        wait = int(error.headers.get("Retry-After", ""))
    except (TypeError, ValueError):
        return None
    return wait if 0 <= wait <= RETRY_MAX else None


def escape(text, code=False):
    """TEXT shown as itself in a message (cluster_tools.rich): &, < and > as Slack's
    entities (a job name with <!channel> would mention everyone), and the Markdown's own
    characters escaped, so a value is never read as a style or a link. The one way a
    value from outside (a name, a path, a reason, a host's answer) enters a message's
    Markdown (tests/cluster-tools-lib/test_slack_escape.py and
    tests/cluster-bot/test_outside_text.py hold each builder to it).
    CODE: TEXT goes between backticks, where nothing is read but the backslash and the
    backtick that would end the span, so only those are escaped and the text reads the
    same in a terminal that prints the Markdown as it is (cluster_tools.usage); a line
    break, which would end the span's line, is a space (render.printable), and & an
    entity only where the text holds what reads as one (&lt;), as rich writes it back."""
    if code:
        text = re.sub(r"([\\`])", r"\\\1", printable(str(text)))
        return text.replace("&", "&amp;") if rich.ENTITY.search(text) else text
    text = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\*_`\[\]:])", r"\\\1", text)


def member(slack, user, user_map, email_domain, cache):
    """A cluster user's Slack member ID: from user_map (an ID, or an email to look up),
    else <user>@<email_domain>; "" when unknown. CACHE (a dict the caller keeps)
    holds each answer for MEMBER_TTL seconds, but never over an ID user_map now gives:
    a person linked since an answer of none is found at once. A client that tells no one
    looks nobody up."""
    target = user_map.get(user) or (f"{user}@{email_domain}" if email_domain else "")
    if not slack.tells and not MEMBER.fullmatch(target):
        return ""
    hit = cache.get(user)
    if (
        hit
        and hit["checked"] > time.time() - MEMBER_TTL
        and not (MEMBER.fullmatch(target) and hit["id"] != target)
    ):
        return hit["id"]
    found = ""
    if MEMBER.fullmatch(target):
        found = target
    elif "@" in target and slack.token:
        found = slack.call("users.lookupByEmail", email=target).get("user", {}).get("id", "")
    cache[user] = {"id": found, "checked": time.time()}
    return found


# --- Message blocks -----------------------------------------------------------


def bar(pct, width=BAR_WIDTH):
    """PCT (0 to 100, None unknown) as a gauge of WIDTH blocks and the percent; the same
    width either way, so a table's columns line up. Drawn full at 100% alone: 95% rounded up
    to a full gauge looked like a disk with no room."""
    if pct is None:
        return "-".ljust(width + 5)
    filled = round(max(0.0, min(pct, 100.0)) / 100 * width)
    if filled == width and round(pct) < 100:
        filled -= 1
    return "█" * filled + "░" * (width - filled) + f" {pct:3.0f}%"


def table(header, rows, right=()):
    """A fixed-width table in a code block; Slack renders it monospaced. Cells may hold
    what users named (folders, jobs): each is escaped after padding, so the columns line
    up as Slack shows them; a wide character (Korean) takes two columns (render.width).
    RIGHT: the positions of the columns that hold figures, set against their right edge,
    so their digits stand under each other."""
    widths = [max(width(str(c)) for c in col) for col in zip(header, *rows)]

    def cell(at, c):
        pad = " " * (widths[at] - width(str(c)))
        return escape(pad + str(c) if at in right else str(c) + pad)

    def fmt(r):
        return "  ".join(cell(at, c) for at, c in enumerate(r)).rstrip()

    return "```\n" + "\n".join([fmt(header)] + [fmt(r) for r in rows]) + "\n```"


def mentioning(who, text, blocks=None):
    """TEXT and BLOCKS with WHO first (a mention: <!subteam^S0123ABCD>, <@U0123ABCD>,
    <!channel>), so Slack notifies them: a message with blocks notifies whom its blocks
    mention, its text is only the fallback. An empty WHO leaves both as they are."""
    if not who:
        return text, blocks
    return f"{who} {text}", ([*rich.blocks(who), *blocks] if blocks else blocks)


def mentioning_closing(who, blocks):
    """BLOCKS with WHO (a mention) opening their closing line: the last line of the last
    rich text, before a button or small print (a notice's "궁금한 점은 ... 남겨 주세요."), so the mention reads as part of that sentence. Without rich text, WHO
    leads the blocks (mentioning()). An empty WHO leaves them as they are."""
    if not who:
        return blocks
    at = next((i for i in range(len(blocks) - 1, -1, -1) if blocks[i].get("type") == "rich_text"), None)
    sections = blocks[at].get("elements") or [] if at is not None else []
    if not sections or sections[-1].get("type") != "rich_text_section":
        return mentioning(who, "", blocks)[1]
    elements = sections[-1].get("elements") or []
    # The last line starts after the last line break of the section's text.
    head, tail = list(elements), []
    for i in range(len(elements) - 1, -1, -1):
        text = elements[i].get("text", "") if elements[i].get("type") == "text" else ""
        if "\n" in text:
            cut = text.rindex("\n") + 1
            head = [*elements[:i], {**elements[i], "text": text[:cut]}]
            rest = {**elements[i], "text": text[cut:]}
            tail = [rest] if rest["text"] else []
            tail += elements[i + 1 :]
            break
    else:
        head, tail = [], list(elements)
    said = rich.blocks(who)[0]["elements"][0]["elements"]
    line = {**sections[-1], "elements": [*head, *said, {"type": "text", "text": " "}, *tail]}
    block = {**blocks[at], "elements": [*sections[:-1], line]}
    return [*blocks[:at], block, *blocks[at + 1 :]]


def unmentioning(text):
    """(who, the text) of a TEXT mentioning() wrote: the mention it put first, "" when there
    is none. A message read back (tidy, a match on what it says) compares what it says."""
    match = MENTIONED.match(text or "")
    return (match[1], text[match.end() :]) if match else ("", text or "")


def _mention_only(block):
    """Whether BLOCK is only a mention, as mentioning() puts first in blocks."""
    if block.get("type") != "rich_text":
        return False
    parts = [e for s in block.get("elements", []) for e in s.get("elements", [])]
    return bool(parts) and all(e.get("type") in ("broadcast", "usergroup", "user") for e in parts)


def shows_alike(a, b):
    """Whether blocks A and B show the same: their types in order and what they read
    (rich.read). The one comparison of what was sent with what Slack holds: Slack stores
    a block with ids and flags of its own and splits rich text its own way, so the JSON of
    a message read back never equals what was posted (2026-12-03: a rule comparing JSON
    edited the same messages on every run)."""
    return [x.get("type") for x in a or []] == [x.get("type") for x in b or []] and rich.read(a) == rich.read(
        b
    )


MENTIONS = ("broadcast", "usergroup", "user")


def _unmentioned(node):
    """NODE (blocks, at any depth) without its mentions, each with the space that follows
    one where mentioning() or mentioning_closing() put it."""
    if isinstance(node, list):
        out, after = [], False
        for e in node:
            if isinstance(e, dict) and e.get("type") in MENTIONS:
                after = True
                continue
            if (
                after
                and isinstance(e, dict)
                and e.get("type") == "text"
                and e.get("text", "").startswith(" ")
            ):
                e = {**e, "text": e["text"][1:]}
                if not e["text"]:
                    after = False
                    continue
            after = False
            out.append(_unmentioned(e))
        return out
    if isinstance(node, dict) and "elements" in node:
        return {**node, "elements": _unmentioned(node["elements"])}
    return node


def said(text, blocks=None):
    """What a message says, whoever it mentions (mentioning(), mentioning_closing()): its
    fallback TEXT, the leading mention dropped, and what its BLOCKS show (rich.read) with
    every mention dropped wherever it stands. Two versions that say the same differ in
    whom they notify, or where the mention stands, only."""
    shown = [b for i, b in enumerate(blocks or []) if i or not _mention_only(b)]
    return unmentioning(text)[1].strip(), rich.read(_unmentioned(shown))


def sections(text):
    """Rich text blocks holding all of TEXT (cluster_tools.rich): a longer text is split at
    lines into several within Slack's limits, a code block closed at the end of one and
    reopened in the next. Nothing is cut: a line left out could be the mention that tells
    an owner about a job leaving its GPUs idle."""
    return rich.blocks(text)


def pages(title, blocks):
    """BLOCKS as thread replies [(text, blocks)], in order, each at most MAX_BLOCKS
    blocks and MAX_PAGE characters of shown text; TEXT is TITLE, numbered when there are
    several. Nothing is cut: a block longer than a page is a page of its own."""
    out, cur, size = [], [], 0
    for block in blocks:
        n = len(rich.read([block]))
        if cur and (len(cur) >= MAX_BLOCKS or size + n > MAX_PAGE):
            out.append(cur)
            cur, size = [], 0
        cur.append(block)
        size += n
    if cur:
        out.append(cur)
    if len(out) == 1:
        return [(title, out[0])]
    return [(f"{title} ({i}/{len(out)})", page) for i, page in enumerate(out, 1)]


# --- Messages kept up to date -------------------------------------------------


def channel_id(slack, channel):
    """CHANNEL as an ID: a name (#...) is looked up, once per client (the workspace's list
    is long); history, edits and pins take an ID."""
    if not channel.startswith("#"):
        return channel
    known = slack.__dict__.setdefault("_channel_ids", {})
    if channel not in known:
        known[channel] = _look_up(slack, channel)
    return known[channel]


def cursored(slack, method, key, **params):
    """Every item under KEY in METHOD's answers, page after page (PAGE each), up to the
    answer whose next_cursor is empty, null or absent (Slack's pagination guide: only that
    ends a list; a page may hold fewer than asked and not be the last). A page that cannot
    be read raises (Error), and so does a next page read before, which would be read again
    without end: a list cut short is never taken for the whole."""
    cursor, read = "", set()
    while True:
        body = slack.call(method, **params, limit=PAGE, **({"cursor": cursor} if cursor else {}))
        yield from body.get(key) or []
        cursor = (body.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return
        if cursor in read:
            raise Error(f"Slack {method} failed: its next page is one read before")
        read.add(cursor)


def channels(slack):
    """The channels the bot can see (conversations.list, archived ones left out), every page."""
    return cursored(slack, "conversations.list", "channels",
                    types="public_channel,private_channel", exclude_archived="true")  # fmt: skip


def _look_up(slack, channel):
    for c in channels(slack):
        if c.get("name") == channel[1:]:
            return c["id"]
    raise Error(f"Slack conversations.list: no channel {channel} the bot can see (invite it)")


def own(slack):
    """(bot_id, app_id) of the token: what the bot's own messages carry. Asked once per
    client."""
    ids = getattr(slack, "_own", None)
    if ids is None:
        me = slack.call("auth.test")
        bot_id = me.get("bot_id") or ""
        slack._own_user = me.get("user_id") or ""  # the bot's user (own_user())
        slack._workspace = (me.get("url") or "", me.get("team_id") or "")  # canvas_link()
        app_id = (slack.call("bots.info", bot=bot_id).get("bot") or {}).get("app_id", "") if bot_id else ""
        ids = slack._own = (bot_id, app_id)
    return ids


def own_user(slack):
    """The member ID of the token's bot user: what Slack names as having changed what the
    bot did (a bookmark's last_updated_by_user_id)."""
    own(slack)
    return slack._own_user


def canvas_link(slack, canvas_id):
    """The address a canvas opens under in Slack, for a link in a message; "" where Slack
    did not say the workspace's."""
    own(slack)
    url, team = slack._workspace
    return f"{url.rstrip('/')}/docs/{team}/{canvas_id}" if url and team else ""


def is_own(message, ids):
    """MESSAGE was posted by the bot of IDS (own()): the only messages the token may edit
    or delete. Another of the app's integrations (an incoming webhook) posts with the
    app's app_id but a bot_id of its own, and Slack refuses those (cant_delete_message,
    cant_update_message: chat.delete and chat.update act on the token's bot's messages
    alone); only an admin in the Slack client removes them."""
    bot_id, _app_id = ids
    return bool(bot_id and message.get("bot_id") == bot_id)


def history(slack, channel, oldest=None):
    """Every message in CHANNEL (an ID), newest first, with its metadata; with OLDEST (a
    Unix time) only those since."""
    since = {} if oldest is None else {"oldest": f"{oldest:.6f}"}
    return list(cursored(slack, "conversations.history", "messages", channel=channel,
                         include_all_metadata="true", **since))  # fmt: skip


def replies(slack, channel, ts):
    """The replies under TS in CHANNEL (an ID), oldest first, with their metadata."""
    return [m for m in cursored(slack, "conversations.replies", "messages", channel=channel, ts=ts,
                                include_all_metadata="true") if m.get("ts") != ts]  # fmt: skip


def gone(error):
    """ERROR (an Error) says the message is not there, or not to be edited."""
    return any(code in str(error) for code in GONE)


def is_page(message):
    """MESSAGE, a reply of the bot's, is a page of what it keeps up to date (marked KEPT, or
    from before the marks), not a record (any other mark: append(), a day log's entry)."""
    return (message.get("metadata") or {}).get("event_type") in (None, KEPT)


def delete(slack, channel, ts, ids=None, *, records=True):
    """Delete the message TS and, given IDS (own()), the bot's own replies under it first
    (Slack keeps a thread whose parent is deleted, showing it as deleted), without
    RECORDS only its pages (is_page): the records stay under the deleted parent. One
    already gone is no error."""
    try:
        if ids is not None:
            for r in replies(slack, channel, ts):
                if is_own(r, ids) and (records or is_page(r)):
                    delete(slack, channel, r["ts"])
        slack.call("chat.delete", channel=channel, ts=ts)
    except Error as e:
        if not gone(e):
            raise


# Slack's answers that mean the pin already stands as asked: no error to whoever pins.
PINNED = ("already_pinned",)
UNPINNED = ("no_pin", "not_pinned", "message_not_found")


def pin_message(slack, channel, ts):
    """Pin the message TS in CHANNEL (an ID); one already pinned is no error."""
    try:
        slack.call("pins.add", channel=channel, timestamp=ts)
    except Error as e:
        if not any(code in str(e) for code in PINNED):
            raise


def unpin_message(slack, channel, ts):
    """Take the pin off TS in CHANNEL (an ID); one already off, or a message gone, is no error."""
    try:
        slack.call("pins.remove", channel=channel, timestamp=ts)
    except Error as e:
        if not any(code in str(e) for code in UNPINNED):
            raise


def marked(key, part=0, **about):
    """The metadata of the message kept as KEY (PART: its reply's number, 0 the message),
    with what else the caller keeps ABOUT it (kept_about), empty values left out."""
    return {
        "event_type": KEPT,
        "event_payload": {"key": key, "part": part, **{k: v for k, v in about.items() if v}},
    }


def kept_about(message):
    """What keep() was told ABOUT a message it keeps ({"lacks": [...], "at": ...}); {} for
    any other message."""
    meta = message.get("metadata") or {}
    payload = (meta.get("event_payload") or {}) if meta.get("event_type") == KEPT else {}
    return {k: v for k, v in payload.items() if k not in ("key", "part")}


def lacking(slack, channel, oldest):
    """[(key, the names it lacks, when it was posted)] of the bot's own messages in CHANNEL
    (an ID) since OLDEST kept with something missing (keep's about lacks), oldest first. The
    message itself says so, so whichever host posts next knows it too."""
    ids = own(slack)
    found = [
        (key_of(m), list(kept_about(m)["lacks"]), float(m["ts"]))
        for m in history(slack, channel, oldest)
        if key_of(m) and is_own(m, ids) and kept_about(m).get("lacks")
    ]
    return sorted(found, key=lambda r: r[2])


def _key(message):
    meta = message.get("metadata") or {}
    if meta.get("event_type") != KEPT:
        return None, None
    payload = meta.get("event_payload") or {}
    return payload.get("key"), payload.get("part", 0)


def find(slack, channel, key, legacy=None, oldest=None):
    """The ts of the bot's own messages in CHANNEL (an ID) kept as KEY, newest first: marked
    so, or (LEGACY(message) true, for those posted before the mark) unmarked; with OLDEST
    only among those since. Raises Error (missing_scope) without the history scopes."""
    ids = own(slack)
    out = []
    for m in history(slack, channel, oldest):
        k, part = _key(m)
        if is_own(m, ids) and ((k == key and not part) or (k is None and legacy is not None and legacy(m))):
            out.append(m["ts"])
    return out


def _digest(message):
    return hashlib.sha256(json.dumps(message, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _no_history(error):
    return "missing_scope" in str(error) or "not_in_channel" in str(error)


def _adopt(slack, cid, key, legacy, record, ids, log):
    """The record after reading the channel: of the copies of KEY found (find()) the
    recorded one, else the newest, kept, the others deleted with their replies. None
    when the history is not readable."""
    try:
        found = find(slack, cid, key, legacy)
    except Error as e:
        if not _no_history(e):
            raise
        log(f"{key}: the channel's history is not readable ({e}); kept by its record alone. "
            "Import the app manifest and reinstall the app")  # fmt: skip
        return None
    kept = record.get("ts") if record.get("ts") in found else (found[0] if found else "")
    for ts in found:
        if ts != kept:
            delete(slack, cid, ts, ids, records=False)
            log(f"{key}: deleted a second copy ({ts}), kept {kept}")
    if kept == record.get("ts"):
        return record
    if kept:
        log(f"{key}: took over the message {kept} found in the channel")
        return {"ts": kept, "taken": True}
    return {}


def keep(slack, channel, key, card, thread=(), record=None, *, legacy=None, pin=False, log=None, about=None):
    """Keep one message in CHANNEL as KEY: CARD (text, blocks) the message, THREAD
    [(text, blocks)] its pages (pages()), in order, or None: its replies are not this
    call's (records appended by append()), left as they are. RECORD (what the last call
    returned, or None) saves edits that change nothing; the returned record is the
    caller's to keep. The history is read on a first call in this client and whenever the
    record has no message: of the copies found (find(); LEGACY matches the unmarked ones
    from before) the recorded one, else the newest, is kept and the others deleted with
    their replies, so no second copy ever stands. A message deleted by hand is posted
    again. PIN: the message is pinned when posted or taken over. LOG(line) says what was
    done beyond an edit. ABOUT: what the message's own metadata says of it (kept_about)."""
    mark = marked(key, **(about or {}))
    log = log or (lambda line: print(f"slack: {line}", file=sys.stderr))
    record = dict(record or {})
    cid = record.get("channel") or channel_id(slack, channel)
    ids = own(slack)
    scanned = slack.__dict__.setdefault("_kept_scanned", set())
    readable = True
    if key not in scanned or not record.get("ts"):
        adopted = _adopt(slack, cid, key, legacy, record, ids, log)
        readable = adopted is not None
        if readable:
            scanned.add(key)
            record = adopted
    sums = {} if record.get("taken") else dict(record.get("sums") or {})
    shown = _digest(list(card))

    def post_card(why=""):
        if why:
            log(f"{key}: the message {record.get('ts')} {why}; posting it again")
        ts = slack.post(cid, card[0], card[1], metadata=mark, cls="kept")
        _pin(ts)
        return {"ts": ts}

    def _pin(ts):
        if not pin:
            return
        try:
            pin_message(slack, cid, ts)
        except Error as e:  # the message stands unpinned (the bot is not in the channel)
            log(f"{key}: not pinned: {e}")

    fresh = not record.get("ts")
    if fresh:
        record = post_card()
    else:
        if record.get("taken"):
            _pin(record["ts"])
        if sums.get("card") != shown:
            try:
                slack.update(cid, record["ts"], card[0], card[1], metadata=mark)
            except Error as e:
                if not gone(e):
                    raise
                delete(slack, cid, record["ts"], ids, records=False)
                record, fresh = post_card(f"could not be edited ({e})"), True
    if thread is None:
        return {"channel": cid, "ts": record["ts"], "replies": [], "sums": {"card": shown, "replies": []}}
    have = [] if fresh else list(record.get("replies") or [])
    if readable and not fresh:
        try:
            have = [r["ts"] for r in replies(slack, cid, record["ts"]) if is_own(r, ids) and is_page(r)]
        except Error as e:
            if not gone(e):
                if not _no_history(e):
                    raise
            else:  # deleted by hand
                record, fresh, have = post_card("is gone"), True, []
    known = (sums.get("replies") or []) if not fresh and have == (record.get("replies") or []) else []
    done, sums = [], {"card": shown, "replies": []}
    for i, (text, blocks) in enumerate(thread):
        page = _digest([text, blocks])
        ts = have[i] if i < len(have) else ""
        if ts and (i >= len(known) or known[i] != page):
            try:
                slack.update(cid, ts, text, blocks, metadata=marked(key, i + 1))
            except Error as e:
                if not gone(e):
                    raise
                ts = ""
        if not ts:
            ts = slack.post(cid, text, blocks, thread_ts=record["ts"], metadata=marked(key, i + 1))
        done.append(ts)
        sums["replies"].append(page)
    for ts in have[len(done) :]:
        delete(slack, cid, ts)
    return {"channel": cid, "ts": record["ts"], "replies": done, "sums": sums}


def append(slack, channel, ts, entry, key):
    """ENTRY [(text, blocks)] (or (text, blocks, attachments) for a copy of a message that
    has them) as replies under TS in CHANNEL (an ID), in order, each marked RECORD with KEY
    and its part: posted once, what it says never edited or deleted after, by keep() either
    (is_page); only its look follows a later one (cluster_bot.restyle). The ts of the
    replies."""
    return [
        slack.post(channel, text, blocks, thread_ts=ts, attachments=rest[0] if rest else None,
                   metadata={"event_type": RECORD, "event_payload": {"key": key, "part": part}})
        for part, (text, blocks, *rest) in enumerate(entry)
    ]  # fmt: skip


def message(slack, channel, ts, thread_ts=None):
    """The message TS in CHANNEL (an ID) as Slack holds it, with its metadata (a
    shortcut's payload carries none), a reply when THREAD_TS names another; None when it
    is gone."""
    params = {"channel": channel, "limit": 1, "inclusive": "true", "include_all_metadata": "true"}
    if thread_ts and thread_ts != ts:
        found = slack.call("conversations.replies", ts=thread_ts, **params, latest=ts).get("messages", [])
    else:
        found = slack.call("conversations.history", latest=ts, oldest=ts, **params).get("messages", [])
    return next((m for m in found if m.get("ts") == ts), None)


def revise(slack, channel, ts, text, blocks=None, metadata=None, *, key, thread_ts=None, attachments=None):
    """Edit the message TS in CHANNEL (an ID; a reply under THREAD_TS) to TEXT and BLOCKS
    (METADATA its mark), its body the latest: what it showed until now first appended to
    its thread as a record (append()), labelled in the channel's language with when it
    was replaced (EARLIER_TEXT), so the thread holds every earlier version; an edit that
    changes only the mention leading it (said()) records nothing, nothing said being
    taken away. Each version is recorded as KEY and
    the time it was written (its last edit, else its post), once: an edit that failed
    after its record went up, tried again, records nothing twice. The caller edits only
    what changed; a message gone raises as Slack says."""
    before = message(slack, channel, ts, thread_ts)
    parent = thread_ts or ts
    if before is not None and said(before.get("text"), before.get("blocks")) != said(text, blocks):
        version = f"{key} {(before.get('edited') or {}).get('ts') or before['ts']}"
        thread = replies(slack, channel, parent) if thread_ts or before.get("reply_count") else []
        if not any(recorded(r) == version for r in thread):
            label = EARLIER_TEXT[slack.language(channel)].format(when=dates.minute(time.time()))
            entry = copies(f"_{label}_", [before])
            if before.get("attachments"):
                entry[1] = (*entry[1], before["attachments"])
            append(slack, channel, parent, entry, version)
    if attachments is None:
        slack.update(channel, ts, text, blocks, metadata=metadata)
    else:
        slack.update(channel, ts, text, blocks, metadata=metadata, attachments=attachments)


def key_of(message):
    """The key of a message kept up to date (KEPT, not one of its pages); None otherwise."""
    meta = message.get("metadata") or {}
    payload = meta.get("event_payload") or {}
    return payload.get("key") if meta.get("event_type") == KEPT and not payload.get("part") else None


def family(key):
    """The kind a kept message's KEY is of, its first word: "gpu-day 2026-12-07"'s gpu-day."""
    return (key or "").split(" ", 1)[0]


def pinned_by(slack, message):
    """Whether the bot itself set the pin MESSAGE has (Slack's pinned_info; a message that
    says nothing of who did is the bot's own to unpin): a person's pin is never taken off."""
    who = (message.get("pinned_info") or {}).get("pinned_by")
    return bool(message.get("pinned_to")) and who in (None, own_user(slack))


def _titled(message, titles):
    """MESSAGE's header names it one of TITLES, a report's (cards.status: its mark, the title,
    two spaces, when)."""
    head = next((b for b in message.get("blocks") or [] if b.get("type") == "header"), {})
    said = ((head.get("text") or {}).get("text") or "").removeprefix(emoji.REPORT).strip()
    return any(said.startswith(f"{title}  ") for title in titles)


def _adopted(slack, channel, kind, found):
    """The newest of the messages FOUND, posted before their kind was kept, given KIND's key
    with its day, what it says left as it is; [] for none."""
    if not found:
        return []
    m = max(found, key=lambda m: float(m["ts"]))
    mark = marked(f"{kind} {dates.day(float(m['ts']))}")
    slack.update(channel, m["ts"], m.get("text", ""), m.get("blocks"), metadata=mark)
    return [{**m, "metadata": mark}]


def pin_newest(slack, channel, kinds, oldest, titles=None, log=None):
    """The one rule of what a channel's pins show: of each of KINDS ({family(): whether it is
    on}, in the order they are to stand, the top one first) the bot's newest kept message in
    CHANNEL (an ID) since OLDEST (a Unix time) is pinned, and no pin the bot set on another of
    it stays; a kind that is off has none. The newest by the day in its key, so a day drawn
    again later takes no pin. Read from the channel itself, so a pin somebody took off, a run
    that failed before it moved one and a message another host keeps all come right at the
    next call. TITLES ({kind: titles}): of a kind with no kept message yet, the newest post of
    one of them is taken for it (_adopted). A pin that fails is said (LOG), stops no other
    and is no failure of the caller's: the next call sets it."""
    log = log or (lambda line: print(f"slack: {line}", file=sys.stderr))
    try:
        ids, read = own(slack), history(slack, channel, oldest)
    except Error as e:
        log(f"the pins were not looked at: {e}")
        return
    mine = [m for m in read if is_own(m, ids)]
    for kind in reversed(kinds):  # Slack shows the latest pin on top
        found = [m for m in mine if family(key_of(m)) == kind]
        try:
            if not found and kinds[kind]:
                of = [m for m in mine if key_of(m) is None and _titled(m, (titles or {}).get(kind, ()))]
                found = _adopted(slack, channel, kind, of)
            found.sort(key=lambda m: (key_of(m), float(m["ts"])), reverse=True)
            stands = found[:1] if kinds[kind] else []
            for m in stands:
                if not m.get("pinned_to"):
                    pin_message(slack, channel, m["ts"])
            for m in found[len(stands) :]:
                if pinned_by(slack, m):
                    unpin_message(slack, channel, m["ts"])
        except Error as e:
            log(f"{kind}: its pin was not moved: {e}")


def recorded(message):
    """The key of a record MESSAGE is (append()), else None."""
    meta = message.get("metadata") or {}
    return (meta.get("event_payload") or {}).get("key") if meta.get("event_type") == RECORD else None
