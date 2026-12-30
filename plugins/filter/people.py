"""Derive access lists from a people roster: the one place a site records its users.

A roster file declares the roles a site uses and the people:

    roles:                        # role -> {description, requires}
      admin: {description: sudo and job-less SSH to compute nodes}
      docker: {description: Docker daemon socket, requires: admin}
    attributes: [slack]           # extra per-person keys the site uses ({lab: [a, b]}: with their values)
    member_keys: [slack]          # what every active Slurm user must set
    several_accounts: [admin]     # optional: only these roles may be in several Slurm
                                  # accounts (each association has its own fair share,
                                  # so a second one doubles a person's); absent: anyone
    project_accounts: [vision]    # optional: Slurm accounts of projects, which anyone may
                                  # be in beside their own: a project's jobs name it, and
                                  # its share is the project's, not one more of theirs
    member_accounts: {cpu: {}, gpu: {}}  # optional: the Slurm accounts every member
                                  # holds, under their own (a person's options for one
                                  # win); for accounts jobs do not choose between, such
                                  # as one per kind of node the submit policy charges
    member_default_account: cpu   # with several member_accounts: their default
    reserved_logins: [shared]     # optional: names no person may have, such as a
                                  # directory under the home root that is no one's home
    projects:                     # optional: collaboration folders (roles/shared_space)
      vision:
        gid: 50001                # group vision: owners and members (read and write)
        read_gid: 50002           # group vision-read: viewers (read); no person's own
                                  # group's GID
        owners: [alice]           # one or more: manage people, roles and purpose
        members: [bob]            # active people, one role each
        viewers: [carol]
        purpose: shared eval set  # optional
        place: home               # optional: home (default) or scratch, the
                                  # filesystem the folder lives on
    people:
      alice:
        uid: 1001                 # required, unique, people_uid_min to people_uid_max
        gid: 1001                 # optional, their own group's GID (default: the uid);
                                  # a migrated site's, where it differs (people_gid)
        name: Alice Example       # optional, the account's comment (GECOS)
        shell: /bin/bash          # optional, the login shell
        slack: U0ALICE01          # an attribute declared above
        accounts:                 # optional, Slurm account -> association options
          team1: {max_jobs: 4}    # (docs/slurm-cluster/accounting.md: fairshare,
          admin: {qos: [high, urgent]}  # qos, max_jobs, grp_tres, ...)
        default_account: admin    # needed with several accounts
        roles: [admin]
        disk_quota:               # optional, per filesystem, over the site's limits
          /home: {block_hard: 16T}  # there (roles/disk_quota)
        disk_quota_exceptions:    # optional, per filesystem: a larger limit for a
          /data:                  # while, approved (quota_exception_problems)
            factor: 1.5           # times the limit they have there without it
            from: 2026-12-15      # the day it starts (its midnight)
            until: 2027-02-13     # the day it ends (its midnight): the limit is back
            reason: paper deadline
        hosts: [srv5]             # optional: the only hosts (inventory names) they log
                                  # in to and whose Slurm takes their jobs (a guest, an
                                  # intern); absent: every host. Never a last-resort
                                  # account's (role break_glass), nor with NIS
        status: active            # active (default), left or purged
        ends: 2027-02-28          # optional: the last day of membership (graduation)
        ssh_keys:                 # optional: their OpenSSH public keys, one line each,
          - ssh-ed25519 AAAA... alice@laptop  # no options; for a door roles/sshd opens

Every list a role consumes (sudo netgroup, group members, Slurm associations,
chat IDs, subordinate IDs) is computed from `people` with the filters below, so access is granted
and revoked in one place. Only `active` people get anything; someone who has left
keeps an entry so the UID stays reserved and the account can be locked.

Leaving has three steps. Past `ends`, a person keeps their account and their files (to
take them away) but no Slurm association and no role; login stops at
people_login_expires (ends + people_leave_grace_days), applied by the directory and
the local accounts from that one date. `status: left` locks the account (the files are
kept for people_leave_keep_days, then an administrator decides). `status: purged`, once
their login has stopped, takes everything away: the account, its directory entry and
own group, their files and the traces on each host (playbooks/utilities/people-purge.yml).
The entry keeps their uid (and gid) and `ends` alone, so neither number is used again.

Each person has a group of their own, named like the login, whose GID is people_gid:
their `gid`, or their UID when they set none. Every consumer (the local accounts, the
directory, the homes' and other directories' owners) reads it there, never from the UID:
on a site migrated from an older system the two differ, and one person's UID is often
another's group (docs/deepops/accounts.md, "A person's own group").

check() is the single validation, used at deploy time through people_check and at
commit time by scripts/deepops/people.py. The roster_* functions (roster_add,
roster_leave, roster_purge, roster_accounts, roster_roles, roster_qos,
roster_quota_exception and the project ones) are the one way a roster file is edited
(scripts/deepops/people.py, the cluster bot's requests); person_view() is the one
reading of a person for people.py show and list; draft_people() drafts a roster from a
host's passwd and group (people.py import).
"""

import importlib.util
import re
import sys
from pathlib import Path
from typing import NamedTuple


def _sibling(name, tree_dir=None):
    """The module NAME.py, loaded from its file, never through sys.path: beside this one
    where the cluster bot ships them together (roles/cluster_tools_lib
    _cluster_tools_lib_roster), else in TREE_DIR of the tree (relative to plugins/).
    This directory on sys.path would shadow other modules for the whole process
    (tests/python-rules/test_filter_path), so siblings are loaded by path."""
    key = f"deepops_people_{name}"
    if key not in sys.modules:
        here = Path(__file__).resolve().parent
        path = here / f"{name}.py"
        if not path.is_file() and tree_dir:
            path = here.parent / tree_dir / f"{name}.py"
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        spec.loader.exec_module(module)
    return sys.modules[key]


days = _sibling("days")  # plugins/filter/days.py: the one reading of a day
logins = _sibling("logins")  # plugins/filter/logins.py: the one rule of a login name


def _accounting_spec():
    """plugins/module_utils/slurm_accounting_spec.py, the one table of a Slurm
    association's settings."""
    return _sibling("slurm_accounting_spec", "module_utils")


STATUSES = ("active", "left", "purged")
# What a purged person's entry holds: the numbers no one else may take and the day they
# left, which the purge's due day is (people_purge_dates).
PURGED_KEYS = ("uid", "gid", "status", "ends")
KEYS = {
    "uid",
    "gid",
    "name",
    "shell",
    "accounts",
    "default_account",
    "roles",
    "status",
    "disk_quota",
    "disk_quota_exceptions",
    "ends",
    "ssh_keys",
    "hosts",
}
# One public key as an authorized_keys line takes it, without options: a key type, its
# base64 body, an optional comment (sshd(8) AUTHORIZED_KEYS FILE FORMAT).
SSH_KEY = re.compile(
    r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com"
    r"|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}( [^\n]*)?$"
)
QUOTA_KEYS = ("block_hard", "inode_hard")  # warn levels: cluster_user_warn_fraction of them
# A limit's keys: its hard limits, and when the kernel enforces them from ("from", a day
# or a day and an hour, plugins/filter/days.py; none: at once). Before it the limit is announced: shown and
# warned about, never set (roles/disk_quota).
LIMIT_KEYS = QUOTA_KEYS + ("from",)
# A temporary larger limit on one filesystem (a person's disk_quota_exceptions): every
# key required. factor multiplies the limits they have there without it; from and until
# are days, the exception holding from from's midnight to until's.
EXCEPTION_KEYS = ("factor", "from", "until", "reason")
# The most an exception may give, and how many may hold at once (roles/disk_quota
# disk_quota_exception_bounds, which a site may change; tests/people holds the two equal):
# factor, the largest factor; days, the longest from..until; people, the most people
# with one at once on the cluster; per_team, the most people of one team at once.
EXCEPTION_CAPS = {"factor": 1.5, "days": 60, "people": 5, "per_team": 1}
# A filesystem's keys in disk_quota_filesystems beside its limits: the limits of the
# people holding a role there ({role: limits}), and whether the daily disk report shows
# it (report: false: a guard on a host's own disk, not a place people keep data).
SITE_KEYS = ("roles", "report")
# A person's IDs: people_uid_min and people_uid_max (roles/people_defaults, which
# tests/accounts holds these to).
UID_MIN = 1000
UID_MAX = 60000
TOP_KEYS = {
    "roles",
    "attributes",
    "member_keys",
    "several_accounts",
    "project_accounts",
    "member_accounts",
    "member_default_account",
    "reserved_logins",
    "projects",
    "people",
}
# A project's roles, most rights first: owners manage it (people, roles, purpose) and
# read and write, members read and write, viewers read.
PROJECT_ROLES = ("owners", "members", "viewers")
PROJECT_KEYS = {"gid", "read_gid", "purpose", "place", *PROJECT_ROLES}
# Where a collaboration folder lives: the home filesystem (roles/shared_space) or the
# scratch space (roles/scratch_space), its files counted to their writers' quotas there; or
# a disk of its own (roles/project_disks), which an administrator sets up, so nobody asks
# the cluster bot for one.
PROJECT_PLACES = ("home", "scratch", "disk")
# The viewers' group is <name>-read; a group name is at most 32 characters.
READ_SUFFIX = "-read"
PROJECT_NAME = re.compile(r"[a-z][a-z0-9-]{1,26}")  # whole: fullmatch, as $ takes a newline


def _date(value):
    """A roster date (YAML reads 2027-02-28 as a date; quoted, a string) or None: the one
    reading of a day, plugins/filter/days.py."""
    return days.parse(value)


def _today(today=None):
    import datetime

    return _date(today) or datetime.date.today()


def _ended(person, today=None):
    """Whether PERSON is past their `ends`: account kept, no Slurm and no role."""
    ends = _date((person or {}).get("ends"))
    return ends is not None and _today(today) > ends


def _member(people, today=None):
    """Active people not past their end: those who hold associations and roles."""
    return {n: p for n, p in _active(people).items() if not _ended(p, today)}


def people_login_expires(person, grace_days):
    """The day PERSON's login stops, "YYYY-MM-DD", or "" for no end: ends + GRACE_DAYS
    for someone leaving; 1970-01-02, long past, for someone who has left. The one
    derivation the directory (shadowExpire) and local accounts (expires) both use."""
    import datetime

    person = person or {}
    if person.get("status", "active") != "active":
        return "1970-01-02"
    ends = _date(person.get("ends"))
    return (ends + datetime.timedelta(days=int(grace_days))).isoformat() if ends else ""


def people_shadow_day(day):
    """A "YYYY-MM-DD" from people_login_expires as shadow(5) counts it, days since
    1970-01-01 in UTC (shadowExpire; the user module's expires is this times 86400), or
    "" for no end. The one conversion: through a local-time timestamp a day would slip."""
    import datetime

    return (_date(day) - datetime.date(1970, 1, 1)).days if _date(day) else ""


def people_login_ended_uids(people, grace_days):
    """{uid as a string: the day their login stops, "YYYY-MM-DD"} of everyone whose login
    has an end (people_login_expires): what a login node judges a former member's
    processes by on the day itself (cluster_tools.login_leftovers), the accounts' own day."""
    out = {}
    for _, p in sorted((people or {}).items()):
        day = people_login_expires(p, grace_days)
        if day and _id((p or {}).get("uid")):
            out[str(p["uid"])] = day
    return out


def people_leaving(people, grace_days):
    """Active people with an end date, login -> {ends, login_expires} (both YYYY-MM-DD,
    sorted by login): what tells them in time to move their files away (the cluster
    bot's reminders) reads it, so the dates are the ones the accounts apply."""
    return {
        n: {"ends": _date(p["ends"]).isoformat(), "login_expires": people_login_expires(p, grace_days)}
        for n, p in sorted(_active(people).items())
        if _date(p.get("ends"))
    }


def people_gid(person):
    """The GID of PERSON's own group (a roster entry): their `gid`, or their UID when they
    set none. The one reading of it: no consumer takes a person's UID for their group."""
    person = person or {}
    gid = person.get("gid")
    return person.get("uid") if gid is None else gid


