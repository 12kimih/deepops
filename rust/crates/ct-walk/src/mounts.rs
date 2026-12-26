//! The mount table, and which filesystems are another host's.

use std::fs;
use std::io;
use std::path::Path;

use ct_sys::procfs;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, lines, strip, words};
use nix::sys::stat::makedev;

use crate::tables::{NETWORK_FSTYPES, PARALLEL_FSTYPES};

pub const MOUNTINFO: &str = "/proc/self/mountinfo";

/// Whether a type is a network or shared filesystem's, or any FUSE's: a path on one is not this
/// host's own.
pub fn is_network(fstype: &str) -> bool {
    let name = strip(fstype);
    let fuse = name.strip_prefix("fuse").is_some_and(|rest| {
        matches!(rest, "" | "blk")
            || (rest.starts_with('.') && rest.len() > 1 && !rest.contains('\n'))
    });
    NETWORK_FSTYPES.contains(&name) || fuse
}

/// Whether many hosts mount the type at once and no host of the cluster holds its disks.
pub fn is_parallel(fstype: &str) -> bool {
    PARALLEL_FSTYPES.contains(&strip(fstype))
}

/// A mount of the table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Mount {
    pub point: String,
    pub fstype: String,
    /// Its own options, then its filesystem's.
    pub options: Vec<String>,
    pub super_options: Vec<String>,
}

/// A path of the mount table: spaces, tabs, newlines and backslashes are octal escapes.
pub fn unescaped(field: &str) -> String {
    let mut out = Vec::new();
    let mut rest = field.as_bytes();
    while let Some((&first, tail)) = rest.split_first() {
        let octal = tail
            .get(..3)
            .filter(|digits| first == b'\\' && digits.iter().all(|b| (b'0'..=b'7').contains(b)));
        let value =
            octal.and_then(|digits| u8::from_str_radix(std::str::from_utf8(digits).ok()?, 8).ok());
        out.push(value.unwrap_or(first));
        rest = if value.is_some() {
            tail.get(3..).unwrap_or_default()
        } else {
            tail
        };
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn mount(line: &str) -> Option<Mount> {
    let (head, tail) = line.split_once(" - ")?;
    let (fields, rest) = (words(head), words(tail));
    let options = |text: &str| text.split(',').map(str::to_owned).collect();
    Some(Mount {
        point: unescaped(fields.get(4)?),
        fstype: (*rest.first()?).to_owned(),
        options: options(fields.get(5)?),
        super_options: options(rest.get(2)?),
    })
}

/// The mount a path is on by the text of a mount table: the longest mount point above it, the
/// last mounted where several share one.
pub fn mount_of(path: &Path, table: &str) -> Option<Mount> {
    let real = fs::canonicalize(path).unwrap_or_else(|_| path.to_owned());
    let above = lines(table)
        .into_iter()
        .filter_map(mount)
        .filter(|mount| real.starts_with(&mount.point));
    above.max_by_key(|mount| mount.point.chars().count())
}

/// A mount as a process sees it.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Seen {
    id: i64,
    /// What a stat of a file there gives as its device, known without asking the filesystem,
    /// which may never answer.
    device: u64,
    point: String,
}

/// The mounts a process sees, in the order they were made.
#[derive(Debug, Clone, Default)]
pub struct Mounts(Vec<Seen>);

impl Mounts {
    /// Those of a process ("self" for this one); none where they cannot be read.
    pub fn of(proc_root: &Path, pid: &str) -> Self {
        let text = procfs::read(&proc_root.join(pid).join("mountinfo")).unwrap_or_default();
        Mounts(procfs::lines(&text).filter_map(seen).collect())
    }

    /// The device of a mount, by its number in the table.
    pub fn device(&self, id: i64) -> Option<u64> {
        let mut mounts = self.0.iter();
        mounts.rfind(|mount| mount.id == id).map(|own| own.device)
    }

    /// The device of the mount a path is on by its text: the longest mount point above it, the
    /// last mounted where several share one.
    pub fn above(&self, path: &str) -> Option<u64> {
        let is_above = |mount: &&Seen| {
            let below = path.strip_prefix(mount.point.trim_end_matches('/'));
            path == mount.point || below.is_some_and(|rest| rest.starts_with('/'))
        };
        let above = self.0.iter().filter(is_above);
        above
            .max_by_key(|mount| mount.point.len())
            .map(|own| own.device)
    }
}

fn seen(line: &str) -> Option<Seen> {
    let mut fields = line.split(' ');
    let id = whole(fields.next()?)?;
    let device = fields.nth(1)?;
    let (major, minor) = device.split_once(':')?;
    let device = makedev(
        whole(major)?.try_into().ok()?,
        whole(minor)?.try_into().ok()?,
    );
    let point = unescaped(fields.nth(1).unwrap_or_default());
    Some(Seen { id, device, point })
}

fn whole(text: &str) -> Option<i64> {
    parse_int(text).filter(|_| all_digits(text))
}

/// The mount table of this process.
pub fn table() -> io::Result<String> {
    fs::read(MOUNTINFO).map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
}
