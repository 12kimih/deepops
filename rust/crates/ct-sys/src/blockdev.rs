//! Which disk a mount is on, and the kernel's name for a block device.

use std::fs;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};

use nix::sys::stat::{major, minor};

use crate::exits::Failure;
use crate::mounts::{MOUNTINFO, Mounts, Table};

/// A mount a disk's own settings cannot be made for; its text says why.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct Unusable(String);

/// The device of what is at a path, a share's by the mount table: a stat even of its mount point
/// may wait for its file server.
pub fn device_number(path: &Path) -> Result<Option<u64>, Failure> {
    let table = Table::read().map_err(|error| Failure::file(MOUNTINFO, error))?;
    let placed = table.at(path);
    if placed.is_own() {
        let there = fs::metadata(path).map_err(|error| Failure::file(path, error))?;
        return Ok(Some(there.dev()));
    }
    let mounts = Mounts::of(Path::new("/proc"), "self");
    Ok(mounts.above(&placed.place.to_string_lossy()))
}

/// The directory in sysfs of the whole block device a mount's filesystem lives on (a
/// partition's disk: sdb1 is sdb's); None for one with no block device of its own.
fn whole(mount: &Path, sys: &Path) -> Option<PathBuf> {
    let device = device_number(mount).ok()??;
    let node = sys
        .join("dev/block")
        .join(format!("{}:{}", major(device), minor(device)));
    if major(device) == 0 || !node.is_dir() {
        return None;
    }
    let node = fs::canonicalize(node).ok()?;
    if node.join("partition").exists() {
        node.parent().map(Path::to_owned)
    } else {
        Some(node)
    }
}

fn number(node: &Path) -> Option<String> {
    let text = fs::read_to_string(node.join("dev")).ok()?;
    Some(ct_text::text::strip(&text).to_owned())
}

/// MAJ:MIN of the whole block device a mount is on: what a cgroup's io.stat names its I/O on.
pub fn whole_disk_of(mount: &Path, sys: &Path) -> Option<String> {
    whole(mount, sys).as_deref().and_then(number)
}

/// MAJ:MIN of the whole request-based disk a mount is on: what iocost works on.
pub fn disk_of(mount: &Path, sys: &Path) -> Result<String, Unusable> {
    let shown = mount.display();
    let node = whole(mount, sys).ok_or_else(|| {
        Unusable(format!(
            "{shown}: its filesystem has no block device of its own"
        ))
    })?;
    if let Some(stacked) = ["dm", "md"]
        .into_iter()
        .find(|stacked| node.join(stacked).is_dir())
    {
        return Err(Unusable(format!(
            "{shown}: on a {stacked} device; iocost works on a request-based disk only"
        )));
    }
    let name = node.file_name().unwrap_or_default().to_string_lossy();
    if !node.join("queue").is_dir() {
        return Err(Unusable(format!("{shown}: {name} has no request queue")));
    }
    number(&node).ok_or_else(|| Unusable(format!("{shown}: {name} has no device number")))
}

/// The kernel's name of the block device MAJ:MIN, else MAJ:MIN.
pub fn device_name(sys: &Path, device: &str) -> String {
    let events =
        fs::read_to_string(sys.join("dev/block").join(device).join("uevent")).unwrap_or_default();
    let name = ct_text::text::lines(&events)
        .into_iter()
        .find_map(|line| line.strip_prefix("DEVNAME="));
    name.unwrap_or(device).to_owned()
}
