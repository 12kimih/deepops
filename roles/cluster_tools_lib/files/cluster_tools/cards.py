"""cards: the one look of every message the cluster posts in Slack, the reports' and the
bot's alike, so a disk report, the hourly GPU status, a rule's DM and the bot's Home tab
read the same way ("structured, eye-catching, easy to read").

    title(name, when)          -> a header block: the message's noun and its time; every
                                  header the code builds is built here (rich.header is
                                  called nowhere else), so each title is checked
    announcement(title)        -> the header of a notice the user docs wrote (their checks)
    status(report, when)       -> a status message's header: emoji.REPORT, its title
                                  (status_title) and its time
    day_log(key, day, count, more) -> an administrators' day log's day message (DAY_LOGS)
    by_person(entries)         -> the blocks naming whom a day's notices were about
    counted(n, one, many)      -> how many, the first line under a title that names them
    status_title(report), status_titles(report)
                               -> a status message's title, the one place it is built; and
                                  with it each title it had before (earlier_titles.STATUS)
    TITLES[key], titled(key, place)
                               -> every section's and list's title, the one table of them
    part(label, *pieces)       -> a divider, then a short bold label and its pieces, a blank
                                  line between them (a sub() each, or plain Markdown)
    sub(label, body)           -> one piece of a part: its own bold label and body
    facts(pairs)               -> a section of up to ten (label, value, state) side by side

A title, a label and a fact's label follow one rule: "[qualifier]
[subject]", a noun phrase naming what the list holds (users, projects, jobs, nodes,
folders), with no count, no unit and nothing in parentheses; how many is what the list
shows. The status channel is written in one language (cluster_tools.slack.LANGUAGE): its
titles, facts, tables and notes, on every cluster.
part(), sub() and facts() refuse a label that breaks it (check_label).
    grid(columns, rows)        -> a status message's table: its columns by their keys
                                  (COLUMNS, the one table of their headers), figures right
    note(text)                 -> small print: an explanation, never a list or a step
    notice(rule_id, text)      -> (text, blocks) of a DM about a rule, titled with the rule's name
    call(severity, what, ...)  -> (text, blocks) of what a program tells the administrators, in
                                  the form of an alert's message

Every text goes through cluster_tools.rich; a state is one of cluster_tools.rules.STATES
and shows its mark from cluster_tools.emoji, the one place every emoji is chosen, as the
usage command's rows and the Home tab show it.
Python 3.9 or newer, standard library only.
"""

import re
from collections import Counter

from . import earlier_titles, emoji, i18n, rich, rules, site
from .slack import LANGUAGE, table

