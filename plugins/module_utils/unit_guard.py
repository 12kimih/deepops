"""The units a host keeps up, read before and after a change that runs other people's
scripts (a package's removal or purge, an upgrade, a reboot), so none is left down unseen.

    snapshot(systemctl, boot_id, own)   {"boot_id", "units": {unit: {"enabled", "invocation",
                                        "boot"}}}: what runs now
    read(systemctl, names)              {unit: {property: value}} of NAMES and their triggers
    not_due(run, before, shown)         the units this boot had no occasion to run
    judge(before, shown, rebooted, buses, undue)
                                        {"stopped", "disabled", "restarted", "on_demand", "not_due"}
    gone(systemctl)                     the failed units whose unit file is gone
    package_units(listing)              the units a package's file list ships
    activatable()                       the bus names D-Bus starts on demand
    wanted(dependencies)                the units in a `systemctl list-dependencies` listing
    parse(show)                         {unit: {property: value}} of `systemctl show`

SYSTEMCTL is a callable taking systemctl's arguments and returning its output, and RUN one
taking a whole command line and returning (exit status, output), so Ansible's module and the
cluster tools (units_kept) read the host the same way.

Watched: every unit of KINDS that runs now, not only those the boot target pulls in: a
service a socket or D-Bus started (ssh by ssh.socket, polkit) is stopped by a script as
easily as one the boot started. Left out: a transient unit, one in a user's slice (logind
starts and stops those with the user's sessions), a mount systemd has no file for (made by
a program, a container or a person, which owns it), and OWN, the units the change's own
packages ship, which go with them.

Judged after the change, on the same boot: a unit still on the host that no longer runs is
STOPPED (the caller starts it again and fails), unless it starts again when asked for (a
running socket, path or automount triggers it, or D-Bus activates its bus name): then it
is ON_DEMAND, said but no fault. A failed unit is stopped whatever triggers it. A unit
running under a new invocation was RESTARTED meanwhile: said, no fault. One no longer
enabled is DISABLED. A unit whose file went with its package (not-found) is the change's
own. After a reboot (the boot id differs) only the units the boot target pulls in are
expected back, and every one runs anew. Of those, systemd's own one-shots that run only where
/usr was updated since the last boot, or at a machine's first (ldconfig, systemd-sysusers), ran
at one boot and rightly not at the next: such a unit is NOT_DUE where systemd says that the
condition for it failed (not_due), and no fault. A healthy node was drained for seven of them
minutes after its rolling update (2026-12-28). A package's maintainer script, run long after its
release, stopped the accounting database and nothing started it again (2026-12-05).
"""

import json
import os
import re

PROPERTIES = (
    "Id", "Names", "LoadState", "ActiveState", "UnitFileState", "Job", "InvocationID", "TriggeredBy",
    "BusName", "Slice", "Transient", "FragmentPath", "SourcePath", "PartOf", "BindsTo", "Requires",
    "Type", "ConditionResult",
)  # fmt: skip
# The dependencies by which a unit stops when another is stopped (systemd.unit(5):
# Requires=, BindsTo=, PartOf=): one that names a unit of the change's goes with it.
STOPS_WITH = ("Requires", "BindsTo", "PartOf")
KINDS = ("service", "socket", "timer", "path", "mount")
# States a unit passes through on its way; a reader waits them out before judging.
MOVING = ("activating", "deactivating", "reloading")
ENABLED = ("enabled", "enabled-runtime")
# The conditions that hold at some boots only, on a host nothing is wrong with (systemd.unit(5)):
# after /usr was updated, at a machine's first boot, and while the machine's id is a mount of
# its own, which it is at a boot that found none (systemd-machine-id-commit.service(8)).
OCCASIONS = ("ConditionNeedsUpdate", "ConditionFirstBoot")
MACHINE_ID = ("ConditionPathIsMountPoint", "/etc/machine-id")
# The system bus's service activation directories (dbus-daemon(1),
# <standard_system_servicedirs/>): a file named after each bus name D-Bus starts on demand.
BUS_DIRS = (
    "/usr/local/share/dbus-1/system-services",
    "/usr/share/dbus-1/system-services",
    "/lib/dbus-1/system-services",
)
_LISTED = re.compile(r"([A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(service|socket|timer|path|mount))\s*$")
_UNIT_FILE = re.compile(r"/(?:systemd/system|init\.d)/([^/]+)$")


def wanted(dependencies, kinds=("service", "socket", "timer", "path")):
    """The units of KINDS in a `systemctl list-dependencies` listing (one unit a line,
    indented; a state mark or a tree's branch may lead it)."""
    found = (_LISTED.search(line) for line in dependencies.splitlines())
    return sorted({m.group(1) for m in found if m and m.group(2) in kinds})


def parse(show):
    """{Id: {property: value}} of `systemctl show --property=...` for several units
    (blocks parted by an empty line)."""
    units = {}
    for block in show.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if fields.get("Id"):
            units[fields["Id"]] = fields
    return units