def people_here(people, passwd):
    """PEOPLE with each person's UID and GID as this host's account has them: PASSWD is
    getent's passwd ({login: [password, uid, gid, ...]}, ansible.builtin.getent). The
    roster's numbers are the cluster's; a host whose accounts predate it (made by hand,
    not moved yet) has its own, and what the system keys on a number (a directory named
    by `id -u`, a user slice, a process) must take that host's. A person with no account
    here keeps the roster's numbers, unless another account here holds that UID: that
    number is someone else's on this host, and they are left out."""
    passwd = passwd or {}
    held = {int(entry[1]) for entry in passwd.values() if entry}
    out = {}
    for name, person in (people or {}).items():
        person = dict(person or {})
        entry = passwd.get(name)
        if entry:
            # A gid as the roster writes one: only where it is not the UID (people_gid).
            person["uid"], gid = int(entry[1]), int(entry[2])
            person.pop("gid", None)
            if gid != person["uid"]:
                person["gid"] = gid
        elif "uid" in person and int(person["uid"]) in held:
            continue
        out[name] = person
    return out


def _id(value):
    """Whether VALUE is an ID as YAML reads one: an integer, not a boolean."""
    return isinstance(value, int) and not isinstance(value, bool)


def _active(people):
    return {n: p or {} for n, p in (people or {}).items() if (p or {}).get("status", "active") == "active"}


def people_active(people):
    """The active part of the roster."""
    return _active(people)


def people_left(people):
    """Login names of people who have left, sorted: `status: left` or purged."""
    return sorted(set(people or {}) - set(_active(people)))


def people_purged(people):
    """Login names of people purged (`status: purged`), sorted: whose account, directory
    entry, files and traces on each host go."""
    return sorted(n for n, p in (people or {}).items() if (p or {}).get("status") == "purged")


def _uses(person, hosts):
    """Whether PERSON may use one of HOSTS at least (None: not asked): their `hosts` are
    the only ones they may use; without the key, every one."""
    own = (person or {}).get("hosts")
    return hosts is None or own is None or bool(set(own) & set(hosts))


def people_elsewhere(people, host, inventory):
    """Sorted logins of the active people whose `hosts` leave HOST out: they do not log in
    here. A name in `hosts` that INVENTORY (every host's name) lacks is refused, as the
    directory refuses it: misspelt, it would keep them out of the host that was meant."""
    unknown = [
        f"{n}: hosts names {', '.join(sorted(set(p['hosts']) - set(inventory)))}, no host of the inventory"
        for n, p in sorted(_active(people).items())
        if p.get("hosts") and set(p["hosts"]) - set(inventory)
    ]
    if unknown:
        raise ValueError("people_elsewhere: " + "; ".join(unknown))
    return sorted(n for n, p in _active(people).items() if not _uses(p, [host]))


def people_of_some_hosts(people):
    """Sorted logins of the active people with `hosts` of their own: whom a source of
    accounts that knows no such thing (NIS) would let in everywhere."""
    return sorted(n for n, p in _active(people).items() if p.get("hosts") is not None)


def people_former(people, today=None, hosts=None):
    """Sorted logins of the roster who are no longer members: left, or past their end; with
    HOSTS (a Slurm cluster's), those who may use none of them too. What holds nothing
    any more (their Slurm associations go, slurm_accounting revoke)."""
    member = {n for n, p in _member(people, today).items() if _uses(p, hosts)}
    return sorted(set(people or {}) - member)


def people_purged_accounts(people):
    """{login: {uid, gid}} of the people purged: the local accounts and own groups that go
    (roles/local_accounts local_accounts_absent), each only where it has these numbers."""
    return {n: {"uid": people[n]["uid"], "gid": people_gid(people[n])} for n in people_purged(people)}


# Where a person leaves a file of their own on a host beside their directories, {login}
# filled in: the mail spool (/var/mail on both families, /var/spool/mail its other
# name), cron's spool (Debian's crontabs/, the RHEL family's own directory) and
# systemd-logind's lingering flag.
PURGE_TRACES = ("/var/mail/{login}", "/var/spool/cron/crontabs/{login}", "/var/spool/cron/{login}",
                "/var/lib/systemd/linger/{login}")  # fmt: skip


def people_purge_trace_paths(people):
    """[{login, path}] of PURGE_TRACES for each person purged: what
    playbooks/utilities/people-purge.yml removes of them beside their directories."""
    out = []
    for n in people_purged(people):
        if not logins.valid(n):  # an odd name must never make {login} mean its directory
            raise ValueError(f"people_purge_trace_paths: {n!r} is not a login: {logins.problem(n)}")
        out += [{"login": n, "path": t.replace("{login}", n)} for t in PURGE_TRACES]
    return out


def people_purge_dates(people, keep_days):
    """{login: {uid, ends, due}} of everyone with an `ends`: their files fall due KEEP_DAYS
    after it, a purged person's on it (dates YYYY-MM-DD). Someone without `ends` never
    falls due (people_purge_undated)."""
    import datetime

    out = {}
    for n, p in sorted((people or {}).items()):
        ends = _date((p or {}).get("ends"))
        if ends is not None:
            keep = 0 if (p or {}).get("status") == "purged" else int(keep_days)
            due = ends + datetime.timedelta(days=keep)
            out[n] = {"uid": p["uid"], "ends": ends.isoformat(), "due": due.isoformat()}
    return out


def people_purge_due(people, keep_days, today=None):
    """people_purge_dates of everyone whose files are due now (playbooks/utilities/
    people-purge.yml): past their due day, or purged."""
    purged = set(people_purged(people))
    return {
        n: d
        for n, d in people_purge_dates(people, keep_days).items()
        if n in purged or _today(today) > _date(d["due"])
    }


def people_only(people, names):
    """PEOPLE with NAMES alone (a comma-separated text), every one when it is empty: a run
    that is about one person leaves the others' files, due or not. A name nobody has is
    refused."""
    wanted = [n.strip() for n in str(names or "").split(",") if n.strip()]
    if unknown := sorted(set(wanted) - set(people or {})):
        raise ValueError(f"not in the roster: {', '.join(unknown)}")
    return {n: p for n, p in (people or {}).items() if not wanted or n in wanted}


def people_purge_undated(people):
    """Sorted logins who have left without an `ends` date: their files never fall due."""
    return sorted(
        n for n, p in (people or {}).items() if (p or {}).get("status") == "left" and not _date(p.get("ends"))
    )


def people_purge_targets(people, keep_days, paths=(), today=None, dated=False):
    """[{login, uid, ends, due, path}] for each due person (people_purge_due), or with
    DATED everyone with an `ends` (people_purge_dates), and each of PATHS, a template
    holding {login} below an absolute directory. Refuses a template that could name
    anything but one person's own directory."""
    import posixpath

    for t in paths:
        parent = posixpath.dirname(t)
        if not (t.startswith("/") and posixpath.basename(t) == "{login}" and parent not in ("", "/")
                and "{" not in parent and posixpath.normpath(t) == t):  # fmt: skip
            raise ValueError(f"people_purge_paths: {t!r} must be /<dir>/{{login}}")
    out = []
    people_of = people_purge_dates(people, keep_days) if dated else people_purge_due(people, keep_days, today)
    for n, d in people_of.items():
        if not logins.valid(n):  # an empty or odd name must never make {login} mean its parent
            raise ValueError(f"people_purge_targets: {n!r} is not a login: {logins.problem(n)}")
        out += [{"login": n, **d, "path": t.replace("{login}", n)} for t in paths]
    return out


def people_purge_owned(results):
    """The purge targets of RESULTS (a stat loop over people_purge_targets, as
    roles/people tasks/purge_local registers it) that exist as a directory, not a link,
    owned by their person: what may be measured or removed."""
    out = []
    for r in results or []:
        st, target = r.get("stat") or {}, r.get("item") or {}
        if (
            st.get("exists")
            and st.get("isdir")
            and not st.get("islnk")
            and st.get("uid") == target.get("uid")
        ):
            out.append(target)
    return out


def people_with_role(people, role, today=None):
    """Sorted login names of members holding role (none once past their end)."""
    return sorted(n for n, p in _member(people, today).items() if role in (p.get("roles") or []))


def people_holders(people, role):
    """The entries of PEOPLE holding ROLE, for a filter that reads more of them than their
    names: what a component reads so counts them alone, not the whole roster
    (scripts/deepops/component_source.py)."""
    return {n: p for n, p in (people or {}).items() if role in ((p or {}).get("roles") or [])}


def people_uids(people, role, today=None):
    """Sorted UIDs of members holding role (a kernel matches a uid, not a name)."""
    return sorted(p["uid"] for n, p in _member(people, today).items() if role in (p.get("roles") or []))


def people_ssh_keys(people, role, today=None):
    """The public keys of the members holding ROLE, one line each, sorted, each once."""
    keys = set()
    for n, p in _member(people, today).items():
        if role in (p.get("roles") or []):
            keys.update(str(k).strip() for k in p.get("ssh_keys") or [])
    return sorted(keys)


def people_attr(people, key):
    """{login: value} of key for active people who set it."""
    return {n: p[key] for n, p in sorted(_active(people).items()) if p.get(key) not in (None, "")}


def people_members(people, key):
    """{login: {"group": value, "ends": "YYYY-MM-DD" or ""}} of active people who set KEY:
    the group (a lab) each belongs to and the last day of membership, for a group's days
    of membership (cluster_tools.energy_ledger)."""
    out = {}
    for n, value in people_attr(people, key).items():
        ends = _date(people[n].get("ends"))
        out[n] = {"group": str(value), "ends": ends.isoformat() if ends else ""}
    return out


def people_local_accounts(people, home_root="/home", shell="/bin/bash", last_resort_root=""):
    """Active people as roles/local_accounts declarations: the roster UID, their own group
    with its GID (people_gid), the name as the comment, the shell, home under HOME_ROOT; a
    last-resort account's (role break_glass) under LAST_RESORT_ROOT where one is given."""

    def root(p):
        return last_resort_root if last_resort_root and "break_glass" in (p.get("roles") or []) else home_root

    return {
        name: {
            "uid": p["uid"],
            "gid": people_gid(p),
            "shell": p.get("shell") or shell,
            "home": f"{root(p)}/{name}",
            "system": False,
            **({"comment": p["name"]} if p.get("name") else {}),
        }
        for name, p in _active(people).items()
    }


def people_shells(people, default="/bin/bash"):
    """Sorted login shells the roster gives active people (DEFAULT for those who set
    none): what every host must have installed for them to log in."""
    return sorted({p.get("shell") or default for p in _active(people).values()} | {default})


def _accounts(roster, person):
    """PERSON's Slurm accounts, {account: options}: the roster's member_accounts, then
    their own, whose options for an account win key by key."""
    out = {a: dict(o or {}) for a, o in ((roster or {}).get("member_accounts") or {}).items()}
    for a, o in ((person or {}).get("accounts") or {}).items():
        out[a] = {**out.get(a, {}), **(o or {})}
    return out


def _default_account(roster, person):
    """PERSON's default account: their own, else the roster's member_default_account."""
    return (person or {}).get("default_account") or (roster or {}).get("member_default_account")


def people_accounting(roster, today=None, hosts=None):
    """{login: {accounts, default_account}} for the members of ROSTER (people_check's
    result) with Slurm accounts: their own and the roster's member_accounts (nobody past
    their end: no new jobs while they take their files away). With HOSTS, a Slurm
    cluster's (slurm_cluster_hosts), only those who may use one of them.

    This is the `users` part of a slurm_accounting spec.
    """
    out = {}
    for n, p in sorted(_member((roster or {}).get("people"), today).items()):
        accounts = _accounts(roster, p)
        if accounts and _uses(p, hosts):
            u = {"accounts": accounts}
            default = _default_account(roster, p)
            if default and len(accounts) > 1:
                u["default_account"] = default
            out[n] = u
    return out


SUBID_MAX = 2**32 - 2  # the highest valid ID; 2**32 - 1 is (uid_t)-1


def people_subids(people, base=100000, count=65536, uid_min=UID_MIN):
    """[{name, uid, gid, start, count}] subordinate ID ranges for active people, by UID
    (gid: their own group's, people_gid, the group of what is theirs alone).

    A range is computed from the UID alone (start = base + (uid - uid_min) * count),
    so every node agrees without coordination and a range never moves when someone is
    added or leaves. A left person's range stays reserved by their UID. The ranges
    must lie above every roster UID and within the 32-bit ID space."""
    from ansible.errors import AnsibleFilterError

    people = people or {}
    uids = [int((p or {})["uid"]) for p in people.values()]
    if uids and base <= max(uids):
        raise AnsibleFilterError(f"subordinate ID base {base} must exceed the highest roster UID {max(uids)}")
    out = []
    for name, p in sorted(_active(people).items(), key=lambda item: int(item[1]["uid"])):
        uid = int(p["uid"])
        start = base + (uid - uid_min) * count
        if uid < uid_min or start + count - 1 > SUBID_MAX:
            raise AnsibleFilterError(
                f"{name}: UID {uid} gives no subordinate range within {base}..{SUBID_MAX} of width {count}"
            )
        out.append({"name": name, "uid": uid, "gid": int(people_gid(p)), "start": start, "count": count})
    return out


