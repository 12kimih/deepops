//! What the reports say of a failure.

use std::io;

use ct_sys::exits::{Failure, numbered};
use ct_text::text::repr;
use nix::errno::Errno;

/// A failure as `str(error)` has it: a file's with its number, and its name after the words.
pub fn of(failure: &Failure) -> String {
    match failure {
        Failure::File { path, error } => {
            let said = numbered(error);
            match path {
                Some(path) => format!("{said}: {}", repr(&path.to_string_lossy())),
                None => said,
            }
        }
        failure => failure.to_string(),
    }
}

/// The name Python has for the kind of a system error.
pub fn kind(error: &io::Error) -> &'static str {
    match error.raw_os_error().map(Errno::from_raw) {
        Some(Errno::EACCES | Errno::EPERM) => "PermissionError",
        Some(Errno::ENOENT) => "FileNotFoundError",
        Some(Errno::EEXIST) => "FileExistsError",
        Some(Errno::EISDIR) => "IsADirectoryError",
        Some(Errno::ENOTDIR) => "NotADirectoryError",
        Some(Errno::ETIMEDOUT) => "TimeoutError",
        Some(Errno::EINTR) => "InterruptedError",
        Some(Errno::EAGAIN) => "BlockingIOError",
        _ => "OSError",
    }
}

/// A failure with the kind before its words, as a program says one it has no words for.
pub fn with_kind(failure: &Failure) -> String {
    let kind = match failure {
        Failure::File { error, .. } => kind(error),
        Failure::NoAnswer(_) => "NoAnswer",
        _ => "OSError",
    };
    format!("{kind}: {}", of(failure))
}
