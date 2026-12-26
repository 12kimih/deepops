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

use ct_sys::exits::Failure;
use ct_sys::mounts::{MOUNTINFO, Table};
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
    marked(path, is_named(path) || matches(path, &MARK))
}

/// [`labelled`] by the name alone, for a link whose text is another host's.
fn labelled_by_name(path: &Path) -> String {
    marked(path, is_named(path))
}

fn is_named(path: &Path) -> bool {
    let name = name_of(path).to_string_lossy().to_lowercase();
    name.contains("deepops")
}

fn marked(path: &Path, ours: bool) -> String {
    format!("{}{}", shown(path), if ours { DEEPOPS } else { "" })
}

/// The mount table of now, which says where a link leads and whether that is on another host's
/// filesystem. What a link leads to there is never looked at: that waits for a file server that
/// is gone, and the audit would find another thing while it is.
pub(crate) fn mount_table() -> Result<Table, Failure> {
    Table::read().map_err(|error| Failure::file(MOUNTINFO, error))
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
/// in; a link into another host's filesystem is one, whatever it leads to, and such a filesystem
/// mounted there is not entered. A directory that cannot be read has none.
fn walked(root: &Path, table: &Table) -> Vec<(PathBuf, Vec<PathBuf>)> {
    let shares = table.below(root);
    let mut found = Vec::new();
    let mut left = vec![root.to_owned()];
    while let Some(top) = left.pop() {
        let Ok(entries) = std::fs::read_dir(&top) else {
            continue;
        };
        let mut files = Vec::new();
        for entry in entries.filter_map(Result::ok) {
            // What the directory says of its entry: a look at the path waits for a dead share.
            let (path, Ok(kind)) = (entry.path(), entry.file_type()) else {
                continue;
            };
            if kind.is_dir() {
                left.extend(Some(path).filter(|path| !shares.contains(path)));
            } else if !kind.is_symlink() || table.at(&path).share().is_some() || !path.is_dir() {
                files.push(path);
            }
        }
        files.sort_by(|a, b| a.as_os_str().cmp(b.as_os_str()));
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
