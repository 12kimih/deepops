"""The filesystem types whose data lives on another host (or that cannot be told from
one that does): the one list. Python 3.9+, standard library only.

A path on one of them is not this host's own: another host serves it (NFS, SMB), many
hosts mount the same tree (GPFS, Lustre, BeeGFS, CephFS, GlusterFS), or a userspace
daemon answers for it (FUSE, any kind). So a role does not purge, measure or set the
options of it as if it were local, and nothing that must never stall sits on it.

Read by plugins/filter/mounts.py (the network_fstype filter and fstab_entries' network
field, for roles), and shipped in cluster_tools (roles/cluster_tools_lib vars
_cluster_tools_lib_shared_modules: cleanup's remote types).
"""

NETWORK_FSTYPES = (
    "nfs",
    "nfs4",
    "cifs",
    "smb3",
    "smbfs",
    "ceph",
    "glusterfs",
    "lustre",
    "beegfs",
    "gpfs",
    "9p",
    "afs",
    "autofs",
)


def network_fstype(fstype):
    """Whether FSTYPE (as findmnt or /proc/mounts names it) is a network or shared
    filesystem: one of NETWORK_FSTYPES, or any FUSE type (fuse, fuseblk, fuse.<name>)."""
    name = str(fstype or "").strip()
    return name in NETWORK_FSTYPES or name.startswith("fuse")
