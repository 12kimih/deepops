"""Values written into systemd unit files."""

from ansible.errors import AnsibleFilterError


def systemd_exec_arg(value):
    """One word of an Exec*= command line that systemd hands the program exactly as
    given: double-quoted, \\ and " escaped, % doubled (no specifier expands) and $
    doubled (no variable expands). systemd.service(5), Command lines; systemd.unit(5),
    Specifiers. A newline cannot be carried and is refused."""
    text = str(value)
    if "\n" in text or "\r" in text:
        raise AnsibleFilterError(f"systemd_exec_arg: a line break cannot be passed: {text!r}")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def systemd_exec_line(argv):
    """An Exec*= command line of ARGV (a list): the program as it is, each argument as
    systemd_exec_arg gives it."""
    if isinstance(argv, str) or not argv:
        raise AnsibleFilterError(f"systemd_exec_line: a non-empty list of words, not {argv!r}")
    return " ".join([str(argv[0])] + [systemd_exec_arg(word) for word in argv[1:]])


def services_installed(services):
    """The names in SERVICES (ansible_facts.services) the host has a unit for. systemd
    lists a unit another one only names (After=firewalld.service in fail2ban's), with the
    status not-found: a name merely listed is no sign that the service is there, and
    asking systemd to stop it fails."""
    if not isinstance(services, dict):
        raise AnsibleFilterError(f"services_installed: the service facts, not {services!r}")
    return sorted(name for name, unit in services.items() if unit.get("status") != "not-found")


def systemd_mount_unit(path):
    """The name of the mount unit for absolute PATH, as `systemd-escape --path --suffix=mount`
    writes it (systemd.unit(5), String Escaping for Inclusion in Unit Names): the path
    normalized (repeated and trailing slashes dropped), "/" alone as "-", each "/"
    between components as "-", every byte other than an ASCII letter, digit, ":", "_" or
    "." (and a leading ".") as \\xNN. systemd loads a mount unit only under this name."""
    text = str(path)
    if not text.startswith("/"):
        raise AnsibleFilterError(f"systemd_mount_unit: an absolute path, not {text!r}")
    parts = [p for p in text.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise AnsibleFilterError(f"systemd_mount_unit: a normalized path, not {text!r}")
    if not parts:
        return "-.mount"
    out = []
    for i, byte in enumerate("/".join(parts).encode()):
        char = chr(byte)
        if char == "/":
            out.append("-")
        elif (char.isascii() and (char.isalnum() or char in ":_.")) and not (i == 0 and char == "."):
            out.append(char)
        else:
            out.append(f"\\x{byte:02x}")
    return "".join(out) + ".mount"


# The resource-control settings that cap a cgroup's writes in the block layer
# (systemd.resource-control(5); the BlockIO names are the cgroup v1 ones).
WRITE_THROTTLES = ("IOWriteBandwidthMax", "IOWriteIOPSMax", "BlockIOWriteBandwidth")


def systemd_write_throttles(settings):
    """The keys of SETTINGS ({directive: value}, a unit's resource control) that cap its
    writes in the block layer, sorted. Such a cap holds the cgroup's buffered writeback
    while the filesystem's journal waits for it, so every other write on that filesystem
    waits behind the journal (the kernel's cgroup-v2 guide, Writeback: priority
    inversion); every local filesystem with a journal or a log is exposed. A read cap
    (IOReadBandwidthMax, IOReadIOPSMax) is not listed: it can hold the journal only while
    a call that changes the filesystem reads metadata (docs/slurm-cluster/io-fairness.md)."""
    if not isinstance(settings, dict):
        raise AnsibleFilterError(f"systemd_write_throttles: a mapping of directives, not {settings!r}")
    return sorted(k for k in settings if str(k) in WRITE_THROTTLES)


class FilterModule:
    def filters(self):
        return {
            "services_installed": services_installed,
            "systemd_exec_arg": systemd_exec_arg,
            "systemd_exec_line": systemd_exec_line,
            "systemd_mount_unit": systemd_mount_unit,
            "systemd_write_throttles": systemd_write_throttles,
        }
