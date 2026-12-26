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
    policy | apt_policy_unsourced                          -> ["libssl1.0.0", ...] installed beyond every repository
    latest | dnf_unsourced(extras, upgrades)               -> ["MegaRAID_Storage_Manager", ...] the same on the RHEL family
    record | record_kept_files                             -> {"/etc/docker/daemon.json": ["docker"]} files staying components claim
    freed | packages_kept_by_pattern(protected)            -> ["linux-generic"] protected by a pattern, not one kernel's
    names | packages_versioned                             -> ["linux-image-6.8.0-90-generic"] one kernel's or driver's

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


def packages_needed_by_kept(needing, kept):
    """The packages of NEEDING ({package: the lines that name what needs it}: dnf repoquery
    --whatrequires, apt-cache rdepends --installed) that one of KEPT (names and shell
    patterns) needs, itself not going, in NEEDING's order. What apt says around the names
    ("Reverse Depends:") is no package's name."""
    patterns = [str(p) for p in kept or []]
    going = set(needing)
    left = []
    for package, lines in needing.items():
        names = {
            _base(line.strip().lstrip("|").strip()) for line in lines if len(line.strip("| ").split()) == 1
        }
        if any(fnmatchcase(n, p) for n in names - going for p in patterns):
            left.append(package)
    return left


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


# A package built for one kernel names its release (linux-image-6.8.0-90-generic,
# linux-headers-6.8.0-90, linux-modules-nvidia-580-server-open-6.8.0-151-generic), one
# for one NVIDIA driver release names that (nvidia-firmware-580-server-580.159.03).
_VERSIONED = re.compile(
    r"^linux-.+-\d+\.\d+\.\d+-\d+(?:-[a-z0-9.]+)*$|^nvidia-firmware-.+-\d+\.\d+(?:\.\d+)?$"
)


def packages_versioned(names):
    """The names of NAMES (with or without an architecture) built for one kernel release or
    one NVIDIA driver release: what apt's versioned-kernel rule keeps (the running kernel,
    the newest, the one before) or lets go as a whole."""
    return sorted({b for b in (re.sub(r":.*$", "", str(n)) for n in names or []) if _VERSIONED.match(b)})


def packages_kept_by_pattern(freed, protected):
    """Of FREED (what a removal would autoremove, names with or without an architecture),
    the names a shell pattern of PROTECTED matches and that are not built for one kernel:
    what the removal keeps, marked installed by name first, instead of being refused for
    taking it. A transitional package that alone held the kernel's metapackage
    (linux-signed-generic, linux-generic automatic beside it) is a leftover to purge, and
    the metapackage stays; a kernel's own packages must stay automatic, for apt to remove
    them with their kernel."""
    pats = [str(p) for p in protected or []]
    names = {re.sub(r":.*$", "", str(n)) for n in freed or []}
    versioned = set(packages_versioned(names))
    return sorted(n for n in names if n not in versioned and any(fnmatchcase(n, p) for p in pats))


_POLICY_PACKAGE = re.compile(r"^(\S+):$")
_POLICY_VERSION = re.compile(r"^ (\*\*\*| {3}) (\S+) -?\d+$")
_POLICY_SOURCE = re.compile(r"^ {8}-?\d+ (.+)$")
DPKG_STATUS = "/var/lib/dpkg/status"


def apt_policy_unsourced(policy):
    """The installed packages whose version no repository has and none surpasses, from
    `LC_ALL=C apt-cache policy <installed packages>` (POLICY, its text): the package is in
    no configured repository any more (apt-patterns(7) ?obsolete: a release's leftovers,
    a removed PPA's), or what is installed is newer than every version one has (a vendor's
    or a beta's .deb). apt-cache lists a package's versions highest first and the dpkg
    status file as the source of what is installed, so such a package's installed version
    (***) comes first with that file its only source. An installed version a repository
    has replaced is an update not yet taken, not one of these: it comes below the newer.
    Names as apt-cache gives them (name, or name:arch for a foreign architecture)."""
    found, name, first, versions = [], None, None, {}

    def close():
        if name is not None and first is not None and first[0] and versions[first[1]] == [DPKG_STATUS]:
            found.append(name)

    for line in str(policy or "").splitlines():
        if m := _POLICY_PACKAGE.match(line):
            close()
            name, first, versions = m.group(1), None, {}
        elif m := _POLICY_VERSION.match(line):
            versions[m.group(2)] = []
            if first is None:
                first = (m.group(1) == "***", m.group(2))
            current = m.group(2)
        elif (m := _POLICY_SOURCE.match(line)) and versions:
            versions[current].append(m.group(1).strip())
    close()
    return sorted(set(found))


def dnf_unsourced(latest, extras, upgrades):
    """apt_policy_unsourced's judgment on the RHEL family, from three dnf-repoquery(8)
    lists of "name arch evr" lines: LATEST, the newest installed version of each name and
    architecture (--installed --latest-limit 1); EXTRAS, the installed versions no enabled
    repository has (--extras); UPGRADES, the names and architectures one has a newer
    version of (--upgrades). A package is unsourced where its newest installed version is
    among the extras and no repository offers a newer one: in no repository any more, or
    newer than every version one has (a vendor's or a beta's .rpm). An older version a
    repository has replaced is an update not yet taken; an older kernel kept beside the
    newest (installonly) is the kernel's retention, not this: only the newest installed
    version of a name is judged. Names alone, as dnf takes them."""

    def rows(lines, width):
        return {tuple(line.split()[:width]) for line in lines or [] if len(line.split()) >= width}

    offered_newer = rows(upgrades, 2)
    missing = rows(extras, 3)
    return sorted(
        {n for n, a, evr in rows(latest, 3) if (n, a, evr) in missing and (n, a) not in offered_newer}
    )


def record_kept_files(record):
    """{path: [components]} of the files components that stay claim in RECORD (the host's
    component record): each file: or edit: item with an owner present or installing. A
    package that shipped such a file (nvidia-docker2 /etc/docker/daemon.json, which
    roles/docker writes) would take it along when it goes, from a component that keeps it."""
    staying = {
        name
        for name, entry in (record.get("components") or {}).items()
        if (entry or {}).get("state") in ("present", "installing")
    }
    kept = {}
    for item, owners in (record.get("items") or {}).items():
        kind, _, path = item.partition(":")
        names = sorted(staying & set(owners or []))
        if kind in ("file", "edit") and path.startswith("/") and names:
            kept[path] = sorted(set(kept.get(path, [])) | set(names))
    return kept


class FilterModule:
    def filters(self):
        return {
            "packages_protected_taken": packages_protected_taken,
            "packages_needed_by_kept": packages_needed_by_kept,
            "packages_recorded": packages_recorded,
            "packages_manual_plan": packages_manual_plan,
            "packages_named_now": packages_named_now,
            "packages_named": packages_named,
            "packages_matching": packages_matching,
            "dnf_removals": dnf_removals,
            "dnf_installs": dnf_installs,
            "release_package_kept": release_package_kept,
            "apt_policy_unsourced": apt_policy_unsourced,
            "dnf_unsourced": dnf_unsourced,
            "record_kept_files": record_kept_files,
            "packages_kept_by_pattern": packages_kept_by_pattern,
            "packages_versioned": packages_versioned,
        }
