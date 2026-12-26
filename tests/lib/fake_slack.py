"""The DM half of a fake cluster_tools.slack.Slack, for the tests of the tools that send
DMs: a test's fake defines post() (and update() where used) and inherits dm(), which is
post() to the member's DM channel (dm_channel(), the member itself unless overridden)
and records each DM's kind and login in self.dms, and the actions it is of (Slack.dm's
EVENTS, cluster_tools.actions) by login in self.events, whether it reached them or not."""

import contextlib
import json
from unittest import mock


class FakeDM:
    tells = True  # a cluster that tells people (cluster_tools.slack.Slack TELLS)

    def dm_channel(self, member):
        return member

    def dm(self, member, text, blocks=None, *, kind, login, log=True, thread_ts=None, events=()):
        if not hasattr(self, "events"):
            self.events = {}
        self.events.setdefault(login, []).extend(events)
        refuse_unlinked(member, kind, login)
        channel = self.dm_channel(member)
        ts = self.post(channel, text, blocks, thread_ts=thread_ts)
        if not hasattr(self, "dms"):
            self.dms = []
        self.dms.append((kind, login, log))
        return channel, ts

    def record(self, kind, login, text, blocks=None):
        """Slack.record: the administrators' record alone, in self.records."""
        if not hasattr(self, "records"):
            self.records = []
        self.records.append((kind, login, text))
        return "", ""


@contextlib.contextmanager
def stopped_at(login):
    """A run of cluster_tools.usage_report ended by Ctrl-C as it comes to tell LOGIN, those
    before it told."""
    from cluster_tools import usage_report

    look_up, came = usage_report.slack_id, []

    def slack_id(user, *args):
        if user == login:
            came.append(user)
            raise KeyboardInterrupt
        return look_up(user, *args)

    with mock.patch.object(usage_report, "slack_id", slack_id), contextlib.suppress(KeyboardInterrupt):
        yield
    assert came, f"the run never came to {login}"


def refuse_unlinked(member, kind, login):
    """Slack.dm's answer to a DM for LOGIN with no MEMBER (not linked to Slack):
    NotDelivered, so no caller records them as told. The one rule of every fake's dm, so
    no test's Slack is kinder."""
    from cluster_tools.slack import NotDelivered

    if not member:
        raise NotDelivered(f"{login} is not linked to Slack: the {kind} DM reached no one", code="unlinked")


def refuse_foreign(method, message, bot_id):
    """Slack's answer to chat.delete or chat.update (METHOD) of MESSAGE by the token of
    BOT_ID: they act on that bot's own messages alone, so another's (an incoming
    webhook's, another app's, a person's) raises cant_delete_message or
    cant_update_message. The one rule of every fake, so no test's Slack is kinder."""
    from cluster_tools.slack import Error

    if message.get("bot_id") != bot_id:
        raise Error(f"Slack {method} failed: cant_{method.split('.')[1]}_message")


def refuse_foreign_words(channel, text):
    """A message to CHANNEL, a place written in English (cluster_tools.slack.LANGUAGE),
    with Korean in it: a tool the tests of the reports do not know posts there too
    (2026-12-24: the maintenance window's lines were the last in Korean)."""
    import re

    if found := re.findall("[\uac00-\ud7a3]+", text):
        raise AssertionError(f"{channel} is written in English: {' '.join(found)} in {text!r}")


def refuse_blocks(blocks):
    """Slack's answer to a message whose BLOCKS give one block_id twice (invalid_blocks) or
    are more than 50 (msg_blocks_too_long).
    The one rule of every fake, so no test's Slack is kinder (2026-11-30: a copy of two
    messages kept their ids)."""
    from cluster_tools.slack import Error

    ids = [b["block_id"] for b in blocks or [] if isinstance(b, dict) and "block_id" in b]
    if len(ids) != len(set(ids)):
        raise Error("Slack chat.postMessage failed: invalid_blocks (a block_id already exists)")
    if len(blocks or []) > 50:
        raise Error("Slack chat.postMessage failed: msg_blocks_too_long (more than 50 blocks)")


