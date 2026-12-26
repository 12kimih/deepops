"""procfs: the kernel's files about processes (proc(5)), read in the one way that a
process cannot use against the reader.

A process chooses its name, and with it bytes of /proc/PID/comm, stat, status and
cmdline. The kernel cuts a name at 15 bytes, wherever that falls: a digit before five
Korean letters of three bytes each leaves the last one short, and one such process ended
every run of host-evidence with a UnicodeDecodeError, so no rule of the host was enforced
while it lived (2026-12-26). A name may also hold what str.splitlines() takes for a line's end (a
vertical tab, a file separator): "x\\vUid:\\t0" read as root's process, which the rules
leave alone. In status the kernel escapes only the newline and the backslash
(fs/proc/array.c, proc_task_name).

Nor does a reader follow a process to its files. A file server goes, or a person mounts a
filesystem of their own that sleeps (a FUSE one refuses who is outside its user namespace,
an overlay over it does not), and a stat of anything there never returns: the reader hung in
it at every run and its rules held for nobody on that host. The kernel says here what a
descriptor is and where (mounts, opened) without asking the filesystem.
"""

import os
import signal

from .cleanup import unescape_mount


def read(path):
    """PATH's text, a byte that is no UTF-8 as U+FFFD; None where it cannot be read (a
    process or cgroup gone meanwhile, or not ours to read)."""
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def lines(text):
    """The lines of TEXT (or none, of None) as the kernel ends them: at a newline alone."""
    return [line for line in (text or "").split("\n") if line]


def fields(text):
    """{name: value} of a "Name:\\tvalue" file (status, io): the first of each name, as the
    kernel writes each once and no value can add a line."""
    out = {}
    for line in lines(text):
        name, sep, value = line.partition(":")
        if sep:
            out.setdefault(name, value.strip())
    return out


def uid(status):
    """The real uid in the text of a /proc/PID/status (a setuid program changes only the
    effective one), or None without one."""
    first = fields(status).get("Uid", "").split()[:1]
    return int(first[0]) if first and first[0].isdigit() else None


def comm(proc_root, pid):
    """The name of process PID, "" once it is gone."""
    return (read(f"{proc_root}/{pid}/comm") or "").rstrip("\n")


def mounts(proc_root, pid):
    """{mount ID: (device number, mount point)} of the mounts PID sees, in the order they
    were made; none where they cannot be read. The device is what stat() gives of a file
    there as st_dev, known without asking the filesystem, which may never answer."""
    out = {}
    for line in lines(read(f"{proc_root}/{pid}/mountinfo")):
        number, _, device, _, point = (line.split(" ") + [""] * 5)[:5]
        major, _, minor = device.partition(":")
        if number.isdigit() and major.isdigit() and minor.isdigit():
            out[int(number)] = (os.makedev(int(major), int(minor)), unescape_mount(point))
    return out


def mount_above(table, path):
    """The device number of the mount of TABLE (mounts()) that PATH is on by its text: the
    longest mount point above it, the last mounted where several share one; None without."""
    best = None
    for device, point in table.values():
        above = path == point or path.startswith(point.rstrip("/") + "/")
        if above and (best is None or len(point) >= len(best[1])):
            best = (device, point)
    return best[0] if best else None


def opened(proc_root, pid, fd):
    """(open(2)'s flags, mount ID) of PID's descriptor FD, or None once it is closed: what
    a stat of it would say, without following it to a filesystem that may never answer."""
    said = fields(read(f"{proc_root}/{pid}/fdinfo/{fd}"))
    try:
        return int(said["flags"], 8), int(said["mnt_id"])
    except (KeyError, ValueError):
        return None


def signal_held(pid, sig, still):
    """SIG to the process PID if STILL() says it is one to signal. The kernel gives the number
    of a process that ended to a new one: PID is held open first (pidfd), STILL reads whose
    it is after that, and the signal goes to the one held. If it is there to take it, its
    number was nobody else's meanwhile; if not, the signal reaches nobody."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        if still():
            signal.pidfd_send_signal(fd, sig)
    except ProcessLookupError:
        pass
    finally:
        os.close(fd)