MAX_FACTS = 10  # fields of one section (Slack)
# The people a status message's top list names (top()), in each of the status
# channel's messages alike (every status message shows its top people): the site's
# count (cluster.json status_top, roles/cluster_info_defaults cluster_status_top), else TOP.
TOP = 10
# That list's one title, in every status message: the list names
# people (dashboards' and sreport's "Top users"); the message's own title says what is
# measured (disk, GPU) and each figure carries its unit (9.5T, 260h).
TOP_TITLE = "Top users"
# Every section's and list's title in the cluster's messages, the one place each is
# written (one rule, "[qualifier] [subject]", no count or unit).
TITLES = {
    "top": TOP_TITLE,
    "past_users": "Users over the warning level",
    "past_projects": "Projects over the warning level",
    "per_user": "Usage by user",
    "per_project": "Usage by project",
    # Accounts the roster does not name: root, services, people who left.
    "other_accounts": "System and other accounts",
    "cleanup": "Cleanup candidates",
    "idle_jobs": "Idle GPU jobs",
    # What a rule ended by itself: a job (GPU idle, the shared disk's I/O) or a login
    # node's process (the I/O rule): one list, so its title names both (2026-12-05: a
    # process ended for its I/O stood under a title of jobs alone).
    "cancelled": "Auto-cancelled jobs and processes",
    "down_nodes": "Unavailable nodes",
    "pending_jobs": "Pending jobs",
    "peak_pending_jobs": "Peak pending jobs",
    "running_jobs": "Running GPU jobs by user",
    # GPU-hours by the GPU's type and the job's QoS (usage_report.kinds_part).
    "by_kind": "GPU hours by type and QoS",
    # The same on a cluster without a QoS of its own.
    "by_type": "GPU hours by type",
    # The alert channel's pinned list (alert_notices.open_card).
    "open_alerts": "Open alerts",
    # What a status message lacks (missing()).
    "missing": "Missing figures",
    # Disk limits announced for a later day (disk_report).
    "limits_ahead": "Upcoming limits",
}
# A status message's title (one form for all of them): its period's word, what it is the
# status of, then STATUS ("Weekly GPU usage").
STATUS = "usage"
DAILY = "Daily"
WEEKLY = "Weekly"
MONTHLY = "Monthly"
# Each status message by the report that posts it (the status channel's reports, as the
# docs' site.json names them): (what it is the status of, its period's word).
STATUS_MESSAGES = {
    "usage": ("GPU", DAILY),
    "weekly": ("GPU", WEEKLY),
    "monthly": ("GPU", MONTHLY),
    "disk": ("storage", DAILY),
}
# The reports whose newest message stands pinned in the status channel, one of each, as the
# pins are to stand, the top one first (cluster_tools.slack.pin_newest).
PINNED_REPORTS = ("usage", "disk", "weekly", "monthly")
# The administrators' day logs (cluster_tools.slack.DailyLog: one message a day, each entry
# in its thread), by the key their day's message is marked with (one
# form, a name, never a count): its name, then what one entry is and what more are. The
# header is the name and the day (day_log); how many is the body's first line. English:
# the administrators' channel.
DAY_LOGS = {
    "dm-log": ("Notices to people", "notice", "notices"),
    "delete-log": ("Delete log", "delete", "deletes"),
    "data-log": ("Data removal log", "shared entry removed", "shared entries removed"),
    "data-would-log": (
        "Data removal preview",
        "shared entry the cleanup would remove",
        "shared entries the cleanup would remove",
    ),
}
# Each day log's day message as the code wrote it before (its whole text, the day and the
# count in it): cluster_bot.restyle brings it to day_log's look. The two data logs had
# one name ("Data log") until 2026-12-07, and the notices' log was the DMs' ("DM log")
# until 2026-12-13, when a cluster that sends none got the same record.
EARLIER_DAY_LOGS = {
    "dm-log": (
        r"DM log (?P<day>\S+): (?P<count>\d+) sent to people \(each in the thread\)",
        r"DM log (?P<day>\S+): (?P<count>\d+) DMs? sent, each in the thread",
    ),
    "delete-log": (r"Deleted bot messages (?P<day>\S+): (?P<count>\d+) \(each in the thread\)",),
    "data-log": (
        r"Data log (?P<day>\S+): (?P<count>\d+) shared entr(?:y|ies) removed \(each in the thread\)",
    ),
    "data-would-log": (
        r"Data log (?P<day>\S+): (?P<count>\d+) shared entr(?:y|ies) the cleanup would remove "
        r"\(report: nothing removed; each in the thread\)",
    ),
}
DIVIDER = {"type": "divider"}


class Name(str):
    """A column headed by a thing's own name (a mount's path, a QoS), with its figures."""


# Every column of the status messages' tables, the one place each is headed: its header,
# and whether it holds figures.
COLUMNS = {
    "user": ("User", False),
    "account": ("Account", False),
    "project": ("Project", False),
    "place": ("Location", False),
    "server": ("Server", False),
    "mount": ("Mount", False),
    "kind": ("Type", False),
    "folder": ("Folder", False),
    "owner": ("Owner", False),
    "gpu": ("GPU", False),
    "qos": ("QoS", False),
    "top": ("Top users", False),
    "node": ("Node", False),
    "state": ("State", False),
    "since": ("Since", False),
    "by": ("Set by", False),
    "reason": ("Reason", False),
    "util": ("Util", False),
    "used": ("Used", True),
    "size": ("Size", True),
    "full": ("Use%", False),  # a bar and its figure
    "day": ("1 day", True),
    "warn": ("Warn", True),
    "limit": ("Limit", True),
    "unused": ("Unused", True),
    "gpus": ("GPUs", True),
    "jobs": ("Jobs", True),
    "wait": ("Longest wait", True),
    "hours": ("Hours", True),
    "total": ("Total", True),
    "idle": ("Idle", True),
}


def header(columns):
    """The header of COLUMNS: keys of the table above, or a Name as it is."""
    return tuple(str(k) if isinstance(k, Name) else COLUMNS[k][0] for k in columns)


