//! The paths the processes of the host use, read once for a whole run.

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::fs;
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;

use ct_sys::exits::Failure;
use ct_sys::procfs;
use ct_text::text::{all_digits, lines, words};
use ct_walk::unescaped;

use super::links::resolved;

/// A path a process uses: its working or root directory, a file it holds open or has mapped.
pub(super) struct Used {
    pid: i64,
    path: Vec<u8>,
}

/// A mount as a table has it: the directory of its filesystem that is mounted, and where.
#[derive(Debug)]
struct Bound {
    device: String,
    root: String,
    point: String,
}

fn mount_table(text: &str) -> Vec<Bound> {
    let bound = |line: &str| {
        let fields = words(line);
        Some(Bound {
            device: (*fields.get(2)?).to_owned(),
            root: unescaped(fields.get(3)?),
            point: unescaped(fields.get(4)?),
        })
    };
    lines(text).into_iter().filter_map(bound).collect()
}

/// A process's mounts, and which namespace they are of; None where it cannot be read.
struct Mounts {
    space: Option<OsString>,
    table: Vec<Bound>,
}

impl Mounts {
    fn of(process: &Path) -> Self {
        let space = fs::read_link(process.join("ns/mnt")).ok();
        let table = space
            .as_ref()
            .and_then(|_| procfs::read(&process.join("mountinfo")));
        Mounts {
            space: space.map(Into::into),
            table: mount_table(&table.unwrap_or_default()),
        }
    }
}

/// What a path has below another, nothing for that one itself; None where it is not in it.
fn below<'p>(path: &'p [u8], top: &[u8]) -> Option<&'p [u8]> {
    let end = top
        .iter()
        .rposition(|&byte| byte != b'/')
        .map_or(0, |at| at + 1);
    let top = top.get(..end).unwrap_or_default();
    let rest = path.strip_prefix(top)?;
    (rest.is_empty() || rest.starts_with(b"/")).then_some(rest)
}

/// A path as Python's `os.path.normpath` has it, for one that begins with a slash and whose
/// first two are not all it begins with.
fn joined(top: &[u8], rest: &[u8]) -> Vec<u8> {
    let mut parts: Vec<&[u8]> = Vec::new();
    for part in top
        .split(|&byte| byte == b'/')
        .chain(rest.split(|&byte| byte == b'/'))
    {
        match part {
            b"" | b"." => {}
            b".." => _ = parts.pop(),
            part => parts.push(part),
        }
    }
    let mut out = Vec::new();
    for part in parts {
        out.push(b'/');
        out.extend_from_slice(part);
    }
    if out.is_empty() {
        out.push(b'/');
    }
    out
}

/// The names a path has on this host, the path being one of a process whose mounts are `theirs`
/// and this host's `ours`: a container has a home bound to another place.
fn here(path: &[u8], theirs: &[Bound], ours: &[Bound]) -> Vec<Vec<u8>> {
    let held = theirs.iter().filter_map(|mount| {
        let rest = below(path, mount.point.as_bytes())?;
        Some((mount, rest))
    });
    // Of those on one point the last is the one seen.
    let Some((mount, rest)) = held.max_by_key(|(mount, _)| mount.point.len()) else {
        return Vec::new();
    };
    let inside = joined(mount.root.as_bytes(), rest);
    let same = ours.iter().filter(|own| own.device == mount.device);
    same.filter_map(|own| {
        let rest = below(&inside, own.root.as_bytes())?;
        Some(joined(own.point.as_bytes(), rest))
    })
    .collect()
}

