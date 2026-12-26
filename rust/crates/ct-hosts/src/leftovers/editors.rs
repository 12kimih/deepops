//! The servers of editors and notebooks, told from what else a person runs.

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

/// Whether a process is an editor's or a notebook's server: its program inside one of the
/// editors' directories of the home (the exe link's path, which a program cannot rename), or
/// Jupyter's command.
pub(super) fn is_editor(process: &Process, home: Option<&str>) -> bool {
    home.is_some_and(|home| accounts::in_home(&process.exe, home, &EDITORS))
        || process
            .argv
            .iter()
            .take(3)
            .any(|word| JUPYTER.is_match(word))
}
