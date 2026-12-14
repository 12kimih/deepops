"""Who is a person on this host: an account from UID_MIN to UID_MAX of /etc/login.defs
that is none of deepops' service accounts (roles/system_accounts).

The service accounts have fixed numbers that may lie in that range (slurm's 22078):
read by the range alone, a service was a person. 2026-12-15: the reserved-ports table
dropped what slurmctld sent, and no client reached the controller. Their numbers are
in the site facts (cluster_tools.site, service_uids: roles/cluster_tools_lib publishes
roles/system_accounts' system_account_uids where these tools run; without them, none).

Python 3.9 or newer, standard library only.
"""

from . import site

LOGIN_DEFS = "/etc/login.defs"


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
    (default cluster_tools.site's); none without them."""
    found = site.info(path).get("service_uids") or []
    return frozenset(int(u) for u in found if isinstance(u, int) or str(u).isdigit())


def is_service(uid, services=None):
    """Whether UID is root's, a system account's below UID_MIN or a deepops service's."""
    return uid < uid_min() or uid in (service_uids() if services is None else services)


def is_person(uid, first=None, last=None, services=None):
    """Whether UID is a person's: from FIRST to LAST (default login.defs UID_MIN to
    UID_MAX) and none of SERVICES (default service_uids())."""
    first = uid_min() if first is None else first
    last = uid_max() if last is None else last
    return first <= uid <= last and uid not in (service_uids() if services is None else services)
