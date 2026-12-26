//! Directories made on the way to a file, and cleared.

use std::fs::{self, DirBuilder};
use std::os::unix::fs::DirBuilderExt as _;
use std::path::Path;

use ct_sys::exits::Failure;

/// Makes a directory and those above it; one that is there is as good. The failure names the
/// one that could not be made. Those above get the usual mode, the last one this.
pub(crate) fn make(path: &Path, mode: u32) -> Result<(), Failure> {
    if let Some(above) = path.parent()
        && !above.as_os_str().is_empty()
        && !above.exists()
    {
        make(above, 0o777)?;
    }
    match DirBuilder::new().mode(mode).create(path) {
        Err(error) if !path.is_dir() => Err(Failure::file(path, error)),
        _ => Ok(()),
    }
}

/// Removes a directory with all in it, as far as that goes; what stays is in nobody's way, or is
/// met again by whoever makes the directory next. A link is no directory, and stays.
pub(crate) fn clear(path: &Path) {
    if !path.is_symlink() {
        drop(fs::remove_dir_all(path));
    }
}
