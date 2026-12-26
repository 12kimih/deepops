"""The Slack form of unban requests (cluster_bot.bans): the request form in Korean (a person
asks); and the ban list, in English (the administrators' channel): a short message with the
numbers and the newest bans (ban_list), and a canvas with every one (canvas). A message holds
too little for them: a table of 100 rows and 10,000 characters
(https://docs.slack.dev/reference/block-kit/blocks/table-block), where a site bans hundreds;
a canvas takes them all, is a tab beside the channel's guide and has an outline."""

import ipaddress
import re
from collections import namedtuple

from cluster_tools import cards, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.site import host_key  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import escape, pages, table  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slurm import hostlist  # the cluster's library (PYTHONPATH, roles/cluster_bot)

from . import canvases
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


def hosts_text(names):
    """NAMES as one short host list, in the site's order."""
    return hostlist(names, host_key)


# The ban list's and its records' titles: names, each count the first line below it
# (cards.counted). The list's is its canvas's too, so its tab reads as the message does.
LIST_TITLE, NEW_TITLE, LIFTED_TITLE = "Banned addresses", "New bans", "Lifted bans"
# The two parts of the bans, which add up to all of them: what the hosts banned themselves,
# and what the site's configuration declares (cluster_tools.bans BLOCKLIST).
AUTOMATIC, INITIAL = "Banned automatically", "Initial list"
NEWEST_TITLE = "Newest automatic bans"
# How many of them the message shows: a look, the canvas has every one.
NEWEST = 5
HEADER = ("Since", "Address", "Where", "Why")
# What a jail counts, by its name: a deepops jail's (roles/fail2ban) or one a declared
# ban's note names. Another is said by its name.
LOGINS = {"sshd": "SSH", "tigervnc": "VNC", "web": "web"}
# One place of a declared ban's note, "host (jail)"; several are set apart by commas.
NOTED = re.compile(r"(\S+) \(([^()\s]+)\)")
SECONDS = re.compile(r"(\d\d:\d\d):\d\d$")

# A banned address: when (as shown), the address, the hosts it failed on, why.
Row = namedtuple("Row", "since ip where why")


def addresses(n):
    return cards.counted(n, "address", "addresses")


def _why(jails):
    kinds = sorted({LOGINS[j] for j in jails if j in LOGINS}, key=str.lower)
    said = [f"Failed {' and '.join(kinds)} logins"] if kinds else []
    return ", ".join(said + [f"fail2ban jail {j}" for j in sorted(set(jails) - set(LOGINS))])


def _newest_first(rows):
    """ROWS, the newest first and each time's addresses ascending. Every other list of the
    cluster ascends; a list of what happened is opened for what happened last, and one that
    ascends would put today's ban under six hundred older ones."""
    rows = sorted(rows, key=lambda r: (lambda a: (a.version, int(a)))(ipaddress.ip_address(r.ip)))
    return sorted(rows, key=lambda r: r.since, reverse=True)


def rows(bans):
    """The Rows of BANS ([{"ip", "host", "jail", "since"}]), one an address: since its first
    ban, every host that made one."""
    by_ip = {}
    for b in bans:
        by_ip.setdefault(b["ip"], []).append(b)
    return _newest_first(
        Row(SECONDS.sub(r"\1", min(b["since"] for b in of)), ip, hosts_text({b["host"] for b in of}),
            _why({b["jail"] for b in of}))
        for ip, of in by_ip.items()
    )  # fmt: skip


def declared_rows(declared):
    """The Rows of the site's DECLARED bans ({address: [day, note]}): where and why as the
    note says them, or the note itself where it is written another way."""
    out = []
    for ip, (day, note) in declared.items():
        places = [NOTED.fullmatch(p) for p in note.split(", ")] if note else []
        if places and all(places):
            where, why = ", ".join(dict.fromkeys(p[1] for p in places)), _why({p[2] for p in places})
        else:
            where, why = note, ""
        out.append(Row(day[:10], ip, where, why))
    return _newest_first(out)


def table_of(bans):
    """BANS as the message's table (rows()), as every record of them shows them."""
    return table(HEADER, rows(bans))


