"""A host's own disks, one filesystem made on them for one use (roles/local_disk).

use | local_disk_dirs(private)  -> [{path, source, mode}]: the places the use puts on
    the filesystem, each a directory of it bound into place
use | local_disk_mounts(private) -> [{spec, file, vfstype, mntops}]: the filesystem by
    its label at the use's root, then each of its directories bound into place, as
    fstab(5) and Warewulf's nodes.conf resources take them
use | local_disk_bind_conditions(private) -> [{path, conditions}]: each bound place and
    the conditions its mount unit is mounted on: the filesystem mounted at the use's
    root, and the directory on it
uses | local_disk_node_mounts(hostvars, nodes, on) -> {node: [fstab entries]}

A use (local_disk_uses, roles/local_disk/vars) is {label, root, options, early, dirs,
private}: the filesystem's label, where it is mounted, its mount options, whether it
is mounted before local-fs.target (early: what every service may write to, such as
/tmp), the directories it holds as {path: mode}, and the component whose
per-login instance parents (<path>-inst, roles/login_private_dirs) it holds too where
that component is on the host (private). A use with no dirs is the filesystem itself
at its root (the job directories' base).

Every entry is nofail with a device timeout: a boot that does not find the disk goes on
without it (a Warewulf node would otherwise wait in emergency mode, out of reach). Each
directory's bind is only ordered after the filesystem's mount, never made to require
it: every service with PrivateTmp= requires the mounts of /tmp and /var/tmp
(systemd.exec(5), RequiresMountsFor=), so a bind failed for a missing disk would fail
D-Bus, NetworkManager and the rest of the boot with it. The bind's conditions
(local_disk_bind_conditions, a drop-in of its mount unit) skip it instead, which leaves
the place as it was and every unit that requires it starting (systemd.unit(5),
Conditions: a unit skipped is not failed).

"""

DEVICE_TIMEOUT = "x-systemd.device-timeout=60s"
EARLY = "x-systemd.before=local-fs.target"
INSTANCE_SUFFIX = "-inst"  # roles/login_private_dirs: login_private_dirs_parents


def _name(path):
    """The directory of the filesystem that holds PATH: /var/tmp -> var-tmp."""
    return str(path).strip("/").replace("/", "-")


def local_disk_dirs(use, private=False):
    """[{path, source, mode}]: each directory of USE, its source on the filesystem and
    its mode; PRIVATE adds the per-login instance parents of each, root's with mode 0000
    as pam_namespace requires."""
    root = str(use["root"]).rstrip("/")
    dirs = [(str(path), str(mode)) for path, mode in (use.get("dirs") or {}).items()]
    if private and use.get("private"):
        dirs += [(path + INSTANCE_SUFFIX, "0000") for path, _ in list(dirs)]
    return [{"path": path, "source": f"{root}/{_name(path)}", "mode": mode} for path, mode in dirs]


def local_disk_mounts(use, private=False):
    """The fstab entries of USE: its filesystem, then its directories bound into place."""
    early = [EARLY] if use.get("early") else []
    base = {
        "spec": f"LABEL={use['label']}",
        "file": str(use["root"]),
        "vfstype": "xfs",
        "mntops": ",".join([str(use["options"]), "nofail", DEVICE_TIMEOUT, *early]),
    }
    binds = [
        {
            "spec": d["source"],
            "file": d["path"],
            "vfstype": "none",
            "mntops": ",".join(["bind", "nofail", f"x-systemd.after={use['root']}", *early]),
        }
        for d in local_disk_dirs(use, private)
    ]
    return [base, *binds]


def local_disk_bind_conditions(use, private=False):
    """[{path, conditions}]: each directory of USE bound into place, with the conditions
    its mount unit needs met to be mounted: the use's filesystem mounted at its root, the
    directory on it, and no mark that the binds wait for the next boot (USE's waits): a
    service with PrivateTmp= pulls the mounts of /tmp and /var/tmp in as it starts (a drop-in
    of the unit, written where the binds are)."""
    root = str(use["root"]).rstrip("/")
    return [
        {
            "path": d["path"],
            "conditions": [
                f"ConditionPathIsMountPoint={root}",
                f"ConditionPathIsDirectory={d['source']}",
                f"ConditionPathExists=!{use['waits']}",
            ],
        }
        for d in local_disk_dirs(use, private)
    ]


def local_disk_node_mounts(uses, hostvars, nodes, on):
    """{node: [fstab entries]}: each of NODES that names its own disks
    (local_disk_devices in its HOSTVARS) gets the mounts of the use whose component is
    on it (ON: {component: [hosts]}, for every use and every use's private component).
    A node two uses claim is refused: its disks hold one filesystem."""
    out = {}
    for node in nodes or []:
        if not (hostvars[node].get("local_disk_devices") or []):
            continue
        claims = [name for name in uses if node in (on.get(name) or [])]
        if len(claims) > 1:
            raise ValueError(f"{node}: its disks (local_disk_devices) are claimed by {' and '.join(claims)}")
        if claims:
            use = uses[claims[0]]
            out[str(node)] = local_disk_mounts(use, node in (on.get(use.get("private")) or []))
    return out


class FilterModule:
    def filters(self):
        return {
            "local_disk_dirs": local_disk_dirs,
            "local_disk_mounts": local_disk_mounts,
            "local_disk_bind_conditions": local_disk_bind_conditions,
            "local_disk_node_mounts": local_disk_node_mounts,
        }
