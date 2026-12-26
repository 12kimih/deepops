"""The canvases the bot keeps in a channel, each a tab of it: the channel's guide
(cluster_bot.channels) and a list too long for a message (cluster_bot.bans).

    keep(slack, channel, info, held, title, markdown, today, log, main=...) -> the record

One canvas for each (channel, TITLE): created once, its ID in the record the caller keeps
({id, hash, day, title}); replaced in full when its text changed and once a day (a hand edit
lasts a day at most), and read-only for the channel's members (canvases.access.set; a
refusal is logged, never fatal). One deleted in Slack is made again (its ID forgotten), and
so is one whose tab has another title: Slack names a canvas's tab when it is made and a
rename leaves the tab as it was (2026-12). Not in a channel whose tabs only its managers may
change: Slack lets the bot delete the canvas there and refuses any new one
(restricted_action), so it stays, and one that was never made is a failure that says what to
change. A record lost takes over the channel's tab of that title, so no second one is made.

MAIN: the canvas is the channel's own (conversations.canvases.create, one a channel);
otherwise one more tab beside it (canvases.create). INFO is called for conversations.info's
channel, only when something has to be done.

table(header, rows) is a canvas's table, tables(...) one longer than Slack takes in one.
"""

import hashlib
import json

from cluster_tools.slack import Error  # the cluster's library (PYTHONPATH)

# The cells one table of a canvas may hold, its header's among them
# (https://docs.slack.dev/surfaces/canvases, read 2026-12-26).
MAX_CELLS = 300
# The errors that mean a canvas is no longer there (a person deleted it): canvases.edit
# names canvas_not_found; the others are the file errors of a deleted file, matched
# too. The stored ID is forgotten and the canvas made again; kept, it stopped the guide
# for good.
GONE = ("canvas_not_found", "canvas_deleted", "file_not_found", "file_deleted")
# What a manager of a channel whose tabs are closed (_tabs_closed) has to do.
OPEN_TABS = (
    "only the channel's managers may manage its tabs: one of them opens the channel's details in Slack, "
    'Settings, and lets everyone "add, remove, and reorder tabs"'
)
# What Slack answers, ok, of a canvas it made and could not show in the channel.
NOT_A_TAB = "failed_adding_canvas_to_tab"


def _failed(error, *codes):
    return any(code in str(error) for code in codes)


def _tabs(info):
    """The tabs of the channel INFO that hold a canvas: [(its ID or None, its label)]. The
    channel's own canvas may stand there as a "channel_canvas", which names no ID."""
    tabs = (info.get("properties") or {}).get("tabs") or []
    return [((t.get("data") or {}).get("file_id"), t.get("label") or "")
            for t in tabs if t.get("type") in ("canvas", "channel_canvas")]  # fmt: skip


def _label(info, canvas_id, main):
    """What the channel's tab of the canvas CANVAS_ID is called, or None where Slack names
    no such tab. The channel's own (MAIN) may be the tab that names no ID: it was left
    under Slack's word for a canvas in one channel while the others showed the title."""
    tabs = _tabs(info)
    named = [label for i, label in tabs if i == canvas_id]
    return (named or [label for i, label in tabs if main and i is None] or [None])[0]


def _tabs_closed(info):
    """Whether only the channel's managers may add a tab to it (a channel setting)."""
    return (info.get("properties") or {}).get("who_can_manage_tabs") == "managers"


def _there(info, title, main, others):
    """The ID of the canvas the channel shows under TITLE, or, for its own (MAIN), of the one
    it has that is none of OTHERS (titles); None."""
    tabs = [(i, label) for i, label in _tabs(info) if i]
    own = (info.get("properties") or {}).get("canvas") or {}
    found = [i for i, label in tabs if label == title]
    if main:
        found += [i for i, label in tabs if label not in others] + [own.get("file_id")]
    return next((i for i in found if i), None)


def _new(slack, channel, info, title, content, record, log, main, others, gone=None):
    """The canvas's record, made now (RECORD with its ID) or, where the channel has one the
    bot did not record, taken over (nothing in it known). GONE: the ID Slack said is gone,
    never taken over."""
    if not main and (canvas_id := _there(info, title, main, others)) and canvas_id != gone:
        log(f"canvas {canvas_id} found in the channel, taken over")
        return {"id": canvas_id, "hash": "", "day": "", "title": title}
    method = "conversations.canvases.create" if main else "canvases.create"
    try:
        made = slack.call(method, channel_id=channel, title=title, document_content=content)
    except Exception as e:
        if _failed(e, "restricted_action"):
            raise Error(f"no canvas ({e}): {OPEN_TABS}") from e
        if not _failed(e, "channel_canvas_already_exists"):
            raise
        canvas_id = _there(info, title, main, others)
        if not canvas_id or canvas_id == gone:
            raise Error(
                "the channel has a canvas the bot did not record, and conversations.info "
                f"names none it can use: {info.get('properties')}"
            ) from e
        log(f"canvas {canvas_id} found in the channel, taken over")
        return {"id": canvas_id, "hash": "", "day": ""}
    if made.get("warning") == NOT_A_TAB:
        slack.call("canvases.delete", canvas_id=made["canvas_id"])  # in no channel: nobody would find it
        raise Error(f"Slack {method} failed: {NOT_A_TAB} {made.get('response_metadata', '')}")
    log(f"canvas {made['canvas_id']} created")
    return {**record, "id": made["canvas_id"]}