def _logged(title, bans):
    """A record's entry ([(text, blocks)]): TITLE, how many, and every one of BANS."""
    n = len({b["ip"] for b in bans})
    return pages(f"{title}: {n}", rich.blocks(cards.sub(title, f"{addresses(n)}\n{table_of(bans)}")))


def new_bans(bans):
    """The record of the bans made since the last look (cluster_bot.bans.show)."""
    return _logged(NEW_TITLE, bans)


def lifted_bans(bans):
    """The record of the bans gone since the last look, lifted by a request, by hand or by
    their ban time: the list drops them, its thread keeps them."""
    return _logged(LIFTED_TITLE, bans)


def by_reason(errors):
    """ERRORS ({host: Failed}) on one line, the hosts of one reason folded into one short
    list: 'gpu[1-8],master: reason; login: reason'."""
    groups = {}
    for host, e in errors.items():
        groups.setdefault(str(e), []).append(host)
    first = sorted(groups.items(), key=lambda g: (min(map(host_key, g[1])), g[0]))
    return "; ".join(f"{hosts_text(hosts)}: {reason}" for reason, hosts in first)


def _as_of(unread):
    """The lines on the hosts not read this time (UNREAD {host: when it was read last, or ""}):
    how old what the list says of them is. Why is the alert's (ClusterBotHostRefused)."""
    by_time = {}
    for host, at in unread.items():
        by_time.setdefault(at, []).append(host)
    return [
        f"{escape(hosts_text(hosts))}: " + (f"bans as of {at}" if at else "bans not read yet")
        for at, hosts in sorted(by_time.items())
    ]


def ban_list(bans, declared, unread, link=""):
    """The bans now as the one message kept up to date, (text, blocks): how many, the parts
    they add up to, and the newest. BANS: what the hosts banned themselves; DECLARED: the
    site's ({address: [day, note]}); an address in both is the site's. UNREAD: the hosts not
    read this time and when they were last (_as_of). LINK: the canvas that lists every one
    (canvas()). English, the administrators' channel."""
    auto = rows(b for b in bans if b["ip"] not in declared)
    n = len(auto) + len(declared)
    known = n or not unread
    parts = f"\n- {AUTOMATIC}: {len(auto)}\n- {INITIAL}: {len(declared)}" if declared else ""
    blocks = [cards.title(LIST_TITLE), *rich.blocks((addresses(n) if known else "Not read yet") + parts)]
    if auto:
        blocks += cards.part(NEWEST_TITLE, table(HEADER, auto[:NEWEST]))
    notes = _as_of(unread)
    if link:
        notes.append(f"Every address, with when, where and why it was banned: [{LIST_TITLE}]({link})")
    if notes:
        blocks += rich.blocks("\n".join(notes))
    return f"{LIST_TITLE}: {n if known else 'not read yet'}", blocks


def _span(rows):
    """The days ROWS cover (newest first), the way a period is said."""
    return f"{rows[-1][0][:10]} to {rows[0][0][:10]}"


def _listed(found):
    return canvases.tables(HEADER, [(r.since, f"`{r.ip}`", r.where, r.why) for r in found], _span)


def canvas(bans, declared, unread, shared):
    """The canvas's Markdown: every banned address with since when, where and why, in the
    message's two parts (ban_list()). SHARED: a ban on one host is made on every one."""
    auto, initial = rows(b for b in bans if b["ip"] not in declared), declared_rows(declared)
    n = len(auto) + len(initial)
    where = (
        "A ban on one host is made on every host. The column Where names the host it failed on."
        if shared
        else "Each host bans for itself. The column Where names the hosts that ban the address."
    )
    out = [
        "Newest first.",
        *_as_of(unread),
        canvases.table(
            ("List", "Addresses"), [(AUTOMATIC, len(auto)), (INITIAL, len(initial)), ("Total", n)]
        ),
        f"## {AUTOMATIC}",
        f"Too many failed logins. {where}",
        _listed(auto) or "None.",
    ]
    if initial:
        out += [
            f"## {INITIAL}",
            "Banned on every host by the cluster's configuration. The column Since gives the day an address "
            "was first banned, Where the hosts that banned it then.",
            _listed(initial),
        ]
    return "\n\n".join(out) + "\n"
