"""unanswered: what people sent the bot in Slack that it did not answer as asked, counted
for the administrators (ClusterBotRequestUnanswered, roles/prometheus rules
cluster-bot.yml).

The Slack app's settings (its slash command, forms, events, scopes) are Slack's copy of
the manifest the deploy writes, changed only when the owner imports it; a message sent
before a deploy keeps the buttons and forms of its time. Where they and the bot differ,
Slack still sends the request: unanswered, it was only a line in the journal (Bolt's
"Unhandled request"), and /cluster went unanswered for two days after the command became
the cluster's name (2026-12-15).

    describe(body)                       (kind, name) of a request Slack sent
    record(path, body, problem)          counts it in the textfile PATH, says it

PROBLEMS are what is counted: unhandled (no handler takes it), failed (its handler
raised), renamed (the slash command under another name than the bot's: answered, but the
app's manifest was not imported since the name changed)."""

import sys

from cluster_tools.files import count_in_textfile
from cluster_tools.prom import key

METRIC = "cluster_bot_requests_unanswered_total"
PROBLEMS = ("unhandled", "failed", "renamed")
# A label value from Slack, bounded: names are the app's own and its messages', never text
# a person typed.
NAME_MAX = 64


def describe(body):
    """(kind, name) of the request BODY (Slack's payload): a command by its name, an
    action by its action ID, a form or shortcut by its callback ID, an event by its type."""
    body = body or {}
    if body.get("command"):
        return "command", body["command"]
    kind = body.get("type") or ""
    if kind == "block_actions":
        actions = body.get("actions") or [{}]
        return "action", actions[0].get("action_id") or ""
    if kind in ("view_submission", "view_closed"):
        return "view", (body.get("view") or {}).get("callback_id") or ""
    if kind in ("shortcut", "message_action"):
        return "shortcut", body.get("callback_id") or ""
    if kind == "block_suggestion":
        return "options", body.get("action_id") or ""
    if kind == "event_callback":
        return "event", (body.get("event") or {}).get("type") or ""
    return "other", kind


def record(path, body, problem):
    """Count the request BODY under PROBLEM in the textfile PATH (none: not counted) and
    say it on stderr, one line. Never raises: the request it is about was already lost."""
    if problem not in PROBLEMS:
        raise ValueError(f"not a problem: {problem!r}")
    kind, name = describe(body)
    name = name[:NAME_MAX]
    print(f"cluster-bot: {problem} {kind} {name!r}", file=sys.stderr)
    if not path:
        return
    try:
        count_in_textfile(path, add={key(METRIC, kind=kind, name=name, problem=problem): 1})
    except OSError as e:
        print(f"cluster-bot: {problem} {kind} {name!r} not counted: {e}", file=sys.stderr)
