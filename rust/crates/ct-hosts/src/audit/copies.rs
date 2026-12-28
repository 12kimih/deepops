//! The copies of configuration files that upgrades, editors and people leave beside them.

use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{self, Read as _};
use std::os::unix::fs::PermissionsExt as _;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use ct_sys::exits::reason;
use ct_sys::mounts::Table;
use ct_text::text::lines;
use regex::Regex;

use super::diff::unified;
use super::files::Scripts;
use super::packages::{canonical, is_shipped};
use super::{name_of, shown, walked};
use crate::fixed;

/// What left a copy, by its name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Left {
    /// The version dpkg, ucf or rpm would have installed over a changed file.
    Offer,
    /// The file before a package's or the installer's took its place. Nothing reads it again.
    Replaced,
    /// dpkg's working files: an unpacked package's file waits as one, and dpkg skips the file
    /// when that is gone.
    Working,
    /// An editor or a person.
    Hand,
}

const ENDS: [(&str, Left); 20] = [
    (".dpkg-dist", Left::Offer),
    (".ucf-dist", Left::Offer),
    (".rpmnew", Left::Offer),
    (".dpkg-old", Left::Replaced),
    (".ucf-old", Left::Replaced),
    (".update-old", Left::Replaced),
    (".curtin.orig", Left::Replaced),
    (".curtin.old", Left::Replaced),
    (".rpmsave", Left::Replaced),
    (".rpmorig", Left::Replaced),
    (".dpkg-new", Left::Working),
    (".dpkg-bak", Left::Working),
    (".dpkg-tmp", Left::Working),
    (".ucf-new", Left::Working),
    (".bak", Left::Hand),
    (".orig", Left::Hand),
    (".save", Left::Hand),
    (".old", Left::Hand),
    ("~", Left::Hand),
    ("", Left::Hand),
];

/// A directory whose *.old files are a package's own working copies.
const SKIP: &str = "/etc/xml/";
/// The copies a running service keeps of its own configuration, written anew as it changes it.
static SERVICE_COPIES: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"^/dirsrv/slapd-[^/]+/dse\.ldif\.bak$"));

/// What left a copy and the file it sits beside, by its name; None for a file that is no copy.
fn copied(path: &str) -> Option<(&str, Left)> {
    let named = ENDS.iter().filter(|(end, _)| !end.is_empty());
    let mut found = named.filter_map(|(end, left)| Some((path.strip_suffix(end)?, *left)));
    found.find(|(beside, _)| !beside.is_empty() && !path.contains('\n'))
}

/// A copy, and what is known by its name.
#[derive(Debug, Clone)]
pub(crate) struct Copy {
    pub(crate) path: PathBuf,
    pub(crate) left: Left,
}

/// The copies under a directory, but those a package's script keeps to put back.
pub(crate) fn found(root: &str, scripts: &Scripts, table: &Table) -> Vec<Copy> {
    let below = root.trim_end_matches('/');
    let mut found: Vec<Copy> = walked(Path::new(root), table)
        .into_iter()
        .filter(|(top, _)| !format!("{}/", top.display()).starts_with(SKIP))
        .flat_map(|(_, files)| files)
        .filter_map(|path| {
            let (_, left) = copied(&name_of(&path).to_string_lossy())?;
            let whole = path.to_string_lossy();
            let service = whole
                .strip_prefix(below)
                .is_some_and(|rest| SERVICE_COPIES.is_match(rest));
            let package = matches!(left, Left::Offer | Left::Replaced);
            let kept = service || (!package && scripts.keep(&path));
            (!kept).then(|| Copy {
                path: path.clone(),
                left,
            })
        })
        .collect();
    found.sort_by(|a, b| a.path.as_os_str().cmp(b.path.as_os_str()));
    found
}

fn beside(path: &Path) -> Option<PathBuf> {
    let (own, _) = copied(path.to_str()?)?;
    Some(PathBuf::from(own))
}

fn is_same(a: &Path, b: &Path) -> io::Result<bool> {
    if fs::metadata(a)?.len() != fs::metadata(b)?.len() {
        return Ok(false);
    }
    let (mut a, mut b) = (File::open(a)?, File::open(b)?);
    loop {
        let (mut left, mut right) = (Vec::new(), Vec::new());
        a.by_ref().take(1 << 16).read_to_end(&mut left)?;
        b.by_ref().take(1 << 16).read_to_end(&mut right)?;
        if left != right || left.is_empty() {
            return Ok(left == right);
        }
    }
}