def _replace(slack, held, content, title, digest):
    changes = [{"operation": "replace", "document_content": json.loads(content)}]
    slack.call("canvases.edit", canvas_id=held["id"], changes=json.dumps(changes))
    if held["hash"] != digest:  # the title, too, when the text changed
        rename = [{"operation": "rename", "title_content": {"type": "markdown", "markdown": title}}]
        slack.call("canvases.edit", canvas_id=held["id"], changes=json.dumps(rename))


def _lock(slack, canvas_id, channel, log):
    try:
        slack.call(
            "canvases.access.set", canvas_id=canvas_id, access_level="read", channel_ids=json.dumps([channel])
        )
    except Exception as e:  # noqa: BLE001 - the canvas stays; the daily replace undoes edits
        log(f"canvas {canvas_id} could not be made read-only: {e}")


def keep(slack, channel, info, held, title, markdown, today, log, *, main=True, others=()):
    """The canvas TITLE of CHANNEL (an ID) kept as MARKDOWN; its record, HELD the last one
    (None for none). OTHERS: the titles of the bot's other canvases there, none of which is
    ever taken for the channel's own. Raises what kept it from being made; a record raised
    away is no loss, the tab is found again."""
    digest = hashlib.sha256(f"{title}\0{markdown}".encode()).hexdigest()
    content = json.dumps({"type": "markdown", "markdown": markdown})
    record = {"hash": digest, "day": today, "title": title}
    if held and {**held, **record} == held:
        return held
    info = info()
    # Its tab under another title: made again, once for each title (the record says which it
    # was made under, so a label Slack writes its own way starts no loop). The text is the
    # caller's in full, so nothing is lost.
    if held and held.get("title") != title and _label(info, held["id"], main) not in (None, "", title):
        if _tabs_closed(info):
            log(f"canvas {held['id']} keeps its old title on its tab: {OPEN_TABS}")
        else:
            log(f"canvas {held['id']} has its old title on its tab; making it again")
            try:
                slack.call("canvases.delete", canvas_id=held["id"])
            except Exception as e:
                if not _failed(e, *GONE):
                    raise
            info, held = _without(info, held["id"]), None
    if not held:
        held = _new(slack, channel, info, title, content, record, log, main, others)
        _lock(slack, held["id"], channel, log)
    if (held["hash"], held["day"]) == (digest, today):
        return held
    try:
        _replace(slack, held, content, title, digest)
    except Exception as e:
        if not _failed(e, *GONE):
            raise
        gone = held["id"]
        log(f"canvas {gone} is gone from Slack ({e}); making it again")
        held = _new(slack, channel, info, title, content, record, log, main, others, gone)
        if (held["hash"], held["day"]) != (digest, today):
            _replace(slack, held, content, title, digest)
    _lock(slack, held["id"], channel, log)
    return {**held, "hash": digest, "day": today}


def _without(info, canvas_id):
    """INFO as it is once CANVAS_ID is deleted: what is gone is never taken over."""
    held = dict(info.get("properties") or {})
    held["tabs"] = [t for t in held.get("tabs") or [] if (t.get("data") or {}).get("file_id") != canvas_id]
    return {**info, "properties": held}


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def table(header, rows):
    """ROWS under HEADER as a canvas's Markdown table, in one that Slack takes."""
    if (len(rows) + 1) * len(header) > MAX_CELLS:
        raise ValueError(f"{len(rows)} rows of {len(header)}: a canvas's table holds {MAX_CELLS} cells")
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(map(_cell, line)) + " |" for line in lines)


def tables(header, rows, label):
    """ROWS as as many tables as MAX_CELLS needs, each of several under a heading of its own
    (LABEL(its rows)): the canvas's outline then leads to each."""
    most = MAX_CELLS // len(header) - 1
    parts = [rows[i : i + most] for i in range(0, len(rows), most)]
    if len(parts) < 2:
        return "\n\n".join(table(header, part) for part in parts)
    return "\n\n".join(f"### {label(part)}\n\n{table(header, part)}" for part in parts)
