"""What systemd-sysctl applies at boot, from `systemd-analyze cat-config sysctl.d`.

The files are printed in the order boot applies them, each after a "# <path>" header;
the last assignment of a key wins. A key is read as sysctl.d(5) reads it: "If the first
separator is a slash, remaining slashes and dots are left intact. If the first
separator is a dot, dots and slashes are interchanged", so net/ipv4/conf/eth0.100/rp_filter
and net.ipv4.conf.eth0/100.rp_filter are one key. A glob is compared as written.

text | sysctl_boot_values                    -> {key: {"value": v, "file": path}}
text | sysctl_boot_values(without=[path])    -> the same, as if the files WITHOUT were gone
text | sysctl_boot_mismatches({key: value})  -> one line per key boot sets otherwise
text | sysctl_file_settings(path)            -> {key: value} the file PATH sets
text | sysctl_superseded(path, by)           -> whether PATH sets something and every
                                                setting of it is set the same in BY
file | sysctl_hand_settings(shipped, boot, prefix)
                                             -> [{key, value, covered}] each setting a
                                                file has that its package's version
                                                (SHIPPED) lacks; covered: a file under
                                                PREFIX (deepops' own) sets the key too
ports | sysctl_port_list                     -> "22,6817-6819": a port list setting
                                                (ip_local_reserved_ports) as the kernel
                                                reads it back, so a rerun changes nothing
"""

import re

HEADER = re.compile(r"^# (/\S+\.conf)$")


def _key(key):
    """KEY as one form: dotted where no part of its path holds a dot, else the path."""
    key = key.strip().lstrip("-").strip()
    first = re.search(r"[./]", key)
    path = key.translate(str.maketrans("./", "/.")) if first and first.group() == "." else key
    parts = path.split("/")
    return path if any("." in part for part in parts) else ".".join(parts)


def _value(value):
    return " ".join(str(value).split())


def _settings(text):
    """(file, key, value) of each assignment, in the order boot applies them."""
    path = None
    for line in (text or "").splitlines():
        header = HEADER.match(line.strip())
        if header:
            path = header.group(1)
            continue
        line = line.strip()
        if not line or line[0] in "#;" or "=" not in line:
            continue
        key, value = line.split("=", 1)
        yield path, _key(key), _value(value)


def sysctl_boot_values(text, without=()):
    gone = set([without] if isinstance(without, str) else without or ())
    return {key: {"value": value, "file": path} for path, key, value in _settings(text) if path not in gone}


def sysctl_file_settings(text, path):
    return {key: value for file, key, value in _settings(text) if file == path}


def sysctl_superseded(text, path, by):
    old, new = sysctl_file_settings(text, path), sysctl_file_settings(text, by)
    return path != by and bool(old) and all(new.get(key) == value for key, value in old.items())


def sysctl_hand_settings(text, shipped, boot, prefix):
    """The settings TEXT (one file) has that SHIPPED (its package's version) lacks: what
    putting the shipped version back would drop. Each is covered when a file under
    PREFIX (deepops' own, which boot applies last) sets the key, so dropping it changes
    nothing at boot; an uncovered one would."""
    mine = dict((key, value) for _, key, value in _settings(text))
    theirs = dict((key, value) for _, key, value in _settings(shipped))
    owned = {key for path, key, _ in _settings(boot) if path and path.startswith(prefix)}
    return [
        {"key": key, "value": value, "covered": key in owned}
        for key, value in mine.items()
        if theirs.get(key) != value
    ]


def sysctl_boot_mismatches(text, wanted):
    boot = sysctl_boot_values(text)
    wrong = []
    for key, value in (wanted or {}).items():
        if value is None:  # not set by the role
            continue
        found = boot.get(_key(key))
        if found is None or found["value"] != _value(value):
            have = f"{found['value']} from {found['file']}" if found else "nothing"
            wrong.append(f"{_key(key)}: boot applies {have}, not {_value(value)}")
    return wrong


def sysctl_port_list(ports):
    """PORTS (numbers) in the form /proc/sys prints a port bitmap: sorted, a run of
    consecutive ports as FIRST-LAST, joined by commas ("" for none)."""
    runs = []
    for port in sorted({int(p) for p in ports or []}):
        if runs and port == runs[-1][1] + 1:
            runs[-1][1] = port
        else:
            runs.append([port, port])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


class FilterModule:
    def filters(self):
        return {
            "sysctl_boot_values": sysctl_boot_values,
            "sysctl_boot_mismatches": sysctl_boot_mismatches,
            "sysctl_file_settings": sysctl_file_settings,
            "sysctl_hand_settings": sysctl_hand_settings,
            "sysctl_superseded": sysctl_superseded,
            "sysctl_port_list": sysctl_port_list,
        }
