//! The servers an editor on somebody's own machine starts on this host, by the folder it installs
//! them in below the home.
//!
//! The one place for every rule that spares them or judges them apart: the I/O rule never ends the
//! server a person's windows stand on, the login rules give a server and what came with it a time
//! of their own. A program is known by the path its exe link gives, which it cannot change, never
//! by its name. What the server starts (a terminal's shell, a search) is its own program.

use std::sync::LazyLock;

use regex::Regex;

use crate::fixed;
use crate::host::base;
use crate::tables::SERVERS;

/// Each folder, and the path below it of the server's program.
static PROGRAMS: LazyLock<Vec<(&str, Regex)>> = LazyLock::new(|| {
    let whole = |program: &str| fixed(&format!(r"\A(?:{program})\z"));
    SERVERS
        .iter()
        .map(|&(folder, program)| (folder, whole(program)))
        .collect()
});

/// The folders a program is in, each with what its server's program is and the program's own path
/// below it: folders of the home, or of any where it is None, one the host cannot tell. By the text
/// alone, and by the name the home's path ends in, as a home that a link leads to is under it too;
/// nothing is read at the home, which may be on a server that does not answer.
fn below<'e>(exe: &'e str, home: Option<&str>) -> Vec<(&'static Regex, &'e str)> {
    let name = home.map(|home| base(home.trim_end_matches('/')));
    if name == Some("") {
        return Vec::new();
    }
    let within = |(folder, program): &'static (&str, Regex)| {
        let folder = match name {
            Some(name) => format!("/{name}/{folder}/"),
            None => format!("/{folder}/"),
        };
        let (_, below) = exe.split_once(&folder)?;
        Some((program, below))
    };
    PROGRAMS.iter().filter_map(within).collect()
}

/// Whether a program is an editor's server, or anything installed with one.
pub(crate) fn is_installed(exe: &str, home: Option<&str>) -> bool {
    !below(exe, home).is_empty()
}

/// Whether a program is an editor's server.
pub(crate) fn is_server(exe: &str, home: Option<&str>) -> bool {
    let is_own = |(program, below): (&Regex, &str)| program.is_match(below);
    below(exe, home).into_iter().any(is_own)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_server_is_known_by_its_path_below_the_home() {
        for (path, home, server, installed) in [
            ("/home/user1/.vscode-server/node", "/home/user1", true, true),
            (
                "/data/user1/.cursor-server/bin/a/node",
                "/home/user1/",
                true,
                true,
            ),
            (
                "/home/user1/.vscode-server/a/rg",
                "/home/user1",
                false,
                true,
            ),
            (
                "/home/user2/.vscode-server/node",
                "/home/user1",
                false,
                false,
            ),
            (
                "/home/xuser1/.vscode-server/node",
                "/home/user1",
                false,
                false,
            ),
            (
                "/home/user1/.vscode-server-old/node",
                "/home/user1",
                false,
                false,
            ),
            (
                "/home/user1/x/.vscode-server/node",
                "/home/user1",
                false,
                false,
            ),
            ("/.vscode-server/node", "/", false, false),
            ("", "/home/user1", false, false),
        ] {
            assert_eq!(is_server(path, Some(home)), server, "{path}");
            assert_eq!(is_installed(path, Some(home)), installed, "{path}");
        }
        assert!(is_server("/home/any/.vscode-server/node", None));
        assert!(!is_server("/usr/bin/node", None));
    }
}
