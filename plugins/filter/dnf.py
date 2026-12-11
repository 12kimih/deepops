"""dnf's settings for Ansible (roles/host_baseline, the RHEL family's absent pin).

    conf_text | dnf_main_excludes(marker)  -> ["excludepkgs=foo"]

dnf.conf(5): [main] holds the global settings; excludepkgs (and its older name exclude)
is a list there, and when [main] names it twice the last line wins, silently. A line
inside the block whose markers name MARKER ("# BEGIN MARKER" to "# END MARKER", as
ansible.builtin.blockinfile writes them) is the role's own.
"""

import re

_SECTION = re.compile(r"^\s*\[(?P<name>[^\]]+)\]\s*$")
_EXCLUDE = re.compile(r"^\s*(exclude|excludepkgs)\s*=", re.IGNORECASE)


def dnf_main_excludes(text, marker):
    """The lines of [main] in TEXT (dnf.conf) that set excludepkgs or exclude outside the
    block of MARKER, stripped."""
    found, section, inside = [], None, False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped == f"# BEGIN {marker}":
            inside = True
            continue
        if stripped == f"# END {marker}":
            inside = False
            continue
        heading = _SECTION.match(line)
        if heading:
            section = heading.group("name").strip()
            continue
        if section == "main" and not inside and _EXCLUDE.match(line):
            found.append(stripped)
    return found


class FilterModule:
    def filters(self):
        return {"dnf_main_excludes": dnf_main_excludes}
