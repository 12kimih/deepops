"""boots: whether the host shut down before each boot it came to, by its journal.

    boots unclean --hours 24    how many times the host went down without a shutdown and
                                was back within the hours: power lost, a crash, a reset

One reading for what takes a node out of service that keeps going down (roles/nhc
check_unclean_boots) and for what says that a host came back so (host_evidence). A host
that shuts down reaches systemd's shutdown.target, and the journal of that boot has it;
one that stopped where it stood does not. Measured on Ubuntu 24.04 and 26.04 and Rocky
Linux 9 and 10: there after a reboot, a power off and `shutdown -r`, not after a panic, a
sysrq reset, a power cut or `systemctl reboot --force`. The login records said the same
on three of them, but Ubuntu 26.04 has no `last` (util-linux without it, wtmpdb not in the
base) and nothing said that no boot was judged there.

A crash can take the journal of its whole boot with it: journald syncs every five minutes,
and a boot cut off before that may leave nothing (seen on Rocky Linux 9 and 10). So each
run of the command writes down the boot it runs in (RECORD, synced), and one written down
that the journal has no more, or without its shutdown, ended in a crash. The health check
runs before a node takes its first job, so a boot that took any is in it.

A journal file journalctl cannot read it leaves out: it says so on stderr and exits 0 (tried on
all four platforms, 2026-12). A boot written down whose file that is counts as a crash all the same:
a crash is what cuts a file short, and one of these would be missed. What journalctl said is passed on.

A host whose journal is not on disk (its root filesystem in memory) forgets each boot
with the next, and cannot be judged: said so, exit 3.
Python 3.9 or newer, standard library only.
"""

import argparse
import json
import os
import sys
import time

from . import proc
from .cli import run_main
from .exits import NoAnswer
from .files import read_state, write_atomic

JOURNAL = "/var/log/journal"
MACHINE_ID = "/etc/machine-id"
BOOT_ID = "/proc/sys/kernel/random/boot_id"
RECORD = "/var/lib/deepops/boots.json"  # {boot id: when it began (Unix time)}
KEPT = 200  # boots written down
TIMEOUT = 20
# systemd's "a unit started" (SD_MESSAGE_UNIT_STARTED, sd-messages(3)), of shutdown.target.
SHUT_DOWN = ("_PID=1", "UNIT=shutdown.target", "MESSAGE_ID=39f53479d3a045ac8e11786248231fbf")


def journal(*args, command="journalctl", told=None):
    """What journalctl prints for ARGS; what it says on stderr of a file it left out goes to the
    list TOLD, once."""
    try:
        argv = [command, "--quiet", "--no-pager", "--output=json", *args]
        done = proc.run(argv, timeout=TIMEOUT, capture_output=True, text=True)
    except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        raise NoAnswer(f"the journal was not read: {e}") from None
    if told is not None:
        told += [line for line in dict.fromkeys(done.stderr.splitlines()) if line and line not in told]
    return done.stdout


def on_disk(kept=JOURNAL, machine=MACHINE_ID):
    """Whether this host's journal outlives a boot: journald writes it there."""
    try:
        with open(machine) as f:
            return os.path.isdir(os.path.join(kept, f.read().strip()))
    except OSError:
        return False


def recorded(path=RECORD, holding=False):
    """{boot id: when it began} of the boots written down (files.read_state, HOLDING it)."""
    found = read_state(path, "boots", "only the journal's boots are known", holding) or {}
    return {k: float(v) for k, v in found.items() if isinstance(v, (int, float))}


def write_down(path=RECORD, boot_id=BOOT_ID, uptime="/proc/uptime", now=None):
    """Write down the boot this is, once."""
    with open(boot_id) as f:
        this = f.read().strip().replace("-", "")
    known = recorded(path, holding=True)
    if this in known:
        return
    with open(uptime) as f:
        began = (time.time() if now is None else now) - float(f.read().split()[0])
    last = sorted(known.items(), key=lambda kv: kv[1])[1 - KEPT :]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_atomic(path, json.dumps({**dict(last), this: round(began)}, indent=1) + "\n")


def read(command="journalctl", kept=JOURNAL, machine=MACHINE_ID, record=RECORD, told=None):
    """[(began, clean)] of the boots the journal has or RECORD, oldest first: when each began
    (Unix time) and whether the host shut down at its end; the last is this one, CLEAN None.
    One of RECORD's before the journal's first is left out: the journal has let go of it.
    TOLD, a list, takes what journalctl says of the files it left out (journal).
    NoAnswer where the journal is not kept, or does not answer."""
    if not on_disk(kept, machine):
        raise NoAnswer(f"no boot before this one can be judged: the journal is not kept on disk ({kept})")
    try:
        boots = json.loads(journal("--list-boots", command=command, told=told) or "[]")
        found = journal("--output-fields=_BOOT_ID", *SHUT_DOWN, command=command, told=told)
        ended = {json.loads(line)["_BOOT_ID"] for line in found.splitlines()}
        began = {b["boot_id"]: b["first_entry"] / 1e6 for b in sorted(boots, key=lambda b: b["index"])}
    except (ValueError, KeyError, TypeError) as e:
        raise NoAnswer(f"the journal's reply was not read: {e}") from None
    if not began:
        raise NoAnswer("the journal has no boot")
    first, this = min(began.values()), list(began)[-1]
    lost = {k: v for k, v in recorded(record).items() if k not in began and first < v < began[this]}
    before = sorted((v, k in ended) for k, v in {**began, **lost}.items() if k != this)
    return [*before, (began[this], None)]


def unclean(boots, since):
    """When the host was back (Unix time) after each end of BOOTS (read) without a shutdown,
    those since SINCE."""
    return [back for (_, clean), (back, _) in zip(boots, boots[1:]) if clean is False and back >= since]


def arguments():
    p = argparse.ArgumentParser(prog="boots", description="Whether the host shut down before its boots.")
    p.add_argument("what", choices=["unclean"], help="count the boots after no shutdown")
    p.add_argument("--hours", type=float, default=24, help="how far back (default 24)")
    return p


def main(argv=None):
    args = arguments().parse_args(argv)

    def body():
        write_down()
        told = []
        count = len(unclean(read(told=told), time.time() - args.hours * 3600))
        for line in told:
            print(f"boots: {line}", file=sys.stderr)
        print(count)

    return run_main("boots", body)


if __name__ == "__main__":
    sys.exit(main())