def _strings(value):
    """Whether VALUE is a list of strings, as every list of names in a roster is (roles,
    keys, logins): an unquoted no or 1e3 in one is YAML's boolean or number."""
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _names(roster, key, what, problems, absent=()):
    """The roster's KEY, a list of names (WHAT, for the message), or ABSENT when it is
    not given; anything but a list of strings is a problem and reads as ABSENT."""
    value = roster.get(key)
    if value is None:
        return absent
    if not _strings(value):
        problems.append(f"{key}: must be a list of {what}")
        return absent
    return value


def _sorted_keys(keys):
    """KEYS sorted as text: YAML may read a key as a number or a boolean beside strings."""
    return sorted(keys, key=str)


def check(roster, uid_min=UID_MIN, uid_max=UID_MAX, reserved_ids=(), exception_caps=None):
    """Problems in a roster document, as a list of messages; empty means valid. Any
    shape of document is reported, never raised on. UID_MIN and UID_MAX bound a person's
    IDs (each uid and gid lies between them: every rule about people finds them by that range); RESERVED_IDS holds the IDs no person's own group may
    take (the system accounts' and groups', people_reserved_ids). EXCEPTION_CAPS (the
    site's disk_quota_exception_bounds) holds the disk quota exceptions to their caps too;
    without them only their shape is checked (quota_exception_problems)."""
    if not isinstance(roster, dict) or not isinstance(roster.get("people"), dict):
        return ["the roster must be a mapping with a `people` mapping"]
    problems = [f"{key}: unknown top-level key" for key in _sorted_keys(set(roster) - TOP_KEYS)]
    roles = roster.get("roles") or {}
    if not isinstance(roles, dict):
        return problems + ["roles: must be a mapping of role -> {description, requires}"]
    requires = {}  # role -> the role it requires, of the roles written as a mapping
    for role, r in roles.items():
        if r is not None and not isinstance(r, dict):
            problems.append(f"roles.{role}: must be a mapping of description, requires")
            continue
        req = (r or {}).get("requires")
        if req is not None and (not isinstance(req, str) or req not in roles):
            problems.append(f"roles.{role}.requires: unknown role {req}")
        elif req is not None:
            requires[role] = req
    values = roster.get("attributes")
    if isinstance(values, dict):
        for key, allowed in values.items():
            if not isinstance(key, str) or not (allowed is None or _strings(allowed)):
                problems.append(f"attributes.{key}: a list of the values it may have, or nothing for any")
                values = {**values, key: None}
        values = attribute_values(values)
    else:
        values = attribute_values(_names(roster, "attributes", "person keys", problems))
    attributes = set(values)
    member_keys = _names(roster, "member_keys", "person keys", problems)
    for key in member_keys:
        if key not in KEYS | attributes:
            problems.append(f"member_keys: {key} is neither a person key nor in attributes")
    several = _names(roster, "several_accounts", "roles", problems, absent=None)
    for role in several or []:
        if role not in roles:
            problems.append(f"several_accounts: unknown role {role}")
    projects = set(_names(roster, "project_accounts", "Slurm accounts", problems, absent=[]) or ())
    shared = roster.get("member_accounts") or {}
    if not isinstance(shared, dict):
        problems.append("member_accounts: must be a mapping of account -> options")
        shared = {}
    for account, options in shared.items():
        problems += _accounting_spec().member_problems(options, f"member_accounts.{account}")
    shared_default = roster.get("member_default_account")
    if shared_default is not None and shared_default not in shared:
        problems.append(f"member_default_account: {shared_default} is not one of member_accounts")
    if shared_default is None and len(shared) > 1:
        problems.append("member_default_account: required with several member_accounts")
    reserved = _names(roster, "reserved_logins", "names", problems, absent=[])
    uids = {}
    reserved_folded = {logins.fold(r): r for r in reserved}
    for first, other in logins.same_but_case(roster["people"]):
        problems.append(
            f"people.{other}: {first} differs only in case; Slurm's accounting and the directory"
            " compare logins without case, so the two would be one person there"
        )
    for name, p in roster["people"].items():
        p = p or {}
        where = f"people.{name}"
        why = logins.problem(name)
        if why:
            problems.append(f"{where}: not a valid login name: {why}")
        elif name in reserved:
            problems.append(f"{where}: a reserved name (reserved_logins), no one's login")
        elif logins.fold(name) in reserved_folded:
            problems.append(
                f"{where}: the reserved name {reserved_folded[logins.fold(name)]} but for case (reserved_logins),"
                " which the directory and Slurm's accounting do not tell apart"
            )
        if not isinstance(p, dict):
            problems.append(f"{where}: must be a mapping")
            continue
        for key in _sorted_keys(set(p) - KEYS - attributes):
            problems.append(f"{where}.{key}: unknown key")
        for key, allowed in values.items():
            if allowed is not None and p.get(key) is not None and p[key] not in allowed:
                problems.append(
                    f"{where}.{key}: {p[key]} is not one of attributes.{key}: {', '.join(map(str, allowed))}"
                )
        uid = p.get("uid")
        if not isinstance(uid, int) or isinstance(uid, bool) or not uid_min <= uid <= uid_max:
            problems.append(f"{where}.uid: must be an integer from {uid_min} to {uid_max}")
        elif uid in uids:
            problems.append(f"{where}.uid: {uid} is also {uids[uid]}'s")
        else:
            uids[uid] = name
        try:
            _date(p.get("ends"))
        except (TypeError, ValueError):
            problems.append(f"{where}.ends: a date, YYYY-MM-DD")
        status = p.get("status", "active")
        if status not in STATUSES:
            problems.append(f"{where}.status: must be one of {', '.join(STATUSES)}")
        held = p.get("roles") or []
        if not _strings(held):
            problems.append(f"{where}.roles: must be a list of roles")
            held = []
        for role in held:
            if role not in roles:
                problems.append(f"{where}.roles: unknown role {role}")
                continue
            req = requires.get(role)
            if req and req not in held:
                problems.append(f"{where}.roles: {role} requires {req}")
        hosts = p.get("hosts")
        if hosts is not None and not (_strings(hosts) and hosts):
            problems.append(f"{where}.hosts: a list of inventory hosts, one or more (absent: every host)")
        if hosts is not None and "break_glass" in held:
            problems.append(
                f"{where}.hosts: a last-resort account (role break_glass) is every host's: no hosts"
            )
        keys = p.get("ssh_keys")
        if keys is not None and not (
            isinstance(keys, list) and all(isinstance(k, str) and SSH_KEY.match(k.strip()) for k in keys)
        ):
            problems.append(f"{where}.ssh_keys: a list of OpenSSH public keys, one line each, no options")
        quota = p.get("disk_quota")
        if quota is not None and not (
            isinstance(quota, dict)
            and all(
                isinstance(mount, str) and mount.startswith("/")
                and isinstance(lim, dict) and not set(lim) - set(LIMIT_KEYS) and _day_ok(lim.get("from"))
                for mount, lim in quota.items()
            )
        ):  # fmt: skip
            problems.append(
                f"{where}.disk_quota: filesystem -> a mapping of {', '.join(LIMIT_KEYS)}"
                " (/home: {block_hard: 16T}; from a day, YYYY-MM-DD)"
            )
        accounts = p.get("accounts") or {}
        if not isinstance(accounts, dict):
            problems.append(f"{where}.accounts: must be a mapping of account -> options")
            accounts = {}
        for account, options in accounts.items():
            problems += _accounting_spec().member_problems(options, f"{where}.accounts.{account}")
        held_accounts = set(shared) | set(accounts) if status == "active" else set(accounts)
        default = p.get("default_account")
        if default is not None and (not isinstance(default, str) or default not in held_accounts):
            problems.append(f"{where}.default_account: {default} is not one of its accounts")
        if default is None and shared_default is None and len(held_accounts) > 1:
            problems.append(f"{where}.default_account: required with several accounts")
        elif isinstance(default, str) and default in projects and held_accounts - projects:
            problems.append(
                f"{where}.default_account: {default} is a project's (project_accounts): its jobs name it"
            )
        # member_accounts are everyone's alike, so they double no one's share against
        # another's, and a project's share is the project's: what counts is a person's own
        # beyond them.
        own = len(set(accounts) - set(shared) - projects) + (1 if shared else 0)
        if several is not None and own > 1 and not set(held) & set(several):
            problems.append(
                f"{where}.accounts: several accounts are for {', '.join(several) or 'nobody'} "
                "(several_accounts): each association is its own fair share"
            )
        if status == "left":
            for key in ("roles", "accounts", "disk_quota_exceptions"):
                if p.get(key):
                    problems.append(f"{where}.{key}: must be empty for someone who has left")
        elif status == "purged":
            for key in _sorted_keys(set(p) - set(PURGED_KEYS)):
                problems.append(f"{where}.{key}: a purged entry holds {', '.join(PURGED_KEYS)} alone")
            if not _day_ok(p.get("ends")) or p.get("ends") is None:
                problems.append(f"{where}.ends: a purged entry keeps the day they left (YYYY-MM-DD)")
        elif held_accounts:
            for key in member_keys:
                if p.get(key) in (None, ""):
                    problems.append(f"{where}.{key}: required for an active Slurm user")
    problems += gid_problems(roster["people"], uid_min, uid_max, reserved_ids)
    problems += quota_exception_problems(roster, exception_caps)
    return problems + project_problems(roster, uid_min)


def gid_problems(people, uid_min=UID_MIN, uid_max=UID_MAX, reserved=()):
    """Problems of the people's own groups (people_gid): a `gid` is an integer from
    UID_MIN to UID_MAX, no two people's groups share a GID, and none is in RESERVED.
    A gid may be another person's UID (a migrated site numbers its groups apart from its
    users, often one apart), but never the GID that person's own group has: a person
    without `gid` has their UID as their group's GID, so it is taken then."""
    problems, owner = [], {}
    people = {n: p for n, p in (people or {}).items() if isinstance(p, dict)}
    explicit = {n for n, p in people.items() if p.get("gid") is not None}
    for name, p in people.items():
        if name in explicit and not (_id(p["gid"]) and uid_min <= p["gid"] <= uid_max):
            problems.append(f"people.{name}.gid: must be an integer from {uid_min} to {uid_max}")
            continue
        gid = people_gid(p)
        if not _id(gid):
            continue  # a bad uid, reported with it
        key = "gid" if name in explicit else "uid"
        if gid in owner:
            other = owner[gid]
            how = (
                ""
                if {name, other} <= explicit
                else " (without a gid of its own, a person's group has their UID)"
            )
            problems.append(f"people.{name}.{key}: GID {gid} is also {other}'s own group's{how}")
        else:
            owner[gid] = name
        if gid in set(reserved or ()):
            problems.append(
                f"people.{name}.{key}: GID {gid} of their own group is a system account's or group's"
                " (roles/system_accounts) or a cluster group's (directory_groups)"
            )
    return problems


def project_people(proj):
    """{login: role} of a project: owners, members and viewers (one role each)."""
    return {login: role for role in PROJECT_ROLES for login in (proj.get(role) or [])}


