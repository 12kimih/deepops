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
- the canvas, the channel's own, its tab under the guide's title (cluster_bot.canvases);
- the bookmarks the bot made (their IDs kept): added, edited or removed to match; a
  bookmark a person added is never touched.
A site that cannot be read changes nothing; the failure of one part of a channel's guide is
logged and its other parts and the other channels still converge. The round fails when a channel did, and when the site describes no
guide for one the config names: a cluster whose docs had none kept its channels bare and
every round a success. Its staleness alert then says so (cluster_bot.rounds).
"""

import re

from cluster_tools.slack import channels, own, own_user  # the cluster's library (PYTHONPATH)

from cluster_tools import state

from . import bans_blocks, canvases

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


def _canvas(slack, cid, info, spec, names, ids, path, role, today, log, urls):
    with state.locked(path, {}) as st:
        kept = st.setdefault("canvases", {})
        kept[role] = canvases.keep(
            slack,
            cid,
            lambda: info,
            kept.get(role),
            spec["title"],
            _text(spec["markdown"], names, ids, urls),
            today,
            lambda line: log(f"{role}: {line}"),
            others=(bans_blocks.LIST_TITLE,),
        )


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
