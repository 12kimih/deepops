#!/usr/bin/python
"""Plan the purge of the packages removed but not purged (dpkg state rc)."""

DOCUMENTATION = r"""
module: purge_plan
short_description: Tell the removed packages safe to purge from those something installed took over
description:
  - Reads dpkg's database and systemd, changes nothing (its task sets check_mode false,
    as every read does, so a preview has the plan too). Returns C(purge), the removed
    packages (state rc) whose purge touches nothing an installed package has, and
    C(held), the others with the reasons, as module_utils/package_purge.py reads them
    (an installed successor, a unit their postrm names that is on the host now, a
    configuration file an installed package also owns).
options:
  reviewed:
    description: Removed packages a person cleared after reading their postrm; purged whatever is read.
    type: list
    elements: str
    default: []
  admindir: {description: dpkg's database directory., type: str, default: /var/lib/dpkg}
"""

import glob
import os

from ansible.module_utils import deepops_command, dpkg_status, package_purge
from ansible.module_utils.basic import AnsibleModule

STATUS = "${db:Status-Abbrev}\t${binary:Package}\t${Replaces}\t${Conflicts}\t${Provides}\n"


def run(module, argv, ok=(0,)):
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


def script(admindir, name):
    """The package's postrm, "" without one. dpkg names it NAME.postrm or, for a
    Multi-Arch: same package, NAME:ARCH.postrm."""
    stem = glob.escape(os.path.join(admindir, "info", package_purge.base(name)))
    for path in [f"{stem}.postrm", *sorted(glob.glob(f"{stem}:*.postrm"))]:
        if os.path.isfile(path):
            with open(path, errors="replace") as f:
                return f.read()
    return ""


def owners(module, paths, installed):
    """{path: [installed packages owning it]} by `dpkg-query -S`, which names every
    package that lists the path (a removed one lists its configuration files still)."""
    found = {path: [] for path in paths}
    names = {package_purge.base(name) for name in installed}
    for start in range(0, len(paths), 200):
        out = run(module, ["dpkg-query", "-S", *paths[start : start + 200]], ok=(0, 1))
        for line in out.splitlines():
            who, sep, path = line.partition(": ")
            if not sep or path not in found:
                continue
            found[path] = sorted(
                {package_purge.base(p.strip()) for p in who.split(",")} & names | set(found[path])
            )
    return found


def aliases(path):
    """PATH and its other spelling on a merged /usr (/lib/x is /usr/lib/x): a package
    lists the one its release used, systemd reports the one it read."""
    for top in ("/lib/", "/bin/", "/sbin/", "/lib64/"):
        if path.startswith(top):
            return [path, "/usr" + path]
        if path.startswith("/usr" + top):
            return [path, path[len("/usr") :]]
    return [path]


def conffiles(module, removed, installed):
    """{removed package: {configuration file: [installed owners]}}."""
    listed = {}
    for start in range(0, len(removed), 200):
        out = run(
            module,
            ["dpkg-query", "-W", "-f", "${binary:Package}\n${Conffiles}\n", *removed[start : start + 200]],
        )
        name = None
        for line in out.splitlines():
            if line.startswith(" "):
                if name:
                    listed[name].append(line.split()[0])
            elif line.strip():
                name = line.strip()
                listed.setdefault(name, [])
    owned = owners(module, sorted({p for paths in listed.values() for p in paths}), installed)
    return {name: {path: owned.get(path, []) for path in paths} for name, paths in listed.items()}


def units(module, names, installed):
    """{unit: {"active": bool, "owners": [...]}} for the NAMES on the host now."""
    if not names:
        return {}
    rc, out, err = deepops_command.run(
        module,
        [
            "systemctl",
            "--no-pager",
            "show",
            "--property=Id,LoadState,ActiveState,FragmentPath,SourcePath",
            "--",
            *names,
        ],
    )
    if rc != 0:
        module.fail_json(msg=f"systemctl show failed ({rc}): {err.strip()}")
    seen = {}
    for block in out.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if fields.get("LoadState") == "loaded":
            seen[fields["Id"]] = fields
    files = {
        name: [p for k in ("FragmentPath", "SourcePath") if f.get(k) for p in aliases(f[k])]
        for name, f in seen.items()
    }
    owned = owners(module, sorted({p for paths in files.values() for p in paths}), installed)
    return {
        name: {
            "active": f.get("ActiveState") in ("active", "activating", "reloading"),
            "owners": sorted({o for p in files[name] for o in owned.get(p, [])}),
        }
        for name, f in seen.items()
    }


def main():
    module = AnsibleModule(
        argument_spec={
            "reviewed": {"type": "list", "elements": "str", "default": []},
            "admindir": {"type": "str", "default": "/var/lib/dpkg"},
        },
    )
    removed, installed = packages(module)
    scripts = {name: script(module.params["admindir"], name) for name in removed}
    named = sorted({unit for text in scripts.values() for unit in package_purge.script_units(text)})
    planned = package_purge.plan(
        removed,
        installed,
        scripts,
        conffiles(module, removed, installed) if removed else {},
        units(module, named, installed),
        module.params["reviewed"],
    )
    module.exit_json(changed=False, removed=sorted(removed), **planned)


if __name__ == "__main__":
    main()
