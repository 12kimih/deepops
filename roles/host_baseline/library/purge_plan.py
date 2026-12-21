#!/usr/bin/python
"""Plan a removal or purge of packages by what their maintainer scripts would do."""

DOCUMENTATION = r"""
module: purge_plan
short_description: Tell which packages a run may remove and purge by itself
description:
  - Reads dpkg's database, the packages' maintainer scripts, systemd and the file system;
    changes nothing (its task sets check_mode false, as every read does, so a preview has
    the plan too). The judgment is module_utils/package_purge.py's.
  - Without I(names), judges every removed package (state rc) for a purge. With I(names),
    judges those of them on the host, an installed one for its removal (prerm and postrm
    with remove) and its purge after it, one in rc for its purge.
  - Returns C(purge), the packages whose purge is proven their own; C(held), {name:
    reasons} of those left in rc; C(refused), {name: reasons} of installed ones whose
    removal would act on what a staying package has; C(unjudged), {name: reasons} of
    installed ones whose removal runs what is not known (removed, and reported);
    C(removing), the installed ones among I(names); C(removed), the ones in rc now.
options:
  names:
    description: Packages to judge (names as dpkg-query prints them); omitted, every one in rc.
    type: list
    elements: str
  reviewed:
    description: Packages a person cleared after reading their maintainer scripts; removed and purged whatever is read.
    type: list
    elements: str
    default: []
  units:
    description: "Units of the calling role (its own unit files) the packages' scripts may stop: it starts them again or reboots."
    type: list
    elements: str
    default: []
  kept:
    description: "{path: [components]}: files deepops components that stay write, which a purge must not delete."
    type: dict
    default: {}
  root: {description: "The installation the packages are in (dpkg --root): paths are read under it.", type: str, default: /}
  admindir: {description: "dpkg's database directory; omitted, ROOT/var/lib/dpkg.", type: str}
"""

import fnmatch
import glob
import os
import pwd

from ansible.module_utils import deepops_command, dpkg_status, package_purge
from ansible.module_utils.basic import AnsibleModule

STATUS = "${db:Status-Abbrev}\t${binary:Package}\t${Replaces}\t${Conflicts}\t${Provides}\n"


def admindir(module):
    return module.params.get("admindir") or os.path.join(module.params.get("root") or "/", "var/lib/dpkg")


def run(module, argv, ok=(0,)):
    if argv[0] == "dpkg-query":
        argv = ["dpkg-query", f"--admindir={admindir(module)}", *argv[1:]]
    rc, out, err = deepops_command.run(module, argv, environ_update={"LC_ALL": "C"})
    if rc not in ok:
        module.fail_json(msg=f"{' '.join(argv[:3])} failed ({rc}): {err.strip()}")
    return out


def packages(module):
    """(the rc packages, {installed package: its relation fields})."""
    removed, installed = [], {}
    for line in run(module, ["dpkg-query", "-W", "-f", STATUS]).splitlines():
        status, _, rest = line.partition("\t")
        name, replaces, conflicts, provides = (rest.split("\t") + ["", "", ""])[:4]
        entry = dpkg_status.parse(status)
        if entry is None:
            continue
        if dpkg_status.has(entry, dpkg_status.CONFIG_FILES):  # removed, its configuration kept
            removed.append(name)
        elif dpkg_status.has(entry, dpkg_status.KNOWN):  # installed, or on its way
            installed[name] = {"replaces": replaces, "conflicts": conflicts, "provides": provides}
    return removed, installed


def script(admin, name, kind):
    """The package's KIND script (prerm, postrm), "" without one. dpkg names it NAME.KIND
    or, for a Multi-Arch: same package, NAME:ARCH.KIND."""
    info = os.path.join(admin, "info")
    stem = glob.escape(os.path.join(info, package_purge.base(name)))
    for path in [
        os.path.join(info, f"{name}.{kind}"),
        f"{stem}.{kind}",
        *sorted(glob.glob(f"{stem}:*.{kind}")),
    ]:
        if os.path.isfile(path):
            with open(path, errors="replace") as f:
                return f.read()
    return ""


def owners(module, patterns):
    """{pattern: [packages listing a path it matches]} by `dpkg-query -S` (a removed
    package lists its configuration files still). A pattern starting with / is matched
    whole, its * and ? matching a slash too (dpkg-query(1))."""
    found = {p: set() for p in patterns}
    for start in range(0, len(patterns), 200):
        batch = patterns[start : start + 200]
        for line in run(module, ["dpkg-query", "-S", *batch], ok=(0, 1)).splitlines():
            who, sep, path = line.partition(": ")
            if not sep or line.startswith("diversion "):
                continue
            names = {package_purge.base(p.strip()) for p in who.split(",")}
            for pattern in batch:
                if path == pattern or fnmatch.fnmatchcase(path, pattern):
                    found[pattern] |= names
    return {p: sorted(n) for p, n in found.items()}


def aliases(path):
    """PATH and its other spelling on a merged /usr (/lib/x is /usr/lib/x): a package
    lists the one its release used, systemd reports the one it read."""
    for top in ("/lib/", "/bin/", "/sbin/", "/lib64/"):
        if path.startswith(top):
            return [path, "/usr" + path]
        if path.startswith("/usr" + top):
            return [path, path[len("/usr") :]]
    return [path]


