"""The login banner: a title, the commands people should know about, and where to find
things, drawn in the shared palette.

text() returns the banner for a terminal of so many columns; script() a file of the login
shell (/etc/profile.d) that prints the one that fits: no other part of a login knows how wide
the terminal is (pam_motd runs before it has one). The banner is drawn at deploy time, at each
of the widths it differs in, so a login only prints text; the colours come from
cluster_tools.render, the one palette every command uses. In the file each text sits in a quoted
here-document: a title or description holding $ or a backquote is printed as written, never run
by the login shell.

A row's text that would run past the width continues on the next line, under the text column, its
lines balanced. A link is never broken (cluster_tools.render.wrap): one longer than the room runs
past.

main() reads the banner settings as JSON on stdin (SETTINGS, SETTINGS_OPTIONAL), checked as every
config is, and writes the file to stdout as a JSON string, for the cluster_tools role: Ansible
strips the trailing newlines of a command's output. Python 3.9 or newer, standard library only.
"""

import importlib
import json
import sys

from . import config, render
from .cli import run_main

SETTINGS = {"title": str}
SETTINGS_OPTIONAL = {"commands": list, "links": list, "flavour": str, "color": bool}
COLUMNS = 80  # the width a terminal opens at: a login that cannot tell its own
NARROW, STEP = 40, 10  # the narrowest terminal drawn for, and how far apart the widths are
# Banner parts -> semantic roles of the shared palette.
_ROLES = {"title": "acc", "name": "part", "link": "info", "text": "sub", "rule": "rule"}


def described(entry):
    """{name, text} for a banner row: a cluster command by its name alone (sq) says what
    its own definition says (cluster_tools.<name, - as _>.COMMAND.summary), so the banner
    never restates it; any other row is {name, text} as given."""
    if isinstance(entry, dict):
        if not (isinstance(entry.get("name"), str) and isinstance(entry.get("text"), str)):
            raise ValueError(f"banner row {entry!r}: it has a name and a text")
        return entry
    try:
        command = importlib.import_module(f"{__package__}.{entry.replace('-', '_')}").COMMAND
    except (ImportError, AttributeError):  # no such module, none with a command, no name at all
        raise ValueError(f"banner: no command {entry!r}") from None
    return {"name": entry, "text": command.summary}


def text(title, commands=(), links=(), flavour=render.DEFAULT_FLAVOUR, color=True, columns=COLUMNS):
    """The banner for TITLE, COMMANDS and LINKS, as printed in COLUMNS columns: a list of rows,
    each {name, text} or the name of a cluster command (described())."""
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
    # A row is 3 spaces, the name, 2 spaces, the text; the text wraps at COLUMNS.
    room = max(columns - 5 - w, 20)
    texts = {id(r): render.balanced(r["text"], room) for r in rows}
    # The rule spans exactly the widest row, less its own 2-space indent, and no more than the
    # width a link may run past.
    width = 3 + w + max((render.width(line) for r in rows for line in texts[id(r)]), default=0)
    width = min(width, columns - 2)
    rule = "  " + paint("rule", t.g["rule"] * width)

    def row(part, r):
        first, *rest = texts[id(r)]
        out = [f"   {paint(part, render.pad(r['name'], w))}  {paint('text', first)}"]
        return out + [f"   {' ' * w}  {paint('text', line)}" for line in rest]

    lines = ["", f"  {paint('title', t.g['sec'] + title)}", rule]
    lines += [line for c in commands for line in row("name", c)]
    if links:
        lines.append(rule)
        lines += [line for c in links for line in row("link", c)]
    # A blank line above and below: what the login prints before it and next stands apart.
    return "\n".join(lines) + "\n\n"


def drawn(title, commands=(), links=(), flavour=render.DEFAULT_FLAVOUR, color=True):
    """[(columns, text())], the widest first: the banner at each width of STEP it differs in, from
    the one all its rows stand on one line at down to NARROW."""
    commands, links = [described(c) for c in commands], [described(c) for c in links]
    rows = [*commands, *links]
    names = max((render.width(str(r["name"])) for r in rows), default=0)
    widest = 5 + names + max((render.width(str(r["text"])) for r in rows), default=0)
    out = []
    for columns in [*range(NARROW, max(widest, NARROW), STEP), max(widest, NARROW)]:
        banner = text(title, commands, links, flavour, color, columns)
        if not out or banner != out[-1][1]:
            out.append((columns, banner))
    return out[::-1]


def script(title, commands=(), links=(), flavour=render.DEFAULT_FLAVOUR, color=True):
    """The login shell's file that prints the banner of the terminal's width, once per login: in an
    interactive shell on the terminal SSH opened alone, so neither in a command over ssh, scp or
    rsync (a byte before their output breaks them) nor in a pane or a shell started from it, and
    not for who asked for quiet logins (~/.hushlogin)."""
    # Every line is empty or indented and none holds a newline, so none can read BANNER.
    banners = drawn(title, commands, links, flavour, color)
    shown = "".join(
        f"{'if' if i == 0 else 'elif'} [ \"$1\" -ge {columns} ]; then\ncat <<'BANNER'\n{banner}BANNER\n"
        for i, (columns, banner) in enumerate(banners[:-1])
    )
    last = f"cat <<'BANNER'\n{banners[-1][1]}BANNER\n"
    body = f"{shown}else\n{last}fi\n" if shown else last
    return (
        "# The login banner, drawn at deploy time by roles/cluster_tools for each width of terminal.\n"
        "_cluster_banner() {\n"
        f"{body}"
        "}\n"
        'if [ "${-#*i}" != "$-" ] && [ -z "${CLUSTER_BANNER_SHOWN-}" ] && [ -t 1 ] && [ -n "${SSH_TTY-}" ] \\\n'
        '    && [ "$(tty)" = "$SSH_TTY" ] && [ ! -e "$HOME/.hushlogin" ]; then\n'
        "    CLUSTER_BANNER_SHOWN=1\n"
        "    export CLUSTER_BANNER_SHOWN\n"
        "    _cluster_columns=$(stty size 2>/dev/null)\n"
        "    _cluster_columns=${_cluster_columns#* }\n"
        f'    [ "$_cluster_columns" -gt 0 ] 2>/dev/null || _cluster_columns={COLUMNS}\n'
        '    _cluster_banner "$_cluster_columns"\n'
        "    unset _cluster_columns\n"
        "fi\n"
        "unset -f _cluster_banner\n"
    )


def main():
    def body():
        settings = config.require("-", SETTINGS, SETTINGS_OPTIONAL)
        settings.pop("_comment", None)
        try:
            written = script(**settings)
        except ValueError as e:
            raise config.ConfigError(str(e)) from None
        json.dump(written, sys.stdout)

    return run_main("banner", body)


if __name__ == "__main__":
    sys.exit(main())
