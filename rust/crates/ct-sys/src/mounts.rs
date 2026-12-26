//! The mount table, and which filesystems are another host's.

use std::collections::HashSet;
use std::ffi::OsString;
use std::fs;
use std::io;
use std::os::unix::ffi::OsStringExt as _;
use std::path::{Component, Path, PathBuf};

use ct_text::number::parse_int;
use ct_text::text::{all_digits, strip};
use nix::sys::stat::makedev;

use crate::procfs;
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

/// A line of the mount table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Mount {
    /// The number of its filesystem's device, as the kernel writes it ("8:1").
    pub device: String,
    /// The directory of the filesystem that is mounted: "/" but for a bind mount of a part.
    pub root: PathBuf,
    pub point: PathBuf,
    /// Its own options, then its filesystem's.
    pub options: Vec<String>,
    pub super_options: Vec<String>,
    pub fstype: String,
    pub source: String,
}

impl Mount {
    /// Whether it is another host's filesystem ([`is_network`]).
    pub fn is_share(&self) -> bool {
        is_network(&self.fstype)
    }

    fn of(line: &[u8]) -> Option<Self> {
        let at = line.windows(3).position(|three| three == b" - ")?;
        let cut = |part: &'_ [u8]| -> Vec<Vec<u8>> {
            part.split(|&byte| byte == b' ')
                .map(<[u8]>::to_vec)
                .collect()
        };
        let (fields, after) = (cut(line.get(..at)?), cut(line.get(at + 3..)?));
        let [_, _, device, root, point, own, ..] = fields.as_slice() else {
            return None;
        };
        let text = |field: &[u8]| String::from_utf8_lossy(field).into_owned();
        let path = |field: &[u8]| PathBuf::from(OsString::from_vec(unescaped_bytes(field)));
        let options = |field: &[u8]| text(field).split(',').map(str::to_owned).collect();
        let said = |at: usize| after.get(at).map(Vec::as_slice);
        Some(Mount {
            device: text(device),
            root: path(root),
            point: path(point),
            options: options(own),
            super_options: said(2).map(options).unwrap_or_default(),
            fstype: text(said(0).unwrap_or_default()),
            source: text(said(1).unwrap_or_default()),
        })
    }
}

/// Every mount in the text of a mountinfo, in its order. A line ends at a newline and a field at
/// a space alone: the kernel escapes these in a name, with the tab and the backslash, and leaves
/// every other byte in it, so that a name may hold what other readers cut at.
pub fn mounts(text: &[u8]) -> Vec<Mount> {
    let lines = text.split(|&byte| byte == b'\n');
    lines.filter_map(Mount::of).collect()
}

/// A path of the mount table: spaces, tabs, newlines and backslashes are octal escapes.
pub fn unescaped(field: &str) -> String {
    String::from_utf8_lossy(&unescaped_bytes(field.as_bytes())).into_owned()
}

/// [`unescaped`] of a name that may be no text.
fn unescaped_bytes(field: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut rest = field;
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
    out
}

/// The links followed on the way of one path, as many as the kernel follows.
const LINKS: usize = 40;

/// What a path is on.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Placed {
    /// Where it leads, its links followed as far as they are this host's.
    pub place: PathBuf,
    /// The mount that is on; None where the table has none above it.
    pub mount: Option<Mount>,
}

impl Placed {
    /// Whether it is on a filesystem of this host's own; one on no mount may be anywhere.
    pub fn is_own(&self) -> bool {
        self.mount.as_ref().is_some_and(|mount| !mount.is_share())
    }

    /// The mount point of the share it is on.
    pub fn share(self) -> Option<PathBuf> {
        let share = self.mount.filter(Mount::is_share);
        share.map(|mount| mount.point)
    }
}

/// The mounts of a host by which a path is placed: the longest mount point first, and of two on
/// one point the last, which hides the other.
#[derive(Debug, Clone)]
pub struct Table(Vec<Mount>);

impl Table {
    /// This process's own.
    pub fn read() -> io::Result<Self> {
        fs::read(MOUNTINFO).map(|text| Table::of(&text))
    }

    /// That in the text of a mountinfo.
    pub fn of(text: &[u8]) -> Self {
        let mut mounts = mounts(text);
        mounts.retain(|mount| !mount.fstype.is_empty());
        mounts.reverse();
        mounts.sort_by_key(|mount| std::cmp::Reverse(mount.point.as_os_str().len()));
        Table(mounts)
    }

    /// The mount that a path is on by its name alone. It is taken as it is written: a ".." left
    /// in it is one below a share, which the kernel walks through that share.
    fn above(&self, path: &Path) -> Option<&Mount> {
        self.0.iter().find(|mount| path.starts_with(&mount.point))
    }

