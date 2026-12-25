"""The Slack channels' guides, kept by the bot: each channel's purpose, topic, canvas (the
channel's README tab) and bookmarks, from the user docs site (channels.json next to the
site, written by the docs' build), so the text people read in Slack has one source.

    channels.json  {"channels": {ROLE: {"purpose", "topic", "canvas": {"title", "markdown"},
                                        "bookmarks": [{"title", "url", "emoji"}]}}}

ROLE is a channel's purpose, a key of slack_channels; the names are the site's (config),
never the docs'. "[[#ROLE]]" in the text is that channel: a mention in the canvas, its
name in a purpose or topic. "[[url:NAME]]" is a service's address (NAME from
service_urls), which the public site never holds: the bot's config gives it, and a line
or bookmark whose address the bot has not is left out.

round_(fetch, slack, names, state_path, today, log, urls, pinned) converges each channel the site
describes and the config names:
- the purpose and the topic, set only when they differ;
- the canvas: created once, its ID kept; replaced in full when its text changed and once
  a day (a hand edit lasts a day at most), and kept read-only for the channel's members
  (canvases.access.set; a refusal is logged, never fatal); one deleted in Slack is made
  again at that replace (its ID forgotten), and so is one whose title changed: Slack
  names a canvas's tab when it is made and a rename leaves the tab as it was (2026-12).
  Not in a channel whose tabs only its managers may change: Slack lets the bot delete the
  canvas there and refuses any new one (restricted_action), so it stays, and one that was
  never made is a failure that says what to change;
- the bookmarks the bot made (their IDs kept): added, edited or removed to match; a
  bookmark a person added is never touched.
A site that cannot be read changes nothing; the failure of one part of a channel's guide is
logged and its other parts and the other channels still converge. The round fails when a channel did, and when the site describes no
guide for one the config names: a cluster whose docs had none kept its channels bare and
every round a success. Its staleness alert then says so (cluster_bot.rounds).
"""

import hashlib
import json
import re

from cluster_tools.slack import channels, own, own_user  # the cluster's library (PYTHONPATH)

from cluster_tools import state

MENTION = re.compile(r"\[\[#([a-z]+)\]\]")
URL = re.compile(r"\[\[url:([a-z]+)\]\]")


def channel_ids(slack):
    """{channel name without '#': ID} of the channels the bot can see."""
    return {c["name"]: c["id"] for c in channels(slack)}


def _text(text, names, ids=None, urls=None):
    """TEXT with each [[#ROLE]] as that channel: a canvas mention (IDS given) or its name;
    each [[url:NAME]] as URLS[NAME], and a line with one the bot has not left out."""

    def repl(m):
        name = names[m.group(1)]
        return f"![](#{ids[name.lstrip('#')]})" if ids is not None else name

    urls = urls or {}
    lines = [line for line in text.split("\n") if all(urls.get(u) for u in URL.findall(line))]
    return URL.sub(lambda m: urls[m.group(1)], MENTION.sub(repl, "\n".join(lines)))


def service_urls(connect):
    """{NAME: address} of the [[url:NAME]] the bot fills, from its config's connect."""
    return {"dashboard": connect.get("dashboard_url", "")}


def _url(link, urls):
    """A bookmark's LINK with its [[url:NAME]] filled, or "" when the bot has not it."""
    wanted = URL.findall(link)
    return URL.sub(lambda m: urls[m.group(1)], link) if all(urls.get(u) for u in wanted) else ""


def _failed(error, *codes):
    return any(code in str(error) for code in codes)


# The errors that mean a canvas is no longer there (a person deleted it): canvases.edit
# names canvas_not_found; the others are the file errors of a deleted file, matched
# too. The stored ID is forgotten and the canvas made again; kept, it stopped the guide
# for good.
GONE = ("canvas_not_found", "canvas_deleted", "file_not_found", "file_deleted")


def _canvas_of(info):
    """The ID of the canvas a channel shows as its tab, or None: conversations.info names it
    among the channel's tabs, and under "canvas" where Slack still fills that."""
    held = info.get("properties") or {}
    tabs = [t for t in held.get("tabs") or [] if t.get("type") == "canvas"]
    return next((i for t in tabs if (i := (t.get("data") or {}).get("file_id"))),
                (held.get("canvas") or {}).get("file_id"))  # fmt: skip


