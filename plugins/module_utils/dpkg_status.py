"""dpkg-query's ${db:Status-Abbrev}, read one way (plugins/filter/dpkg.py for Ansible,
the in-tree modules and scripts directly).

The field is three characters (dpkg-query(1): "the abbreviated package status (as three
characters), such as "ii " or "iHR""): the wanted state (u, i, h, r, p), the package
state (n not installed, c config-files, H half-installed, U unpacked, F half-configured,
W triggers-awaited, t triggers-pending, i installed) and the error flag (a space, or R).
In a line that starts with it, '${db:Status-Abbrev} ${binary:Package} ${Version}', the
next field follows one more space ("ii  apache2 2.4.58-1ubuntu8"), so the status is the
line's first three characters, never its first word or a pattern of fixed spacing.
Standard library only.
"""

KNOWN = "known"  # anything but not-installed: installed, or files of it left (rc)
INSTALLED = "installed"
CONFIG_FILES = "config-files"  # removed, its configuration kept


def parse(line):
    """{want, state, error, fields} of one line, or None for a line too short to hold
    the status. FIELDS are the words after it (the package, its version: whatever the
    format named next)."""
    line = line.rstrip("\n")
    if len(line) < 3:
        return None
    return {"want": line[0], "state": line[1], "error": line[2], "fields": line[3:].split()}


def entries(text):
    """parse() of each line of TEXT (a string or a list of lines), short lines left out."""
    lines = text.splitlines() if isinstance(text, str) else text
    return [e for e in map(parse, lines) if e is not None]


def has(entry, which):
    state = entry["state"]
    if which == KNOWN:
        return state != "n"
    if which == INSTALLED:
        return state == "i"
    if which == CONFIG_FILES:
        return state == "c"
    raise ValueError(f"unknown package state {which!r}: one of {KNOWN}, {INSTALLED}, {CONFIG_FILES}")


def packages(text, which):
    """The first field (the package) of each line in state WHICH, in order, once each."""
    found = []
    for entry in entries(text):
        if has(entry, which) and entry["fields"] and entry["fields"][0] not in found:
            found.append(entry["fields"][0])
    return found
