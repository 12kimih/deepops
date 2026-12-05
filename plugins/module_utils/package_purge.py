"""Which removed packages (dpkg state rc) a run may purge by itself: the one reading of
what a purge would touch that something installed has since taken over.

    plan(removed, installed, scripts, conffiles, units, reviewed)
        -> {"purge": [name, ...], "held": {name: [reason, ...]}}

Purging a removed package runs its own postrm with "purge" and deletes the configuration
files it still lists (dpkg(1), Debian Policy 6.8 and 10.7.3). The script was written for
the release the package came from and runs whenever the purge happens, years later too:
an OS release upgrade leaves mariadb-server-10.6 removed beside the mariadb-server that
replaced it, and its postrm stops mariadb.service, the unit the new package runs
(2026-12-05: the accounting database went down for three hours). What dpkg and systemd
can tell of that beforehand is read here, and a package any of it names is left for a
person, with the reason:

  successor     an installed package declares Replaces, Conflicts or Provides of it: it
                took over what the removed one had (its files, and so its service and data)
  unit          its postrm names a unit that is on the host now, shipped by an installed
                package or running
  configuration a configuration file it would delete is an installed package's too

A script's other effects (a data directory it deletes, a user it removes) cannot be read
from outside it: the service guard (unit_guard) catches a unit a purge stops whatever
the cause, and a person clears a held package by name (REVIEWED) after reading its postrm.
"""

import re

# A relation field's packages: "a (<< 1), b | c:any, d" names a, b, c and d. The version
# is not weighed: a successor that replaces only older versions still took the role over.
_RELATION = re.compile(r"^\s*([a-z0-9][a-z0-9+.-]*)", re.I)
# The units a maintainer script can name: a unit's file name, or the service name its
# helpers take (invoke-rc.d NAME ACTION, service NAME ACTION, update-rc.d NAME remove).
_UNIT = re.compile(
    r"(?<![\w$@{}./-])([A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(?:service|socket|timer|path))(?![\w-])"
)
_HELPER = re.compile(
    r"\b(?:invoke-rc\.d|service|update-rc\.d)\s+((?:--?[\w=-]+\s+)*)([A-Za-z0-9][A-Za-z0-9+._-]*)\s+"
    r"(?:stop|restart|force-stop|remove|disable|purge)\b"
)


def base(name):
    """A package's name without its architecture (libc6:i386 is libc6)."""
    return name.partition(":")[0]


def relation_names(field):
    """The package names a Replaces, Conflicts or Provides field lists."""
    names = set()
    for clause in (field or "").split(","):
        for alternative in clause.split("|"):
            found = _RELATION.match(alternative)
            if found:
                names.add(found.group(1).lower())
    return names


def successors(removed, installed):
    """{removed package: [the installed packages that took it over]}. INSTALLED is
    {name: {"replaces": field, "conflicts": field, "provides": field}}."""
    taken = {}
    for name, fields in installed.items():
        for kind in ("replaces", "conflicts", "provides"):
            for other in relation_names(fields.get(kind)):
                taken.setdefault(other, set()).add(base(name))
    return {
        name: sorted(taken[base(name)] - {base(name)})
        for name in removed
        if taken.get(base(name), set()) - {base(name)}
    }


def script_units(text):
    """The units a maintainer script names, as systemd names them (a bare service name
    is NAME.service). A name held in a shell variable cannot be read and is not here."""
    units = set(_UNIT.findall(text or ""))
    for _options, name in _HELPER.findall(text or ""):
        units.add(
            name
            if "." in name and name.rsplit(".", 1)[1] in ("service", "socket", "timer", "path")
            else f"{name}.service"
        )
    return sorted(units)


def plan(removed, installed, scripts, conffiles, units, reviewed=()):
    """What to purge and what to leave. REMOVED: the rc packages. INSTALLED: as
    successors takes it. SCRIPTS: {removed package: its postrm's text}. CONFFILES:
    {removed package: {path: [the installed packages owning that path]}}. UNITS: {unit:
    {"active": bool, "owners": [installed packages shipping its file]}} for every unit on
    the host a script names. REVIEWED: packages a person cleared, purged whatever is read."""
    took = successors(removed, installed)
    cleared = {base(name) for name in reviewed}
    out = {"purge": [], "held": {}}
    for name in sorted(removed):
        reasons = []
        if took.get(name):
            reasons.append(f"{', '.join(took[name])} replaced it (Replaces, Conflicts or Provides)")
        for unit in script_units(scripts.get(name, "")):
            seen = units.get(unit)
            if not seen or not (seen.get("active") or seen.get("owners")):
                continue
            whose = f"{', '.join(seen['owners'])} ships" if seen.get("owners") else "the host runs"
            reasons.append(f"its postrm names {unit}, which {whose} now")
        for path, owners in sorted((conffiles.get(name) or {}).items()):
            if owners:
                reasons.append(f"its configuration file {path} is also {', '.join(owners)}'s")
        if reasons and base(name) not in cleared:
            out["held"][name] = reasons
        else:
            out["purge"].append(name)
    return out