def package_units(listing):
    """The units the files of a `dpkg-query -L` LISTING ship: a unit file's name, and
    NAME.service for an init script /etc/init.d/NAME (systemd makes that unit of it)."""
    units = set()
    for line in listing.splitlines():
        found = _UNIT_FILE.search(line.strip())
        if not found:
            continue
        name = found.group(1)
        if "/init.d/" in line:
            units.add(f"{name}.service")
        elif name.rsplit(".", 1)[-1] in KINDS + ("automount", "target"):
            units.add(name)
    return sorted(units)


def activatable(dirs=BUS_DIRS):
    """The bus names D-Bus starts on demand: each activation file is named after its bus
    name with .service added (dbus-daemon(1))."""
    names = set()
    for d in dirs:
        try:
            names.update(f[: -len(".service")] for f in os.listdir(d) if f.endswith(".service"))
        except OSError:
            continue
    return sorted(names)


def _sessions(fields):
    slice_ = fields.get("Slice", "")
    return slice_ == "user.slice" or slice_.startswith("user-")


def _unowned_mount(name, fields):
    return name.endswith(".mount") and not fields.get("FragmentPath") and fields.get("SourcePath", "") in (
        "", "/proc/self/mountinfo",
    )  # fmt: skip


def with_dependents(shown, own):
    """OWN, by every name, with the units of SHOWN that systemd stops when one of them
    stops (STOPS_WITH), and theirs in turn: a driver's removal stops its persistence daemon,
    and the power cap PartOf it with it."""
    own = set(own)
    for fields in shown.values():
        names = set(fields.get("Names", "").split()) | {fields.get("Id", "")}
        if own & names:
            own |= names
    grown = True
    while grown:
        grown = False
        for name, fields in shown.items():
            names = set(fields.get("Names", "").split()) | {name}
            if names <= own:
                continue
            if own & {d for key in STOPS_WITH for d in fields.get(key, "").split()}:
                own |= names
                grown = True
    return own


def watched(shown, boot=(), own=()):
    """{unit: {"enabled", "invocation", "boot"}}: the units of SHOWN a change is held to
    (see the module's text). BOOT: the units the boot target pulls in; OWN: the change's
    own units, by any of their names."""
    own, boot = with_dependents(shown, own), set(boot)
    out = {}
    for name, fields in sorted(shown.items()):
        if fields.get("LoadState") != "loaded" or fields.get("ActiveState") != "active":
            continue
        if name.rsplit(".", 1)[-1] not in KINDS or own & set(fields.get("Names", "").split() + [name]):
            continue
        if fields.get("Transient") == "yes" or _sessions(fields):
            continue
        if _unowned_mount(name, fields) and name not in boot:
            continue
        out[name] = {
            "enabled": fields.get("UnitFileState", ""),
            "invocation": fields.get("InvocationID", ""),
            "boot": name in boot,
        }
    return out


def snapshot(systemctl, boot_id, own=()):
    """What runs now (watched), with the boot it runs in."""
    boot = wanted(systemctl("list-dependencies", "--plain", "--all", "default.target"), KINDS)
    running = [
        line.split()[0]
        for line in systemctl(
            "list-units", "--all", "--plain", "--no-legend", "--state=active", f"--type={','.join(KINDS)}"
        ).splitlines()
        if line.strip()
    ]
    names = sorted(set(boot) | set(running))
    shown = parse(systemctl("show", f"--property={','.join(PROPERTIES)}", "--", *names)) if names else {}
    return {"boot_id": boot_id, "units": watched(shown, boot, own)}


def read(systemctl, names):
    """`systemctl show` of NAMES and of the units that trigger them (whether those run
    tells a unit started on demand). It answers for a unit it does not know too."""
    if not names:
        return {}
    shown = parse(systemctl("show", f"--property={','.join(PROPERTIES)}", "--", *names))
    triggers = sorted({t for f in shown.values() for t in f.get("TriggeredBy", "").split()} - set(shown))
    if triggers:
        shown.update(parse(systemctl("show", f"--property={','.join(PROPERTIES)}", "--", *triggers)))
    return shown


def gone(systemctl):
    """The failed units with no unit file any more: systemd keeps a failed unit in its
    list after its package went (systemctl(1), reset-failed), a fault nobody can mend."""
    listed = systemctl("list-units", "--all", "--plain", "--no-legend", "--state=failed")
    rows = [line.split() for line in listed.splitlines()]
    return sorted(row[0] for row in rows if len(row) > 1 and row[1] == "not-found")


def starting(fields):
    """Whether a unit is on its way up: activating or reloading, or not yet active with a
    job of systemd's queued for it (a boot that has not reached it, a restart)."""
    active = fields.get("ActiveState")
    return active in ("activating", "reloading") or (
        active != "active" and fields.get("Job", "") not in ("", "0")
    )