def stored(blocks, salt=""):
    """BLOCKS as Slack stores and returns them, so no test's Slack is kinder: every block
    gets an id of Slack's own when it has none (block_id), a header's and a plain text's
    emoji flag, a mrkdwn text its verbatim flag, a button its action_id, an emoji element its
    unicode, and a rich text's text split at its line breaks into elements of their own.
    What a message shows is the same; its JSON is not what was sent (2026-12-03: restyle
    compared JSON and edited the same messages on every run). SALT varies the ids."""
    import copy
    import hashlib

    def ident(*parts):
        return hashlib.sha256("|".join(map(str, (salt, *parts))).encode()).hexdigest()[:5]

    def text_obj(obj):
        if isinstance(obj, dict) and obj.get("type") == "plain_text":
            obj.setdefault("emoji", True)
        elif isinstance(obj, dict) and obj.get("type") == "mrkdwn":
            obj.setdefault("verbatim", False)

    def split(elements):
        out = []
        for e in elements:
            if e.get("type") == "text" and "\n" in e.get("text", "") and e["text"] != "\n":
                pieces = e["text"].split("\n")
                for i, piece in enumerate(pieces):
                    if piece:
                        out.append({**e, "text": piece})
                    if i < len(pieces) - 1:
                        out.append({**e, "text": "\n"})
            elif e.get("type") == "emoji":
                out.append({"unicode": "1f4ca", **e})
            elif isinstance(e.get("elements"), list):
                out.append({**e, "elements": split(e["elements"])})
            else:
                out.append(e)
        return out

    out = copy.deepcopy(blocks or [])
    for i, b in enumerate(out):
        if not isinstance(b, dict):
            continue
        b.setdefault("block_id", ident(i, b.get("type")))
        text_obj(b.get("text"))
        for f in b.get("fields") or []:
            text_obj(f)
        for j, e in enumerate(b.get("elements") or []):
            text_obj(e)
            if e.get("type") == "button":
                text_obj(e.get("text"))
                e.setdefault("action_id", ident(i, j))
        if b.get("type") == "rich_text":
            b["elements"] = split(b.get("elements") or [])
    return out


def stored_attachments(attachments):
    """ATTACHMENTS as Slack stores them: each with an id of its own (from 1) and a fallback
    when it had none (its text, else its title), as conversations.history returns them."""
    import copy

    out = copy.deepcopy(attachments or [])
    for i, a in enumerate(out, 1):
        a["id"] = i
        a.setdefault("fallback", a.get("text") or a.get("title") or "")
    return out


def pins_call(pins, method, p):
    """pins.add and pins.remove on PINS (the set of pinned ts) as Slack answers them: a
    message pinned twice is already_pinned, one not pinned no_pin. The one pin board of
    every fake, so no test's Slack is kinder than Slack."""
    from cluster_tools.slack import Error

    ts = p["timestamp"]
    if method == "pins.add":
        if ts in pins:
            raise Error("Slack pins.add failed: already_pinned")
        pins.add(ts)
    elif method == "pins.remove":
        if ts not in pins:
            raise Error("Slack pins.remove failed: no_pin")
        pins.discard(ts)
    return {"ok": True}


# Slack's stand-in for a deleted message whose thread stands (conversations.history and
# conversations.replies show it).
TOMBSTONE = {"type": "message", "subtype": "tombstone", "text": "This message was deleted.",
             "user": "USLACKBOT", "hidden": True}  # fmt: skip


