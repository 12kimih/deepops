//! One walk of a tree, and when what it finds was last used.

use std::collections::HashSet;
use std::ffi::{OsStr, OsString};
use std::fs::Metadata;
use std::io;
use std::ops::ControlFlow;
use std::os::unix::ffi::OsStrExt as _;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};

use nix::dir::Dir;
use nix::errno::Errno;
use nix::fcntl::OFlag;
use nix::sys::stat::Mode;

use ct_sys::mounts::{MOUNTINFO, Table};

/// By what a cleanup judges when a file was last used. Both count the status change time: a
/// move from another filesystem keeps the times the data had there, and only that one says it
/// arrived.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Clock {
    /// The latest of its access, modification and status change times.
    Access,
    /// The later of its modification and status change times: reads never count.
    Modification,
}

/// When a file was last used, in seconds since 1970.
pub fn last_use(entry: &Metadata, clock: Clock) -> f64 {
    let changed = directory_use(entry);
    match clock {
        Clock::Access => changed.max(at(entry.atime(), entry.atime_nsec())),
        Clock::Modification => changed,
    }
}

/// When a directory was last used, by either clock: an entry made, removed or renamed in it, or
/// its inode changed. Never its access time: anyone's listing of it moves that.
pub fn directory_use(entry: &Metadata) -> f64 {
    at(entry.mtime(), entry.mtime_nsec()).max(at(entry.ctime(), entry.ctime_nsec()))
}

fn at(seconds: i64, nanoseconds: i64) -> f64 {
    ct_text::number::float(seconds) + ct_text::number::float(nanoseconds) * 1e-9
}

/// A directory opened so that listing it leaves no trace. Reading one moves its access time, so
/// a walk without this writes an inode a directory, and keeps one that systemd-tmpfiles ages
/// by access from ever aging. Only its owner and root may ask that.
pub fn open_directory(path: &Path) -> io::Result<Dir> {
    open_as(path, OFlag::empty())
}

fn open_as(path: &Path, how: OFlag) -> io::Result<Dir> {
    let open = |flags: OFlag| {
        Dir::open(
            path,
            flags | how | OFlag::O_RDONLY | OFlag::O_DIRECTORY | OFlag::O_CLOEXEC,
            Mode::empty(),
        )
    };
    match open(OFlag::O_NOATIME) {
        Err(Errno::EPERM | Errno::EACCES) => Ok(open(OFlag::empty())?),
        other => Ok(other?),
    }
}

/// The names in a directory, read through [`open_directory`] as they stream; one that cannot be
/// read ends the list.
pub fn names(directory: Dir) -> impl Iterator<Item = OsString> {
    let named = |entry: nix::dir::Entry| OsStr::from_bytes(entry.file_name().to_bytes()).to_owned();
    directory
        .into_iter()
        .map_while(Result::ok)
        .map(named)
        .filter(|name| name != "." && name != "..")
}

/// Looks at every regular file, symbolic link and directory under a directory on one device,
/// never following a link nor entering another filesystem, the paths of `skip` left out, and the
/// shares mounted there too, unasked ([`Table::below`]). `look`
/// is given each with its lstat, and may stop the walk; `budget` counts the entries looked at
/// down to 0, which stops it too.
///
/// It holds the directories still to enter and one entry at a time: a directory of millions of
/// files is never kept whole.
pub fn walk(
    top: &Path,
    device: u64,
    skip: &[PathBuf],
    budget: &mut u64,
    mut look: impl FnMut(&Path, &Metadata) -> ControlFlow<()>,
) {
    let shares = Table::read().map(|table| table.below(top));
    let shares = shares.unwrap_or_default();
    let skip: HashSet<&Path> = skip.iter().chain(&shares).map(PathBuf::as_path).collect();
    let mut left = vec![top.to_owned()];
    // The top may be reached by a link; what is found below it was a directory when looked at,
    // and a link its owner has put there since is not followed.
    let mut how = OFlag::empty();
    while let Some(directory) = left.pop() {
        let opened = open_as(&directory, how);
        how = OFlag::O_NOFOLLOW;
        // One that cannot be read, or went meanwhile, has nothing to show.
        let Ok(found) = opened else {
            continue;
        };
        for name in names(found) {
            if *budget == 0 {
                return;
            }
            *budget -= 1;
            let child = directory.join(name);
            if skip.contains(child.as_path()) {
                continue;
            }
            let Ok(metadata) = child.symlink_metadata() else {
                continue;
            };
            if metadata.dev() != device {
                continue;
            }
            let kind = metadata.file_type();
            if (kind.is_dir() || kind.is_file() || kind.is_symlink())
                && look(&child, &metadata).is_break()
            {
                return;
            }
            if kind.is_dir() {
                left.push(child);
            }
        }
    }
}

/// The bytes a file takes on its disk. A filesystem of somebody's own making may say any number
/// of blocks.
pub fn on_disk(entry: &Metadata) -> u64 {
    // What st_blocks counts in, whatever the filesystem's own blocks are.
    entry.blocks().saturating_mul(512)
}

/// Whether a filesystem records what a clock reads, and how or why not.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Known {
    pub known: bool,
    pub why: String,
}

/// Whether the filesystem a path is on records what the clock reads, by the text of the mount
/// table. The modification clock always is; the access clock is not on a noatime mount, nor on
/// a network filesystem, whose server keeps the times.
pub fn clock_known(path: &Path, clock: Clock, table: &Table) -> Known {
    let unknown = |why: String| Known { known: false, why };
    if clock == Clock::Modification {
        return Known {
            known: true,
            why: "modification and change times".to_owned(),
        };
    }
    let Some(mount) = table.at(path).mount else {
        return unknown(format!(
            "{} is on no mount in {}",
            path.display(),
            MOUNTINFO
        ));
    };
    let has = |option: &str| mount.options.iter().any(|own| own == option);
    let point = mount.point.display();
    if mount.is_share() || mount.fstype.starts_with("fuse") {
        let fstype = &mount.fstype;
        return unknown(format!(
            "{point} is {fstype}: its access times are kept by its server, whose options are not seen here"
        ));
    }
    if has("noatime") {
        return unknown(format!(
            "{point} is mounted noatime: reads are not recorded"
        ));
    }
    let kind = if has("relatime") {
        "relatime"
    } else {
        "strictatime"
    };
    Known {
        known: true,
        why: format!("access and modification times, {point} {kind}"),
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::os::unix::fs::symlink;

    use super::*;

    #[test]
    fn a_directory_swapped_for_a_link_is_not_followed() {
        let place = std::env::temp_dir().join(format!("ct-walk-{}", std::process::id()));
        let (tree, other) = (place.join("tree"), place.join("other"));
        fs::create_dir_all(tree.join("own")).unwrap();
        fs::create_dir_all(other.join("secret")).unwrap();
        // The top itself is reached by a link: that one is the caller's choice.
        symlink(&tree, place.join("top")).unwrap();
        let device = fs::metadata(&tree).unwrap().dev();
        let mut seen = Vec::new();
        walk(&place.join("top"), device, &[], &mut 100, |path, _| {
            seen.push(path.to_owned());
            if path.ends_with("own") {
                fs::remove_dir(path).unwrap();
                symlink(&other, path).unwrap();
            }
            ControlFlow::Continue(())
        });
        fs::remove_dir_all(&place).unwrap();
        assert_eq!(seen, [place.join("top/own")]);
    }
}
