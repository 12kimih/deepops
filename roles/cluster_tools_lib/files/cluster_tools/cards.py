"""cards: the one look of every message the cluster posts in Slack, the reports' and the
bot's alike, so a disk report, the hourly GPU status, a rule's DM and the bot's Home tab
read the same way (owner, 2026-11-27: "structured, eye-catching, easy to read").

    title(name, when, report)  -> a header block: the message's noun and its time (REPORT:
                                  a usage report, emoji.REPORT first)
    part(label, *pieces)       -> a divider, then a short bold label and its pieces, a blank
                                  line between them (a sub() each, or plain Markdown)
    sub(label, body)           -> one piece of a part: its own bold label and body
    facts(pairs)               -> a section of up to ten (label, value, state) side by side
    ranked(rows, n)            -> the first N of ROWS [(name, figure)], a bullet each: a
                                  status message's top list, titled TOP_TITLE
    note(text)                 -> small print: an explanation, never a list or a step
    step(text)                 -> the "what you can do" line, last; its command from cluster_tools.rules
    notice(rule_id, text)      -> (text, blocks) of a DM about a rule, titled with the rule's name

Every text goes through cluster_tools.rich; a state is one of cluster_tools.rules.STATES
and shows its mark from cluster_tools.emoji, the one place every emoji is chosen, as the
usage command's rows and the Home tab show it.
Python 3.9 or newer, standard library only.
"""

from . import emoji, rich, rules
from .slack import escape

MAX_FACTS = 10  # fields of one section (Slack)
# The people a status message's top list names (ranked()), in each of the status
# channel's messages alike (owner 2026-12-02: every status message shows its top people).
TOP = 5
# That list's one title, in every status message (owner 2026-12-03): the list names
# people (dashboards' and sreport's "Top users"); the message's own title says what is
# measured (disk, GPU) and each figure carries its unit (9.5T, 260시간).
TOP_TITLE = "상위 사용자"
DIVIDER = {"type": "divider"}


def mark(state):
    """STATE's mark ("" for none), the one the CLI's rows and the Home tab show."""
    return emoji.mark(state)


def title(name, when="", report=False):
    """The message's header: NAME, a noun, then WHEN (its date or time) if given; a usage
    REPORT's (the GPU and disk reports) with emoji.REPORT first."""
    text = f"{name}  {when}" if when else name
    return rich.header(f"{emoji.REPORT} {text}" if report else text)


def part(label, *pieces):
    """One part of a message: a divider above it, LABEL in bold, then PIECES (Markdown:
    plain text, or a sub()), a blank line between each, so a reader sees where a part
    begins and where each group within it does (owner 2026-11-30: one section ran into the
    next). A label is a section's name and carries no mark; a state shows on the rows and
    values that have it."""
    body = "\n\n".join(p for p in pieces if p)
    return [DIVIDER, *rich.blocks(f"**{label}**\n{body}" if body else f"**{label}**")]


def sub(label, body):
    """A group within a part: LABEL in bold, BODY below it (a part keeps a blank line
    before it)."""
    return f"**{label}**\n{body}" if body else f"**{label}**"


def facts(pairs):
    """A section of PAIRS [(label, value, state)] side by side, each label bold above its
    value (STATE's mark before the value; state "" for none)."""
    if len(pairs) > MAX_FACTS:
        raise ValueError(f"{len(pairs)} facts: a section holds at most {MAX_FACTS}")
    return rich.fields(*(f"**{label}**\n{mark(state)}{value}" for label, value, state in pairs))


def ranked(rows, n=TOP):
    """The first N of ROWS [(name, figure)], already in order, as bullets "- name: figure",
    the name as text (a record names people, never mentions them: decision 12); "" for
    none. Every status message's top list is this one, under TOP_TITLE."""
    return "\n".join(f"- {escape(name)}: {figure}" for name, figure in list(rows)[:n])


def note(text):
    """Small print under a part: what a figure means, where it comes from."""
    return rich.context(text)


def step(text):
    """The last line: what the reader can do, with the command (a rule's check, from
    cluster_tools.rules, never typed here)."""
    return rich.blocks(text)


def notice(rule_id, text):
    """(text, blocks) of a DM about RULE_ID: the rule's title as the header (the glossary's
    word, rules.RULES), then TEXT, whose last line is its step (every rule DM's text ends
    with the command that shows the person where they stand, on a line of its own). TEXT
    stays the notification's fallback and the DM log's line."""
    body, _, last = text.rpartition("\n")
    if not body:
        raise ValueError(f"a {rule_id} DM ends with its step on a line of its own: {text!r}")
    return text, [title(rules.BY_ID[rule_id].title), *rich.blocks(body), *step(last)]
