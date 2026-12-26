//! Whose a process is, from its /proc/PID/cgroup, by the kernel's cgroup structure.
//!
//! Slurm puts every process of a job under one job directory: on cgroup v2 a child of
//! slurmstepd.scope other than "system", slurmstepd's waiting area; on cgroup v1 a child of
//! `/slurm/uid_UID`. That directory's name is the job's key, opaque here: which job id a key is
//! comes from Slurm (scontrol listpids), never from the name.

use std::fs;
use std::hash::Hash;
use std::path::Path;

use ct_sys::procfs::lines;
use indexmap::IndexMap;

/// How deep in slices Slurm's scope may sit (cgroup.conf's `CgroupSlice` may nest).
const SLICE_DEPTH: usize = 4;

/// Where a process is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Place {
    /// In a job, by the job directories, one in practice.
    Job(Vec<String>),
    /// In Slurm's hierarchy, in no job.
    Slurm,
    Outside,
    /// The text is no cgroup file: whoever asks must not take the process for no job's.
    Unreadable,
}

fn is_scope(name: &str) -> bool {
    let Some(stem) = name.strip_suffix(".scope") else {
        return false;
    };
    let named = |at: usize| {
        let (before, after) = (
            stem.get(..at).unwrap_or_default(),
            stem.get(at + "slurmstepd".len()..).unwrap_or_default(),
        );
        let before = before.is_empty() || (before.len() > 1 && before.ends_with('_'));
        before && (after.is_empty() || (after.len() > 1 && after.starts_with('_')))
    };
    stem.match_indices("slurmstepd").any(|(at, _)| named(at))
}

/// The path of a line of a cgroup file.
fn path_of(line: &str) -> Option<&str> {
    let (number, rest) = line.split_once(':')?;
    let (_, path) = rest.split_once(':')?;
    let numbered = !number.is_empty() && number.bytes().all(|b| b.is_ascii_digit());
    path.starts_with('/').then_some(path).filter(|_| numbered)
}

/// Where Slurm's scope is among the parts of a path. A directory of its name counts only where
/// root alone makes directories, in slices and never below user.slice: the rest of the tree is
/// delegated, and a person or a container names directories there as it likes.
fn scope_of(parts: &[&str]) -> Option<usize> {
    let at = parts.iter().position(|part| is_scope(part))?;
    let slices = parts
        .get(..at)?
        .iter()
        .all(|part| part.strip_suffix(".slice").is_some());
    (slices && parts.first() != Some(&"user.slice")).then_some(at)
}

/// Whether a path is in Slurm's hierarchy, and the key of its job there.
fn key_of(path: &str) -> (bool, Option<&str>) {
    let parts: Vec<&str> = path.split('/').filter(|part| !part.is_empty()).collect();
    if let Some(scope) = scope_of(&parts) {
        return (
            true,
            parts
                .get(scope + 1)
                .copied()
                .filter(|below| *below != "system"),
        );
    }
    let v1 = parts.first().is_some_and(|root| {
        *root == "slurm"
            || root
                .strip_prefix("slurm_")
                .is_some_and(|node| !node.is_empty())
    });
    let user = |part: &&str| {
        part.strip_prefix("uid_")
            .is_some_and(|uid| !uid.is_empty() && uid.bytes().all(|b| b.is_ascii_digit()))
    };
    (
        v1,
        parts
            .get(1)
            .filter(|part| v1 && user(part))
            .and_then(|_| parts.get(2))
            .copied(),
    )
}

/// Where the process of a cgroup file's text is.
pub fn classify(text: &str) -> Place {
    let paths: Option<Vec<&str>> = lines(text).map(path_of).collect();
    let Some(paths) = paths.filter(|paths| !paths.is_empty()) else {
        return Place::Unreadable;
    };
    let mut keys: Vec<String> = Vec::new();
    for key in paths.iter().filter_map(|path| key_of(path).1) {
        if !keys.iter().any(|known| known == key) {
            keys.push(key.to_owned());
        }
    }
    if !keys.is_empty() {
        Place::Job(keys)
    } else if paths.iter().any(|path| key_of(path).0) {
        Place::Slurm
    } else {
        Place::Outside
    }
}

