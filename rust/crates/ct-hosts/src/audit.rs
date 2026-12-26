//! What changes how a host behaves without a package's or deepops' say, read-only: the core of
//! the drift check. Nothing here removes or changes anything.
//!
//! An item deepops wrote is marked "(deepops)": its name or its text says so. Debian's family
//! for the dpkg, apt and pam-auth-update readings, RHEL's for the dnf and authselect ones, rpm
//! for the conffiles there; each finds nothing where its tool is not.

pub(crate) mod conffiles;
pub(crate) mod copies;
mod diff;
pub(crate) mod files;
pub(crate) mod history;
mod ini;
pub(crate) mod packages;
pub(crate) mod pam;
pub(crate) mod sources;

use std::collections::HashSet;
use std::ffi::OsStr;
use std::fs::File;
use std::io::Read as _;
use std::os::unix::ffi::OsStrExt as _;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use ct_sys::procfs;
use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::text::partition;
use regex::Regex;

use crate::fixed;

/// What marks an item deepops wrote.
pub(crate) const DEEPOPS: &str = " (deepops)";
/// How much of a file is searched for a mark, in characters: a marker stands near its start.
const LIMIT: usize = 1 << 20;
/// A deepops role says so in what it writes: the role by its path, or "`DeepOps`". A template's
/// "Ansible managed" header is every Ansible's default: it marks a file for an audit alone.
static MARK: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"(?i)ansible managed|deepops|\broles/[a-z0-9_-]+"));

/// A path as text for people and labels: a byte that is no UTF-8 as \xNN.
pub(crate) fn shown(path: &Path) -> String {
    let chunks = path.as_os_str().as_bytes().utf8_chunks();
    let mut parts = Vec::new();
    for chunk in chunks {
        parts.push(chunk.valid().to_owned());
        parts.extend(chunk.invalid().iter().map(|byte| format!("\\x{byte:02x}")));
    }
    parts.concat()
}

/// The first so many characters of a file, each line end a newline; None where it cannot be
/// read.
fn head(path: &Path, characters: usize) -> Option<String> {
    let mut bytes = Vec::new();
    // Four bytes at most to a character.
    let most = u64::try_from(characters).ok()?.checked_mul(4)?;
    File::open(path)
        .ok()?
        .take(most)
        .read_to_end(&mut bytes)
        .ok()?;
    let mut text = String::from_utf8_lossy(&bytes).into_owned();
    if text.contains('\r') {
        text = text.replace("\r\n", "\n").replace('\r', "\n");
    }
    if let Some((end, _)) = text.char_indices().nth(characters) {
        text.truncate(end);
    }
    Some(text)
}

/// Whether a file's text matches a pattern.
fn matches(path: &Path, pattern: &Regex) -> bool {
    head(path, LIMIT).is_some_and(|text| pattern.is_match(&text))
}

/// A path's own name, "" for none.
fn name_of(path: &Path) -> &OsStr {
    path.file_name().unwrap_or_default()
}

/// The path as an item: marked when its name or its text says a deepops role wrote it.
pub(crate) fn labelled(path: &Path) -> String {
    let named = name_of(path)
        .to_string_lossy()
        .to_lowercase()
        .contains("deepops");
    let mark = if named || matches(path, &MARK) {
        DEEPOPS
    } else {
        ""
    };
    format!("{}{mark}", shown(path))
}

/// The sorted names in a directory; None where it is none.
fn listed(directory: &Path) -> Option<Vec<PathBuf>> {
    let entries = std::fs::read_dir(directory).ok()?;
    let mut paths: Vec<PathBuf> = entries
        .filter_map(Result::ok)
        .map(|entry| entry.path())
        .collect();
    paths.sort_by(|a, b| a.as_os_str().cmp(b.as_os_str()));
    Some(paths)
}

fn ends_with(path: &Path, end: &str) -> bool {
    path.as_os_str().as_bytes().ends_with(end.as_bytes())
}

/// Every file under a directory that is no directory and no link to one, by the directory it is
/// in. A directory that cannot be read has none.
fn walked(root: &Path) -> Vec<(PathBuf, Vec<PathBuf>)> {
    let mut found = Vec::new();
    let mut left = vec![root.to_owned()];
    while let Some(top) = left.pop() {
        let Some(paths) = listed(&top) else {
            continue;
        };
        let (directories, files): (Vec<_>, Vec<_>) =
            paths.into_iter().partition(|path| path.is_dir());
        left.extend(directories.into_iter().filter(|path| !path.is_symlink()));
        found.push((top, files));
    }
    found
}

/// What the component record says deepops wrote: the files (those a role writes, and the
/// packages' it edits in place), and the directories it owns, each with a "/" at its end.
#[derive(Debug, Clone, Default)]
pub(crate) struct Claims {
    pub(crate) files: HashSet<PathBuf>,
    pub(crate) directories: Vec<String>,
}

impl Claims {
    /// Nothing for a missing or unreadable record.
    pub(crate) fn read(record: &Path) -> Self {
        let text = procfs::read(record).unwrap_or_default();
        let record = json::parse(&text).unwrap_or_default();
        let items = record.get("items");
        let listed = items.items().iter().filter_map(Json::as_str);
        let named = items.as_map().map(Map::keys).into_iter().flatten();
        let mut claims = Claims::default();
        for item in named.chain(listed) {
            match partition(item, ":") {
                (_, "") => {}
                ("file" | "edit", path) => {
                    claims.files.insert(packages::canonical(Path::new(path)));
                }
                ("dir" | "tree", path) => {
                    let directory = format!("{}/", path.trim_end_matches('/'));
                    claims.directories.push(directory);
                }
                _ => {}
            }
        }
        claims
    }

    /// Whether a path lies in one of the directories.
    pub(crate) fn holds(&self, path: &Path) -> bool {
        let path = path.as_os_str().as_bytes();
        self.directories
            .iter()
            .any(|own| path.starts_with(own.as_bytes()))
    }
}
