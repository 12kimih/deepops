"""What a package removal would take that the host needs (roles/host_baseline, tasks/absent.yml).

    removal | packages_protected_taken(named, protected)  -> ["nvidia-driver-580-server-open"]
    items | packages_recorded(desired)                     -> ["nvidia-driver-*", "munge"]
    manual | packages_manual_plan(auto, record, claimed, today, only, installs, grace)  -> what to mark, and the new record
    fact | packages_named_now                              -> {"slurm": ["munge", ...]} of this run
    record | packages_named                                -> ["munge", ...] every role names (None: no record says)
    ansible_facts.packages | packages_matching(patterns)   -> ["mariadb-server", ...] installed, by shell pattern
    result.results | dnf_removals                          -> ["httpd", ...] what the dnf module's transaction removes
    result.results | dnf_installs                          -> ["mod_ssl", ...] what it installs
    rpm_query | release_package_kept(request)              -> true where the host has the release package

REMOVAL is every package the removal takes (apt's plan, names with or without an
architecture), NAMED the absent list as given, PROTECTED the patterns the host needs
(host_baseline_protected_packages and every package a component records, either of
which may be a shell pattern: nvidia-driver-*). A package matching a protected pattern
is taken unless the absent list names it whole: a name given whole is a decision to
remove it, a pattern that happens to match it is not. The records were compared by
exact name and a pattern's matches were never checked, so removing xserver-xorg-core
would have taken the NVIDIA driver along unrefused (audit, 2026-11-23).
"""

import datetime
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
import dnf_transaction  # noqa: E402
from deepops_run import run_id  # noqa: E402


def packages_named_now(fact):
    """The packages this run's installs named, by role: the host's note
    (deepops_packages_named, plugins/action/repo_package.py) when it is this run's, not
    one the fact cache kept from an earlier run."""
    if isinstance(fact, dict) and fact.get("run") == run_id() and isinstance(fact.get("names"), dict):
        return {str(role): sorted(map(str, names)) for role, names in fact["names"].items()}
    return {}


def packages_named(record):
    """Every package a role's install names on this host (RECORD: the component record,
    its "named": {role: [package, ...]}), or None when RECORD is not one that says: no
    record (a host no play has recorded yet, a lost file) or one without "named". No
    record is not "no role names a package": read that way, every package a role
    installed would be claimed by nothing."""
    if not isinstance(record, dict) or not isinstance(record.get("named"), dict):
        return None
    return sorted({str(n) for names in record["named"].values() for n in names or []})


def packages_recorded(items, desired, released=()):
    """The packages the component records (ITEMS: {"package:<name>": [owner, ...]}) hold
    for a component that stays: one whose desired state on this host (DESIRED,
    deepops_components) is not absent. Components retired together that share a package
    (the NIS client and server, both recording yp-tools) can then go in either order; one
    absent while the other stays keeps the package protected. An owner DESIRED does not
    name counts as staying. RELEASED names the owners the removal itself is for (the
    component that is going, whatever DESIRED says: a host whose facts retire it, as a
    node without GPUs retires DCGM): their record never protects what they remove, a
    pattern they record (datacenter-gpu-manager*) least of all."""
    gone = set(released or [])
    out = []
    for item, owners in (items or {}).items():
        if str(item).startswith("package:") and any(
            (desired or {}).get(o) != "absent" and o not in gone for o in owners or []
        ):
            out.append(str(item)[len("package:") :])
    return sorted(out)


def _base(name):
    return str(name).split(":", 1)[0]


def packages_matching(installed, patterns):
    """The names of INSTALLED (package_facts' ansible_facts.packages, or a list of names)
    that a shell pattern of PATTERNS matches, sorted: rpm's reading of an absent list, as
    dpkg-query -W resolves apt's wildcards. A name no pattern matches (another release's,
    one not installed) drops out."""
    pats = [str(p) for p in patterns or []]
    return sorted({str(n) for n in installed or [] if any(fnmatchcase(str(n), p) for p in pats)})


def dnf_removals(results):
    """The packages the dnf module's transaction (its RESULTS) removes, by name
    (plugins/module_utils/dnf_transaction.py)."""
    return dnf_transaction.removals(results)


def dnf_installs(results):
    """The packages the dnf module's transaction (its RESULTS) installs, by name."""
    return dnf_transaction.installs(results)