def conffiles(module, names):
    """{package: {configuration file: [other packages listing it]}}."""
    listed = {}
    for start in range(0, len(names), 200):
        out = run(
            module,
            ["dpkg-query", "-W", "-f", "${binary:Package}\n${Conffiles}\n", *names[start : start + 200]],
        )
        name = None
        for line in out.splitlines():
            if line.startswith(" "):
                if name:
                    listed[name].append(line.split()[0])
            elif line.strip():
                name = line.strip()
                listed.setdefault(name, [])
    owned = owners(module, sorted({p for paths in listed.values() for p in paths}))
    return {
        name: {path: [o for o in owned.get(path, []) if o != package_purge.base(name)] for path in paths}
        for name, paths in listed.items()
    }


def units(module, names):
    """{unit, under each of its names: {"active": bool, "owners": [...]}} for the NAMES
    loaded on the host now: an alias (mysql.service of mariadb.service) answers for the
    unit it names."""
    if not names:
        return {}
    shown = run(
        module,
        ["systemctl", "--no-pager", "show", "--property=Id,Names,LoadState,ActiveState,FragmentPath,SourcePath",
         "--", *names],
    )  # fmt: skip
    seen = {}
    for block in shown.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if fields.get("LoadState") == "loaded":
            seen[fields["Id"]] = fields
    files = {
        name: [p for k in ("FragmentPath", "SourcePath") if f.get(k) for p in aliases(f[k])]
        for name, f in seen.items()
    }
    owned = owners(module, sorted({p for paths in files.values() for p in paths}))
    out = {}
    for name, f in seen.items():
        unit = {
            "active": f.get("ActiveState") in ("active", "activating", "reloading"),
            "owners": sorted({o for p in files[name] for o in owned.get(p, [])}),
        }
        for alias in {name, *f.get("Names", "").split()}:
            out[alias] = unit
    return out


def above(path):
    """The directories above PATH, nearest first, / left out."""
    found, parent = [], os.path.dirname(path.rstrip("/"))
    while parent not in ("/", ""):
        found.append(parent)
        parent = os.path.dirname(parent)
    return found


def paths(module, patterns):
    """{path: {"exists": bool, "owners": [packages listing it or what is under it],
    "above": [{"dir": each directory above it that a package lists, nearest first,
    "owners": [those packages]}]}, under either spelling of a merged /usr}."""
    root = module.params.get("root") or "/"
    asked = {p: [q for a in aliases(p) for q in (a, a.rstrip("/") + "/*")] for p in patterns}
    dirs = {p: [aliases(d) for d in above(p)] for p in patterns}
    owned = owners(
        module,
        sorted({q for qs in asked.values() for q in qs} | {a for ds in dirs.values() for d in ds for a in d}),
    )
    under = {p: os.path.join(root, p.lstrip("/")) for p in patterns}
    listing = {
        p: [{"dir": d[0], "owners": sorted({o for a in d for o in owned.get(a, [])})} for d in dirs[p]]
        for p in patterns
    }
    return {
        p: {
            "exists": bool(glob.glob(under[p])) or os.path.lexists(under[p]),
            "owners": sorted({o for q in asked[p] for o in owned.get(q, [])}),
            "above": [d for d in listing[p] if d["owners"]],
        }
        for p in patterns
    }


def running(users):
    """The USERS that run a process now (/proc/PID/status, Uid)."""
    uids = {}
    for user in users:
        try:
            uids[str(pwd.getpwnam(user).pw_uid)] = user
        except KeyError:
            continue
    found = set()
    for status in glob.glob("/proc/[0-9]*/status") if uids else []:
        try:
            with open(status) as f:
                uid = next((line.split()[1] for line in f if line.startswith("Uid:")), None)
        except OSError:  # the process ended meanwhile
            continue
        if uid in uids:
            found.add(uids[uid])
    return sorted(found)


def judged(module, names, removing, installed, reviewed, kept=None, callers=()):
    """package_purge.plan of NAMES with what it reads of the host."""
    scripts = {
        name: {kind: script(admindir(module), name, kind) for kind in ("prerm", "postrm")} for name in names
    }
    read = package_purge.wants(scripts, names)
    facts = {
        "units": units(module, read["units"]),
        "paths": paths(module, read["paths"]),
        "conffiles": conffiles(module, names) if names else {},
        "running": running(read["users"]),
        "kept": kept or {},
    }
    return package_purge.plan(names, removing, installed, scripts, facts, reviewed, callers)


def main():
    module = AnsibleModule(
        argument_spec={
            "names": {"type": "list", "elements": "str"},
            "reviewed": {"type": "list", "elements": "str", "default": []},
            "units": {"type": "list", "elements": "str", "default": []},
            "kept": {"type": "dict", "default": {}},
            "root": {"type": "str", "default": "/"},
            "admindir": {"type": "str"},
        },
    )
    removed, installed = packages(module)
    asked = module.params["names"]
    if asked is None:
        names = removed
    else:
        wanted = set(asked)  # a name without its architecture names every one
        names = [n for n in removed + list(installed) if n in wanted or package_purge.base(n) in wanted]
    removing = [n for n in names if n in installed]
    planned = judged(
        module,
        names,
        removing,
        installed,
        module.params["reviewed"],
        module.params["kept"],
        module.params["units"],
    )
    module.exit_json(changed=False, removed=sorted(removed), removing=sorted(removing), **planned)


if __name__ == "__main__":
    main()
