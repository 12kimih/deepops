//! What one account holds on a mounted filesystem and its limit there, as the kernel counts it.
//!
//! An account may ask for its own figures, root for anyone's: no program with rights of its own
//! is needed. XFS and ext4 answer alike.

use std::io;
use std::os::unix::fs::MetadataExt as _;
use std::path::Path;

use nix::sys::quota::{QuotaType, quotactl_get};
use nix::sys::stat::{major, minor};

/// The unit of the limits on space.
const BLOCK: u64 = 1024;

/// What an account holds, and its hard limits; 0 for no limit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Held {
    pub bytes: i64,
    pub files: i64,
    pub hard_bytes: i64,
    pub hard_files: i64,
}

/// What an account holds on the filesystem of a path. Permission is denied for the figures of
/// another asked by anyone but root; any other error is a filesystem without them.
pub fn held(path: &Path, uid: u32) -> io::Result<Held> {
    // The filesystem's disk by its number: a path may be a mount of a directory, which names no
    // disk that can be opened, and nothing is opened here.
    let device = path.metadata()?.dev();
    let device = format!("/dev/block/{}:{}", major(device), minor(device));
    let uid = i32::try_from(uid).map_err(io::Error::other)?;
    let own = quotactl_get(QuotaType::USRQUOTA, device.as_str(), uid)?;
    let whole = |n: Option<u64>| i64::try_from(n.unwrap_or(0)).unwrap_or(i64::MAX);
    Ok(Held {
        bytes: whole(own.occupied_space()),
        files: whole(own.allocated_inodes()),
        hard_bytes: whole(
            own.blocks_hard_limit()
                .map(|blocks| blocks.saturating_mul(BLOCK)),
        ),
        hard_files: whole(own.inodes_hard_limit()),
    })
}
