//! Writing the kernel's own files: sysfs, a cgroup's settings.

use std::fs::OpenOptions;
use std::io::{self, Write as _};
use std::path::Path;

/// Writes a value into a file of the kernel's in one write, which it takes whole or refuses.
/// Never by a new file renamed over it, as a file on a disk is replaced.
pub(crate) fn put(path: impl AsRef<Path>, value: &str) -> io::Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .open(path)?;
    file.write_all(value.as_bytes())
}
