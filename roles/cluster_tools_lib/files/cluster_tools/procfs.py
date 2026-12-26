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
"""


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
