//! Written by `tools/shared_tables.py` from the Python package's fstypes. Never edited by hand.

/// Types whose data another host serves or many mount.
pub const NETWORK_FSTYPES: &[&str] = &["nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs", "lustre", "beegfs", "gpfs", "autofs"];

/// Those many hosts mount at once.
pub const PARALLEL_FSTYPES: &[&str] = &["ceph", "glusterfs", "lustre", "beegfs", "gpfs"];