def project_problems(roster, uid_min=UID_MIN):
    """Problems of the roster's projects: each two groups of active people, <name> (its
    owners and members: read and write) and <name>-read (its viewers: read), each with
    its own GID (none a person's own group has, people_gid), at least one owner, one
    role a person, and names that are no one's login."""
    projects = roster.get("projects") or {}
    if not isinstance(projects, dict):
        return ["projects: must be a mapping of name -> {gid, read_gid, owners, members, viewers, purpose}"]
    people = {n: p or {} for n, p in (roster.get("people") or {}).items()}
    people = {n: p for n, p in people.items() if isinstance(p, dict)}  # the others: check()'s
    active = {n for n, p in people.items() if p.get("status", "active") == "active"}
    # A group's name is compared without case where a login's is (the directory's cn):
    # project vision and the own group of a login Vision would be one group there.
    reserved = roster.get("reserved_logins")
    taken_names = {logins.fold(str(n)) for n in [*people, *(reserved if _strings(reserved) else [])]}
    own = {people_gid(p): n for n, p in people.items() if _id(people_gid(p))}
    problems, gids = [], {}
    for name, proj in projects.items():
        where = f"projects.{name}"
        if not isinstance(name, str) or not PROJECT_NAME.fullmatch(name):
            problems.append(f"{where}: a name of lowercase letters, digits and dashes (2 to 27)")
        elif {name, f"{name}{READ_SUFFIX}"} & taken_names:  # PROJECT_NAME is lower case
            problems.append(f"{where}: its groups ({name}, {name}{READ_SUFFIX}) need names no login has")
        if not isinstance(proj, dict):
            problems.append(f"{where}: must be a mapping")
            continue
        for key in _sorted_keys(set(proj) - PROJECT_KEYS):
            problems.append(f"{where}.{key}: unknown key")
        for key in ("gid", "read_gid"):
            gid = proj.get(key)
            if not isinstance(gid, int) or isinstance(gid, bool) or gid < uid_min:
                problems.append(f"{where}.{key}: must be an integer >= {uid_min}")
            elif gid in own:
                problems.append(f"{where}.{key}: {gid} is the GID of {own[gid]}'s own group")
            elif gid in gids:
                problems.append(f"{where}.{key}: {gid} is also {gids[gid]}'s")
            else:
                gids[gid] = f"{name}.{key}"
        seen = {}
        for role in PROJECT_ROLES:
            names = proj.get(role) or []
            if not isinstance(names, list):
                problems.append(f"{where}.{role}: must be a list of logins")
                continue
            for login in names:
                if not isinstance(login, str):  # unquoted no, on, 1e3: YAML's, not a name
                    problems.append(f"{where}.{role}: {logins.problem(login)}")
                    continue
                if login not in active:
                    problems.append(f"{where}.{role}: {login} is not an active person of the roster")
                if login in seen:
                    problems.append(f"{where}: {login} is listed as {seen[login]} and {role}; one role each")
                seen.setdefault(login, role)
        if not proj.get("owners"):
            problems.append(f"{where}.owners: at least one owner")
        if not isinstance(proj.get("purpose", ""), str):
            problems.append(f"{where}.purpose: must be text")
        if proj.get("place", "home") not in PROJECT_PLACES:
            problems.append(f"{where}.place: one of {', '.join(PROJECT_PLACES)}")
    return problems


def people_projects_at(projects, place):
    """The projects (roster `projects`) whose folder lives at PLACE (PROJECT_PLACES; home
    when a project names none)."""
    if place not in PROJECT_PLACES:
        raise ValueError(f"people_projects_at: {place!r} is not one of {', '.join(PROJECT_PLACES)}")
    return {n: p for n, p in (projects or {}).items() if (p or {}).get("place", "home") == place}


def people_groups(groups, people, attributes=None):
    """GROUPS (directory_groups) with each one's members worked out, for
    directory_groups_all: those it names, and where it has a rule (where: {lab: x}) every
    active person whose own keys say so, but those in `except`. Whoever has left is in none,
    so a person's entry in the roster is all that is written when they join or leave. A
    group that names its lab's people by hand was a second list to keep: a new person
    missed it, and one who had left stopped the deploy (2026-12-17). ATTRIBUTES, the
    roster's (attribute_values): a value it does not declare is refused, as a misspelt one
    would empty the group."""
    people, active = people or {}, _active(people)
    declared = attribute_values(attributes)
    out, problems = [], []
    for g in groups or []:
        where, out_of_it = g.get("where") or {}, list(g.get("except") or [])
        if not isinstance(where, dict) or (out_of_it and not where):
            problems.append(f"group {g.get('name')}: where is {{person key: value}}, and except goes with it")
            continue
        for key, value in where.items():
            if declared.get(key) is not None and value not in declared[key]:
                problems.append(f"group {g.get('name')}: where: {key} {value} is not declared in the roster")
        for login in sorted(set(out_of_it) - set(people)):
            problems.append(f"group {g.get('name')}: except: {login} is not in the roster")
        named = [n for n in g.get("members") or [] if n not in people or n in active]
        held = [
            n for n, p in sorted(active.items())
            if where and n not in {*named, *out_of_it} and all(p.get(k) == v for k, v in where.items())
        ]  # fmt: skip
        out.append({**{k: v for k, v in g.items() if k not in ("where", "except")}, "members": named + held})
    if problems:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError("directory_groups: " + "; ".join(problems))
    return out


def attribute_values(attributes):
    """{key: the values it may have, or None for any} of a roster's `attributes`: a list of
    keys, or a mapping of each to its values (lab: [a, b]; nothing: any)."""
    if isinstance(attributes, dict):
        return {k: list(v) if v else None for k, v in attributes.items()}
    return dict.fromkeys(attributes or [])


def people_project_groups(projects):
    """The cluster groups of each project (roster `projects`, checked by check()), for
    directory_groups_all: <name> {gid, owners and members} and <name>-read {read_gid,
    viewers}, so a role change is a membership change and never touches a file."""
    out = []
    for name, p in sorted((projects or {}).items()):
        out.append(
            {
                "name": str(name),
                "gid": p["gid"],
                "members": list(p.get("owners") or []) + list(p.get("members") or []),
            }
        )
        out.append(
            {"name": f"{name}{READ_SUFFIX}", "gid": p["read_gid"], "members": list(p.get("viewers") or [])}
        )
    return out


class EditError(ValueError):
    """A roster edit refused: the reason, or the check's problems, one per line."""


def plain_reads_as_text(value):
    """Whether VALUE written bare in YAML reads back as this text both as Ansible reads it
    (YAML 1.1: no, on and yes are booleans) and as the roster's editor does (YAML 1.2:
    1e3 is a number); 2024-01-01 is a date to both. A login that does not is quoted."""
    from ruamel.yaml.nodes import ScalarNode
    from ruamel.yaml.resolver import VersionedResolver

    return all(
        str(VersionedResolver(version=v).resolve(ScalarNode, value, (True, False))) == "tag:yaml.org,2002:str"
        for v in ((1, 1), (1, 2))
    )


def _text(value):
    """VALUE (a login) to write into the roster, quoted unless plain_reads_as_text:
    ruamel quotes only what its own YAML 1.2 would misread."""
    from ruamel.yaml.scalarstring import SingleQuotedScalarString

    return value if plain_reads_as_text(value) else SingleQuotedScalarString(value)


def _round_trip(text):
    from ruamel.yaml import YAML  # only the editors need it, not the deploy's filters

    rt = YAML()
    rt.preserve_quotes = True
    rt.indent(mapping=2, sequence=4, offset=2)
    # Never folds a long line (ruamel's default width is 80): an edit for one person
    # rewrapped a role's long description elsewhere in the file (2026-12-03).
    rt.width = 4096
    rt.explicit_start = text.lstrip().startswith("---")
    return rt, rt.load(text)


def _dump_checked(rt, doc, uid_min, exception_caps=None):
    import io

    from ruamel.yaml import YAML

    out = io.StringIO()
    rt.dump(doc, out)
    problems = check(rt.load(out.getvalue()), uid_min, exception_caps=exception_caps)
    # As the deploy reads it too: Ansible's YAML is 1.1, where a bare no or on is a boolean.
    ansible = YAML(typ="safe", pure=True)
    ansible.version = (1, 1)
    try:
        read = ansible.load(out.getvalue())
    except Exception as exc:  # a duplicate key in 1.1's reading (on and yes, both true)
        raise EditError(f"the roster as Ansible reads it (YAML 1.1): {exc}") from None
    problems += [p for p in check(read, uid_min, exception_caps=exception_caps) if p not in problems]
    if problems:
        raise EditError("\n".join(problems))
    return out.getvalue()


def taken_ids(doc, reserved=()):
    """Every ID a new person's UID or a new project's GID must not take in DOC (a roster
    document): the people's UIDs and their own groups' GIDs (people_gid), every
    project's gid and read_gid, and RESERVED (the site's system accounts and other
    cluster groups). The one set both editors read: a new person's UID is also their
    group's GID, so it never lands on a project's group or on another person's group (a
    migrated site's, numbered apart from its UIDs)."""
    people = [p for p in (doc.get("people") or {}).values() if isinstance(p, dict)]
    projects = [p for p in (doc.get("projects") or {}).values() if isinstance(p, dict)]
    found = {p.get("uid") for p in people} | {people_gid(p) for p in people}
    found |= {p.get(k) for p in projects for k in ("gid", "read_gid")}
    return {i for i in found if _id(i)} | set(reserved)


def people_reserved_ids(accounts, groups=None, shared=()):
    """Sorted IDs of the service accounts (ACCOUNTS, roles/system_accounts
    system_accounts: each its UID and its group's GID, the UID when none is given),
    their shared groups (GROUPS, system_groups: each its GID) and the site's cluster
    groups (SHARED, directory_groups: each its gid): what no person's UID or own group,
    and no new project, may take. The one list the roster's editors and check are given:
    a new person numbered as a lab's group stops the directory's deploy."""
    ids = set()
    for a in (accounts or {}).values():
        ids |= {a["uid"], a.get("gid", a["uid"])}
    ids |= {g["gid"] for g in (groups or {}).values()}
    ids |= {g["gid"] for g in shared or ()}
    return sorted(int(i) for i in ids)


class Draft(NamedTuple):
    """draft_people's result: login -> roster entry, the notes (what neither the roster nor
    the groups can say, one line each), login -> the notes about that login alone, and the
    cluster groups (directory_groups entries: {name, gid, members}) the people share."""

    people: dict
    notes: list
    about: dict
    groups: list


def _fields(text, count):
    """The lines of TEXT with COUNT colon-separated fields, and how many had another
    count (never shown: a shadow line holds a hash)."""
    rows, odd = [], 0
    for line in (text or "").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) == count:
            rows.append(parts)
        else:
            odd += 1
    return rows, odd


def _groups(rows):
    """{gid: group} and {name: group} of ROWS (`getent group` lines, split), each group
    {name, gid, members}; the first of a GID or a name, as getent answers."""
    by_gid, by_name = {}, {}
    for name, _, gid, members in rows:
        if gid.isdigit():
            entry = {"name": name, "gid": int(gid), "members": [m for m in members.split(",") if m]}
            by_gid.setdefault(int(gid), entry)
            by_name.setdefault(name, entry)
    return by_gid, by_name


def _own_group(login, a, sharers, groups, uid_min, uid_max):
    """(the gid to draft for LOGIN, or None, and the notes): their primary group's GID
    when it is their own group (named like the login, no one else's primary group, from
    UID_MIN to UID_MAX) and not their UID. GROUPS is _groups' pair, or None without a
    group file."""
    if sharers:
        return None, [
            f"{login}: primary group GID {a['gid']} is also the primary group of {', '.join(sharers)};"
            " the roster gives each person a group of their own (no gid drafted: their UID)"
        ]
    if not uid_min <= a["gid"] <= uid_max:
        return None, [
            f"{login}: primary group GID {a['gid']} is outside {uid_min} to {uid_max}, where a person's"
            " own group lies (no gid drafted: their UID)"
        ]
    if groups is None:
        return (a["gid"] if a["gid"] != a["uid"] else None), []
    by_gid, by_name = groups
    notes = []
    own = by_name.get(login)
    if own is not None and own["gid"] != a["gid"]:
        notes.append(f"{login}: group {login} (GID {own['gid']}) is not their primary group (GID {a['gid']})")
    group = by_gid.get(a["gid"])
    if group is None:
        return None, notes + [
            f"{login}: primary group GID {a['gid']} has no group entry (no gid drafted: their UID)"
        ]
    if group["name"] != login:
        return None, notes + [
            f"{login}: primary group {group['name']} (GID {a['gid']}) is not named like the login;"
            " the roster's own group is (no gid drafted: their UID)"
        ]
    return (a["gid"] if a["gid"] != a["uid"] else None), notes