def _tab_label(info, canvas_id):
    """What the channel's tab of the canvas CANVAS_ID is called, or None where Slack
    names no such tab."""
    tabs = (info.get("properties") or {}).get("tabs") or []
    return next((t.get("label") for t in tabs if (t.get("data") or {}).get("file_id") == canvas_id), None)


def _tabs_closed(info):
    """Whether only the channel's managers may add a tab to it (a channel setting)."""
    return (info.get("properties") or {}).get("who_can_manage_tabs") == "managers"


# What a manager of a channel whose tabs are closed (_tabs_closed) has to do.
OPEN_TABS = (
    "only the channel's managers may manage its tabs: one of them opens the channel's details in Slack, "
    'Settings, and lets everyone "add, remove, and reorder tabs"'
)


def _new_canvas(slack, cid, info, title, content, digest, role, today, log, gone=None):
    """The channel's canvas, made now or, when the channel has one the bot did not record,
    taken over: {id, hash, day}. GONE: the ID Slack said is gone, never taken over."""
    try:
        canvas_id = slack.call(
            "conversations.canvases.create", channel_id=cid, title=title, document_content=content
        )["canvas_id"]
        log(f"{role}: canvas {canvas_id} created")
        return {"id": canvas_id, "hash": digest, "day": today, "title": title}
    except Exception as e:
        if _failed(e, "restricted_action"):
            raise RuntimeError(f"no canvas ({e}): {OPEN_TABS}") from e
        if not _failed(e, "channel_canvas_already_exists"):
            raise
    canvas_id = _canvas_of(info)
    if not canvas_id or canvas_id == gone:
        raise RuntimeError(
            f"{role}: the channel has a canvas the bot did not record, and "
            f"conversations.info names none it can use: {info.get('properties')}"
        )
    log(f"{role}: canvas {canvas_id} found in the channel, taken over")
    return {"id": canvas_id, "hash": "", "day": ""}  # replaced by the caller


def _replace(slack, held, content, title, digest):
    changes = [{"operation": "replace", "document_content": json.loads(content)}]
    slack.call("canvases.edit", canvas_id=held["id"], changes=json.dumps(changes))
    if held["hash"] != digest:  # the title, too, when the text changed
        rename = [{"operation": "rename", "title_content": {"type": "markdown", "markdown": title}}]
        slack.call("canvases.edit", canvas_id=held["id"], changes=json.dumps(rename))


def _canvas(slack, cid, info, spec, names, ids, path, role, today, log, urls):
    title, markdown = spec["title"], _text(spec["markdown"], names, ids, urls)
    digest = hashlib.sha256(f"{title}\0{markdown}".encode()).hexdigest()
    content = json.dumps({"type": "markdown", "markdown": markdown})
    with state.locked(path, {}) as st:
        canvases = st.setdefault("canvases", {})
        held = canvases.get(role)
        # Its tab under another title: made again, once for each title (the record says which
        # it was made under, so a label Slack writes its own way starts no loop). The text is
        # the docs' in full, so nothing is lost.
        stale = held and held.get("title") != title and _tab_label(info, held["id"]) not in (None, "", title)
        if stale and _tabs_closed(info):
            log(f"{role}: canvas {held['id']} keeps its old title on its tab: {OPEN_TABS}")
        elif stale:
            log(f"{role}: canvas {held['id']} has its old title on its tab; making it again")
            try:
                slack.call("canvases.delete", canvas_id=held["id"])
            except Exception as e:
                if not _failed(e, *GONE):
                    raise
            del canvases[role]
            held = None
        if held is None:
            held = canvases[role] = _new_canvas(slack, cid, info, title, content, digest, role, today, log)
            _lock(slack, held["id"], cid, role, log)
        if (held["hash"], held["day"]) == (digest, today):
            return
        try:
            _replace(slack, held, content, title, digest)
        except Exception as e:
            if not _failed(e, *GONE):
                raise
            gone = canvases.pop(role)["id"]
            log(f"{role}: canvas {gone} is gone from Slack ({e}); making it again")
            held = canvases[role] = _new_canvas(
                slack, cid, info, title, content, digest, role, today, log, gone
            )
            if (held["hash"], held["day"]) != (digest, today):
                _replace(slack, held, content, title, digest)
        _lock(slack, held["id"], cid, role, log)
        held.update(hash=digest, day=today)