def release_package_kept(query, request):
    """Whether the host has the vendor's release package REQUEST (package_repos_release)
    asks for, from QUERY, the result of rpm -q for the package ("FILE SIGNATURES") and its
    key's package, which fails when either is missing: signed by the request's key, and
    the version its URL names. A URL that names none (epel-release-latest-9) is met by
    any: the repository the package adds updates it from there."""
    if not isinstance(query, dict) or query.get("rc") != 0:
        return False
    name, key = str(request["name"]), str(request["fingerprint"])[-16:].lower()
    asked = str(request["url"]).rsplit("/", 1)[-1]
    named = re.match(re.escape(name) + r"-\d", asked)
    for line in str(query.get("stdout") or "").splitlines():
        have, _, signatures = line.partition(" ")
        if have.startswith(name + "-"):
            return f"key id {key}" in signatures.lower() and (not named or have == asked)
    return False


def packages_protected_taken(removal, named, protected):
    whole = {_base(n) for n in named or [] if not any(c in str(n) for c in "*?[")}
    patterns = [str(p) for p in protected or []]
    taken = []
    for name in removal or []:
        base = _base(name)
        if base in whole or base in taken:
            continue
        if any(fnmatchcase(base, p) for p in patterns):
            taken.append(base)
    return taken


def packages_manual_plan(manual, auto, record, claimed, today, only=None, installs=(), grace=None):
    """What tasks_from manual_packages does this run, from apt's marks (MANUAL and AUTO:
    apt-mark showmanual and showauto), its RECORD of earlier runs ({"marked": {name:
    day}, "named": {name: day}}), the patterns something claims (CLAIMED: the site's
    keep list, the protected packages, the components' records, the base system), the
    packages the roles' installs name (INSTALLS, packages_named; None when no record says:
    then nothing is marked or ripe, "unread" says why), TODAY (YYYY-MM-DD, the host's
    date, the one every record day is in) and GRACE (days):

        mark_auto    installed by name, claimed by nothing (and, when ONLY is given,
                     matching one of its patterns: a site names what it lets go while
                     its roles' packages are not all recorded yet): marked automatic now
        left         claimed by nothing and outside ONLY: reported, never marked
        mark_manual  marked by an earlier run, claimed since (the site keeps it, a
                     component records it): marked by name again
        named        marked by an earlier run and installed by name again since, by a
                     role's install task or a person: wanted, so kept from now on
        record       the new record: what stays marked (each with the day it was first
                     marked) and what was named again (while installed)
        ripe         of what stays marked, what was marked GRACE or more days before
                     TODAY (none when GRACE is None): what a removal may take
        unread       INSTALLS was None

    Ansible's apt module marks every package an install task names as installed by name
    at each run, present already or not, without calling it a change. A package a role
    installs and no component records would otherwise be marked automatic here and by
    name there, forever (and removed if this role ran a week after that one last did):
    being named again after the marking is the evidence that something installs it."""
    manual, auto = {_base(n) for n in manual or [] if n}, {_base(n) for n in auto or [] if n}
    unread = installs is None
    patterns = [str(p) for p in claimed or []] + [str(p) for p in installs or []]

    def is_claimed(name):
        return any(fnmatchcase(name, p) for p in patterns)

    marked_before = dict((record or {}).get("marked") or {})
    named = {n: day for n, day in ((record or {}).get("named") or {}).items() if n in manual | auto}
    named_now = sorted(n for n in marked_before if n in manual and not is_claimed(n) and n not in named)
    named.update({n: today for n in named_now})
    mark_manual = sorted(n for n in marked_before if n in auto and is_claimed(n))
    marked = {n: day for n, day in marked_before.items() if n in auto and not is_claimed(n)}
    considered = None if only is None else [str(p) for p in only]
    unclaimed = sorted(n for n in manual if not is_claimed(n) and n not in named)
    mark_auto = [
        n
        for n in unclaimed
        if not unread and (considered is None or any(fnmatchcase(n, p) for p in considered))
    ]
    marked.update({n: today for n in mark_auto})
    ripe = []
    if grace is not None and not unread:
        due = (datetime.date.fromisoformat(str(today)) - datetime.timedelta(days=int(grace))).isoformat()
        ripe = sorted(n for n, day in marked.items() if n not in mark_auto and str(day) <= due)
    return {
        "mark_auto": mark_auto,
        "left": [n for n in unclaimed if n not in mark_auto],
        "mark_manual": mark_manual,
        "named": named_now,
        "record": {"marked": dict(sorted(marked.items())), "named": dict(sorted(named.items()))},
        "ripe": ripe,
        "unread": unread,
    }


class FilterModule:
    def filters(self):
        return {
            "packages_protected_taken": packages_protected_taken,
            "packages_recorded": packages_recorded,
            "packages_manual_plan": packages_manual_plan,
            "packages_named_now": packages_named_now,
            "packages_named": packages_named,
            "packages_matching": packages_matching,
            "dnf_removals": dnf_removals,
            "dnf_installs": dnf_installs,
            "release_package_kept": release_package_kept,
        }