def draft_people(passwd_text, group_text=None, uid_min=UID_MIN, uid_max=UID_MAX, home_root="/home",
                 shell="/bin/bash", reserved=()):  # fmt: skip
    """A roster draft of the accounts in PASSWD_TEXT (`getent passwd`) whose UID lies from
    UID_MIN to UID_MAX, with GROUP_TEXT (`getent group`, or None) to tell each one's own
    group: a Draft of {login: {uid, gid (only where it is not the uid), name (the GECOS's
    first field, where set), shell (only where it is not SHELL)}} and the notes, each a
    line naming what the roster cannot express. The password fields are never read: a
    draft holds no hash.

    The roster gives each person a group of their own, named like the login (people_gid).
    A group the people share beyond that, numbered in their range and no one's own, is a
    cluster group as the directory publishes it (directory_groups), drafted with its GID
    and its drafted members. A primary group that is not their own (shared, or named
    otherwise), a group named like the login that is not their primary group, any other
    shared group (the OS's, below UID_MIN, or one on someone's own GID), members left out
    of the draft and a home other than HOME_ROOT/<login> (None: homes are not compared) are
    notes, so nothing is dropped in silence; the person keeps their UID, and a gid only
    where it is their own group's. Without GROUP_TEXT a primary group no one else has is
    taken as their own. An account whose UID is in RESERVED (people_reserved_ids: a
    service account deepops creates in the person range) is no person: it is left out,
    with a note."""
    users, odd_users = _fields(passwd_text, 7)
    notes, about, groups = [], {}, None
    if odd_users:
        notes.append(f"passwd: {odd_users} line(s) without the 7 fields of a passwd entry, skipped")
    if group_text is not None:
        rows, odd_groups = _fields(group_text, 4)
        groups = _groups(rows)
        if odd_groups:
            notes.append(f"group: {odd_groups} line(s) without the 4 fields of a group entry, skipped")
    persons = {}
    for login, _, uid, gid, gecos, home, login_shell in users:
        if uid.isdigit() and gid.isdigit() and uid_min <= int(uid) <= uid_max:
            if int(uid) in reserved:
                notes.append(f"{login} (uid {uid}): a service account (roles/system_accounts), left out")
                continue
            persons[login] = {
                "uid": int(uid),
                "gid": int(gid),
                "gecos": gecos,
                "home": home,
                "shell": login_shell,
            }
    primary_of = {}  # gid -> the logins whose primary group it is
    for login, a in persons.items():
        primary_of.setdefault(a["gid"], []).append(login)
    out = {}
    for login, a in sorted(persons.items(), key=lambda kv: kv[1]["uid"]):
        why = logins.problem(login)
        if why:
            about[login] = [f"{login} (uid {a['uid']}): not a login the roster takes ({why}), left out"]
            notes += about[login]
            continue
        person = {"uid": a["uid"]}
        sharers = sorted(set(primary_of[a["gid"]]) - {login})
        gid, mine = _own_group(login, a, sharers, groups, uid_min, uid_max)
        if gid is not None:
            person["gid"] = gid
        name = a["gecos"].split(",")[0].strip()
        if name:
            person["name"] = name
        if a["shell"] and a["shell"] != shell:
            person["shell"] = a["shell"]
        if home_root is not None and a["home"] != f"{home_root}/{login}":
            mine.append(
                f"{login}: home {a['home']} is not {home_root}/{login}; the roster's homes are"
                " people_home_root/<login>: move it there, or set people_home_root"
            )
        out[login] = person
        about[login] = mine
        notes += mine
    own_gids = {people_gid(p): login for login, p in out.items()}
    shared = []
    for g in sorted((groups or ({}, {}))[0].values(), key=lambda g: g["gid"]):
        members = sorted(set(g["members"]) & set(out))
        others = [m for m in members if m != g["name"]]
        if not others:
            continue  # nobody's, or someone's own group with no one else in it
        where = f"group {g['name']} (GID {g['gid']})"
        if g["name"] in out and people_gid(out[g["name"]]) == g["gid"]:
            notes.append(
                f"{where}: {g['name']}'s own group, with other members ({', '.join(others)}); the"
                " roster's own group has none: share through a project instead"
            )
        elif g["gid"] < uid_min:
            notes.append(
                f"{where}: the OS's own group, with {', '.join(members)}; the directory publishes none"
                " below the person range: give what it grants through the roster's roles"
            )
        elif g["gid"] in own_gids:
            notes.append(
                f"{where}: shared by {', '.join(members)} on {own_gids[g['gid']]}'s own group's GID;"
                " renumber one of them by hand"
            )
        else:
            shared.append({"name": g["name"], "gid": g["gid"], "members": members})
            left = sorted(set(g["members"]) - set(out))
            if left:
                notes.append(f"{where}: {', '.join(left)} left out of its members, not drafted people")
    notes += [f"the draft fails the roster check: {p}" for p in check({"people": out}, uid_min, uid_max)]
    return Draft(out, notes, about, shared)


def directory_groups_text(draft):
    """DRAFT's cluster groups (draft_people) as group_vars text: directory_groups, each
    group with its GID and members as the host has them, for the site's config."""
    import io

    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    rt, _ = _round_trip("directory_groups: []\n")
    entries = CommentedSeq()
    for g in draft.groups:
        members = CommentedSeq(g["members"])
        members.fa.set_flow_style()
        entries.append(CommentedMap([("name", _text(g["name"])), ("gid", g["gid"]), ("members", members)]))
    out = io.StringIO()
    rt.dump(CommentedMap([("directory_groups", entries)]), out)
    head = (
        "# Drafted by scripts/deepops/people.py import from a host's getent group: the groups\n"
        "# its people share, as the directory publishes them (roles/directory_defaults).\n"
    )
    return head + out.getvalue()


def roster_draft_text(draft):
    """DRAFT (draft_people) as a roster file's text: the people, then the notes as
    comments ("Not expressed"), so a reviewer sees both in one place."""
    import io

    from ruamel.yaml.comments import CommentedMap

    rt, _ = _round_trip("people: {}\n")
    doc = CommentedMap()
    doc["people"] = CommentedMap()
    for login, person in draft.people.items():
        entry = CommentedMap(person)
        doc["people"][_text(login)] = entry
    out = io.StringIO()
    rt.dump(doc, out)
    head = (
        "# Drafted by scripts/deepops/people.py import from a host's getent passwd and group:\n"
        "# each person's UID and own group as the host has them. Review it, add roles,\n"
        "# accounts and the site's attributes, then check it: people.py check\n"
    )
    tail = ""
    if draft.notes:
        tail = "\n# Not expressed (the roster has no way to say these; decide each):\n" + "".join(
            f"#   {n}\n" for n in draft.notes
        )
    return head + out.getvalue() + tail


class Added(NamedTuple):
    """roster_add's result: the roster's new text and the UID it gave."""

    text: str
    uid: int


class NewProject(NamedTuple):
    """roster_project_new's result: the roster's new text and the project's two GIDs."""

    text: str
    gid: int
    read_gid: int


def roster_add(
    text,
    login,
    account=None,
    name=None,
    slack=None,
    reserved=(),
    accounts=None,
    uid_min=UID_MIN,
    own=None,
    hosts=(),
):
    """TEXT (a roster file) with LOGIN added in ACCOUNT, and the UID given: the next after
    the roster's, never one taken_ids holds (a UID, a person's or a project's GID, one in
    RESERVED: system account IDs), so it is free as a UID and as a GID: the new person's
    group has their UID (no gid written). ACCOUNT may be left out, or be one of them, where
    the roster's member_accounts give every member theirs. ACCOUNTS, when given, the
    declared Slurm accounts. OWN is {key: value} of the roster's attributes (their lab); one
    whose values the roster declares is needed, as what follows from it (a group, a bill)
    would be missing without a word. HOSTS, the only hosts they may use (none given: every
    host). The person goes beside their neighbours and every other line
    and comment stays. An Added; EditError unless the result passes check()."""
    from ruamel.yaml.comments import CommentedMap

    if account is not None and accounts is not None and account not in accounts:
        raise EditError(f"account {account} is not declared in the Slurm accounting file")
    rt, doc = _round_trip(text)
    shared = doc.get("member_accounts") or {}
    if account is None and not shared:
        raise EditError("an account is needed: the roster gives members none (member_accounts)")
    roster = doc["people"]
    if login in roster:
        raise EditError(f"{login} is already in the roster")
    own, values = dict(own or {}), attribute_values(doc.get("attributes"))
    for key in sorted(set(own) - set(values)):
        raise EditError(f"{key} is no key of this roster's people (attributes)")
    for key in [k for k, allowed in values.items() if allowed and k not in own]:
        raise EditError(f"{key} is needed, one of: {', '.join(values[key])}")
    uids = {p["uid"] for p in roster.values() if p and isinstance(p.get("uid"), int)}
    taken = taken_ids(doc, reserved)
    uid = max(uids | {uid_min - 1}) + 1
    while uid in taken:
        uid += 1
    entry = CommentedMap(uid=uid)
    if name:
        entry["name"] = name
    if slack:
        entry["slack"] = slack
    entry.update(own)
    if hosts:
        entry["hosts"] = _flow([_text(h) for h in hosts])
    if account is not None and account not in shared:
        entry["accounts"] = CommentedMap({account: CommentedMap()})
        entry["accounts"][account].fa.set_flow_style()
    roster.insert(sum(1 for other in roster if str(other) < login), _text(login), entry)
    return Added(_dump_checked(rt, doc, uid_min), uid)


def roster_leave(text, login, ends=None, uid_min=UID_MIN):
    """TEXT with LOGIN leaving: with ENDS ("YYYY-MM-DD"), their last day (the account stays
    for the grace period, see the module's doc); without, `status: left` at once: no
    roles, accounts or quota, the UID stays reserved."""
    rt, doc = _round_trip(text)
    entry = doc["people"].get(login)
    if entry is None:
        raise EditError(f"{login} is not in the roster")
    if entry.get("status") == "purged":
        raise EditError(f"{login} has been purged")
    if ends is not None:
        try:
            entry["ends"] = _date(ends)  # written as a day, unquoted
        except (TypeError, ValueError):
            raise EditError(f"ends: {ends} is not a date, YYYY-MM-DD") from None
        return _dump_checked(rt, doc, uid_min)
    for name, proj in (doc.get("projects") or {}).items():
        if project_people(proj).get(login):
            _set_role(proj, name, login, None)
    for key in ("roles", "accounts", "default_account", "disk_quota", QUOTA_EXCEPTIONS):
        entry.pop(key, None)
    entry["status"] = "left"
    return _dump_checked(rt, doc, uid_min)


def _project(doc, name):
    proj = (doc.get("projects") or {}).get(name)
    if proj is None:
        raise EditError(f"project {name} is not in the roster")
    return proj


def _set_role(proj, name, login, role):
    """LOGIN takes ROLE in PROJ (None: leaves it); the last owner never goes."""
    from ruamel.yaml.comments import CommentedSeq

    current = project_people(proj).get(login)
    if current == "owners" and role != "owners" and len(proj["owners"]) == 1:
        raise EditError(f"{login} is the only owner of project {name}: make someone else an owner first")
    if current:
        proj[current].remove(login)
        if not proj[current]:
            del proj[current]
    if role:
        if role not in proj:
            proj[role] = CommentedSeq()
            proj[role].fa.set_flow_style()
        proj[role].append(_text(login))
        # The roles stay in their order, whatever order they were added in.
        for key in [k for k in PROJECT_ROLES if k in proj]:
            proj.move_to_end(key)
        if "purpose" in proj:
            proj.move_to_end("purpose")


def roster_project_new(text, name, owners, purpose="", members=(), viewers=(), reserved=(), *, gid_min,
                       uid_min=UID_MIN, place="home"):  # fmt: skip
    """TEXT with project NAME added: OWNERS (one or more), MEMBERS and VIEWERS, and its two
    GIDs (gid, read_gid) given: the lowest free from GID_MIN (shared_projects_gid_min in
    roles/shared_space_defaults), never one taken_ids holds (a person's UID, another
    project's GID, one in RESERVED: the site's other cluster groups). A NewProject;
    EditError unless check() passes."""
    from ruamel.yaml.comments import CommentedMap

    rt, doc = _round_trip(text)
    if doc.get("projects") is None:
        doc["projects"] = CommentedMap()
    projects = doc["projects"]
    if name in projects:
        raise EditError(f"project {name} is already in the roster")
    taken = taken_ids(doc, reserved)
    free = []
    gid = gid_min
    while len(free) < 2:
        if gid not in taken:
            free.append(gid)
        gid += 1
    entry = CommentedMap(gid=free[0], read_gid=free[1])
    for role, names in (("owners", owners), ("members", members), ("viewers", viewers)):
        for login in names:
            if login not in project_people(entry):  # one role each, the first given
                _set_role(entry, name, login, role)
    if purpose:
        entry["purpose"] = purpose
    if place != "home":  # home is the default, not written
        entry["place"] = place
    projects.insert(sum(1 for other in projects if str(other) < name), name, entry)
    return NewProject(_dump_checked(rt, doc, uid_min), free[0], free[1])


