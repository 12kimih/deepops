"""The units a host is meant to keep up, read before and after a change that runs other
people's scripts (a package's removal or purge), so none is left down unseen.

    wanted(dependencies)          the units the boot target pulls in, from
                                  `systemctl list-dependencies --plain --all default.target`
    parse(show)                   {unit: {property: value}} of `systemctl show` output
    watched(shown)                {unit: {"enabled": state}} for those running now
    lost(before, shown)           ({unit: state now} no longer running, [units no longer enabled])

A package's maintainer script may stop or disable a unit that is not its own: an old
package's postrm, run at a purge long after a successor took the unit over, stopped the
accounting database (2026-12-05). A unit whose file went with the package (LoadState
not-found) is the removal's own and is not counted; one still on the host that was
running and is not, or was enabled and is not, is.
"""

import re

PROPERTIES = ("Id", "LoadState", "ActiveState", "UnitFileState", "Job")
# States a unit passes through on its way; a reader waits them out before judging.
MOVING = ("activating", "deactivating", "reloading")
ENABLED = ("enabled", "enabled-runtime")
_LISTED = re.compile(r"([A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(?:service|socket|timer|path))\s*$")


def wanted(dependencies):
    """The service, socket, timer and path units in a `systemctl list-dependencies`
    listing (one unit a line, indented; a state mark or a tree's branch may lead it)."""
    return sorted({found.group(1) for found in map(_LISTED.search, dependencies.splitlines()) if found})


def parse(show):
    """{Id: {property: value}} of `systemctl show --property=...` for several units
    (blocks parted by an empty line)."""
    units = {}
    for block in show.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if fields.get("Id"):
            units[fields["Id"]] = fields
    return units


def watched(shown):
    """The units to hold a change to: those on the host and running now."""
    return {
        name: {"enabled": fields.get("UnitFileState", "")}
        for name, fields in sorted(shown.items())
        if fields.get("LoadState") == "loaded" and fields.get("ActiveState") == "active"
    }


def starting(fields):
    """Whether a unit is on its way up: activating or reloading, or not yet active with a
    job of systemd's queued for it (a boot that has not reached it, a restart)."""
    active = fields.get("ActiveState")
    return active in ("activating", "reloading") or (
        active != "active" and fields.get("Job", "") not in ("", "0")
    )


def moving(before, shown):
    """The watched units still changing state."""
    return sorted(
        name
        for name in before
        if shown.get(name, {}).get("ActiveState") in MOVING or starting(shown.get(name, {}))
    )


def lost(before, shown):
    """(stopped, disabled) among BEFORE (watched's result): a unit still on the host that
    no longer runs (or is still stopping when judged), as {unit: its state now}, and the
    units that were enabled and are not. A unit gone with its package (not-found) is
    neither, nor is one on its way up (starting); a masked one cannot run, so it counts
    as stopped."""
    stopped, disabled = {}, []
    for name, was in sorted(before.items()):
        now = shown.get(name, {})
        load, active = now.get("LoadState", "not-found"), now.get("ActiveState", "inactive")
        if load == "not-found":
            continue
        if active != "active" and not starting(now):
            stopped[name] = "masked" if load == "masked" else active
        if was.get("enabled") in ENABLED and now.get("UnitFileState") == "disabled":
            disabled.append(name)
    return stopped, disabled
