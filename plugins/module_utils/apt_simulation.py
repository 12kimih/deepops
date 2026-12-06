"""apt-get's simulation (`apt-get -s`), read one way: plugins/action/repo_package.py
refuses an install that changes a held package, and plugins/filter/apt.py
(apt_held_changes) tells roles/maintenance which held stateful packages an upgrade
changes. apt-get(8) -s prints one line per action: "Inst NAME [OLD] (NEW ...)",
"Remv NAME [OLD]", "Purg NAME [OLD]", "Conf NAME (NEW ...)". Standard library only.
"""

import re
from fnmatch import fnmatchcase

_ACTION = re.compile(r"(?m)^(Inst|Remv|Purg) (\S+)(?: \[([^\]]*)\])?")


def held_changes(simulation, held):
    """The packages of HELD (shell globs) apt's SIMULATION upgrades or removes: "Inst NAME
    [OLD] (NEW ...)" (installed, so an upgrade or a downgrade), "Remv NAME", "Purg NAME".
    "Inst NAME (NEW ...)" without the installed version is a new install."""
    found = []
    for kind, name, old in _ACTION.findall(simulation or ""):
        base = name.split(":", 1)[0]
        if (kind != "Inst" or old) and any(fnmatchcase(base, g) for g in held) and base not in found:
            found.append(base)
    return found
