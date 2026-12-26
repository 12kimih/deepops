"""The filesystem types whose data lives on another host (or that cannot be told from
one that does): the one list. Python 3.9+, standard library only.

A path on one of them is not this host's own: another host serves it (NFS, SMB), many
hosts mount the same tree (GPFS, Lustre, BeeGFS, CephFS, GlusterFS), or a userspace
daemon answers for it (FUSE, any kind). So a role does not purge, measure or set the
options of it as if it were local, and nothing that must never stall sits on it.

Read by plugins/filter/mounts.py (the network_fstype filter and fstab_entries' network
field, for roles; fstype_patterns, node_exporter's exclusion and what os-updates-metrics
and break-glass-check are told), shipped in cluster_tools
(roles/cluster_tools_lib vars _cluster_tools_lib_shared_modules: cleanup's remote
types), and read by the monitoring: the GPU node dashboard (scripts/dashboards), the
alert rules (their fstype matchers are SHARED_PROMQL and NOT_OWN_PROMQL, as
tests/monitoring/test_filesystem_types.py holds them) and validate_monitoring.

Two kinds, which the monitoring tells apart. Another host serves a SERVED one: statfs on
it blocks while that host stalls, and that host reports its disk's space itself, so
node_exporter does not collect it. Many hosts mount a PARALLEL one at once and no host
of the cluster holds its disks: node_exporter collects it on every client, and its
space is judged once per filesystem, never as one host's disk (rules host.yml,
SharedFilesystem*).
"""

import re

SERVED_FSTYPES = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs")
PARALLEL_FSTYPES = ("ceph", "glusterfs", "lustre", "beegfs", "gpfs")
NETWORK_FSTYPES = SERVED_FSTYPES + PARALLEL_FSTYPES + ("autofs",)
# Every FUSE type, a userspace daemon answering for it (fuse, fuseblk, fuse.<name>): as
# a regular expression, the same in Python, PromQL and node_exporter's flag (each
# matches it whole), with no backslash for a string to escape.
FUSE_PATTERN = "fuse(blk|[.].+)?"
# Filesystems with no disk's space of their own: memory, or a layer over or an image on
# another filesystem. Neither a host's disk nor a shared one.
VIRTUAL_FSTYPES = ("tmpfs", "ramfs", "overlay", "squashfs")


def promql(types, fuse=False):
    """TYPES (and every FUSE type, FUSE) as the alternatives of one regular expression."""
    return "|".join(tuple(types) + ((FUSE_PATTERN,) if fuse else ()))


# The fstype matchers of the alert rules: a shared filesystem (fstype=~; the pattern
# path_placement tells a share by, too), and what is not a host's own disk (fstype!~).
SHARED_PROMQL = promql(NETWORK_FSTYPES, fuse=True)
NOT_OWN_PROMQL = promql(VIRTUAL_FSTYPES + NETWORK_FSTYPES, fuse=True)


def parallel_fstype(fstype):
    """Whether many hosts mount FSTYPE at once and no host of the cluster holds its disks:
    what is done once to such a tree needs one host named for it."""
    return str(fstype or "").strip() in PARALLEL_FSTYPES


def network_fstype(fstype):
    """Whether FSTYPE (as findmnt or /proc/mounts names it) is a network or shared
    filesystem: one of NETWORK_FSTYPES, or any FUSE type (fuse, fuseblk, fuse.<name>)."""
    name = str(fstype or "").strip()
    return name in NETWORK_FSTYPES or re.fullmatch(FUSE_PATTERN, name) is not None