def roster_project_set(text, name, login, role, uid_min=UID_MIN):
    """TEXT with LOGIN in project NAME as ROLE (owners, members or viewers), added or
    moved; None removes them. The last owner never goes."""
    if role is not None and role not in PROJECT_ROLES:
        raise EditError(f"role {role} is not one of {', '.join(PROJECT_ROLES)}")
    rt, doc = _round_trip(text)
    proj = _project(doc, name)
    current = project_people(proj).get(login)
    if current == role:
        raise EditError(f"{login} is already {role or 'out'} in project {name}")
    _set_role(proj, name, login, role)
    return _dump_checked(rt, doc, uid_min)


def roster_project_purpose(text, name, purpose, uid_min=UID_MIN):
    """TEXT with project NAME's purpose set ("" removes it)."""
    rt, doc = _round_trip(text)
    proj = _project(doc, name)
    if purpose:
        proj["purpose"] = purpose
    else:
        proj.pop("purpose", None)
    return _dump_checked(rt, doc, uid_min)


def roster_project_close(text, name, uid_min=UID_MIN):
    """TEXT without project NAME: its groups go, its folder and files stay for an
    administrator to move to an owner's home (roles/shared_space lists it)."""
    rt, doc = _round_trip(text)
    _project(doc, name)
    del doc["projects"][name]
    return _dump_checked(rt, doc, uid_min)


# --- Editing one person ------------------------------------------------------------
# Each editor takes the roster's text and returns its new text, unchanged where the
# person already is as asked (so a repeated edit changes nothing), and refuses with an
# EditError unless the result passes check().

# The order of a person's keys, as config.example/people.yml writes them: a key an editor
# adds goes before the first present key that comes after it here. A site's attributes
# (slack) sit where ATTRIBUTES is.
ATTRIBUTES = "<attributes>"
PERSON_ORDER = ("uid", "gid", "name", "shell", ATTRIBUTES, "accounts", "default_account", "roles",
                "disk_quota", "disk_quota_exceptions", "status", "ends", "ssh_keys")  # fmt: skip
# The per-person key of the temporary disk quota exceptions, {filesystem: {factor, from,
# until, reason}} (quota_exception_item); their caps are check()'s.
QUOTA_EXCEPTIONS = "disk_quota_exceptions"


def _entry(doc, login):
    entry = (doc.get("people") or {}).get(login)
    if entry is None:
        raise EditError(f"{login} is not in the roster")
    return entry


def _member_entry(doc, login, what):
    """LOGIN's entry, refused unless they are active: WHAT is for members alone."""
    entry = _entry(doc, login)
    status = entry.get("status", "active")
    if status != "active":
        raise EditError(f"{login} has {'left' if status == 'left' else 'been purged'}: {what} is for members")
    return entry


def _rank(key):
    return PERSON_ORDER.index(key if key in PERSON_ORDER else ATTRIBUTES)


def _put(entry, key, value):
    """ENTRY[KEY] = VALUE: in place where KEY is, else before the first key after it in
    PERSON_ORDER."""
    if key in entry:
        entry[key] = value
        return
    later = [i for i, k in enumerate(entry) if _rank(k) > _rank(key)]
    entry.insert(later[0] if later else len(entry), key, value)


def _new_map():
    """An empty mapping as ruamel writes it in block style."""
    from ruamel.yaml.comments import CommentedMap

    return CommentedMap()