class Canvases:
    """The canvases of a workspace's channels as Slack keeps them, for the fakes: CALL answers
    the canvas methods and conversations.info (None: not one of them). BY_ID: {canvas ID:
    {channel, title, tab, markdown, access, main}}, the tabs in the order they were made. A
    tab's name is given when the canvas is made: a rename leaves it. TABS_BY {channel ID}:
    whose tabs only the managers may change. A table over Slack's 300 cells is refused, so no
    test's Slack is kinder."""

    def __init__(self):
        self.by_id, self.tabs_by, self.calls, self.n = {}, {}, [], 0

    def of(self, channel):
        """{title: canvas} of CHANNEL."""
        return {c["title"]: c for c in self.by_id.values() if c["channel"] == channel}

    @staticmethod
    def _read(content):
        from cluster_tools.slack import Error

        cells = 0
        for line in content["markdown"].splitlines():
            cells = cells + len(line.strip("|").split(" | ")) if line.startswith("|") else 0
            if cells > 300 + 4:  # the rule under the header is no row
                raise Error("Slack canvases.edit failed: canvas_editing_failed (a table over 300 cells)")
        return content["markdown"]

    def call(self, method, p):
        from cluster_tools.slack import Error

        if method == "conversations.info":
            tabs = [{"type": "canvas", "label": c["tab"], "data": {"file_id": i}}
                    for i, c in self.by_id.items() if c["channel"] == p["channel"]]  # fmt: skip
            who = self.tabs_by.get(p["channel"], "everyone")
            properties = {"tabs": [{"type": "bookmarks"}, *tabs], "who_can_manage_tabs": who}
            return {"ok": True, "channel": {"properties": properties}}
        if "canvases." not in method:
            return None
        self.calls.append((method, p))
        main = method == "conversations.canvases.create"
        if main or method == "canvases.create":
            if self.tabs_by.get(p["channel_id"]) == "managers":
                raise Error(f"Slack {method} failed: restricted_action")
            if main and any(c["main"] and c["channel"] == p["channel_id"] for c in self.by_id.values()):
                raise Error(f"Slack {method} failed: channel_canvas_already_exists")
            self.n += 1
            self.by_id[f"F{self.n}"] = {
                "channel": p["channel_id"], "title": p["title"], "tab": p["title"], "access": "write",
                "main": main, "markdown": self._read(json.loads(p["document_content"])),
            }  # fmt: skip
            return {"ok": True, "canvas_id": f"F{self.n}"}
        if p["canvas_id"] not in self.by_id:
            raise Error(f"Slack {method} failed: canvas_not_found")
        held = self.by_id[p["canvas_id"]]
        if method == "canvases.delete":
            del self.by_id[p["canvas_id"]]
        elif method == "canvases.access.set":
            held["access"] = p["access_level"]
        else:
            [change] = json.loads(p["changes"])
            assert "section_id" not in change, "a full replace names no section"
            if change["operation"] == "rename":
                held["title"] = change["title_content"]["markdown"]
            else:
                held["markdown"] = self._read(change["document_content"])
        return {"ok": True}


