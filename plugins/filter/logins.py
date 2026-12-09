"""A login name: the one rule, for the people roster (people.py), the local accounts
(accounts.py) and the tools that take a login (cluster_tools, the bot).

    {{ name | login_problem }}     why NAME cannot be a login, or "" when it can

A cluster moving onto deepops keeps its people's logins: renaming an account breaks its
home, its files' owners, its SSH keys, its Slurm history and its person's habits. So the
rule takes every name the supported platforms' useradd creates and refuses only what
breaks something, saying what (docs/deepops/accounts.md, "Login names"):

- Letters of either case, digits, ".", "_" and "-": POSIX's portable filename character
  set, from which a portable user name is composed (POSIX.1-2024 3.409 User Name, 3.265).
  It is what useradd takes on every platform deepops supports: shadow-utils on Rocky
  Linux 9 (4.9 with Red Hat's goodname patch) and 10, and on Ubuntu 26.04 (4.17),
  `[a-zA-Z0-9_.][a-zA-Z0-9_.-]*$?`; Ubuntu 24.04's (4.13, Debian's relaxed-names patch)
  takes more. The trailing "$" those allow marks a Samba machine account, not a person.
- Not "-" first: POSIX; useradd refuses it, and every command would read it as an option.
- Not all digits: useradd and systemd refuse it, as a UID would be read instead. Nor any
  other name a program reads as a number before it looks the name up: digits joined by
  "_" (1_000), which Python's int() reads, as Ansible's user and file modules do with an
  owner or a group (module_utils/basic.py set_owner_if_different, user.py group_info),
  and C's numbers 0x1f and 0b101, which quota-tools' setquota reads with strtoul(name,
  0) (common.c user2uid): the limit would be set on that UID.
- Not "." first: its home would be hidden (systemd's USER_NAMES calls it problematic),
  and a tool keeping a file per login takes a dot file for its own (ssh_rate).
- At most 32 characters: utmp's ut_user (UT_NAMESIZE, what `who` and `last` record), and
  useradd on Rocky Linux 9 (USER_NAME_MAX_LENGTH); adduser on Ubuntu refuses more too.
- Two logins equal but for case cannot both exist (same_but_case): Slurm's accounting
  stores user names in lower case unless told otherwise (sacctmgr(1) "user"), and the
  directory's uid matches without case (RFC 4519 2.39, caseIgnoreMatch), so the second
  would be the first person there.

Dots and upper case stay: deepops quotes and escapes a login wherever it is code (a
shell word, a regular expression, a Lua pattern, a YAML key; tests/logins). A YAML key
that YAML would read as something else (no, on, 1e3, 2024-01-01) is written
quoted; the roster check says so when it was not.

Shipped beside people.py to the bot and in the cluster_tools package (roles/
cluster_tools_lib), so it imports nothing but the standard library.
"""

import re

MAX_LENGTH = 32
CHARACTERS = re.compile(r"[A-Za-z0-9._-]+")
# What strtoul(name, &end, 0) reads whole besides digits: hexadecimal, and binary (C23,
# glibc 2.38 and later).
C_NUMBER = re.compile(r"0[xX][0-9a-fA-F]+|0[bB][01]+")
# The whole rule as one expression, for a tool that only matches (fullmatch): not a
# number (digits, alone or joined by "_", 0x1f, 0b101), not "." or "-" first, 32 at most.
LOGIN = re.compile(r"(?!(?:\d+(?:_\d+)*|0[xX][0-9a-fA-F]+|0[bB][01]+)$)[A-Za-z0-9_][A-Za-z0-9._-]{0,31}")


def problem(name):
    """Why NAME cannot be a login, or "" when it can."""
    if not isinstance(name, str):
        kind = {bool: "true or false", int: "a number", float: "a number"}.get(type(name))
        kind = kind or ("nothing" if name is None else f"a {type(name).__name__}")
        return f"YAML read it as {kind} ({name!r}), not a name: write the login in quotes"
    if not name:
        return "empty"
    if len(name.encode()) > MAX_LENGTH:
        return f"longer than {MAX_LENGTH} characters (utmp records no more, useradd refuses it)"
    if not CHARACTERS.fullmatch(name):
        return "only letters, digits, '.', '_' and '-' (POSIX's portable user name; useradd refuses others)"
    if name.startswith("-"):
        return "starts with '-' (POSIX; every command would read it as an option)"
    if name.startswith("."):
        return "starts with '.' (its home would be hidden, and tools take a dot file for their own)"
    if name.isdigit():
        return "all digits (it would be read as a UID; useradd refuses it)"
    if _number(name):
        return "a number (1_000, 0x1f): Ansible's modules and setquota would take it for a UID or GID"
    return ""


def _number(name):
    """Whether a program reads NAME as a number before it looks the name up: Python's
    int() (Ansible's modules), or C's strtoul with base 0 (setquota)."""
    if C_NUMBER.fullmatch(name):
        return True
    try:
        int(name)
    except ValueError:
        return False
    return True


def valid(name):
    """Whether NAME can be a login."""
    return not problem(name)


def fold(name):
    """NAME as Slurm's accounting and the directory compare it: without case."""
    return name.lower()


def same_but_case(names):
    """[(first, other)] for each name of NAMES equal to an earlier one but for case."""
    seen, out = {}, []
    for name in names:
        if not isinstance(name, str):
            continue
        first = seen.setdefault(fold(name), name)
        if first != name:
            out.append((first, name))
    return out


def login_problem(name):
    return problem(name)


class FilterModule:
    def filters(self):
        return {"login_problem": login_problem}
