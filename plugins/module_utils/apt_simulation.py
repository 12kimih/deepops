"""apt-get's simulation (`apt-get -s`), read one way: plugins/action/repo_package.py
refuses an install that changes a held package, and plugins/filter/apt.py
(apt_held_changes) tells roles/maintenance which held stateful packages an upgrade
changes; plugins/filter/apt.py (apt_takes_only_metapackages) tells a removal that takes
no file anything runs from. apt-get(8) -s prints one line per action: "Inst NAME [OLD] (NEW ...)",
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


# Where a package that ships nothing but its documentation keeps it: a metapackage
# (dpkg -L lists "/." and the directories down to here, and its doc directory or link).
DOCS = "/usr/share/doc"


def removed(simulation):
    """The packages apt's SIMULATION removes or purges ("Remv NAME", "Purg NAME"), without
    an architecture."""
    return sorted(
        {name.split(":", 1)[0] for kind, name, _ in _ACTION.findall(simulation or "") if kind != "Inst"}
    )


def only_docs(listing):
    """LISTING (dpkg-query -L of some packages) holds no file outside DOCS: what they
    ship is their documentation, so removing them takes no file anything runs from."""
    for path in (line.strip() for line in (listing or "").splitlines()):
        if not path or path.startswith("package diverts") or path.startswith("diverted by"):
            continue
        if path == "/." or DOCS.startswith(path.rstrip("/") + "/") or path == DOCS:
            continue
        if not path.startswith(DOCS + "/"):
            return False
    return True


def takes_only_metapackages(simulation, listing, packages):
    """Removing PACKAGES (apt's SIMULATION of it, dpkg-query -L LISTING of them) takes
    exactly them, and they ship nothing but documentation: a userspace's metapackage whose
    dependencies another one keeps (nvidia-headless-no-dkms-* beside nvidia-driver-*)."""
    named = sorted({str(p).split(":", 1)[0] for p in packages or []})
    return bool(named) and removed(simulation) == named and only_docs(listing)