class FakeChannel:
    """A fake cluster_tools.slack.Slack over channels of messages, for what the bot keeps
    up to date (cluster_tools.slack.keep): posts, replies, edits, deletes and pins, with
    message metadata and the bot's IDs as Slack reports them. A name (#x) is channel "C" +
    x upper-cased. NO_HISTORY: the history scopes are missing (the manifest not imported).
    The bot's posts carry its user (USER), as Slack's do; another poster's carry the USER
    given (none: an incoming webhook's) and what else Slack shows (EXTRA: attachments,
    subtype, username). A post with replies shows reply_count in the history; a deleted
    one whose replies stand shows as Slack's tombstone (TOMBSTONE), there and in its thread.
    chat.delete and chat.update act on the bot's own messages alone, as Slack's do: any
    other (an incoming webhook's, another app's, a person's) is cant_delete_message or
    cant_update_message. REFUSE: more ts chat.delete refuses (cant_delete_message)."""

    BOT = ("B1", "A1")
    USER = "UBOT"

    def __init__(self, no_history=False):
        self.messages, self.pins, self.log, self.no_history, self.n = [], set(), [], no_history, 0
        self.refuse = set()
        self.usergroups = {}  # usergroup ID -> its members, as usergroups.users.list answers
        self.places = {}  # channel ID -> its role, as Slack(places=...) knows them
        self.canvases = Canvases()

    @staticmethod
    def cid(channel):
        return "C" + channel[1:].upper() if channel.startswith("#") else channel

    def add(
        self, text, channel="CADMIN", bot=BOT, metadata=None, thread_ts=None, blocks=None, user=None, **extra
    ):
        self.n += 1
        ts = f"{1000 + self.n}.0"
        user = user or (self.USER if bot == self.BOT else None)
        self.messages.append({"ts": ts, "channel": self.cid(channel), "text": text, "blocks": blocks or [],
                              "bot_id": bot[0], "app_id": bot[1], "thread_ts": thread_ts or ts,
                              **({"user": user} if user else {}), **extra,
                              **({"metadata": metadata} if metadata else {})})  # fmt: skip
        return ts

    def language(self, channel):
        """As cluster_tools.slack.Slack.language: the channel's role's language (LANGUAGE)."""
        from cluster_tools.slack import LANGUAGE

        return LANGUAGE.get(self.places.get(channel, ""), "en")

    def _edit(self):
        """What Slack stamps on an edited message: who edited it and when (a fresh ts)."""
        self.n += 1
        return {"user": self.USER, "ts": f"{1000 + self.n}.0"}

    def at(self, ts):
        return next(m for m in self.messages if m["ts"] == ts)

    def posts(self, channel="CADMIN"):
        """The channel's messages (not replies), oldest first."""
        return [m for m in self.messages if m["channel"] == channel and m["thread_ts"] == m["ts"]]

    def thread(self, ts):
        return [m for m in self.messages if m["thread_ts"] == ts and m["ts"] != ts]

    def tombstones(self, channel):
        """What Slack shows for each deleted message of CHANNEL whose replies stand."""
        gone = {m["thread_ts"] for m in self.messages if m["channel"] == channel} - {
            m["ts"] for m in self.messages
        }
        return [{**TOMBSTONE, "ts": ts, "thread_ts": ts, "channel": channel} for ts in gone]

    def did(self, *kinds):
        return [e for e in self.log if e[0] in kinds]

    def _scope(self):
        from cluster_tools.slack import Error

        if self.no_history:
            raise Error("Slack conversations.history failed: missing_scope")

    def call(self, method, **p):
        from cluster_tools.slack import Error

        if method == "chat.getPermalink":
            return {
                "ok": True,
                "permalink": f"https://slack.example/archives/{p['channel']}/p{p['message_ts']}",
            }
        if method == "usergroups.users.list":
            if p["usergroup"] not in self.usergroups:
                raise Error("Slack usergroups.users.list failed: no_such_subteam")
            return {"ok": True, "users": list(self.usergroups[p["usergroup"]])}
        if method == "auth.test":
            return {"ok": True, "bot_id": self.BOT[0], "user_id": self.USER,
                    "url": "https://lab.slack.example/", "team_id": "T1"}  # fmt: skip
        if method == "bots.info":
            return {"ok": True, "bot": {"app_id": self.BOT[1]}}
        if method == "conversations.list":
            names = {m["channel"] for m in self.messages} | {"CADMIN"}
            return {"ok": True, "channels": [{"name": c[1:].lower(), "id": c} for c in names]}
        if method == "conversations.history":
            self._scope()
            shown = sorted(
                self.posts(p["channel"]) + self.tombstones(p["channel"]), key=lambda m: -float(m["ts"])
            )
            return {"ok": True, "messages": [{**m, **({"pinned_to": [m["channel"]]} if m["ts"] in self.pins else {}),
                                              **({"reply_count": n} if (n := len(self.thread(m["ts"]))) else {})}
                                             for m in shown]}  # fmt: skip
        if method == "conversations.replies":
            self._scope()
            if not any(m["ts"] == p["ts"] for m in self.messages):
                if not self.thread(p["ts"]):
                    raise Error("Slack conversations.replies failed: thread_not_found")
                return {"ok": True, "messages": [{**TOMBSTONE, "ts": p["ts"]}, *self.thread(p["ts"])]}
            return {"ok": True, "messages": [self.at(p["ts"]), *self.thread(p["ts"])]}
        if (answer := self.canvases.call(method, p)) is not None:
            return answer
        self.log.append((method, p.get("ts") or p.get("timestamp")))
        if method == "chat.delete":
            if not any(m["ts"] == p["ts"] for m in self.messages):
                raise Error("Slack chat.delete failed: message_not_found")
            if p["ts"] in self.refuse:
                raise Error("Slack chat.delete failed: cant_delete_message")
            refuse_foreign(method, self.at(p["ts"]), self.BOT[0])
            self.messages = [m for m in self.messages if m["ts"] != p["ts"]]
        elif method == "chat.update":
            if not any(m["ts"] == p["ts"] for m in self.messages):
                raise Error("Slack chat.update failed: message_not_found")
            refuse_foreign(method, self.at(p["ts"]), self.BOT[0])
            self.at(p["ts"]).update(text=p.get("text", ""), edited=self._edit())
            if "attachments" in p:
                self.at(p["ts"])["attachments"] = stored_attachments(json.loads(p["attachments"]))
        elif method in ("pins.add", "pins.remove"):
            return pins_call(self.pins, method, p)
        elif method == "chat.postMessage":  # the DM log's day message
            ts = self.add(
                p["text"], p["channel"], metadata=json.loads(p["metadata"]) if p.get("metadata") else None
            )
            return {"ok": True, "ts": ts, "channel": self.cid(p["channel"])}
        return {"ok": True}

    def post(self, channel, text, blocks=None, thread_ts=None, metadata=None, *, cls=None, attachments=None):
        from cluster_tools.slack import CLASSES, Error

        if not thread_ts and cls not in CLASSES:  # as cluster_tools.slack.Slack.post refuses
            raise Error(f"Slack chat.postMessage to {channel}: a top-level post says what it is")
        return self.wire(channel, text, blocks, thread_ts, metadata, attachments)

    def wire(self, channel, text, blocks=None, thread_ts=None, metadata=None, attachments=None):
        """chat.postMessage itself, below Slack.post's rule: what Slack._send sends."""
        refuse_blocks(blocks)
        extra = {"attachments": stored_attachments(attachments)} if attachments else {}
        ts = self.add(
            text, channel, metadata=metadata, thread_ts=thread_ts, blocks=stored(blocks, self.n), **extra
        )
        self.log.append(("post", text))
        return ts

    def update(self, channel, ts, text, blocks=None, metadata=None, attachments=None, old=None):
        from cluster_tools.slack import Error, mentioned

        refuse_blocks(blocks)
        if old is not None and mentioned({"text": text, "blocks": blocks}) - mentioned(old):
            raise Error(f"Slack chat.update to {channel}: a mention {ts} did not have")
        if not any(m["ts"] == ts for m in self.messages):
            raise Error("Slack chat.update failed: message_not_found")
        refuse_foreign("chat.update", self.at(ts), self.BOT[0])
        self.at(ts).update(text=text, blocks=stored(blocks, ts), edited=self._edit(),
                           **({"metadata": metadata} if metadata else {}),
                           **({"attachments": stored_attachments(attachments)} if attachments is not None else {}))  # fmt: skip
        self.log.append(("update", text))


def poster(channel, **kw):
    """The real cluster_tools.slack.Slack, its rules and counts, over CHANNEL (a
    FakeChannel): its Web API calls and its posts go there."""
    from cluster_tools import slack

    class Poster(slack.Slack):
        def call(self, method, **params):
            return channel.call(method, **params)

        def _send(self, to, msg, thread_ts=None, metadata=None):
            return channel.wire(to, msg["text"], msg["blocks"], thread_ts, metadata, msg.get("attachments"))

    return Poster("xoxb-test", **kw)