def _lock(slack, canvas_id, cid, role, log):
    try:
        slack.call(
            "canvases.access.set", canvas_id=canvas_id, access_level="read", channel_ids=json.dumps([cid])
        )
    except Exception as e:  # noqa: BLE001 - the guide stays; the daily replace undoes edits
        log(f"{role}: canvas {canvas_id} could not be made read-only: {e}")


def _bookmarks(slack, cid, wanted, path, role, urls):
    """The bot's bookmarks in CID made what WANTED says. The bot's are those whose IDs it
    recorded, or that Slack names as its app's (app_id) or as last changed by its user
    (last_updated_by_user_id): a state file lost re-added every bookmark beside the ones
    there. One of each title is kept (the recorded one, else the first), and the copies
    removed."""
    existing = slack.call("bookmarks.list", channel_id=cid).get("bookmarks", [])
    want = {b["title"]: {**b, "url": url} for b in wanted if (url := _url(b["url"], urls))}
    app_id, user = own(slack)[1], own_user(slack)
    with state.locked(path, {}) as st:
        recorded = st.setdefault("bookmarks", {}).setdefault(role, {})
        ours = {}
        for b in existing:
            by_bot = (app_id and b.get("app_id") == app_id) or (
                user and b.get("last_updated_by_user_id") == user
            )
            if b["id"] in recorded.values() or by_bot:
                ours.setdefault(b.get("title", ""), []).append(b)
        mine = {}
        for title, copies in ours.items():
            copies.sort(key=lambda b: b["id"] != recorded.get(title))
            extra = copies[1:] if title in want else copies
            for b in extra:
                slack.call("bookmarks.remove", channel_id=cid, bookmark_id=b["id"])
            if title in want:
                mine[title] = copies[0]
        for title, b in want.items():
            have = mine.get(title)
            if have is None:
                added = slack.call(
                    "bookmarks.add", channel_id=cid, title=title, type="link", link=b["url"], emoji=b["emoji"]
                )
                mine[title] = added["bookmark"]
            elif (have.get("link"), have.get("emoji") or "") != (b["url"], b["emoji"]):
                slack.call(
                    "bookmarks.edit", channel_id=cid, bookmark_id=have["id"], link=b["url"], emoji=b["emoji"]
                )
        st["bookmarks"][role] = {title: b["id"] for title, b in mine.items()}


def round_(fetch, slack, names, state_path, today, log, urls=None, pinned=None):
    """PINNED: the site's {ROLE: channel ID} (slack_channel_ids), which a rename in Slack
    never breaks; a channel without one is found by its name."""
    guides, failed = (fetch() or {}).get("channels") or {}, []
    ids = channel_ids(slack)
    ids.update({names[r].lstrip("#"): cid for r, cid in (pinned or {}).items() if names.get(r)})
    for role, spec in sorted(guides.items()):
        name = names.get(role, "")
        if not name:
            continue
        try:
            cid = ids.get(name.lstrip("#"))
            if cid is None:
                raise RuntimeError(f"{name}: no such channel the bot can see (invite it)")
            info = slack.call("conversations.info", channel=cid)["channel"]
        except Exception as e:  # noqa: BLE001 - one channel's failure leaves the others
            log(f"{role}: {e}")
            failed.append(role)
            continue

        def line(field, method):
            value = _text(spec[field], names, urls=urls)
            if (info.get(field) or {}).get("value", "") != value:
                slack.call(method, channel=cid, **{field: value})

        for part in (
            lambda: line("purpose", "conversations.setPurpose"),
            lambda: line("topic", "conversations.setTopic"),
            lambda: _canvas(
                slack, cid, info, spec["canvas"], names, ids, state_path, role, today, log, urls or {}
            ),
            lambda: _bookmarks(slack, cid, spec.get("bookmarks") or [], state_path, role, urls or {}),
        ):
            try:
                part()
            except Exception as e:  # noqa: BLE001 - one part's failure leaves the others
                log(f"{role}: {e}")
                failed.append(role)
    if bare := sorted(role for role, name in names.items() if name and role not in guides):
        log(f"the docs site describes no guide for {', '.join(bare)} (its slack/ pages)")
    if failed or bare:
        raise RuntimeError(f"channels without their guide: {', '.join(sorted({*failed, *bare}))}")