/// Every process's paths as /proc names them (every link resolved), read once for a whole run. A
/// process in a mount namespace of its own (a container's) names them by its own mounts: each
/// is given by its names on this host, and what is bound into it is in use as long as it runs.
pub(super) fn paths_in_use() -> Result<Vec<Used>, Failure> {
    let mut found = Vec::new();
    let host = Mounts::of(Path::new("/proc/self"));
    let failed = |error| Failure::file("/proc", error);
    for entry in fs::read_dir("/proc").map_err(failed)? {
        let name = entry.map_err(failed)?.file_name();
        let Some(pid) = name.to_str().filter(|name| all_digits(name)) else {
            continue;
        };
        let own = Path::new("/proc").join(pid);
        let Ok(pid) = pid.parse() else { continue };
        let mut paths = BTreeSet::new();
        let mut add = |path: &[u8]| {
            let path = path.strip_suffix(b" (deleted)").unwrap_or(path);
            if path.starts_with(b"/") {
                paths.insert(path.to_owned());
            }
        };
        // What went meanwhile, or cannot be read, uses nothing that can be told.
        let files = fs::read_dir(own.join("fd")).into_iter().flatten();
        let links = [own.join("cwd"), own.join("root")]
            .into_iter()
            .chain(files.filter_map(Result::ok).map(|file| file.path()));
        for target in links.filter_map(|link| fs::read_link(link).ok()) {
            add(target.as_os_str().as_bytes());
        }
        let maps = fs::read(own.join("maps")).unwrap_or_default();
        for line in maps.split(|&byte| byte == b'\n') {
            // address, permissions, offset, device, inode, then the path to the line's end.
            let mut rest = line;
            for _ in 0..5 {
                let end = rest
                    .iter()
                    .position(|&byte| byte == b' ')
                    .unwrap_or(rest.len());
                rest = rest.get(end..).unwrap_or_default().trim_ascii_start();
            }
            add(rest);
        }
        let its = Mounts::of(&own);
        if host.space.is_some() && its.space.is_some() && its.space != host.space {
            paths.extend(
                its.table
                    .iter()
                    .map(|mount| mount.point.clone().into_bytes()),
            );
            let named = paths
                .iter()
                .flat_map(|path| here(path, &its.table, &host.table));
            paths = named.collect();
        }
        found.extend(paths.into_iter().map(|path| Used { pid, path }));
    }
    Ok(found)
}

/// The processes that use a path or anything below it.
pub(super) fn users(path: &Path, used: &[Used]) -> Vec<i64> {
    let real = resolved(path);
    let top = real.as_os_str().as_bytes();
    let within = |used: &&Used| {
        let rest = used.path.strip_prefix(top);
        rest.is_some_and(|rest| rest.is_empty() || rest.starts_with(b"/") || top == b"/")
    };
    let mut pids: Vec<i64> = used.iter().filter(within).map(|used| used.pid).collect();
    pids.sort_unstable();
    pids.dedup();
    pids
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_of_a_containers_has_the_names_of_what_is_bound_there() {
        let ours = mount_table(
            "1 0 8:1 / / rw - x y rw\n2 1 8:2 / /home rw - x y rw\n3 1 8:2 /alice /way rw - x y rw",
        );
        let theirs = mount_table(
            "4 0 0:9 / / rw - x y rw\n5 4 8:2 /bob /a\\040b rw - x y rw\n6 4 8:2 /alice /a\\040b rw - x y rw",
        );
        let named = |path: &str| -> Vec<String> {
            let names = here(path.as_bytes(), &theirs, &ours);
            names
                .into_iter()
                .map(|name| String::from_utf8(name).unwrap())
                .collect()
        };
        assert_eq!(
            named("/a b/.cache/x"),
            ["/home/alice/.cache/x", "/way/.cache/x"],
            "the last on it"
        );
        assert_eq!(named("/a b"), ["/home/alice", "/way"]);
        assert_eq!(named("/home/alice/x"), [""; 0], "a file of its own");
    }

    #[test]
    fn a_process_uses_what_is_at_or_below_a_path_and_nothing_beside_it() {
        let used = [
            Used {
                pid: 9,
                path: b"/nowhere/.local/lib/a.so".to_vec(),
            },
            Used {
                pid: 7,
                path: b"/nowhere/.local".to_vec(),
            },
            Used {
                pid: 9,
                path: b"/nowhere/.local/x".to_vec(),
            },
            Used {
                pid: 8,
                path: b"/nowhere/.locals".to_vec(),
            },
        ];
        assert_eq!(users(Path::new("/nowhere/.local"), &used), [7, 9]);
        assert_eq!(users(Path::new("/nowhere/.loc"), &used), [0; 0]);
    }
}