def expected(before, rebooted=False):
    """The units of BEFORE expected to run: after a reboot only those the boot pulls in
    (a snapshot without the mark held only those)."""
    return {name: was for name, was in before.items() if not rebooted or was.get("boot", True)}


def moving(before, shown, rebooted=False):
    """The expected units still changing state."""
    return sorted(
        name
        for name in expected(before, rebooted)
        if shown.get(name, {}).get("ActiveState") in MOVING or starting(shown.get(name, {}))
    )


def on_demand(fields, shown, buses):
    """Whether a stopped unit starts again when asked for: a unit triggering it runs, or
    D-Bus activates its bus name."""
    if any(shown.get(t, {}).get("ActiveState") == "active" for t in fields.get("TriggeredBy", "").split()):
        return True
    return bool(fields.get("BusName")) and fields["BusName"] in buses


def _object(name):
    """The D-Bus path of the unit NAME: each byte but a letter or a digit, and a leading digit,
    as _ and its two hexadecimal digits (sd_bus_path_encode(3))."""
    return "/org/freedesktop/systemd1/unit/" + "".join(
        chr(b) if chr(b).isalnum() and b < 128 and not (i == 0 and chr(b).isdigit()) else f"_{b:02x}"
        for i, b in enumerate(name.encode())
    )


def conditions(run, name):
    """The conditions of the unit NAME as the system manager has them, each (kind, one of several
    that are enough, negated, argument, result: 1 held, -1 failed, 0 not known), or [] where it
    does not say. `systemctl show` prints them on no release ("[unprintable]")."""
    rc, out = run(
        "busctl", "--json=short", "get-property", "org.freedesktop.systemd1", _object(name),
        "org.freedesktop.systemd1.Unit", "Conditions",
    )  # fmt: skip
    try:
        return [tuple(c) for c in json.loads(out)["data"] if len(c) == 5] if rc == 0 else []
    except (ValueError, KeyError, TypeError):
        return []


def _failed(run, condition):
    """Whether CONDITION failed. The manager forgets each one's result when it is reloaded, and
    keeps the unit's alone (ConditionResult): what it no longer knows is asked anew of
    systemd-analyze, which holds one condition to the host. One nobody can ask did not fail."""
    kind, _enough, negated, argument, result = condition
    if result:
        return result < 0
    text = str(argument).replace("%", "%%")  # a specifier's mark, in a unit's own language
    return run("systemd-analyze", "condition", f"{kind}={'!' if negated else ''}{text}")[0] == 1


def _occasion(condition):
    """Whether CONDITION is one that holds at some boots only."""
    kind, _enough, negated, argument, _result = condition
    return not negated and (kind in OCCASIONS or (kind, argument) == MACHINE_ID)


def not_due(run, before, shown):
    """The units of BEFORE that did not run at this boot since it was no occasion for them: a
    one-shot nobody enabled, whose conditions systemd found not to hold, and that for a
    condition of that kind (_occasion). Every other keeps to what it was: a unit whose device or
    file is gone since the upgrade fails its condition too, and that is the fault."""
    found = []
    for name in sorted(expected(before, rebooted=True)):
        now = shown.get(name, {})
        if (now.get("LoadState"), now.get("ActiveState")) != ("loaded", "inactive"):
            continue
        if now.get("Type") != "oneshot" or now.get("ConditionResult") != "no":
            continue
        if now.get("UnitFileState") in ENABLED:
            continue
        given = conditions(run, name)
        # Each of these must hold, and of those marked | any one is enough.
        each, enough = [c for c in given if not c[1]], [c for c in given if c[1]]
        if any(_occasion(c) and _failed(run, c) for c in each) or (
            any(map(_occasion, enough)) and all(_failed(run, c) for c in enough)
        ):
            found.append(name)
    return found


def judge(before, shown, rebooted=False, buses=(), undue=()):
    """{"stopped": {unit: its state now}, "disabled": [...], "restarted": [...],
    "on_demand": [...], "not_due": [...]} among BEFORE (watched's result); UNDUE is not_due's
    answer. See the module's text."""
    out = {"stopped": {}, "disabled": [], "restarted": [], "on_demand": [], "not_due": []}
    for name, was in sorted(expected(before, rebooted).items()):
        now = shown.get(name, {})
        load, active = now.get("LoadState", "not-found"), now.get("ActiveState", "inactive")
        if load == "not-found":
            continue
        if active == "active":
            invocation = now.get("InvocationID", "")
            if not rebooted and was.get("invocation") and invocation and invocation != was["invocation"]:
                out["restarted"].append(name)
        elif not starting(now):
            if name in undue:
                out["not_due"].append(name)
            elif load != "masked" and active != "failed" and on_demand(now, shown, buses):
                out["on_demand"].append(name)
            else:
                out["stopped"][name] = "masked" if load == "masked" else active
        if was.get("enabled") in ENABLED and now.get("UnitFileState") == "disabled":
            out["disabled"].append(name)
    return out
