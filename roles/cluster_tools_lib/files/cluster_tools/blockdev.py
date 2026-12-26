"""blockdev: which disk a mount is on, and the kernel's name for a block device.

    whole_disk_of(mount, sys_root)    -> MAJ:MIN of the whole block device under MOUNT, or None
    disk_of(mount, sys_root)          -> MAJ:MIN of the whole request-based disk under MOUNT
    device_name(sys_root, "8:16")     -> "sdb" (node_exporter's device label), else MAJ:MIN

Python 3.9 or newer, standard library only.
"""

import os

from . import procfs, shares


class Unusable(RuntimeError):
    """A mount iocost cannot be set for; str() says why."""


def device_number(path):
    """The st_dev of what is at PATH; a share's by the mount table, as a stat even of its
    mount point may wait for its file server."""
    if shares.own(path):
        return os.stat(path).st_dev
    return procfs.mount_above(procfs.mounts("/proc", "self"), shares.lands(path))


def _whole(mount, sys_root):
    """The sysfs directory of the whole block device MOUNT's filesystem lives on (a
    partition's disk: sdb1 -> sdb, nvme0n1p1 -> nvme0n1), or None for a filesystem with
    no block device of its own (NFS, tmpfs, overlay)."""
    dev = device_number(mount)
    major, minor = os.major(dev), os.minor(dev)
    node = os.path.join(sys_root, "dev/block", f"{major}:{minor}")
    if major == 0 or not os.path.isdir(node):
        return None
    node = os.path.realpath(node)
    if os.path.exists(os.path.join(node, "partition")):
        node = os.path.dirname(node)
    return node


def _dev(node):
    with open(os.path.join(node, "dev")) as f:
        return f.read().strip()


def whole_disk_of(mount, sys_root="/sys"):
    """MAJ:MIN of the whole block device MOUNT's filesystem lives on, the one a cgroup's
    io.stat names its I/O on (a partition's I/O is the disk's), or None when it has none."""
    node = _whole(mount, sys_root)
    return _dev(node) if node else None


def disk_of(mount, sys_root="/sys"):
    """MAJ:MIN of the whole request-based disk MOUNT's filesystem lives on."""
    node = _whole(mount, sys_root)
    if node is None:
        raise Unusable(f"{mount}: its filesystem has no block device of its own")
    for stacked in ("dm", "md"):
        if os.path.isdir(os.path.join(node, stacked)):
            raise Unusable(f"{mount}: on a {stacked} device; iocost works on a request-based disk only")
    if not os.path.isdir(os.path.join(node, "queue")):
        raise Unusable(f"{mount}: {os.path.basename(node)} has no request queue")
    return _dev(node)


def device_name(sys_root, device):
    """The kernel's name of block device MAJ:MIN (DEVNAME in its uevent), else MAJ:MIN."""
    try:
        with open(os.path.join(sys_root, "dev/block", device, "uevent")) as f:
            uevent = f.read()
    except OSError:
        return device
    return next(
        (line.split("=", 1)[1] for line in uevent.splitlines() if line.startswith("DEVNAME=")), device
    )
