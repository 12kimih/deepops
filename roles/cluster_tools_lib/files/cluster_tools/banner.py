"""The login banner: a title, the commands people should know about, and where to find
things, drawn in the shared palette.

text() returns the banner as printed; script() an update-motd.d fragment that prints it
(the Debian family runs those at each login), and pam_motd prints text() itself from
/etc/motd.d (the RHEL family). The banner is drawn once, at deploy time, so a login only
prints text; the colours come from cluster_tools.render, the one palette every command
uses. In the fragment the text sits in a quoted here-document: a title or description
holding $ or a backquote is printed as written, never run by the login shell.

main() reads the banner settings as JSON on stdin (and "form": "script", the default, or
"text") and writes the banner in that form to stdout, for the cluster_tools role. Python
3.9 or newer, standard library only.
"""

import importlib
import json
import sys

from . import render

# Banner parts -> semantic roles of the shared palette.
_ROLES = {"title": "acc", "name": "part", "link": "info", "text": "sub", "rule": "rule"}


def described(entry):
    """{name, text} for a banner row: a cluster command by its name alone (sq) says what
    its own definition says (cluster_tools.<name, - as _>.COMMAND.summary), so the banner
    never restates it; any other row is {name, text} as given."""
    if isinstance(entry, dict):
        return entry
    command = importlib.import_module(f"{__package__}.{entry.replace('-', '_')}").COMMAND
    return {"name": entry, "text": command.summary}


def text(title, commands=(), links=(), flavour=render.DEFAULT_FLAVOUR, color=True):
    """The banner for TITLE, COMMANDS and LINKS, as printed: a list of rows, each {name,
    text} or the name of a cluster command (described())."""
    commands = [described(c) for c in commands]
    links = [described(c) for c in links]
    name = render.flavour_name(flavour)
    if not name:
        raise ValueError(f"unknown flavour {flavour!r}; choose one of {', '.join(render.FLAVOURS)}")
    t = render.Theme(name, color=color, depth=24, ascii=False)
    # Each text is one printed line. A newline would let a line read BANNER, ending the
    # here-document so the rest ran as shell; other control characters garble the screen.
    for where, value in [("title", title)] + [
        (r.get("name", "?"), r[k]) for r in [*commands, *links] for k in ("name", "text")
    ]:
        if not str(value).isprintable():
            raise ValueError(
                f"banner {where}: {value!r} holds a control character (a newline?); keep it to one line"
            )

    def paint(part, text):
        return t.paint(t.c[_ROLES[part]] + (t.bold if part == "title" else ""), text)

    rows = [*commands, *links]
    w = max((render.width(r["name"]) for r in rows), default=0)
    # The rule spans exactly the widest row: 3 spaces, the name, 2 spaces, the text,
    # less the rule's own 2-space indent.
    width = 3 + w + max((render.width(r["text"]) for r in rows), default=0)
    rule = "  " + paint("rule", t.g["rule"] * width)

    lines = ["", f"  {paint('title', t.g['sec'] + title)}", rule]
    lines += [f"   {paint('name', render.pad(c['name'], w))}  {paint('text', c['text'])}" for c in commands]
    if links:
        lines.append(rule)
        lines += [f"   {paint('link', render.pad(c['name'], w))}  {paint('text', c['text'])}" for c in links]
    # A blank line above and below: what the login prints next ("Last login", the prompt)
    # stands apart, whichever form prints the banner.
    return "\n".join(lines) + "\n\n"


def script(title, commands=(), links=(), flavour=render.DEFAULT_FLAVOUR, color=True):
    """The update-motd.d fragment that prints text()."""
    # Every line is empty or indented and none holds a newline, so none can read BANNER.
    # The here-document holds text() to the byte: both forms print the same.
    return (
        "#!/bin/sh\n"
        "# Printed once per login by update-motd; drawn at deploy time by roles/cluster_tools.\n"
        f"cat <<'BANNER'\n{text(title, commands, links, flavour, color)}BANNER\n"
    )


FORMS = {"script": script, "text": text}


def main():
    settings = json.load(sys.stdin)
    sys.stdout.write(FORMS[settings.pop("form", "script")](**settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
