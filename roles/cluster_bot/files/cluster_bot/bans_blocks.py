"""The Slack form of unban requests (cluster_bot.bans): the request form in Korean (a
person asks), the ban list and the new bans in English (the administrators' channel)."""

from cluster_tools import cards, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.site import host_key  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import escape, pages  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slurm import hostlist  # the cluster's library (PYTHONPATH, roles/cluster_bot)

from .blocks import field


def unban_form():
    """The unban request: the banned address and what happened."""
    return {
        "type": "modal", "callback_id": "unban.submit",
        "title": {"type": "plain_text", "text": "차단 해제 신청"},
        "submit": {"type": "plain_text", "text": "신청"},
        "blocks": [
            rich.context("로그인에 여러 번 실패하면 접속한 IP 주소가 차단됩니다. 차단된 네트워크(집, 카페 등)의 "
                "공인 IP 주소를 입력하세요. 그 네트워크에서 웹 브라우저로 \"what is my ip\"를 검색하면 확인할 수 있습니다. "
                "관리자가 확인한 뒤 차단을 해제합니다."),
            field("ip", "IP 주소", {"type": "plain_text_input", "placeholder": {"type": "plain_text", "text": "203.0.113.7"}}),
            field("reason", "상황", {"type": "plain_text_input", "multiline": True}),
        ],
    }  # fmt: skip


def _line(b):
    return f"`{escape(b['ip'])}` on {escape(b['host'])} ({escape(b['jail'])}) since {escape(b['since'])}"


def hosts_text(names):
    """NAMES as one short host list, in the site's order."""
    return hostlist(names, host_key)


def _summary(bans):
    """The Markdown that sums BANS up: how many on each host, one bullet each, and the
    newest."""
    hosts = {}
    for b in bans:
        hosts[b["host"]] = hosts.get(b["host"], 0) + 1
    newest = max(bans, key=lambda b: b["since"])
    return "\n".join(
        [
            "**By host**",
            *(f"- {escape(h)}: {n}" for h, n in sorted(hosts.items(), key=lambda r: host_key(r[0]))),
            f"**Newest**: {_line(newest)}",
        ]
    )


# The ban list's and its records' titles: names, each count the first line below it
# (cards.counted).
LIST_TITLE, NEW_TITLE, LIFTED_TITLE = "Banned addresses", "New bans", "Lifted bans"


def addresses(n):
    return cards.counted(n, "address", "addresses")


def _distinct(bans):
    """How many addresses BANS hold: hosts that keep their own bans may each have one."""
    return len({b["ip"] for b in bans})


def _listing(bans):
    """BANS as a card (text, blocks: how many, each host's count, the newest) and the
    thread [(text, blocks)] with every ban, newest first, one bullet each, in as many
    replies as Slack's limits need (cluster_tools.slack.pages); none when the card shows
    them all. The administrators' channel: English."""
    bans = sorted(bans, key=lambda b: b["since"], reverse=True)
    text = f"{LIST_TITLE}: {_distinct(bans)}"
    blocks = [cards.title(LIST_TITLE), *rich.blocks(addresses(_distinct(bans))), *rich.blocks(_summary(bans))]
    if len(bans) < 2:
        return (text, blocks), []
    lines = rich.blocks("\n".join(f"- {_line(b)}" for b in bans))
    return (text, blocks), pages(f"{LIST_TITLE}: every ban", lines)


def _logged(title, bans):
    """A day log's entry ([(text, blocks)]): TITLE, how many, and every one of BANS,
    oldest first."""
    lines = "\n".join(f"- {_line(b)}" for b in sorted(bans, key=lambda b: b["since"]))
    return pages(
        f"{title}: {_distinct(bans)}", rich.blocks(cards.sub(title, f"{addresses(_distinct(bans))}\n{lines}"))
    )


def new_bans(bans):
    """The day log's entry of the bans made since the last look (cluster_bot.bans.watch)."""
    return _logged(NEW_TITLE, bans)


def lifted_bans(bans):
    """The day log's entry of the bans gone since the last look, lifted by a request, by
    hand or by their ban time: the list drops them, the log keeps them."""
    return _logged(LIFTED_TITLE, bans)


def unread(errors):
    """ERRORS ({host: Failed}) grouped by reason: [(host list, reason, fix)], the hosts
    of one reason folded into one short list (gpu[1-8],master)."""
    groups = {}
    for host, e in errors.items():
        groups.setdefault((str(e), getattr(e, "fix", "")), []).append(host)
    first = sorted(groups.items(), key=lambda g: (min(map(host_key, g[1])), g[0]))
    return [(hosts_text(hosts), reason, fix) for (reason, fix), hosts in first]


def by_reason(errors):
    """ERRORS on one line: 'gpu[1-8],master: reason; login: reason'."""
    return "; ".join(f"{hosts}: {reason}" for hosts, reason, _ in unread(errors))


def ban_list(bans, errors, command, read=True, declared=0):
    """The bans now as the one message kept up to date: the card (text, blocks) sums them
    up, the thread [(text, blocks)] lists every one, newest first. ERRORS ({host: Failed})
    are the hosts not read this time, by reason with what to do; their bans stay as last
    seen. READ: any host was read. DECLARED: how many more the site's configuration bans,
    counted only. COMMAND is the bot's, "" where it answers nobody (an administrator then
    lifts a ban with the hosts' own `cluster-bot unban`). The administrators' channel: English."""
    if bans:
        (text, blocks), thread = _listing(bans)
    else:
        state = "none" if read else "unread"
        text = f"{LIST_TITLE}: {state}"
        blocks, thread = [cards.title(LIST_TITLE), *rich.blocks(state.capitalize())], []
    if errors:
        shown = [
            f"- {escape(hosts)}: {escape(reason)}"
            + (f" (to fix: {fix})" if fix else "")  # FIX: the bot's own Markdown
            for hosts, reason, fix in unread(errors)
        ]
        blocks += cards.part("Hosts not read", "\n".join(shown))
        blocks.append(cards.note("Their bans are as last read."))
    if declared:
        blocks.append(cards.note(f"The configuration bans {addresses(declared)} more (the blocklist jail)."))
    note = (
        f"An unban is asked with `{command} unban` and approved here."
        if command
        else "`sudo cluster-bot unban ADDRESS` on the cluster's controller lifts a ban on every host."
    )
    if thread:
        note = f"Every ban is in this message's thread. {note}"
    blocks.append(cards.note(note))
    return (text, blocks), thread
