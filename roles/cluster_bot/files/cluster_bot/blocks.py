"""Block Kit pieces every feature shares: buttons, form fields, and the message for a
held request (cluster_bot.requests), approved or denied with request.approve and
request.deny whatever the feature: in Korean to the people it is held for (a project's
owners, by DM), in English in the administrators' channel (held_admin, decided_admin)."""

from cluster_tools import cards, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import escape


def button(text, action, value, style=None, confirm=None):
    b = {
        "type": "button",
        "text": {"type": "plain_text", "text": text},
        "action_id": action,
        "value": str(value),
    }
    if style:
        b["style"] = style
    if confirm:
        b["confirm"] = confirm
    return b


def field(block_id, label, element, optional=False):
    """A form field. Its value is read back as state.values[BLOCK_ID]["v"]."""
    return {"type": "input", "block_id": block_id, "optional": optional,
            "label": {"type": "plain_text", "text": label}, "element": {**element, "action_id": "v"}}  # fmt: skip


def said(text):
    """A form that only says TEXT: the answer to what was sent with it."""
    return {
        "type": "modal",
        "title": {"type": "plain_text", "text": "신청 결과"},
        "close": {"type": "plain_text", "text": "닫기"},
        "blocks": [rich.section(text)],
    }


def held(user_mention, text, key):
    """The message to a person a request is held for (a project's owner, by DM)."""
    return [
        rich.section(f"{user_mention}: {text}"),
        {"type": "actions", "elements": [
            button("승인", "request.approve", key, style="primary"),
            button("거절", "request.deny", key, style="danger"),
        ]},
    ]  # fmt: skip


# The headline of a request held for the administrators.
APPROVAL = "Approval needed"


def held_admin(who, what, key):
    """(text, blocks) of a request held for the administrators, in their channel: WHO
    asked (a login, as text), WHAT (the feature's describe_en); both escaped by the caller
    (cluster_tools.slack.escape)."""
    text = f"{APPROVAL}: {what} (asked by {who})"
    return text, [
        cards.title(APPROVAL),
        rich.section(f"{what}\nAsked by {who}"),
        {"type": "actions", "elements": [
            button("Approve", "request.approve", key, style="primary"),
            button("Deny", "request.deny", key, style="danger"),
        ]},
    ]  # fmt: skip


def decided_admin(outcome, approved, by):
    """The administrators' line on a held request once decided: approved or denied BY (a
    login, as text) and how it went (OUTCOME, cluster_bot.requests); for a request decided
    already, the answer to the late click."""
    if not outcome.request:
        return outcome.data.get("objection") or "Already decided."
    if not approved:
        return f"Denied by {escape(by)}."
    error = outcome.data.get("error")  # what the system acted on answered
    return f"Approved by {escape(by)}. " + (
        f"Failed: {escape(error)}" if error else outcome.data.get("next", "Done.")
    )


def decided(message, line, *more):
    """(text, blocks, MORE below) of a held MESSAGE (Slack's, as the button's payload carries it) once
    decided: all it said, as it said it, its buttons gone, and LINE below (an edit never takes a record away)."""
    kept = [b for b in message.get("blocks") or [] if b.get("type") != "actions"]
    return f"{message.get('text', '')}\n{line}", kept + [rich.section(line), *more]