def _flow(value):
    """VALUE (a list or a mapping) as ruamel writes it on one line: [a, b], {k: v}."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    out = CommentedSeq(value) if isinstance(value, list) else CommentedMap(value)
    out.fa.set_flow_style()
    return out


def _edited(rt, doc, uid_min, before, exception_caps=None):
    """The roster's text after an edit: BEFORE unchanged when DOC dumps as it was (no
    change), else the checked dump (its disk quota exceptions held to EXCEPTION_CAPS too,
    when given: check's)."""
    out = _dump_checked(rt, doc, uid_min, exception_caps)
    return before if _dump_plain(rt, rt.load(before)) == _dump_plain(rt, doc) else out


def _dump_plain(rt, doc):
    import io

    out = io.StringIO()
    rt.dump(doc, out)
    return out.getvalue()


def roster_stay(text, login, uid_min=UID_MIN):
    """TEXT with LOGIN's last day (`ends`) taken away: they stay a member."""
    rt, doc = _round_trip(text)
    entry = _member_entry(doc, login, "staying")
    entry.pop("ends", None)
    return _edited(rt, doc, uid_min, text)


def roster_purge(text, login, grace_days, today=None, uid_min=UID_MIN):
    """TEXT with LOGIN purged: their entry keeps its uid (and gid) and the day they left
    alone (PURGED_KEYS), so the deploy takes the rest away (the account, its directory
    entry and own group, their Slurm user) and people-purge.yml their files and traces.
    Only once their login has stopped: `status: left`, or past `ends` plus GRACE_DAYS."""
    rt, doc = _round_trip(text)
    entry = _entry(doc, login)
    status = entry.get("status", "active")
    if status == "purged":
        return text
    ends = _date(entry.get("ends"))
    if status == "active":
        if ends is None:
            raise EditError(
                f"{login} is a member: set their last day first (leave {login} --on DAY), or leave now"
            )
        stops = _date(people_login_expires(entry, grace_days))
        if _today(today) < stops:
            raise EditError(
                f"{login}'s login lasts until {stops.isoformat()} (ends {ends.isoformat()} and"
                f" people_leave_grace_days {grace_days}): purge from that day, or leave now first"
            )
    for name, proj in (doc.get("projects") or {}).items():
        if project_people(proj).get(login):
            _set_role(proj, name, login, None)
    for key in [k for k in entry if k not in ("uid", "gid")]:
        del entry[key]
    entry["status"] = "purged"
    entry["ends"] = ends or _today(today)
    return _dump_checked(rt, doc, uid_min)


def roster_accounts(text, login, add=(), remove=(), default=None, declared=None, uid_min=UID_MIN):
    """TEXT with LOGIN's own Slurm accounts changed: ADD joined, REMOVE left, DEFAULT their
    default account. An account of member_accounts is everyone's: added it is no change,
    removed it is refused. DECLARED, when given, the accounting file's accounts."""
    rt, doc = _round_trip(text)
    entry = _member_entry(doc, login, "a Slurm account")
    shared = doc.get("member_accounts") or {}
    named = [*add, *remove, *([default] if default else [])]
    for account in named:
        if declared is not None and account not in declared:
            raise EditError(f"account {account} is not declared in the Slurm accounting file")
    own = entry.get("accounts")
    for account in add:
        if account in shared or (own and account in own):
            continue
        if own is None:
            own = _new_map()
            _put(entry, "accounts", own)
        own[account] = _flow({})
    for account in remove:
        if account in shared:
            raise EditError(f"{account} is every member's account (member_accounts): no one leaves it alone")
        if own and account in own:
            del own[account]
        if entry.get("default_account") == account:
            del entry["default_account"]
    if own is not None and not own:
        del entry["accounts"]
    if default:
        if default not in set(shared) | set(entry.get("accounts") or {}):
            raise EditError(f"{default} is not one of {login}'s accounts")
        _put(entry, "default_account", default)
    return _edited(rt, doc, uid_min, text)


def roster_roles(text, login, grant=(), revoke=(), uid_min=UID_MIN):
    """TEXT with LOGIN holding the roles of GRANT and not those of REVOKE. A role another
    one requires is granted by name, never implied (check names what is missing)."""
    rt, doc = _round_trip(text)
    entry = _member_entry(doc, login, "a role") if grant else _entry(doc, login)
    declared = doc.get("roles") or {}
    for role in grant:
        if role not in declared:
            raise EditError(f"role {role} is not one of the roster's roles: {', '.join(map(str, declared))}")
    held = entry.get("roles")
    if held is None:
        held = _flow([])
    for role in grant:
        if role not in held:
            held.append(role)
    for role in revoke:
        while role in held:
            held.remove(role)
    if held:
        _put(entry, "roles", held)
    else:
        entry.pop("roles", None)
    return _edited(rt, doc, uid_min, text)


def account_qos(spec):
    """{account: its QoS list} of an accounting SPEC (the file slurm_accounting_file
    names), each inherited from the nearest parent that sets one, as Slurm resolves it."""
    accounts = (spec or {}).get("accounts") or {}

    def qos(name, seen=()):
        a = accounts.get(name) or {}
        if a.get("qos") is not None or name in seen:
            return list(a.get("qos") or [])
        parent = a.get("parent")
        return (
            qos(parent, (*seen, name))
            if parent in accounts
            else list((accounts.get("root") or {}).get("qos") or [])
        )

    return {name: qos(name) for name in accounts}


def _base_qos(doc, account, qos_of):
    """The QoS list a member of ACCOUNT has without their own: member_accounts' option for
    it, else the account's (QOS_OF, account_qos), else None (not known)."""
    shared = (doc.get("member_accounts") or {}).get(account) or {}
    if shared.get("qos") is not None:
        return list(shared["qos"])
    return None if qos_of is None or account not in qos_of else list(qos_of[account])


def qos_account(text, login, qos, grant, qos_of=None):
    """The account a QoS grant or revocation for LOGIN is about, when not named: for a
    revocation the one account whose own list holds QOS; for a grant the one account
    others in the roster are given QOS in beyond its own (QOS_OF, account_qos), else
    LOGIN's one account. EditError naming the choices otherwise."""
    doc = _round_trip(text)[1]
    entry = _entry(doc, login)
    shared = doc.get("member_accounts") or {}
    held = sorted({*shared, *(entry.get("accounts") or {})}, key=str)
    if not grant:
        found = [a for a, o in (entry.get("accounts") or {}).items() if qos in ((o or {}).get("qos") or [])]
    else:
        found = sorted({a for n, p in (doc.get("people") or {}).items() if n != login
                        for a, o in ((p or {}).get("accounts") or {}).items()
                        if qos in ((o or {}).get("qos") or []) and a in held
                        and qos not in (_base_qos(doc, a, qos_of) or [])}, key=str)  # fmt: skip
        if not found and len(held) == 1:
            found = held
    if len(found) == 1:
        return found[0]
    what = f"{login}'s accounts: {', '.join(map(str, held)) or 'none'}"
    raise EditError(f"name the account of QoS {qos} (--account), one of {what}")


def roster_qos(text, login, qos, account, grant=True, qos_of=None, declared_qos=None, uid_min=UID_MIN):
    """TEXT with QOS granted to LOGIN in ACCOUNT (GRANT) or taken from them: their own
    association's QoS list, the account's (_base_qos) with QOS added or removed. A list
    that comes back to the account's is written no more. QOS_OF: account_qos of the
    accounting file; DECLARED_QOS: its QoS in their order (qos_by_priority), which the list
    is written in."""
    rt, doc = _round_trip(text)
    entry = _member_entry(doc, login, "a QoS")
    shared = doc.get("member_accounts") or {}
    own = entry.get("accounts")
    if account not in set(shared) | set(own or {}):
        raise EditError(
            f"{login} does not hold account {account}: add it first (people.py account {login} --add {account})"
        )
    if grant and declared_qos is not None and qos not in declared_qos:
        raise EditError(f"QoS {qos} is not declared in the Slurm accounting file")
    base = _base_qos(doc, account, qos_of)
    options = (own or {}).get(account)
    current = (options or {}).get("qos")
    current = list(current) if current is not None else base
    if current is None:
        raise EditError(
            f"the QoS of account {account} are not known: no Slurm accounting file (slurm_accounting_file)"
        )
    if (qos in current) == grant:
        return text
    if not grant and qos == (options or {}).get("default_qos"):
        raise EditError(f"{qos} is {login}'s default QoS in {account}: change that first")
    new = current + [qos] if grant else [q for q in current if q != qos]
    place = {name: at for at, name in enumerate(declared_qos or ())}
    new.sort(key=lambda name: place.get(name, len(place)))
    if options is None:
        options = _flow({})
        if own is None:
            own = _new_map()
            _put(entry, "accounts", own)
        own[account] = options
    if base is not None and sorted(new) == sorted(base):
        options.pop("qos", None)
    else:
        options["qos"] = _flow(new)
    if not options and account in shared:
        del own[account]
    if own is not None and not own:
        del entry["accounts"]
    return _edited(rt, doc, uid_min, text)


def quota_exceptions(person):
    """PERSON's temporary disk quota exceptions, [{path, factor, from, until, reason}]: the
    one reading of their shape, {filesystem: {factor, from, until, reason}}."""
    items = (person or {}).get(QUOTA_EXCEPTIONS) or {}
    if not isinstance(items, dict):
        return []
    return [{"path": path, **e} for path, e in items.items() if isinstance(e, dict)]


def quota_exception_item(factor, start, until, reason):
    """One exception as the roster writes it, under its filesystem: FACTOR times the
    person's limit from START to UNTIL (days), for REASON."""
    return _flow({"factor": factor, "from": start, "until": until, "reason": reason})


def roster_quota_exception(text, login, path=None, factor=None, until=None, reason=None, revoke=False,
                           today=None, uid_min=UID_MIN, caps=None):  # fmt: skip
    """TEXT with LOGIN's disk quota exception on PATH (a filesystem) granted, FACTOR times
    their limit from today until UNTIL (a day) for REASON, one there before replaced; or,
    with REVOKE, taken away (all of theirs without PATH). The roster as it would be
    written is held to CAPS (how large, how long, how many at once: the site's
    disk_quota_exception_bounds) by check(), quota_exception_problems, as the deploy holds
    it: a grant past them is refused and nothing written."""
    rt, doc = _round_trip(text)
    entry = _member_entry(doc, login, "a quota exception") if not revoke else _entry(doc, login)
    items = entry.get(QUOTA_EXCEPTIONS)
    if revoke:
        if items:
            for key in [k for k in items if path is None or k == path]:
                del items[key]
            if not items:
                del entry[QUOTA_EXCEPTIONS]
        return _edited(rt, doc, uid_min, text)
    if not (isinstance(path, str) and path.startswith("/")):
        raise EditError(f"path: an absolute path, the filesystem the exception is on, not {path!r}")
    try:
        day = _date(until)
    except (TypeError, ValueError):
        day = None
    if day is None or day < _today(today):
        raise EditError(f"until: a day from today on (YYYY-MM-DD), not {until!r}")
    if not reason:
        raise EditError("reason: why the exception is given, for whoever reads the roster next")
    if items is None:
        items = _new_map()
        _put(entry, QUOTA_EXCEPTIONS, items)
    items[path] = quota_exception_item(factor, _today(today), day, reason)
    return _edited(rt, doc, uid_min, text, caps)


def people_quota_exceptions(people, today=None):
    """[{login, path, factor, from, until, reason, days_left}] of every exception the roster's
    active people hold, the soonest to end first; days_left below 0 once past."""
    out = []
    for login, p in sorted(_active(people).items()):
        for e in quota_exceptions(p):
            day = _date(e.get("until")) if _day_ok(e.get("until")) else None
            left = (day - _today(today)).days if day else None
            out.append(
                {"login": login, **e, "until": day.isoformat() if day else e.get("until"), "days_left": left}
            )
    return sorted(out, key=lambda e: (e["days_left"] is None, e["days_left"] or 0, e["login"]))


def person_view(roster, login, today=None, grace_days=14, qos_of=None):
    """What LOGIN holds in ROSTER, for people.py show and list: their status (active,
    leaving: an `ends` to come, ended: past it with login left, stopped: login over,
    left, purged), the days, roles, Slurm accounts with each one's QoS (and those beyond
    the account's, `extra_qos`) and default, projects, disk quota and its exceptions."""
    people = (roster or {}).get("people") or {}
    if login not in people:
        raise EditError(f"{login} is not in the roster")
    p = people[login] or {}
    status = p.get("status", "active")
    ends = _date(p.get("ends")) if _day_ok(p.get("ends")) else None
    stops = people_login_expires(p, grace_days) if status == "active" else ""
    if status == "active" and ends:
        now = _today(today)
        status = "leaving" if now <= ends else ("ended" if now < _date(stops) else "stopped")
    accounts = {}
    if status in ("active", "leaving"):  # past the end no association is held
        for name, options in _accounts(roster, p).items():
            base = _base_qos(roster, name, qos_of)
            qos = options.get("qos") if options.get("qos") is not None else base
            accounts[name] = {
                "qos": list(qos) if qos is not None else None,
                "extra_qos": [q for q in (qos or []) if base is not None and q not in base],
                "options": {k: v for k, v in options.items() if k != "qos"},
            }
    held = set(accounts)
    default = _default_account(roster, p) if len(held) > 1 else next(iter(held), None)
    projects = {n: r for n, proj in ((roster or {}).get("projects") or {}).items()
                if (r := project_people(proj or {}).get(login))}  # fmt: skip
    return {
        "login": login,
        "uid": p.get("uid"),
        "gid": people_gid(p),
        "name": p.get("name"),
        "status": status,
        "ends": ends.isoformat() if ends else None,
        "login_expires": stops or None,
        "roles": list(p.get("roles") or []),
        "accounts": accounts,
        "default_account": default,
        "projects": projects,
        "disk_quota": dict(p.get("disk_quota") or {}),
        "quota_exceptions": people_quota_exceptions({login: p}, today),  # an active person's alone
    }


def people_disk_quotas(people, filesystems):
    """{filesystem: {login: limits}} for every active person: on each of FILESYSTEMS
    ({filesystem: the site's limits there, a mapping of LIMIT_KEYS, with SITE_KEYS}) the
    site's, over them the limits of a role they hold (roles), over those their own
    disk_quota for it, its from as Unix time. Someone with none there is left out of it:
    not limited there. A person's exception there (disk_quota_exceptions) goes with their
    limits as "exception": {factor, from, until}, the days as Unix time (their local
    midnights): the tool applies it from from and drops it at until, with no deploy. One
    for a filesystem that does not limit them is refused: a factor of no limit."""
    out = _disk_limits(people, filesystems)
    for mount, limits in out.items():
        for lim in limits.values():
            if "from" in lim:  # as Unix time, the tool's reading: a day's midnight, an hour's own moment
                lim["from"] = days.moment_start(lim["from"]) if _day_ok(lim["from"]) else _bad_day(mount)
    for name, p in sorted(_active(people).items()):
        for mount, exc in sorted(((p or {}).get("disk_quota_exceptions") or {}).items()):
            if mount not in out:
                continue  # another host's filesystem
            if name not in out[mount]:
                _filter_error(
                    f"people.{name}.disk_quota_exceptions[{mount}]: {name} has no limit on {mount}"
                    " to raise (disk_quota_filesystems, their disk_quota)"
                )
            problems = _exception_shape(f"people.{name}.disk_quota_exceptions[{mount}]", exc)
            if problems:
                _filter_error("; ".join(problems))
            out[mount][name]["exception"] = {
                "factor": float(exc["factor"]),
                "from": days.day_start(exc["from"]),
                "until": days.day_start(exc["until"]),
            }
    return out


def _exception_shape(where, exc):
    """Problems of one exception EXC (a mapping of EXCEPTION_KEYS), WHERE naming it."""
    if not isinstance(exc, dict):
        return [f"{where}: a mapping of {', '.join(EXCEPTION_KEYS)}"]
    problems = [f"{where}.{k}: unknown key" for k in _sorted_keys(set(exc) - set(EXCEPTION_KEYS))]
    problems += [f"{where}.{k}: required" for k in EXCEPTION_KEYS if exc.get(k) in (None, "")]
    factor = exc.get("factor")
    if factor is not None and (
        isinstance(factor, bool) or not isinstance(factor, (int, float)) or factor <= 1
    ):
        problems.append(f"{where}.factor: a number above 1 (1.5: half as much again)")
    for k in ("from", "until"):
        if exc.get(k) in (None, ""):
            continue
        try:
            days.parse(exc[k])
        except (TypeError, ValueError):
            problems.append(f"{where}.{k}: a day, YYYY-MM-DD")
    if not problems and days.parse(exc["until"]) <= days.parse(exc["from"]):
        problems.append(f"{where}.until: after from")
    if exc.get("reason") is not None and not isinstance(exc["reason"], str):
        problems.append(f"{where}.reason: text, why the exception was approved")
    return problems


def _exception_spans(people):
    """{login: [(from, until), ...]}, each active person's exceptions as days, the
    overlapping ones joined: when they hold one (on any filesystem). Exceptions whose
    shape is wrong are left out (their own problems say so)."""
    out = {}
    for name, p in _active({n: p for n, p in (people or {}).items() if isinstance(p, dict)}).items():
        spans = []
        exceptions = p.get("disk_quota_exceptions")
        for mount, exc in exceptions.items() if isinstance(exceptions, dict) else ():
            if not _exception_shape(mount, exc):
                spans.append((days.parse(exc["from"]), days.parse(exc["until"])))
        joined = []
        for start, end in sorted(spans):
            if joined and start <= joined[-1][1]:
                joined[-1] = (joined[-1][0], max(end, joined[-1][1]))
            else:
                joined.append((start, end))
        if joined:
            out[name] = joined
    return out


def _most_at_once(spans):
    """(the most people holding an exception at once, the first day it happens, who) of
    SPANS ({login: [(from, until), ...]}, each until the first day without it)."""
    starts = sorted({start for joined in spans.values() for start, _ in joined})
    best = (0, None, [])
    for day in starts:
        holding = sorted(n for n, joined in spans.items() if any(s <= day < e for s, e in joined))
        if len(holding) > best[0]:
            best = (len(holding), day, holding)
    return best


def person_teams(roster, person):
    """PERSON's teams: their own Slurm accounts in the roster (`accounts`) beyond the
    roster's member_accounts, which every member holds alike, and project_accounts, which
    are a project's. A person with none is in
    no team: only the cluster-wide cap holds them."""
    shared = {*((roster or {}).get("member_accounts") or {}), *((roster or {}).get("project_accounts") or ())}
    accounts = (person or {}).get("accounts") or {}
    return sorted(set(accounts) - shared) if isinstance(accounts, dict) else []


def quota_exception_problems(roster, caps=None):
    """Problems of the disk quota exceptions in ROSTER (people.<login>.disk_quota_exceptions:
    {filesystem: {factor, from, until, reason}}), as a list of messages; empty means
    valid. The shape always: every key of EXCEPTION_KEYS, factor a number above 1, from
    and until days (YYYY-MM-DD) with until after from, reason text. With CAPS (a mapping
    of EXCEPTION_CAPS' keys, the site's disk_quota_exception_bounds) their caps too: factor
    at most caps.factor, until at most caps.days after from, at most caps.people people
    holding one on any day, and at most caps.per_team of one team (person_teams) on any
    day. The caps are of days, never of today, so a roster that passed stays valid as
    time goes by; an exception past its until is reported (people_quota_exceptions_expired,
    the disk quota metrics), never refused here. The one validation of the shape:
    scripts/deepops/people.py and the cluster bot write it through this."""
    people = (roster or {}).get("people") if isinstance(roster, dict) else None
    if not isinstance(people, dict):
        return []
    problems = []
    for name, p in people.items():
        exceptions = (p or {}).get("disk_quota_exceptions") if isinstance(p, dict) else None
        if exceptions is None:
            continue
        where = f"people.{name}.disk_quota_exceptions"
        if not isinstance(exceptions, dict) or not all(
            isinstance(m, str) and m.startswith("/") for m in exceptions
        ):
            problems.append(
                f"{where}: filesystem -> {{{', '.join(EXCEPTION_KEYS)}}} (/data: {{factor: 1.5, ...}})"
            )
            continue
        for mount, exc in exceptions.items():
            shape = _exception_shape(f"{where}[{mount}]", exc)
            problems += shape
            if shape or caps is None:
                continue
            if exc["factor"] > float(caps["factor"]):
                problems.append(
                    f"{where}[{mount}].factor: at most {caps['factor']} (disk_quota_exception_bounds)"
                )
            span = (days.parse(exc["until"]) - days.parse(exc["from"])).days
            if span > int(caps["days"]):
                problems.append(
                    f"{where}[{mount}]: {span} days from from to until, at most {caps['days']}"
                    " (disk_quota_exception_bounds)"
                )
    if caps is None:
        return problems
    spans = _exception_spans(people)
    count, day, who = _most_at_once(spans)
    if count > int(caps["people"]):
        problems.append(
            f"disk_quota_exceptions: {count} people hold one on {day.isoformat()} ({', '.join(who)}),"
            f" at most {caps['people']} at once (disk_quota_exception_bounds)"
        )
    teams = {}
    for name in spans:
        for team in person_teams(roster, people[name]):
            teams.setdefault(team, {})[name] = spans[name]
    for team, members in sorted(teams.items()):
        count, day, who = _most_at_once(members)
        if count > int(caps["per_team"]):
            problems.append(
                f"disk_quota_exceptions: {count} people of team {team} hold one on {day.isoformat()}"
                f" ({', '.join(who)}), at most {caps['per_team']} of a team at once (disk_quota_exception_bounds)"
            )
    return problems


def people_quota_left_alone(people, logins, roles):
    """{login: person} of PEOPLE less the accounts the disk quota tool leaves as the file
    system holds them (not people: a service's, a vendor's, the last-resort ones): each
    of LOGINS, and each login holding one of ROLES. Their limits are never set nor lifted
    (roles/disk_quota); one with disk_quota_exceptions is refused, an exception of a
    limit never set."""
    roles, logins = set(roles or []), set(logins or [])
    left = {n for n, p in (people or {}).items() if n in logins or roles & set((p or {}).get("roles") or [])}
    for name in sorted(left):
        if ((people or {}).get(name) or {}).get("disk_quota_exceptions"):
            _filter_error(
                f"people.{name}.disk_quota_exceptions: {name} is left as the file system holds"
                " them (disk_quota_left_alone, disk_quota_left_alone_roles), never limited here"
            )
    return {n: p for n, p in (people or {}).items() if n not in left}


def people_quota_exceptions_expired(people, today=None):
    """[{login, filesystem, until}] of the exceptions past their until on TODAY (the
    limit is back): what the roster should drop, by login and filesystem."""
    day = _today(today)
    out = []
    for name, p in sorted((people or {}).items(), key=lambda item: str(item[0])):
        exceptions = p.get("disk_quota_exceptions") if isinstance(p, dict) else None
        if not isinstance(exceptions, dict):
            continue  # none, or a shape check() names
        for mount, exc in sorted(exceptions.items(), key=lambda item: str(item[0])):
            try:
                until = days.parse((exc or {}).get("until"))
            except (TypeError, ValueError, AttributeError):
                continue
            if until is not None and until <= day:
                out.append({"login": name, "filesystem": mount, "until": until.isoformat()})
    return out


def _disk_limits(people, filesystems):
    """people_disk_quotas without reading the days: who is limited where."""
    if not isinstance(filesystems, dict):
        from ansible.errors import AnsibleFilterError  # only under Ansible, as above

        raise AnsibleFilterError(
            f"disk_quota_filesystems is filesystem -> its limits ({{'/': {{}}}}), not {filesystems!r}"
        )
    out = {}
    for mount, entry in sorted(filesystems.items()):
        site, by_role = _site_limits(mount, entry)
        out[mount] = {}
        for name, p in sorted(_active(people).items()):
            held = sorted(set(p.get("roles") or []) & set(by_role))
            layers = (site, _role_limits(f"disk_quota_filesystems[{mount}].roles", name, held,
                                         by_role, "give that person their own disk_quota"),
                      (p.get("disk_quota") or {}).get(mount) or {})  # fmt: skip
            paired = (_paired(site), any(_paired(by_role[r]) for r in held), _paired(layers[2]))
            _counts_follow_space(mount, name, layers, paired)
            limits = {k: v for layer in layers for k, v in layer.items()}
            if any(_set(limits, k) for k in QUOTA_KEYS):
                out[mount][name] = limits
    return out


def _set(limits, key):
    return limits.get(key) not in (None, "", 0, "0")


def _paired(limits):
    """Whether LIMITS give an inode_hard with a block_hard: a file count for that space."""
    return _set(limits, "inode_hard") and _set(limits, "block_hard")


def _counts_follow_space(mount, name, layers, paired):
    """Refuse a block_hard set over a layer (LAYERS: the site's, the roles', the person's
    own) whose inode_hard went with a block_hard of its own (PAIRED): that file count was
    for the smaller space. An inode_hard given alone (a role's own count) stays."""

    def top(key):
        return max((i for i, layer in enumerate(layers) if _set(layer, key)), default=-1)

    inode, block = top("inode_hard"), top("block_hard")
    if 0 <= inode < block and paired[inode]:
        _filter_error(
            f"disk_quota_filesystems[{mount}]: {name}'s block_hard is set over one given with an"
            " inode_hard; set inode_hard beside it"
        )


def people_disk_unreported(filesystems):
    """The filesystems of FILESYSTEMS (disk_quota_filesystems) the daily disk report
    leaves out (report: false), sorted."""
    return sorted(m for m, entry in (filesystems or {}).items() if (entry or {}).get("report", True) is False)


def _filter_error(message):
    from ansible.errors import AnsibleFilterError  # only under Ansible, as above

    raise AnsibleFilterError(message)


def _site_limits(mount, entry):
    """(the site's limits, {role: limits}) of a filesystem's ENTRY, each a mapping of
    LIMIT_KEYS: anything else, or a report that is not true or false, is refused."""
    entry = entry or {}
    if not isinstance(entry, dict) or set(entry) - set(LIMIT_KEYS) - set(SITE_KEYS):
        _filter_error(f"disk_quota_filesystems[{mount}]: {', '.join(LIMIT_KEYS + SITE_KEYS)}, not {entry!r}")
    if not isinstance(entry.get("report", True), bool):
        _filter_error(f"disk_quota_filesystems[{mount}].report: true or false, not {entry['report']!r}")
    by_role = entry.get("roles") or {}
    if not isinstance(by_role, dict) or not all(
        isinstance(lim, dict) and not set(lim) - set(LIMIT_KEYS) for lim in by_role.values()
    ):
        _filter_error(f"disk_quota_filesystems[{mount}].roles: role -> a mapping of {', '.join(LIMIT_KEYS)}")
    return {k: v for k, v in entry.items() if k in LIMIT_KEYS}, by_role


def _role_limits(setting, name, held, by_role, instead):
    """The limits of the roles NAME holds (HELD) in BY_ROLE ({role: limits}, SETTING's),
    merged: two roles setting one key differently are refused, never one picked, with
    what to do INSTEAD."""
    out = {}
    for role in sorted(set(held) & set(by_role)):
        for k, v in by_role[role].items():
            if k in out and out[k] != v:
                _filter_error(f"{setting}: {name} holds roles giving {k} {out[k]!r} and {v!r}: {instead}")
            out[k] = v
    return out


def people_slice_limits(people, role_limits, today=None):
    """{login: {uid, limits}} of the members whose roles have login limits of their own in
    ROLE_LIMITS (cluster_tools_user_slice_role_limits, {role: {[Slice] directive: value}}):
    the keys those roles set, over everyone's. A weight is refused: it is what shares a
    busy node equally, so a higher quota takes only what others leave."""
    where = "cluster_tools_user_slice_role_limits"
    if not isinstance(role_limits, dict) or not all(isinstance(lim, dict) for lim in role_limits.values()):
        _filter_error(f"{where} is role -> its limits ({{admin: {{CPUQuota: 1600%}}}}), not {role_limits!r}")
    weights = sorted({k for lim in role_limits.values() for k in lim if "Weight" in str(k)})
    if weights:
        _filter_error(f"{where} sets {', '.join(weights)}: every person's weight stays equal")
    out = {}
    for name, p in sorted(_member(people, today).items()):
        limits = _role_limits(
            where, name, p.get("roles") or [], role_limits, "give both roles the same value"
        )
        if limits:
            out[name] = {"uid": p["uid"], "limits": limits}
    return out


def _day_ok(value):
    try:
        days.parse(value)
        return True
    except (TypeError, ValueError):
        return False


def _bad_day(mount):
    from ansible.errors import AnsibleFilterError

    raise AnsibleFilterError(
        f"disk_quota_filesystems {mount}: from is a day (YYYY-MM-DD) or a day and an hour (YYYY-MM-DDTHH:MM)"
    )


def people_disk_limited(people, filesystems_each):
    """Whether anyone active is limited on any filesystem of FILESYSTEMS_EACH (one
    disk_quota_filesystems per host, as people_disk_quotas reads it): what the disk
    rule needs before it warns or holds anyone (cluster_tools usage, the docs' rules).
    Announced or enforced alike, and the days unread: the docs' data reads host_vars
    as written, a day there still a template (from: "{{ a_day }}")."""
    return any(any(_disk_limits(people, fs or {}).values()) for fs in filesystems_each)


def people_check(roster, uid_min=UID_MIN, uid_max=UID_MAX, reserved_ids=(), exception_caps=None):
    """The roster unchanged, or an error listing every problem (check)."""
    from ansible.errors import AnsibleFilterError

    problems = check(roster, uid_min, uid_max, reserved_ids, exception_caps)
    if problems:
        raise AnsibleFilterError("invalid people roster:\n  " + "\n  ".join(problems))
    return roster


def _is_roster(value):
    """Whether VALUE is a roster document: a mapping whose `people` is a mapping of persons."""
    return isinstance(value, dict) and isinstance(value.get("people"), dict)


def _argument_problem(kind, value):
    """Why VALUE is not a KIND ("roster": people_roster, the whole document; "people": its
    `people` mapping, login -> person), or None. Both are mappings, so a filter given the
    other one used to read it as empty and answer for nobody: people_accounting given the
    people mapping returned no users, and an accounting run with prune then removed every
    association (2026-12-17)."""
    if kind == "roster":
        return (
            None
            if _is_roster(value)
            else "takes the roster (people_roster), a mapping with a `people` mapping"
        )
    if value is None:
        return None
    if not isinstance(value, dict) or any(p is not None and not isinstance(p, dict) for p in value.values()):
        return "takes the roster's people (login -> person), a mapping of mappings"
    if _is_roster(value) and set(value) <= TOP_KEYS:
        return "takes the roster's people (people_roster.people or people), not the whole roster"
    return None


def _typed(name, fn):
    """FN as filter NAME, refusing a first argument of the wrong kind: one named `roster` or
    `people` (the signature says which), so a filter can never read one as the other."""
    import inspect

    first = next(iter(inspect.signature(fn).parameters))
    if first not in ("roster", "people"):
        return fn

    def checked(value, *args, **kwargs):
        problem = _argument_problem(first, value)
        if problem:
            _filter_error(
                f"{name} {problem}; got {type(value).__name__} with keys {sorted(value)[:5] if isinstance(value, dict) else '-'}"
            )
        return fn(value, *args, **kwargs)

    checked.__name__, checked.__doc__ = fn.__name__, fn.__doc__
    return checked


class FilterModule:
    def filters(self):
        return {name: _typed(name, fn) for name, fn in self._filters().items()}

    @staticmethod
    def _filters():
        return {
            "people_active": people_active,
            "people_left": people_left,
            "people_purged": people_purged,
            "people_purged_accounts": people_purged_accounts,
            "people_purge_trace_paths": people_purge_trace_paths,
            "people_former": people_former,
            "people_elsewhere": people_elsewhere,
            "people_of_some_hosts": people_of_some_hosts,
            "people_purge_dates": people_purge_dates,
            "people_only": people_only,
            "people_purge_due": people_purge_due,
            "people_purge_undated": people_purge_undated,
            "people_purge_targets": people_purge_targets,
            "people_purge_owned": people_purge_owned,
            "people_with_role": people_with_role,
            "people_uids": people_uids,
            "people_attr": people_attr,
            "people_members": people_members,
            "people_ssh_keys": people_ssh_keys,
            "people_accounting": people_accounting,
            "people_local_accounts": people_local_accounts,
            "people_shells": people_shells,
            "people_subids": people_subids,
            "people_gid": people_gid,
            "people_here": people_here,
            "people_holders": people_holders,
            "people_reserved_ids": people_reserved_ids,
            "people_disk_quotas": people_disk_quotas,
            "people_disk_limited": people_disk_limited,
            "people_disk_unreported": people_disk_unreported,
            "people_quota_exception_problems": quota_exception_problems,
            "people_quota_exceptions_expired": people_quota_exceptions_expired,
            "people_quota_left_alone": people_quota_left_alone,
            "people_slice_limits": people_slice_limits,
            "people_check": people_check,
            "people_project_groups": people_project_groups,
            "people_groups": people_groups,
            "people_projects_at": people_projects_at,
            "people_login_expires": people_login_expires,
            "people_shadow_day": people_shadow_day,
            "people_leaving": people_leaving,
            "people_login_ended_uids": people_login_ended_uids,
        }
