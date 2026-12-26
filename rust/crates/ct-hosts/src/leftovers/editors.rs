//! The servers of editors and notebooks, told from what else a person runs.

use std::fs;
use std::sync::LazyLock;

use ct_sys::accounts;
use regex::Regex;

use super::processes::Process;
use crate::fixed;

/// Where an editor installs its server in its user's home (VS Code's Remote docs:
/// "~/.vscode-server"; the others' forks name theirs the same way; `JetBrains`' remote IDE under
/// its cache).
const EDITORS: [&str; 6] = [
    ".vscode-server",
    ".vscode-server-insiders",
    ".cursor-server",
    ".windsurf-server",
    ".vscodium-server",
    ".cache/JetBrains/RemoteDev",
];
static JUPYTER: LazyLock<Regex> = LazyLock::new(|| fixed(r"(^|/)jupyter-(lab|notebook|server)$"));

/// The directories an editor's server is in, below a home, and below where the home leads.
pub(super) fn editor_roots(uid: i64) -> Vec<String> {
    let home = u32::try_from(uid)
        .ok()
        .and_then(accounts::by_uid)
        .map(|user| user.dir);
    let Some(home) = home.filter(|home| !home.as_os_str().is_empty()) else {
        return Vec::new();
    };
    // A home that cannot be followed is known by its own path alone.
    let real = fs::canonicalize(&home).ok();
    let homes = [Some(home), real].into_iter().flatten();
    homes
        .flat_map(|home| EDITORS.map(|editor| format!("{}/", home.join(editor).display())))
        .collect()
}

/// Whether a process is an editor's or a notebook's server: its program inside one of the
/// editors' directories (the exe link's path, which a program cannot rename), or Jupyter's
/// command.
pub(super) fn is_editor(process: &Process, roots: &[String]) -> bool {
    roots
        .iter()
        .any(|root| process.exe.starts_with(root.as_str()))
        || process
            .argv
            .iter()
            .take(3)
            .any(|word| JUPYTER.is_match(word))
}
