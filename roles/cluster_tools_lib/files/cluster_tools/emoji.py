"""emoji: every emoji the cluster shows in Slack, chosen in this one place.

An emoji earns its place where it helps the reader, nowhere else:
- REPORT, before the title of a usage report (the hourly and weekly GPU reports and the
  daily disk report), so the reports stand out in the status channel.
- STATE, before a rule's state or a row that needs a look: an orange circle for a
  warning, a red one for what is at its limit (the circles read best;
  the small diamond and triangle of 2026-11-28 went). A state that needs nothing (ok,
  off, unknown) shows its word alone. Never before a section's name
  (cluster_tools.cards.part), which marks would hide among its rows.
- ALERT, before an alert's title (roles/alertmanager/files/slack.tmpl, which states them
  too: Go cannot import this) and its row in the list of open ones
  (cluster_tools.alert_notices).
Nothing else: no pointer before a step, no icon before a log's title. The tests hold every
emoji the code and its messages show to ALLOWED.
Python 3.9 or newer, standard library only.
"""

REPORT = ":bar_chart:"
STATE = {
    "ok": "",
    "warn": ":large_orange_circle:",
    "act": ":red_circle:",
    "off": "",
    "elsewhere": "",
    "?": "",
}
# An alert's severity marked as the state it means; info, which asks for nothing now, blue,
# so it never reads as a warning; resolved, the white check mark.
ALERT = {
    "critical": STATE["act"],
    "warning": STATE["warn"],
    "info": ":large_blue_circle:",
    "resolved": ":white_check_mark:",
}

ALLOWED = frozenset(e for e in (REPORT, *STATE.values(), *ALERT.values()) if e)


def mark(state):
    """STATE's mark with the space after it, or "" for a state that shows none."""
    return f"{STATE[state]} " if STATE.get(state) else ""
