//! Every program of the cluster's own, in one binary: `cluster-tools PROGRAM [ARGUMENTS]`.
//!
//! One file is one release: it is copied and switched to whole, and what the programs share is
//! in it once. Each command people run is a launcher that names its program here.

use std::process::ExitCode;

use ct_cli::{Program, own_arguments};
use ct_sys::exits::{CANNOT_RUN, OK};
use ct_sys::{limits, output};

/// The programs, each crate's own list.
const PROGRAMS: &[&[Program]] = &[
    ct_devices::PROGRAMS,
    ct_hosts::PROGRAMS,
    ct_notify::PROGRAMS,
    ct_operations::PROGRAMS,
    ct_queue::PROGRAMS,
    ct_reports::PROGRAMS,
    ct_storage::PROGRAMS,
    ct_usage::PROGRAMS,
];

/// The commit this was built from, and the release of the Python package it was judged against
/// (its directory's name on a host, by its content). Given at the build
/// (`rust/tools/release_build.py`); a build without them says so.
const COMMIT: &str = known(option_env!("CLUSTER_TOOLS_COMMIT"));
const PYTHON: &str = known(option_env!("CLUSTER_TOOLS_PYTHON"));

const fn known(given: Option<&'static str>) -> &'static str {
    match given {
        Some(given) => given,
        None => "unknown",
    }
}

fn main() -> ExitCode {
    limits::no_core();
    let mut words = own_arguments().into_iter();
    let name = words.next().unwrap_or_default();
    let mut programs = PROGRAMS.iter().copied().flatten();
    if name == "--list" {
        let names: Vec<&str> = programs.map(|program| program.name).collect();
        let written = output::write(&(names.join("\n") + "\n"));
        return ExitCode::from(written.map_or_else(|failure| failure.status().0, |()| OK));
    }
    if name == "--version" {
        let written = output::write(&format!("commit {COMMIT}\npython {PYTHON}\n"));
        return ExitCode::from(written.map_or_else(|failure| failure.status().0, |()| OK));
    }
    if let Some(program) = programs.find(|program| program.name == name) {
        return (program.main)(words.collect());
    }
    output::say(&format!(
        "cluster-tools: no program {name:?} here; cluster-tools --list names them"
    ));
    ExitCode::from(CANNOT_RUN)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_build_that_is_not_told_what_it_is_says_so() {
        assert_eq!(known(None), "unknown");
        assert_eq!(known(Some("abc")), "abc");
    }
}
