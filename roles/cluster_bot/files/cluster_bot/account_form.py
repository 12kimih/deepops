"""An account request as a small fixed form: what the bot shows for approval and what the
provisioning machine applies (scripts/deepops/account_requests.py) are the same record,
checked by the same rules on both sides.

    form = make("join", login=..., name=..., member=..., key=..., slack=...)
    form = make("leave", login=..., ends="2027-02-28")
    form = make("remove", login=...)            leave now, every file goes after the hold
    digest(form)                                what an approval is bound to

A form holds no command and no free text but the person's name. make() refuses every key it
does not know and every value of another shape, so nothing a request says reaches a shell, a
roster key or a path unread. The digest is of the whole form: an approval names it, and a
form changed after its approval no longer has it.

Whether the login exists, who may approve and which kinds of member a cluster has are not
the form's to say: the roster's own editors judge that where it is applied.
"""

import datetime
import hashlib
import json
import re

from . import sshkeys

# What each kind of request holds: {field: needed}.
FIELDS = {
    "join": {"login": True, "name": True, "member": False, "account": False, "key": True, "slack": False},
    "leave": {"login": True, "ends": True},
    "remove": {"login": True},
}
# A login's shape at most; the roster has the full rule (plugins/filter/logins.py).
LOGIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,31}")
# A kind of member or an account: a word of the site's own config.
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SLACK = re.compile(r"[UW][A-Z0-9]{2,20}")
NAME_LONGEST = 80


class Invalid(ValueError):
    """Not a request of this form; str() says which field and why."""


def _login(value):
    if not LOGIN.fullmatch(value):
        raise Invalid("login: letters, digits, '.', '_' and '-', 32 at most")
    return value


def _name(value):
    value = " ".join(value.split())
    if not value or len(value) > NAME_LONGEST or not value.isprintable():
        raise Invalid(f"name: one line of 1 to {NAME_LONGEST} characters")
    if ":" in value or "," in value:  # passwd(5) and its GECOS fields end there
        raise Invalid("name: no ':' and no ','")
    return value


def _word(value):
    if not WORD.fullmatch(value):
        raise Invalid("a word of letters, digits, '.', '_' and '-'")
    return value


def _slack(value):
    if not SLACK.fullmatch(value):
        raise Invalid("slack: a member ID (U...)")
    return value


def _key(value):
    """The key as one line of its kind, its blob and a comment without control characters:
    no options before it, so it opens a login and nothing else."""
    try:
        key = sshkeys.parse(value)
    except sshkeys.Invalid as e:
        raise Invalid(f"key: {e}") from None
    if not key.comment.isprintable():
        raise Invalid("key: its comment holds characters that do not print")
    return key.line()


def _ends(value):
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        raise Invalid("ends: a day, YYYY-MM-DD") from None
    return day.isoformat()


CHECKS = {"login": _login, "name": _name, "member": _word, "account": _word, "key": _key,
          "slack": _slack, "ends": _ends}  # fmt: skip


def make(kind, **fields):
    """The form of KIND with FIELDS (an empty or None one is left out), or Invalid."""
    if kind not in FIELDS:
        raise Invalid(f"kind: one of {', '.join(FIELDS)}")
    wanted = FIELDS[kind]
    given = {k: v for k, v in fields.items() if v not in (None, "")}
    if unknown := sorted(set(given) - set(wanted)):
        raise Invalid(f"{kind} has no {', '.join(unknown)}")
    if missing := [k for k, needed in wanted.items() if needed and k not in given]:
        raise Invalid(f"{kind} needs {', '.join(missing)}")
    if odd := sorted(k for k, v in given.items() if not isinstance(v, str)):
        raise Invalid(f"{', '.join(odd)}: text")
    return {"kind": kind, **{k: CHECKS[k](given[k]) for k in wanted if k in given}}


def read(form):
    """FORM (a record from elsewhere) if it is exactly what make() gives for it, or Invalid."""
    if not isinstance(form, dict):
        raise Invalid("a request is an object")
    kind = form.get("kind")
    made = make(kind if isinstance(kind, str) else "", **{str(k): v for k, v in form.items() if k != "kind"})
    if made != form:
        raise Invalid("not in the form's own spelling")
    return made


def digest(form):
    """The SHA-256 of FORM, whatever the order of its keys."""
    text = json.dumps(form, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
