//! The way back: what a login has in its instances into the shared directories again.

use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::fs;
use std::io;
use std::os::unix::ffi::OsStrExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::mounts::{Mount, mounts};
use ct_sys::proc::{Call, outcome};
use ct_text::Json;
use ct_text::json::object;
use ct_text::text::all_digits;

use super::carry::carry;
use super::{Parent, check_parents, each, instance, pairs, reasons, without_slash};
use crate::handles::{self, Directory, Entry};

/// A directory taken off a login's view, at most.
const UMOUNT_TIMEOUT: Duration = Duration::from_secs(60);

/// What the way back came to.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct GivenBack {
    pub moved: Vec<(PathBuf, PathBuf)>,
    pub failed: Vec<(PathBuf, String)>,
    /// How many open logins see the shared directory again.
    pub uncovered: i64,
}

impl GivenBack {
    pub(super) fn to_json(&self) -> Json {
        object([
            ("moved", pairs(&self.moved)),
            ("failed", reasons(&self.failed)),
            ("uncovered", self.uncovered.into()),
        ])
    }
}

/// Moves an entry into a directory everyone may write in, under a name; whether that was free.
/// One somebody makes between the look and the move is taken like any other: nothing of
/// theirs is replaced.
fn place(
    (source, name): (&Directory, &OsStr),
    (target, to): (&Directory, &OsStr),
    seen: &Entry,
) -> io::Result<bool> {
    if target.look(to)?.is_some() {
        return Ok(false);
    }
    let placed = match source.rename_new(name, target, to) {
        Err(error) if error.kind() == io::ErrorKind::CrossesDevices => {
            carry(source, name, target, to, seen).and_then(|same| {
                same.then_some(())
                    .ok_or_else(|| io::Error::other(super::CHANGED))
            })
        }
        renamed => renamed,
    };
    match placed {
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => Ok(false),
        placed => placed.map(|()| true),
    }
}

/// Moves each entry of one directory into another. A directory both have of one owner is
/// merged; another name the target has already keeps it, and ours goes beside it as
/// NAME.private.
fn merge(
    (source, from): (&Directory, &Path),
    (target, into): (&Directory, &Path),
    moved: &mut Vec<(PathBuf, PathBuf)>,
    failed: &mut Vec<(PathBuf, String)>,
) -> io::Result<()> {
    for name in source.sorted_names()? {
        let entry = from.join(&name);
        let why = each(source, &name, |seen| {
            let there = target.look(&name)?;
            let ours = seen.look;
            let both = there.filter(|there| {
                ours.is_directory() && there.is_directory() && ours.owner() == there.owner()
            });
            if let Some(there) = both {
                // Both are in directories their owner writes in: what is open is what was looked
                // at, or its entries would go into, or come out of, another's directory put there
                // since.
                let inner = source.below(&name)?;
                let outer = target.below(&name)?;
                let same = inner.own()?.identity == ours.identity;
                if !same || outer.own()?.identity != there.identity {
                    return Err(io::Error::other(super::CHANGED));
                }
                merge((&inner, &entry), (&outer, &into.join(&name)), moved, failed)?;
                return source.remove_directory(&name);
            }
            let mut to = name.clone();
            let mut number = 1;
            while !place((source, &name), (target, &to), seen)? {
                to.clone_from(&name);
                to.push(".private");
                if number > 1 {
                    to.push(format!(".{number}"));
                }
                number += 1;
            }
            moved.push((entry.clone(), into.join(&to)));
            Ok(())
        });
        failed.extend(why.map(|why| (entry, why)));
    }
    Ok(())
}

/// Whether a line of a mount table is the instance mounted on the shared directory. The
/// mounted directory is named within its own filesystem, so with /var a filesystem of its own
/// the instance /var/tmp-inst/alice is /tmp-inst/alice there: the end of it, never all of it.
fn covers(mount: &Mount, theirs: &str, path: &str) -> bool {
    let root = mount.root.as_os_str();
    mount.point.as_os_str() == path && root != "/" && theirs.as_bytes().ends_with(root.as_bytes())
}

