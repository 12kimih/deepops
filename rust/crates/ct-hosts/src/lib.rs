//! What runs on a host outside Slurm, and what changed on it.

mod ask;
mod audit;
mod boots;
mod container_conf;
mod container_gc;
mod docker;
mod drift;
mod editors;
mod egress;
mod evidence;
mod forbidden;
mod host;
mod leftovers;
mod load;
pub mod login_procs;
mod neighbours;
mod networks;
mod package_copies;
mod settings;
#[allow(clippy::unreadable_literal, clippy::doc_markdown, unreachable_pub, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
mod unit_guard;
mod units_kept;
mod unix_http;

use ct_cli::Program;
use ct_sys::exits::{Failure, numbered};
use ct_sys::output;
use ct_text::text::repr;
use regex::Regex;

/// The programs of this crate.
pub const PROGRAMS: &[Program] = &[
    Program {
        name: "boots",
        main: |arguments| boots::main(&arguments),
    },
    Program {
        name: "container_conf",
        main: |arguments| container_conf::main(&arguments),
    },
    Program {
        name: "container_gc",
        main: |arguments| container_gc::main(&arguments),
    },
    Program {
        name: "egress_metrics",
        main: |arguments| egress::main(&arguments),
    },
    Program {
        name: "host_drift",
        main: |arguments| drift::main(&arguments),
    },
    Program {
        name: "host_evidence",
        main: |arguments| evidence::main(&arguments),
    },
    Program {
        name: "neighbour_metrics",
        main: |arguments| neighbours::main(&arguments),
    },
    Program {
        name: "package_copies",
        main: |arguments| package_copies::main(&arguments),
    },
    Program {
        name: unix_http::NAME,
        main: |arguments| unix_http::main(&arguments),
    },
    Program {
        name: "units_kept",
        main: |arguments| units_kept::main(&arguments),
    },
];

/// A pattern written in this crate.
fn fixed(pattern: &str) -> Regex {
    #[expect(
        clippy::expect_used,
        reason = "each is written here, and used in a test"
    )]
    Regex::new(pattern).expect("a pattern of our own")
}

/// A line on standard output, the record of what a run did.
fn told(line: &str) {
    // A closed output takes nothing from what was done.
    drop(output::write(&format!("host-evidence: {line}\n")));
}

/// A failure as `str(error)` of Python's `OSError` says it: "[Errno 2] No such file or directory:
/// '/x'".
fn os_words(failure: &Failure) -> String {
    match failure {
        Failure::File {
            path: Some(path),
            error,
        } => format!("{}: {}", numbered(error), repr(&path.display().to_string())),
        other => other.to_string(),
    }
}

/// The two lines before a metric's series in a textfile.
fn metric_head(name: &str, kind: &str, help: &str) -> String {
    format!("# HELP {name} {help}\n# TYPE {name} {kind}\n")
}
