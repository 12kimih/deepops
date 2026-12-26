//! The servers of editors and notebooks, told from what else a person runs.

use std::sync::LazyLock;

use regex::Regex;

use super::processes::Process;
use crate::{editors, fixed};

static JUPYTER: LazyLock<Regex> = LazyLock::new(|| fixed(r"(^|/)jupyter-(lab|notebook|server)$"));

/// Whether a process is an editor's or a notebook's server, or came with one: its program
/// installed below the home by an editor, or Jupyter's command.
pub(super) fn is_editor(process: &Process, home: Option<&str>) -> bool {
    home.is_some_and(|home| editors::is_installed(&process.exe, Some(home)))
        || process
            .argv
            .iter()
            .take(3)
            .any(|word| JUPYTER.is_match(word))
}
