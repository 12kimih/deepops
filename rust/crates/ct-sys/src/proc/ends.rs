//! How a program ended, and why one did not do its work.

use std::fmt;
use std::io;
use std::time::Duration;

use ct_text::text::repr;
use nix::sys::signal::Signal;

/// The same with its output as it came: a dump, an archive.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Raw {
    /// Its exit status; minus the signal that ended it.
    pub status: i32,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

impl Raw {
    /// The same as text, as `subprocess` gives it.
    pub fn text(self) -> Done {
        Done {
            status: self.status,
            stdout: decoded(self.stdout),
            stderr: decoded(self.stderr),
        }
    }
}

/// What a program that ended left.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Done {
    /// Its exit status; minus the signal that ended it.
    pub status: i32,
    pub stdout: String,
    pub stderr: String,
}

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("command not found: {0}")]
    NotFound(String),
    #[error("{program}: {}", crate::exits::reason(error))]
    NotStarted { program: String, error: io::Error },
    #[error("timeout after {}s", .0.as_secs_f64())]
    Timeout(Duration),
    /// A signal this process caught ended the wait ([`signals::check`] tells which).
    #[error("interrupted")]
    Stopped,
}

/// A program that did not do its work ([`Call::check`]). Its text is the Python's of the same
/// failure, which names the whole command: a secret goes to a program by its input or its
/// environment, never as an argument.
#[derive(Debug)]
pub struct Failed {
    pub argv: Vec<String>,
    pub how: How,
}

/// How it failed.
#[derive(Debug)]
pub enum How {
    /// It ended with a status other than 0, or minus the signal that ended it.
    Ended(Raw),
    Timeout(Duration),
    NotStarted(io::Error),
    /// A signal this process caught ended the wait.
    Stopped,
}

impl std::error::Error for Failed {}

impl fmt::Display for Failed {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let words: Vec<String> = self.argv.iter().map(|word| repr(word)).collect();
        let command = format!("Command '[{}]'", words.join(", "));
        match &self.how {
            How::Ended(Raw { status, .. }) if *status >= 0 => {
                write!(f, "{command} returned non-zero exit status {status}.")
            }
            How::Ended(Raw { status, .. }) => {
                let number = status.unsigned_abs();
                match signal_name(number) {
                    Some(name) => write!(f, "{command} died with <Signals.{name}: {number}>."),
                    None => write!(f, "{command} died with unknown signal {number}."),
                }
            }
            How::Timeout(limit) => {
                write!(
                    f,
                    "{command} timed out after {} seconds",
                    limit.as_secs_f64()
                )
            }
            How::NotStarted(error) => {
                let program = self.argv.first().map(String::as_str).unwrap_or_default();
                write!(f, "{}: {}", crate::exits::numbered(error), repr(program))
            }
            How::Stopped => f.write_str("interrupted"),
        }
    }
}

/// The name Python's `signal.Signals` has for a number.
fn signal_name(number: u32) -> Option<&'static str> {
    match number {
        // SIGSTKFLT, which nothing sends: Python has a name for it from 3.11 on.
        16 => None,
        34 => Some("SIGRTMIN"),
        64 => Some("SIGRTMAX"),
        _ => Signal::try_from(i32::try_from(number).ok()?)
            .ok()
            .map(Signal::as_str),
    }
}

/// Text as `subprocess` gives it: bytes that are no UTF-8 replaced, every line end a newline.
fn decoded(bytes: Vec<u8>) -> String {
    // An answer of Slurm's may be 100 MB: it is copied only where something in it changes.
    let text = String::from_utf8(bytes)
        .unwrap_or_else(|odd| String::from_utf8_lossy(odd.as_bytes()).into_owned());
    if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text
    }
}
