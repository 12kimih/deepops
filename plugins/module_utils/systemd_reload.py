"""Whether systemd has to read its units again (systemctl daemon-reload), by systemd's own
account of when it last did. Python 3.9+, standard library only. Run on the host by
plugins/action/systemd_unit.py:

    python3 systemd_reload.py [--reload] [UNIT...]
        {"due": "why" or "", "reloaded": bool} as JSON; with --reload, systemd is reloaded
        where it is due, and a reload that fails ends this with its words

A reload was asked for at every run by whichever task started a unit, changed or not. Each
runs every generator and reads every unit again; with the file server of a mounted share
gone it takes 90 s, the generators' time limit, in which PID 1 answers nobody.

It is due when one of these holds:
  - what systemd reads was changed since it last began to read it. It keeps that moment
    (UnitsLoadTimestamp; after a boot or a daemon-reexec GeneratorsStartTimestamp, as the
    generators run first), and each entry of its unit directories (UnitPath), of theirs
    (<unit>.d, .wants, .requires) and of the files its generators read tells when it
    changed: the inode's own change time, which no copy keeps and a removal leaves on the
    directory. So a new unit, one in /etc before the package's in /usr/lib, a drop-in, a
    link made or removed and a mask are all seen;
  - it says so of the unit (NeedDaemonReload), or could not load it (LoadState). Of a unit
    linked from elsewhere too, whose file no unit directory tells of;
  - it cannot be told: systemd does not answer, or the clock was set since.

NeedDaemonReload alone misses three of these. It compares the file the unit was read from
with its age then, so it never sees one that comes before it in the unit path; up to 256 it
looks for drop-ins through the cache of the last load, so not a unit's first; and it knows
no link of .wants. What a site's own generator reads from elsewhere nobody can know here:
such a task says daemon_reload: true.
"""

import json
import os
import subprocess
import sys
import time

# systemd writes these itself, at a reload or for a unit it already has.
OWN = ("/run/systemd/generator", "/run/systemd/transient", "/system.control")
# Units for this boot alone. A package's generator may write here too, not into the
# directories systemd gives it (netplan's on Ubuntu 24.04), and so after the load began: each
# reload made the next one due. What is here is compared with the end of the last load, when
# systemd touches LOADED; one written by hand while systemd was reading may be missed.
RUNTIME = "/run/systemd/system"
LOADED = "/run/systemd/systemd-units-load"
# What systemd reads at a reload beside the units: its settings, the generators, and what the
# generators it ships read (systemd-fstab-generator, -cryptsetup-, -sysv-, -rc-local-).
ALSO = (
    "/etc/systemd/system.conf", "/etc/systemd/system.conf.d", "/usr/lib/systemd/system.conf.d",
    "/etc/systemd/system-generators", "/usr/local/lib/systemd/system-generators", "/usr/lib/systemd/system-generators",
    "/etc/systemd/system-environment-generators", "/usr/lib/systemd/system-environment-generators",
    "/etc/fstab", "/etc/crypttab", "/etc/init.d", "/etc/rc.d", "/etc/rc.local",
)  # fmt: skip
BUS = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")
TIMES = (
    "UnitsLoadTimestamp", "UnitsLoadTimestampMonotonic", "GeneratorsStartTimestamp",
    "GeneratorsStartTimestampMonotonic", "UnitsLoadFinishTimestampMonotonic",
)  # fmt: skip
# A file's time is the kernel's at its last tick, systemd's the exact one: 1 to 10 ms as the
# kernel is built (CLOCK_REALTIME_COARSE, 5). No longer than that: a package's script makes
# its unit's link and reloads some milliseconds later (deb-systemd-helper, then systemctl).
try:
    TICK = time.clock_getres(5) + 0.0005
except OSError:
    TICK = 0.01
# How far apart the two clocks may drift and count as not set.
SET = 0.02
TIMEOUT = 60
RELOAD_TIMEOUT = 300