def grid(columns, rows):
    """The table of ROWS under COLUMNS (header()), its figures set right: every table of a
    status message is drawn here."""
    right = {i for i, k in enumerate(columns) if isinstance(k, Name) or COLUMNS[k][1]}
    return table(header(columns), rows, right)


# What a title may not carry: a count with its unit, a number standing alone (an English
# title's count, "New bans: 3"; a number within a name, "gpu8:/scratch", is the name's),
# or anything in parentheses.
_COUNTED = re.compile(r"\d[\d,.]*\s*(?:명|개|대|장|건|시간|일|%|h\b)|(?<![\w./:-])\d[\d,.]*(?![\w./:-])|[()]")


def check_label(label):
    """LABEL when it follows the title rule (module docstring), else ValueError."""
    if _COUNTED.search(str(label)):
        raise ValueError(
            f"title {label!r}: [qualifier] [subject], no count, unit or parentheses (cards.TITLES)"
        )
    return label


def titled(key, place=""):
    """TITLES[KEY], then PLACE when the list is one place's: "Usage by user: node1:/home"."""
    return f"{TITLES[key]}: {place}" if place else TITLES[key]


def mark(state):
    """STATE's mark ("" for none), the one the CLI's rows and the Home tab show."""
    return emoji.mark(state)


def title(name, when=""):
    """The message's header: NAME, a noun (check_label), then WHEN (its date or time) if
    given. The one builder of a header the code titles (a test fails on any other)."""
    return _header(check_label(name), when)


def _header(name, when=""):
    return rich.header(f"{name}  {when}" if when else name)


def announcement(title):
    """The header of a notice the user docs wrote (cluster_bot.notices): its title as
    written there, held to the docs' own checks, not to this module's title rule (a
    notice may name its day: "12월 9일 점검")."""
    return rich.header(title)


def status_title(report):
    """The title of REPORT's status message (a key of STATUS_MESSAGES): its period's word,
    what it is the status of, then STATUS ("Weekly GPU usage")."""
    resource, period = STATUS_MESSAGES[report]
    return " ".join(w for w in (period, resource, STATUS) if w)


def status_titles(report):
    """(today's title, *each earlier one) of REPORT's status message: what finds a message
    by its title finds it under either (cluster_bot.restyle rewrites the earlier ones)."""
    return (status_title(report), *earlier_titles.STATUS.get(report, ()))


def in_status(draw):
    """DRAW, a renderer of the status channel's messages, saying every word it shares with
    other places (cluster_tools.i18n: a duration, a level) in that channel's language."""
    return i18n.language(LANGUAGE["status"])(draw)


def status(report, when=""):
    """The header of REPORT's status message: emoji.REPORT, its title, then WHEN (its date,
    time or period) if given. A status message is titled here alone."""
    return _header(f"{emoji.REPORT} {check_label(status_title(report))}", when)


def counted(n, one, many):
    """How many, as the first line of a body under a title (a title is
    a name; its count goes below it): "1 address", "3 addresses"."""
    return f"{n} {one if n == 1 else many}"


def day_log(key, day, count, more=()):
    """(text, blocks) of the day message of the day log KEY (DAY_LOGS) for DAY with COUNT
    entries: its name and day as the header, how many as the first line ("3 notices,
    each in the thread"), then the blocks MORE; the fallback the first two, "Notices to
    people 2026-12-13: 3 notices, ..."."""
    name, one, many = DAY_LOGS[key]
    line = f"{counted(count, one, many)}, each in the thread"
    return f"{name} {day}: {line}", [title(name, day), *rich.blocks(line), *more]


# How many people by_person() names: the rest are in the thread.
PEOPLE_SHOWN = 20


def by_person(entries):
    """The part of the notices' day message that says who keeps coming up: of ENTRIES [(login, kind)], a row per person, the most notices first, with
    how many of each kind; [] for none."""
    people = {}

    def most(item):
        return -item[1], item[0]

    for login, kind in entries:
        people.setdefault(login, Counter())[kind] += 1
    rows = [
        (login, sum(kinds.values()), ", ".join(f"{k} {n}" for k, n in sorted(kinds.items(), key=most)))
        for login, kinds in sorted(people.items(), key=lambda p: (-sum(p[1].values()), p[0]))
    ]
    if not rows:
        return []
    more = len(rows) - PEOPLE_SHOWN
    return part(
        "By person",
        table(("Person", "Notices", "About"), rows[:PEOPLE_SHOWN]),
        f"{counted(more, 'person', 'people')} more in the thread" if more > 0 else "",
    )