/// Why a package's copy holds nothing the host needs, or None while it may: it is the version a
/// package replaced; or an offer beside a file that is already what the package ships or that a
/// role writes; or it equals the file. An offer beside a file changed by hand stays, the sign of
/// that change. Never without the file itself: a package's script may be between moving it away
/// and writing the new one.
pub(crate) fn superseded(
    copy: &Copy,
    shipped: &HashMap<PathBuf, String>,
    claimed: &HashSet<PathBuf>,
) -> Option<String> {
    let (path, own) = (&copy.path, beside(&copy.path)?);
    if copy.left == Left::Working
        || path.is_symlink()
        || own.is_symlink()
        || !path.is_file()
        || !own.is_file()
    {
        return None;
    }
    let shown = shown(&own);
    // A file that cannot be read may hold anything.
    if is_same(path, &own).ok()? {
        return Some(format!("equals {shown}"));
    }
    match copy.left {
        Left::Replaced => Some(format!("the version {shown} replaced")),
        Left::Offer if claimed.contains(&canonical(&own)) => Some(format!("a role writes {shown}")),
        Left::Offer if is_shipped(&own, shipped.get(&own)).ok()? => {
            Some(format!("{shown} is its package's current version"))
        }
        _ => None,
    }
}

/// How much of a file is looked at, and how many lines of a difference are shown.
const LOOKED: u64 = 1 << 20;
const LINES: usize = 200;

fn start_of(path: &Path) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    File::open(path)?.take(LOOKED).read_to_end(&mut bytes)?;
    Ok(bytes)
}

/// Why a person may not be shown a file, or None: what is shown is what any account on the host
/// could read, so its mode lets everyone read it, every directory above it lets everyone
/// through, and it is text.
fn hidden(path: &Path) -> Option<String> {
    let look = || -> io::Result<Option<String>> {
        if fs::metadata(path)?.permissions().mode() & 0o004 == 0 {
            return Ok(Some(
                "not readable by everyone: it may hold a secret".to_owned(),
            ));
        }
        for parent in std::path::absolute(path)?.ancestors().skip(1) {
            if fs::metadata(parent)?.permissions().mode() & 0o001 == 0 {
                return Ok(Some(format!(
                    "in {}, which not everyone may enter: it may hold a secret",
                    shown(parent)
                )));
            }
        }
        Ok(start_of(path)?.contains(&0).then(|| "binary".to_owned()))
    };
    look().unwrap_or_else(|error| Some(unreadable(&error)))
}

fn unreadable(error: &io::Error) -> String {
    format!("unreadable: {}", reason(error))
}

/// What a copy holds against the file it is of, for the record of its removal: the difference,
/// or in parentheses why it is not shown.
pub(crate) fn difference(path: &Path) -> String {
    let own = beside(path).filter(|own| own.is_file());
    let Some(own) = own else {
        return "(no file of the name it copies beside it)".to_owned();
    };
    if let Some(why) = hidden(path).or_else(|| hidden(&own)) {
        return format!("({why})");
    }
    let (old, new) = match (start_of(&own), start_of(path)) {
        (Ok(old), Ok(new)) => (old, new),
        (Err(error), _) | (_, Err(error)) => return format!("({})", unreadable(&error)),
    };
    let (old, new) = (String::from_utf8_lossy(&old), String::from_utf8_lossy(&new));
    let mut said = unified(&lines(&old), &lines(&new), &shown(&own), &shown(path));
    if said.is_empty() {
        return "(the same text)".to_owned();
    }
    if said.len() > LINES {
        let more = said.len() - LINES;
        said.truncate(LINES);
        said.push(format!("({more} more lines)"));
    }
    said.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_copy_is_known_by_the_end_of_its_name() {
        for (name, known) in [
            ("a.dpkg-dist", Some(("a", Left::Offer))),
            ("a.dpkg-old", Some(("a", Left::Replaced))),
            ("a.sources.curtin.orig", Some(("a.sources", Left::Replaced))),
            ("a.bak~", Some(("a.bak", Left::Hand))),
            (".old", None),
            ("a.old", Some(("a", Left::Hand))),
            ("a.ucf-new", Some(("a", Left::Working))),
            ("a.conf", None),
            ("a\nb.old", None),
        ] {
            assert_eq!(copied(name), known, "{name}");
        }
    }
}
