//! What stops a step of these programs, in words that say which command or file it was.

use std::io;

use ct_sys::exits::{AT_RISK, Failure, numbered};
use ct_sys::output;
use ct_text::text::repr;
use nix::sys::signal::Signal;

use crate::names;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A configuration, a host or a request the program refuses.
    #[error("{0}")]
    Refused(String),
    /// The account database does not answer, so no uid can be named.
    #[error("{0}")]
    NobodyNamed(String),
    /// A command that ended with another status than 0, or by a signal (minus its number).
    #[error("Command '{}' {}.", listed(argv), ending(*status))]
    Command { argv: Vec<String>, status: i32 },
    #[error("Command '{}' timed out after {seconds} seconds", listed(argv))]
    Timeout { argv: Vec<String>, seconds: u64 },
    /// A call of the system's, with the file or the two files it was about where they are known.
    #[error("{}{}", numbered(error), about(paths))]
    System {
        paths: Vec<String>,
        error: io::Error,
    },
    /// Something nobody expects: a figure that is no number, a state that is no document.
    #[error("{0}")]
    Broken(String),
    #[error(transparent)]
    Other(Failure),
}

/// `repr` of a list of words.
pub(crate) fn listed<S: AsRef<str>>(words: &[S]) -> String {
    let words: Vec<String> = words.iter().map(|word| repr(word.as_ref())).collect();
    format!("[{}]", words.join(", "))
}

fn ending(status: i32) -> String {
    if status >= 0 {
        return format!("returned non-zero exit status {status}");
    }
    let number = status.saturating_neg();
    match Signal::try_from(number) {
        Ok(signal) => format!("died with <Signals.{}: {number}>", signal.as_str()),
        Err(_) => format!("died with unknown signal {number}"),
    }
}

fn about(paths: &[String]) -> String {
    if paths.is_empty() {
        return String::new();
    }
    let named: Vec<String> = paths.iter().map(|path| names::repr(path)).collect();
    format!(": {}", named.join(" -> "))
}

impl Error {
    /// A failed call about a file, named as [`names::text`] has it.
    pub(crate) fn at(path: &str, error: impl Into<io::Error>) -> Self {
        Error::System {
            paths: vec![path.to_owned()],
            error: error.into(),
        }
    }

    /// A failed call about an open file, which has no name by then.
    pub(crate) fn unnamed(error: impl Into<io::Error>) -> Self {
        Error::System {
            paths: Vec::new(),
            error: error.into(),
        }
    }

    /// What ends the program with this error. What nobody expects, a failed command among it,
    /// is said here and ends with status 1.
    pub(crate) fn ends(self, program: &str) -> Failure {
        match self {
            Error::Refused(why) | Error::NobodyNamed(why) => Failure::CannotRun(why),
            Error::System { paths, error } => Failure::File {
                path: paths.first().map(|path| names::path(path)),
                error,
            },
            Error::Command { .. } | Error::Timeout { .. } | Error::Broken(_) => {
                output::say(&format!("{program}: {self}"));
                Failure::Exit(AT_RISK)
            }
            Error::Other(failure) => failure,
        }
    }
}

impl From<Failure> for Error {
    fn from(failure: Failure) -> Self {
        match failure {
            Failure::File { path, error } => Error::System {
                paths: path
                    .iter()
                    .map(|path| names::text(path.as_os_str()))
                    .collect(),
                error,
            },
            Failure::CannotRun(why) => Error::Refused(why),
            other => Error::Other(other),
        }
    }
}

impl From<ct_state::Error> for Error {
    fn from(error: ct_state::Error) -> Self {
        Failure::from(error).into()
    }
}

impl From<ct_site::config::Error> for Error {
    fn from(error: ct_site::config::Error) -> Self {
        Failure::from(error).into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failure_names_its_command_or_file() {
        let argv = vec!["setquota".to_owned(), "it's".to_owned()];
        let said = [
            Error::Command {
                argv: argv.clone(),
                status: 2,
            },
            Error::Command {
                argv: argv.clone(),
                status: -9,
            },
            Error::Timeout { argv, seconds: 600 },
            Error::at("a", nix::errno::Errno::ENOENT),
        ]
        .map(|error| error.to_string());
        assert_eq!(
            said,
            [
                r#"Command '['setquota', "it's"]' returned non-zero exit status 2."#,
                r#"Command '['setquota', "it's"]' died with <Signals.SIGKILL: 9>."#,
                r#"Command '['setquota', "it's"]' timed out after 600 seconds"#,
                "[Errno 2] No such file or directory: 'a'",
            ]
        );
    }
}