    /// Where an absolute path leads once each link on its way is followed, read from the links
    /// alone and never past a share.
    pub fn lands(&self, path: &Path) -> PathBuf {
        // What is still to go, the next name last.
        let mut left: Vec<PathBuf> = Vec::new();
        let add = |left: &mut Vec<PathBuf>, path: &Path| {
            let names = path.components().rev();
            left.extend(
                names
                    .filter(|name| *name != Component::RootDir)
                    .map(|name| PathBuf::from(name.as_os_str())),
            );
        };
        add(&mut left, path);
        let (mut here, mut links) = (PathBuf::from("/"), 0);
        while let Some(name) = left.pop() {
            if name == Path::new(".") {
                continue;
            }
            if name == Path::new("..") {
                here.pop();
                continue;
            }
            here.push(name);
            let own = self.above(&here).is_some_and(|mount| !mount.is_share());
            if !own || links > LINKS {
                here.extend(left.into_iter().rev());
                return here;
            }
            // No link, or nothing there.
            let Ok(target) = fs::read_link(&here) else {
                continue;
            };
            links += 1;
            if target.is_absolute() {
                here = PathBuf::from("/");
            } else {
                here.pop();
            }
            add(&mut left, &target);
        }
        here
    }

    /// The shares mounted below a directory, as paths below it even where it leads elsewhere:
    /// what a walk of it leaves out unasked, since the very stat that would say it is another
    /// filesystem waits for its file server.
    pub fn below(&self, top: &Path) -> HashSet<PathBuf> {
        let place = self.lands(top);
        let shares = self.0.iter().filter(|mount| mount.is_share());
        let below = shares.filter_map(|mount| mount.point.strip_prefix(&place).ok());
        let below = below.filter(|rest| !rest.as_os_str().is_empty());
        below.map(|rest| top.join(rest)).collect()
    }

    /// What an absolute path is on.
    pub fn at(&self, path: &Path) -> Placed {
        let place = self.lands(path);
        Placed {
            mount: self.above(&place).cloned(),
            place,
        }
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    const TABLE: &[u8] =
        b"22 1 8:1 / / rw shared:1 - xfs /dev/a rw\n30 22 8:2 / /home rw - xfs /dev/b rw\n\
        31 22 0:40 / /net rw - nfs4 s:/ rw\n32 31 0:41 / /net/a\\040b rw - xfs /dev/c rw\n\
        33 22 0:50 / /tmp/a\x0b- rw - fuse.x x rw\n34 30 0:51 / /home rw - gpfs fs rw\n";

    #[test]
    fn a_path_is_on_the_longest_mount_above_it_the_last_of_one_point() {
        let table = Table::of(TABLE);
        let on = |path: &str| {
            let placed = table.at(Path::new(path));
            (placed.mount.clone().unwrap().point, !placed.is_own())
        };
        assert_eq!(on("/etc/x"), ("/".into(), false));
        assert_eq!(on("/network"), ("/".into(), false), "beside the mount");
        assert_eq!(on("/net/x"), ("/net".into(), true));
        assert_eq!(on("/net/a b/x"), ("/net/a b".into(), false));
        assert_eq!(
            on("/home/x"),
            ("/home".into(), true),
            "the one mounted over"
        );
        assert_eq!(
            on("/tmp/a\x0b-/x"),
            ("/tmp/a\x0b-".into(), true),
            "only a newline ends a line"
        );
        assert!(
            !Table::of(b"").at(Path::new("/x")).is_own(),
            "on no mount: it may be anywhere"
        );
    }

    #[test]
    fn the_shares_below_a_directory_are_named_as_the_directory_is() {
        let table = Table::of(TABLE);
        let below = |top: &str| {
            let found = table.below(Path::new(top));
            let mut found: Vec<_> = found.iter().map(|share| share.to_string_lossy()).collect();
            found.sort();
            found.join(" ")
        };
        assert_eq!(below("/"), "/home /net /tmp/a\x0b-");
        assert_eq!(below("/tmp"), "/tmp/a\x0b-");
        assert_eq!(below("/proc/self/root/tmp"), "/proc/self/root/tmp/a\x0b-");
        assert_eq!(below("/net"), "", "itself is none, nor is a disk below it");
        assert_eq!(below("/ne"), "", "beside it");
    }

    #[test]
    fn a_way_is_followed_by_its_names_alone_and_not_past_a_share() {
        let table = Table::of(TABLE);
        let lands = |path: &str| table.lands(Path::new(path));
        assert_eq!(lands("//no/./such/../place/"), Path::new("/no/place"));
        assert_eq!(lands("/../.."), Path::new("/"));
        assert_eq!(
            lands("/net/x/../y"),
            Path::new("/net/x/../y"),
            "nothing below a share is looked at"
        );
        assert!(
            !table.at(Path::new("/net/x/../../etc")).is_own(),
            "it leads through the share"
        );
        assert_eq!(lands("/proc/self/root/net/x"), Path::new("/net/x"));
    }
}
