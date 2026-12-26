"""The dnf module's account of a transaction, read one way (plugins/action/repo_package.py
for its previews and refusals, plugins/filter/packages.py for roles/host_baseline's removal
plan), as apt_simulation.py reads apt-get's simulation. Standard library only.

ansible.builtin.dnf resolves the transaction with dnf's own Base, in check mode as in a
run, and lists it in `results`: "Installed: NEVRA" for each package of dnf's install set
(an install, an upgrade's or a downgrade's new version, a reinstall) and "Removed: NEVRA"
for each of its remove set (an erased package, and the version an upgrade or a downgrade
replaces). A local file is listed apart ("Installed /path/x.rpm", no colon), its package
again under "Installed: ". NEVRA is name-[epoch:]version-release.arch (rpm(8), dnf(8)
"Specifying Packages"): the name is what is left of the last two "-".
"""

from fnmatch import fnmatchcase

INSTALLED = "Installed: "
REMOVED = "Removed: "


def nevra_name(nevra):
    """The package name of NEVRA (name-[epoch:]version-release.arch); NEVRA itself when it
    has no version and release to drop."""
    parts = str(nevra).strip().rsplit("-", 2)
    return parts[0] if len(parts) == 3 else str(nevra).strip()


def _listed(results, prefix):
    found = []
    for line in results or []:
        line = str(line)
        if line.startswith(prefix):
            name = nevra_name(line[len(prefix) :])
            if name not in found:
                found.append(name)
    return found


def install_set(results):
    """The transaction's install set, each package as its NEVRA."""
    return [str(line)[len(INSTALLED) :].strip() for line in results or [] if str(line).startswith(INSTALLED)]


def installs(results):
    """The packages the transaction installs, upgrades or downgrades to, by name."""
    return _listed(results, INSTALLED)


def removals(results):
    """The packages the transaction removes, or replaces by another version, by name."""
    return _listed(results, REMOVED)


def held_changes(results, held):
    """The installed packages of HELD (shell globs) the transaction upgrades, downgrades or
    removes: each is in its remove set (its installed version goes). A held package installed
    new is in the install set only and changes nothing that runs."""
    return [name for name in removals(results) if any(fnmatchcase(name, g) for g in held)]