/// One process of each mount namespace in which the instance covers the shared directory.
fn lookers(theirs: &str, path: &str) -> io::Result<Vec<u32>> {
    let mut found = BTreeMap::new();
    for entry in fs::read_dir("/proc")? {
        let name = entry?.file_name();
        let Some(pid) = name.to_str().filter(|name| all_digits(name)) else {
            continue;
        };
        let own = Path::new("/proc").join(pid);
        // One that went meanwhile looks at nothing.
        let Ok(space) = fs::read_link(own.join("ns/mnt")) else {
            continue;
        };
        if found.contains_key(&space) {
            continue;
        }
        let Ok(table) = fs::read(own.join("mountinfo")) else {
            continue;
        };
        if let Ok(pid) = pid.parse::<u32>()
            && mounts(&table)
                .iter()
                .any(|mount| covers(mount, theirs, path))
        {
            found.insert(space, pid);
        }
    }
    let mut pids: Vec<u32> = found.into_values().collect();
    pids.sort_unstable();
    Ok(pids)
}

/// Takes the instance off the shared directory in a process' mount namespace.
fn uncover(pid: u32, path: &str) -> Result<(), String> {
    let space = format!("--mount=/proc/{pid}/ns/mnt");
    let done = outcome(Call::new(
        ["nsenter", &space, "umount", "--lazy", path],
        UMOUNT_TIMEOUT,
    ));
    match done.status {
        0 => Ok(()),
        status if done.stderr.is_empty() => Err(format!("exit {status}")),
        _ => Err(done.stderr),
    }
}

/// Puts what the logins have in their instances back in the shared directories. Each open login
/// that looks at an instance then has it taken off and goes on with the same files under the
/// same paths; what it wrote meanwhile follows, and the emptied instance goes.
pub fn give_back(
    paths: &[String],
    logins: &[String],
    parent: Parent,
) -> Result<GivenBack, Failure> {
    check_parents(paths, parent)?;
    let mut out = GivenBack::default();
    for path in paths.iter().map(|path| without_slash(path)) {
        let shared = Path::new(path);
        for login in logins {
            let theirs = instance(path, login);
            if !handles::look(&theirs)
                .is_ok_and(|look| look.is_some_and(|look| look.is_directory()))
            {
                continue;
            }
            let opened =
                |path: &Path| Directory::open(path).map_err(|error| Failure::file(path, error));
            let (source, target) = (opened(&theirs)?, opened(shared)?);
            let mut merged = |failed: &mut Vec<(PathBuf, String)>| {
                merge(
                    (&source, &theirs),
                    (&target, shared),
                    &mut out.moved,
                    failed,
                )
                .map_err(|error| Failure::file(&theirs, error))
            };
            // What cannot move is named the second time, if it still cannot.
            merged(&mut Vec::new())?;
            let covering = lookers(&theirs.to_string_lossy(), path)
                .map_err(|error| Failure::file("/proc", error))?;
            for pid in covering {
                match uncover(pid, path) {
                    Ok(()) => out.uncovered += 1,
                    Err(why) => out
                        .failed
                        .push((format!("{path} of process {pid}").into(), why)),
                }
            }
            // What an open login wrote until then.
            merged(&mut out.failed)?;
            // What stays keeps its directory, and is listed.
            _ = fs::remove_dir(&theirs);
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_instance_on_a_separate_var_is_found_by_its_mount_point() {
        let line = "301 23 8:2 /tmp-inst/alice /var/tmp rw shared:2 - ext4 /dev/sda2 rw";
        for (line, theirs, path, covered) in [
            (line, "/var/tmp-inst/alice", "/var/tmp", true),
            (line, "/var/tmp-inst/alice", "/tmp", false),
            (line, "/var/tmp-inst/malice", "/var/tmp", false),
            (
                "401 23 0:41 / /var/tmp rw - tmpfs t rw",
                "/var/tmp-inst/alice",
                "/var/tmp",
                false,
            ),
            (
                r"3 2 8:2 /tmp-inst/a\040b /var/tmp rw - xfs x rw",
                "/var/tmp-inst/a b",
                "/var/tmp",
                true,
            ),
            ("301 23 8:2", "/var/tmp-inst/alice", "/var/tmp", false),
        ] {
            let mounts = mounts(line.as_bytes());
            assert_eq!(
                mounts.iter().any(|mount| covers(mount, theirs, path)),
                covered,
                "{line} {theirs} {path}"
            );
        }
    }
}
