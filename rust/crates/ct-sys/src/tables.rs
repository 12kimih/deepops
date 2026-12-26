//! Written by `tools/shared_tables.py` from the Python package's exits, dates and fstypes. Never edited by hand.

/// The exit statuses, as a command's help states them.
pub const NOTE: &str = "Exit status:\n  0  ok\n  2  could not run: a wrong option, a broken config, no Slurm client here\n  3  no answer from Slurm, Prometheus or a file: retry later";

/// The same for a command that judges risk.
pub const NOTE_JUDGES: &str = "Exit status:\n  0  ok\n  1  at risk: a rule at warn or act\n  2  could not run: a wrong option, a broken config, no Slurm client here\n  3  no answer from Slurm, Prometheus or a file: retry later";

/// The days from Monday, in Korean.
pub const WEEKDAYS: &[&str] = &["월", "화", "수", "목", "금", "토", "일"];

/// The days from Monday, in English.
pub const WEEKDAYS_EN: &[&str] = &["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/// Types whose data another host serves or many mount.
pub const NETWORK_FSTYPES: &[&str] = &["nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs", "lustre", "beegfs", "gpfs", "autofs"];

/// Those many hosts mount at once.
pub const PARALLEL_FSTYPES: &[&str] = &["ceph", "glusterfs", "lustre", "beegfs", "gpfs"];