def part(label, *pieces):
    """One part of a message: a divider above it (cluster_tools.rich.dividers keeps it only
    between two parts, so none right under the title), LABEL in bold, then PIECES (Markdown:
    plain text, or a sub()), a blank line between each, so a reader sees where a part
    begins and where each group within it does (one section ran into the
    next). A label is a section's name and carries no mark; a state shows on the rows and
    values that have it."""
    check_label(label)
    body = "\n\n".join(p for p in pieces if p)
    return [DIVIDER, *rich.blocks(f"**{label}**\n{body}" if body else f"**{label}**")]


def sub(label, body):
    """A group within a part: LABEL in bold, BODY below it (a part keeps a blank line
    before it)."""
    check_label(label)
    return f"**{label}**\n{body}" if body else f"**{label}**"


def facts(pairs):
    """A section of PAIRS [(label, value, state)] side by side, each label bold above its
    value (STATE's mark before the value; state "" for none)."""
    if len(pairs) > MAX_FACTS:
        raise ValueError(f"{len(pairs)} facts: a section holds at most {MAX_FACTS}")
    for label, _, _ in pairs:
        check_label(label)
    return rich.fields(*(f"**{label}**\n{mark(state)}{value}" for label, value, state in pairs))


def top():
    """How many people a status message's top list names: the site's count (cluster.json
    status_top), else TOP."""
    n = site.info().get("status_top")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else TOP


# The word each severity of an alert is said as, after its mark (emoji.ALERT): an alert's
# message (roles/alertmanager files/slack.tmpl, which states them too), the list of open ones
# and call().
SEVERITY = {"critical": "Critical", "warning": "Warning", "info": "Notice"}


def call(severity, what, when="", effect="", now="", todo=""):
    """(text, blocks) of what a program tells the administrators itself, read from the top as
    an alert's message is (roles/alertmanager files/slack.tmpl): the state and WHAT is wrong,
    in plain words, as the title; WHEN; its EFFECT on people; the facts NOW; what TO DO, the
    one part that names a command. Each but WHAT is Markdown, left out where empty."""
    title = f"{emoji.ALERT[severity]} {SEVERITY[severity]}: {what}"
    said = [when, *(f"**{lead}:** {said}" for lead, said in
                     (("Effect", effect), ("Now", now), ("To do", todo)) if said)]  # fmt: skip
    body = "\n".join(line for line in said if line)
    return "\n".join(filter(None, (title, rich.plain(body)))), [rich.header(title), *rich.blocks(body)]


def missing(lines):
    """The part of a status message naming what it lacks, LINES (Markdown) a bullet each, []
    for none: figures left out are said where the figures are, never in small print."""
    return part(TITLES["missing"], "\n".join(f"- {line}" for line in lines)) if lines else []


def dashboard(url):
    """The last line of a status message: the page with the same figures, [] without one. The
    word is the one an alert's message links its page by."""
    return [note(f"<{url}|Dashboard>")] if url else []


def note(text):
    """Small print under a part: what a figure means, where it comes from."""
    return rich.context(text)


def notice(rule_id, text):
    """(text, blocks) of a DM about RULE_ID: the rule's title as the header (the glossary's
    word, rules.RULES), then TEXT, its facts. A message states facts and names no command
    or page to look at (the line every DM ended with, "내 현황: `usage`",
    was read by no one; the Home tab and the docs' page of the rule show where a person
    stands). A header takes plain text only (Slack), so the title is no link. TEXT stays
    the notification's fallback and the notices' log's line."""
    return text, [title(rules.BY_ID[rule_id].title), *rich.blocks(text)]


def notices(parts):
    """(text, blocks) of one DM of several notices PARTS [(rule_id, text)], in order (one DM per person per run): each rule's title once, then its texts; one
    part is notice()'s."""
    if len(parts) == 1:
        return notice(*parts[0])
    by_rule = {}
    for rule_id, text in parts:
        by_rule.setdefault(rule_id, []).append(text)
    blocks = []
    for rule_id, texts in by_rule.items():
        blocks += [title(rules.BY_ID[rule_id].title), *rich.blocks("\n".join(texts))]
    return "\n".join(text for _, text in parts), blocks