def ask(argv, timeout=TIMEOUT):
    """What ARGV prints; ValueError with its words where it fails or does not end."""
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError(f"{' '.join(argv[:3])}: {e}") from None
    if done.returncode:
        raise ValueError(f"{' '.join(argv[:3])}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def began(times):
    """(realtime, monotonic) in seconds of when systemd last began to read its units, from
    TIMES ({property: microseconds}); (0, 0) where it does not say."""
    at, mono = times["UnitsLoadTimestamp"], times["UnitsLoadTimestampMonotonic"]
    # A boot sets no UnitsLoadTimestamp. A boot or a daemon-reexec runs the generators before
    # it reads the units, and ends with UnitsLoadFinishTimestamp, which a reload leaves alone.
    if not at or mono <= times["UnitsLoadFinishTimestampMonotonic"]:
        at, mono = times["GeneratorsStartTimestamp"], times["GeneratorsStartTimestampMonotonic"]
    return at / 1e6, mono / 1e6


def newer(path, since, now):
    """PATH or the entry of it, two levels down, that changed after SINCE; "" where none did.
    A link is looked at, never followed. A time after NOW is from before the clock was set
    back, and so from before SINCE (due() reloads where it was set since)."""

    def changed(st):
        return since < st.st_ctime <= now + TICK

    try:
        if changed(os.lstat(path)):
            return path
        entries = list(os.scandir(path)) if os.path.isdir(path) else []
    except FileNotFoundError:
        return ""
    for entry in entries:
        if changed(entry.stat(follow_symlinks=False)):
            return entry.path
        if entry.is_dir(follow_symlinks=False):
            for below in list(os.scandir(entry.path)):
                if changed(below.stat(follow_symlinks=False)):
                    return below.path
    return ""


def linked(directories):
    """The units among DIRECTORIES that are links to a file in none of them."""
    out = set()
    for directory in directories:
        for entry in list(os.scandir(directory)) if os.path.isdir(directory) else ():
            if entry.is_symlink() and "." in entry.name:
                to = os.path.normpath(os.path.join(directory, os.readlink(entry.path)))
                if to != "/dev/null" and os.path.dirname(to) not in directories:
                    out.add(entry.name)
    return out


def told(shown):
    """Why a reload is due by `systemctl show -p Id -p LoadState -p NeedDaemonReload`'s answer
    for some units, or ""."""
    for block in shown.strip().split("\n\n"):
        said = dict(line.split("=", 1) for line in block.split("\n") if "=" in line)
        # Up to 256 a masked unit that a drop-in names says yes for ever, a reload or none
        # (unit_need_daemon_reload compares its drop-ins with those of a loaded unit). That a
        # mask came or went, the unit directories tell.
        if said.get("LoadState") == "masked":
            continue
        if said.get("NeedDaemonReload") == "yes":
            return f"{said.get('Id')} changed on disk"
        if said.get("LoadState") not in ("loaded", "not-found", None):
            return f"{said.get('Id')} could not be loaded ({said['LoadState']})"
    return ""


def due(units, now=time.time, monotonic=time.monotonic, asked=ask, also=ALSO, runtime=RUNTIME, loaded=LOADED):
    """Why systemd has to read its units again before UNITS are acted on, or ""."""
    try:
        words = asked(["busctl", "get-property", *BUS, *TIMES]).split()  # a line each: "t 1798298127996799"
        if len(words) != 2 * len(TIMES):
            return "systemd does not say when it read its units"
        at, mono = began(dict(zip(TIMES, map(int, words[1::2]))))
        if not at:
            return "systemd does not say when it read its units"
        if abs((now() - monotonic()) - (at - mono)) > SET:
            return "the clock was set since systemd read its units"
        path = asked(["systemctl", "show", "--property=UnitPath", "--value"]).split()
        path = [d for d in path if not any(own in d for own in OWN)]
        if not path:
            return "systemd does not say where its units are"
        ended = os.stat(loaded).st_ctime
        for place in (*path, *also):
            changed = newer(place, ended if place == runtime else at - TICK, now())
            if changed:
                return f"{changed} changed since systemd read its units"
        names = sorted({*units, *linked(path)})
        # A template is no unit: only its instances are loaded, and its file is in the path.
        names = [name for name in names if "@." not in name]
        if names:
            shown = ["systemctl", "show", "--property=Id,LoadState,NeedDaemonReload", "--", *names]
            return told(asked(shown))
    except (OSError, ValueError) as e:
        return f"it cannot be told ({e})"
    return ""


def main(argv):
    acting, units = argv[:1] == ["--reload"], [a for a in argv if a != "--reload"]
    why = due(units)
    if why and acting:
        try:
            ask(["systemctl", "daemon-reload"], RELOAD_TIMEOUT)
        except ValueError as e:
            sys.exit(str(e))
    print(json.dumps({"due": why, "reloaded": bool(why and acting)}))


if __name__ == "__main__":
    main(sys.argv[1:])
