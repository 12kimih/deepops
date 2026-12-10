"""rpm -V's report for Ansible: the configuration files a host changed or lost.

    out.stdout_lines | rpm_config_changed('/etc/ssh/')  -> ["/etc/ssh/sshd_config", ...]

rpm(8), VERIFY OPTIONS: each line is nine result characters, an attribute marker (c for
a %config file) and the file; "S" says its size differs and "5" its digest, a "."
passed and a "?" could not be tested; a file gone is "missing" in place of the nine.
Only content counts here: a changed mode, owner or time leaves the file as the package
wrote it.
"""

import re

# A file rpm could not read ends in its error, "(Permission denied)" for one.
_LINE = re.compile(
    r"^(?P<flags>missing|[.?SM5DLUGTP]{9})\s+(?P<marker>[cdglr])?\s*(?P<path>/.*?)(?: \([^)]*\))?$"
)


def rpm_config_changed(lines, prefix="/"):
    """The %config files under PREFIX whose content differs from the package's, or that
    are gone, in the order rpm -V named them."""
    out = []
    for line in lines or []:
        m = _LINE.match(line.rstrip())
        if not m or m.group("marker") != "c" or not m.group("path").startswith(prefix):
            continue
        flags = m.group("flags")
        if flags == "missing" or flags[0] == "S" or flags[2] == "5":
            out.append(m.group("path"))
    return out


class FilterModule:
    def filters(self):
        return {"rpm_config_changed": rpm_config_changed}