/// The job directory of a cgroup file's text, under the cgroup v2 root; None for a process in no
/// job or on cgroup v1, whose controllers each have a tree.
pub fn job_path(text: &str) -> Option<String> {
    let mut filled = lines(text);
    let path = path_of(filled.next()?).filter(|_| filled.next().is_none())?;
    let parts: Vec<&str> = path.split('/').filter(|part| !part.is_empty()).collect();
    let scope = scope_of(&parts)?;
    parts.get(scope + 1).filter(|below| **below != "system")?;
    Some(format!("/{}", parts.get(..scope + 2)?.join("/")))
}

/// Every slurmstepd scope under the cgroup v2 root, as a path below it.
pub fn scopes(root: &Path) -> Vec<String> {
    let mut found = Vec::new();
    let mut left = vec![(String::new(), 0)];
    while let Some((path, depth)) = left.pop() {
        // A slice that went while it was looked at has no scope.
        let Ok(entries) = fs::read_dir(root.join(path.trim_start_matches('/'))) else {
            continue;
        };
        let directories = entries
            .filter_map(Result::ok)
            .filter(|entry| entry.file_type().is_ok_and(|kind| kind.is_dir()));
        for name in directories.map(|entry| entry.file_name().to_string_lossy().into_owned()) {
            if is_scope(&name) {
                found.push(format!("{path}/{name}"));
            } else if name.strip_suffix(".slice").is_some()
                && depth < SLICE_DEPTH
                && (depth > 0 || name != "user.slice")
            {
                left.push((format!("{path}/{name}"), depth + 1));
            }
        }
    }
    found.sort();
    found
}

/// Every job directory under the cgroup v2 root, as a path below it; None where there is no
/// slurmstepd scope (no slurmd here, or cgroup v1).
pub fn job_dirs(root: &Path) -> Option<Vec<String>> {
    let scopes = scopes(root);
    if scopes.is_empty() {
        return None;
    }
    let mut jobs = Vec::new();
    for scope in scopes {
        // A scope that went while it was looked at has no jobs.
        let Ok(entries) = fs::read_dir(root.join(scope.trim_start_matches('/'))) else {
            continue;
        };
        let directories = entries
            .filter_map(Result::ok)
            .filter(|entry| entry.file_type().is_ok_and(|kind| kind.is_dir()));
        let names = directories.map(|entry| entry.file_name().to_string_lossy().into_owned());
        jobs.extend(
            names
                .filter(|name| name != "system")
                .map(|name| format!("{scope}/{name}")),
        );
    }
    jobs.sort();
    Some(jobs)
}

/// The uid a job runs as: the most common among its processes' but root's, which are
/// slurmstepd's; 0 where every one is root's. Of equals, the first met.
pub fn owner(uids: &[u32]) -> u32 {
    most(uids.iter().copied().filter(|&uid| uid != 0)).unwrap_or(0)
}

/// The value there is most of, of equals the first met; None of none.
pub fn most<T: Eq + Hash>(values: impl IntoIterator<Item = T>) -> Option<T> {
    let mut counts: IndexMap<T, usize> = IndexMap::new();
    for value in values {
        *counts.entry(value).or_default() += 1;
    }
    // The last of equals is what max_by_key takes.
    let most = counts.into_iter().rev().max_by_key(|&(_, count)| count);
    most.map(|(value, _)| value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn of_as_many_the_first_met_is_most() {
        assert_eq!(most(["b", "a", "a", "b", "c"]), Some("b"));
        assert_eq!(most(["c", "a", "a"]), Some("a"));
        assert_eq!(most(Vec::<u32>::new()), None);
        assert_eq!((owner(&[0, 7, 0, 8]), owner(&[0, 0])), (7, 0));
    }
}
