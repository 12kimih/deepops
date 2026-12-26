"""Who is a person on this host: an account from UID_MIN to UID_MAX of /etc/login.defs
that is none of deepops' service accounts (roles/system_accounts).

The service accounts have fixed numbers that may lie in that range (slurm's 22078):
read by the range alone, a service was a person. 2026-12-15: the reserved-ports table
dropped what slurmctld sent, and no client reached the controller. Their numbers are
in the site facts (cluster_tools.site, service_uids: roles/cluster_tools_lib publishes
roles/system_accounts' system_account_uids where these tools run). Facts that are missing
or damaged are no answer, never "no services": until 2026-12-26 a broken file made every
service a person to the rules that end, stop and remove. service_uids() refuses then, and
a program with more to do than that takes nobody for a person meanwhile (EVERYONE).

A directory's people are in no list: SSSD answers for a name or a number asked, and
leaves them out of the whole passwd list (enumerate = false, its default), so
pwd.getpwall() is the local accounts alone. home_owner() asks by the name a home's path
ends in, and people() joins to the listed accounts the owners of the homes beside theirs.
2026-12-25: a container's owner and the homes to link were looked up in that list, and
no person of the directory was in it.

Python 3.9 or newer, standard library only.
"""

import os
import pwd

from . import shares, site
from .config import ConfigError

LOGIN_DEFS = "/etc/login.defs"
HOME_ROOT = "/home"  # where homes are, with no local account to show it


def _login_defs(name, default, path=LOGIN_DEFS):
    try:
        with open(path) as f:
            for line in f:
                words = line.split()
                if len(words) >= 2 and words[0] == name and words[1].isdigit():
                    return int(words[1])
    except OSError:
        pass
    return default


def uid_min(path=LOGIN_DEFS):
    """The first UID of a person's account, as the system's own tools read it."""
    return _login_defs("UID_MIN", 1000, path)


def uid_max(path=LOGIN_DEFS):
    """The last UID of a person's account (above it: nobody, and what a container maps)."""
    return _login_defs("UID_MAX", 60000, path)


def service_uids(path=None):
    """The UIDs of deepops' service accounts, a frozenset, from the site facts at PATH
    (default cluster_tools.site's); a ConfigError where they do not say."""
    found = site.fact("service_uids", path)
    if not isinstance(found, list) or not all(str(u).isdecimal() for u in found):
        raise ConfigError(f"{path or site.PATH}: service_uids is not a list of numbers")
    return frozenset(map(int, found))


class _Everyone:
    def __contains__(self, uid):
        return True


# In place of service_uids() where they are not known: nobody is taken for a person, so
# nothing is ended, stopped, told or counted as a person's.
EVERYONE = _Everyone()


def is_service(uid, services=None):
    """Whether UID is root's, a system account's below UID_MIN or a deepops service's."""
    return uid < uid_min() or uid in (service_uids() if services is None else services)


def is_person(uid, first=None, last=None, services=None):
    """Whether UID is a person's: from FIRST to LAST (default login.defs UID_MIN to
    UID_MAX) and none of SERVICES (default service_uids())."""
    first = uid_min() if first is None else first
    last = uid_max() if last is None else last
    return first <= uid <= last and uid not in (service_uids() if services is None else services)


def name_of(uid):
    """The login of UID, or UID as text while this host cannot name it (unnamed)."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def unnamed(user):
    """Whether USER (name_of's answer, or Slurm's) stands for a login nobody gave: whose it is
    is not known, so no rule may act on it (an exempt login is known by its name). A number,
    as Slurm writes one too that it has no name for (uid_to_string of its
    src/common/uid.c), or nothing.

    Why there is none cannot be told here. Python's KeyError, the errno of getpwuid_r and
    nss_sss itself say "no such account" for one the directory has never heard of and for
    one it holds while sssd is out of reach alike (2026-12-26, sssd's directory hidden
    from a process: NSS_STATUS_NOTFOUND, errno 0), and sssd does so for one it has not
    cached while its server is away. A login of digits alone is none useradd(8) makes."""
    return not user or user.isdigit()


def home_owner(path, first=None, last=None, services=None):
    """The passwd entry of the person (is_person, by FIRST, LAST and SERVICES) whose home
    directory PATH is, None for any other path. The account is asked for by PATH's last
    part, as homes are named; nothing is read at PATH, which may be on a server that does
    not answer."""
    path = os.path.normpath(path)
    try:
        entry = pwd.getpwnam(os.path.basename(path))
    except (KeyError, ValueError):  # no such account; no name an account can have
        return None
    same = os.path.isabs(entry.pw_dir) and os.path.normpath(entry.pw_dir) == path
    return entry if same and is_person(entry.pw_uid, first, last, services) else None


def in_home(path, home, directories):
    """Whether the program at PATH is in one of DIRECTORIES of HOME: below a directory named
    as HOME is, by the text alone. A home that a link leads to, and an entry of it kept on
    another disk (cluster_tools.home_links), are under the login's name too, as homes are
    named; nothing is read at HOME, which may be on a server that does not answer."""
    name = os.path.basename(home.rstrip("/"))
    return bool(name) and any(f"/{name}/{directory}/" in path for directory in directories)


def people(first=None, last=None, services=None):
    """The passwd entries of the people (is_person, by FIRST, LAST and SERVICES) this host
    knows, by login: the accounts its passwd list has, and those of the directory with a
    home beside one of them or in HOME_ROOT. A share those homes are on is asked first
    (shares.require): where it is silent this raises NoAnswer naming it, as the list of what
    can be seen then would have everybody on it for gone."""
    services = service_uids() if services is None else services
    found = {e.pw_name: e for e in pwd.getpwall() if is_person(e.pw_uid, first, last, services)}
    parents = {os.path.dirname(os.path.normpath(e.pw_dir)) for e in found.values() if os.path.isabs(e.pw_dir)}
    parents = sorted((parents | {HOME_ROOT}) - {"/"})
    shares.require(*parents)
    for parent in parents:
        try:
            names = os.listdir(parent)
        except OSError:  # none here, or not readable
            continue
        for name in names:
            entry = None if name in found else home_owner(os.path.join(parent, name), first, last, services)
            if entry:
                found[entry.pw_name] = entry
    return [found[name] for name in sorted(found)]
