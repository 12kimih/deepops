//! What a host says of itself, in the words every program here uses.

use std::collections::HashMap;
use std::path::Path;
use std::sync::{LazyLock, Mutex, PoisonError};

use ct_sys::procfs;
use ct_text::text::{lines, strip};
use regex::Regex;

use crate::fixed;

/// A person's own part of the cgroup tree: what their logins run.
static USER_SLICE: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"/user\.slice/user-(\d+)\.slice(?:/|$)"));

/// The number of the user whose slice a process is in, by its cgroup file, as it is written.
pub(crate) fn slice_of(cgroup: &str) -> Option<&str> {
    let found = USER_SLICE.captures(cgroup)?.get(1)?;
    Some(found.as_str())
}

/// The processes there are now; none where there is no such /proc.
pub(crate) fn pids(proc_root: &Path) -> Vec<u32> {
    procfs::pids(proc_root).unwrap_or_default()
}

/// The text of a file of a process.
pub(crate) fn of(proc_root: &Path, pid: u32, file: &str) -> Option<String> {
    procfs::read(&proc_root.join(pid.to_string()).join(file))
}

/// What a rule asks of an account.
#[derive(Debug, Clone)]
struct Account {
    name: String,
    home: String,
}

/// The account of a number, None where the name service has none now. One that is found is asked
/// for once: these programs run for seconds, and a host's processes are thousands of a few
/// people's. One that is not is asked for again, as a rule looks once more before it ends
/// anything: the directory may have been silent for a moment.
fn account(uid: i64) -> Option<Account> {
    static KNOWN: LazyLock<Mutex<HashMap<u32, Account>>> = LazyLock::new(Mutex::default);
    let uid = u32::try_from(uid).ok()?;
    // Taken from a lock whose holder panicked too: an entry is whole or not there. It is not
    // held while the name service is asked, which may be long: two may then ask for one.
    let known = || KNOWN.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(own) = known().get(&uid) {
        return Some(own.clone());
    }
    let user = ct_sys::accounts::by_uid(uid)?;
    let own = Account {
        home: user.dir.to_string_lossy().into_owned(),
        name: user.name,
    };
    known().insert(uid, own.clone());
    Some(own)
}

/// The name of an account, its number where there is none.
pub(crate) fn name_of(uid: i64) -> String {
    account(uid).map_or_else(|| uid.to_string(), |own| own.name)
}

/// The home directory of an account, None where it is not known or has none.
pub(crate) fn home_of(uid: i64) -> Option<String> {
    let home = account(uid)?.home;
    (!home.is_empty()).then_some(home)
}

/// The lines of a text that are not blank.
pub(crate) fn filled(text: &str) -> Vec<&str> {
    lines(text)
        .into_iter()
        .filter(|line| !strip(line).is_empty())
        .collect()
}

/// A block of "Name=value" lines, the last of a name counting.
pub(crate) fn property<'t>(block: &'t str, name: &str) -> Option<&'t str> {
    lines(block)
        .into_iter()
        .filter_map(|line| line.split_once('='))
        .rfind(|(own, _)| *own == name)
        .map(|(_, value)| value)
}

/// `os.path.normpath`: without `.`, `..` and doubled slashes, nothing looked at. Two slashes at
/// the start stay, as POSIX leaves them a meaning.
pub(crate) fn normal(path: &str) -> String {
    let root = match path.bytes().take_while(|&b| b == b'/').count() {
        0 => "",
        2 => "//",
        _ => "/",
    };
    let mut parts: Vec<&str> = Vec::new();
    for part in path.split('/') {
        match part {
            "" | "." => {}
            ".." if parts.last().is_some_and(|last| *last != "..") => {
                parts.pop();
            }
            ".." if !root.is_empty() => {}
            part => parts.push(part),
        }
    }
    let whole = format!("{root}{}", parts.join("/"));
    if whole.is_empty() {
        ".".to_owned()
    } else {
        whole
    }
}

/// `os.path.dirname`.
pub(crate) fn parent(path: &str) -> &str {
    let head = path.rfind('/').and_then(|at| path.get(..=at)).unwrap_or("");
    let trimmed = head.trim_end_matches('/');
    if trimmed.is_empty() { head } else { trimmed }
}

/// `os.path.basename`.
pub(crate) fn base(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_are_taken_apart_as_posix_does() {
        for (path, whole) in [
            ("", "."),
            ("/", "/"),
            ("//a//b/", "//a/b"),
            ("///a/../..", "/"),
            ("../a/./..", ".."),
            ("a/..", "."),
        ] {
            assert_eq!(normal(path), whole, "{path}");
        }
        for (path, up) in [
            ("/a", "/"),
            ("a", ""),
            ("/a/b/", "/a/b"),
            ("//a", "//"),
            ("/", "/"),
        ] {
            assert_eq!(parent(path), up, "{path}");
        }
    }
}
