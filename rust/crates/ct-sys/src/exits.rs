//! The exit status of every cluster command, and the failures that set it.
//!
//! One convention, so a script or an agent reads any command the same way, as monitoring tools
//! do: 0 ok; 1 at risk, only from a command that judges; 2 could not run, where the same call
//! again fails again; 3 a source (Slurm, Prometheus, a file) did not answer, retry later.

use std::io;
use std::path::PathBuf;

use crate::tables::{NOTE, NOTE_JUDGES};

pub const OK: u8 = 0;
pub const AT_RISK: u8 = 1;
pub const CANNOT_RUN: u8 = 2;
pub const UNKNOWN: u8 = 3;
/// The reader of the output went before all was said. No success: a program that says each step
/// as it takes it stops there, its work half done.
const UNREAD: u8 = 120;
/// What a shell adds to the number of the signal that ended a command.
const SIGNALLED: u8 = 128;

/// What ends a program before its work is done. Its text is the one line a person reads.
#[derive(Debug, thiserror::Error)]
pub enum Failure {
    /// What was asked cannot be done here: a wrong option, a broken config, no Slurm client.
    #[error("{0}")]
    CannotRun(String),
    /// A source gave no usable answer: it failed, was silent, or said what nobody can read.
    #[error("{0}")]
    NoAnswer(String),
    /// A file that could not be read or written, by its name where one is known.
    #[error("{}", file_words(path.as_ref(), error))]
    File {
        path: Option<PathBuf>,
        error: io::Error,
    },
    /// Ctrl-C, or another signal the program caught.
    #[error("stopped by signal {signal}")]
    Stopped { signal: u8 },
    /// The reader of the output has gone (`sq | head`): nothing is left to say.
    #[error("the reader has gone")]
    Closed,
    /// The program has said all there is and ends with this status: a help, a wrong option.
    #[error("exit status {0}")]
    Exit(u8),
}

impl Failure {
    /// The exit status, and whether the failure's text is still to be said.
    pub fn status(&self) -> (u8, bool) {
        match self {
            Failure::CannotRun(_) => (CANNOT_RUN, true),
            Failure::NoAnswer(_) | Failure::File { .. } => (UNKNOWN, true),
            Failure::Stopped { signal } => (SIGNALLED.saturating_add(*signal), false),
            Failure::Closed => (UNREAD, false),
            Failure::Exit(status) => (*status, false),
        }
    }

    pub fn file(path: impl Into<PathBuf>, error: io::Error) -> Self {
        Failure::File {
            path: Some(path.into()),
            error,
        }
    }
}

fn file_words(path: Option<&PathBuf>, error: &io::Error) -> String {
    match path {
        Some(path) => format!("{}: {}", path.display(), reason(error)),
        None => numbered(error),
    }
}

/// `error.strerror`: the system's words for an error, without Rust's "(os error N)".
pub fn reason(error: &io::Error) -> String {
    let said = error.to_string();
    let ours = error
        .raw_os_error()
        .and_then(|code| said.strip_suffix(&format!(" (os error {code})")));
    ours.map_or_else(|| said.clone(), str::to_owned)
}

/// An error of a program's own words that has a number of the system's.
#[derive(Debug, thiserror::Error)]
#[error("{words}")]
pub struct Worded {
    pub code: i32,
    pub words: String,
}

/// `str(error)` of an `OSError` without a file: "[Errno 111] Connection refused".
pub fn numbered(error: &io::Error) -> String {
    let worded = error.get_ref().and_then(|own| own.downcast_ref::<Worded>());
    match error.raw_os_error().or(worded.map(|worded| worded.code)) {
        Some(code) => format!("[Errno {code}] {}", reason(error)),
        None => error.to_string(),
    }
}

/// Whether a command's status can be 1 (at risk).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Judges {
    No,
    Risk,
}

/// The exit statuses as a command's help states them.
pub fn note(judges: Judges) -> &'static str {
    match judges {
        Judges::No => NOTE,
        Judges::Risk => NOTE_JUDGES,
    }
}
