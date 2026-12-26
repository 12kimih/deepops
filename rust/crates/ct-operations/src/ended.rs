//! The end of a program on a failure it has no status of its own for, and the words of values
//! nobody planned for.

use std::io;

use ct_sys::exits::{Failure, numbered};
use ct_sys::output;
use ct_text::Json;
use ct_text::number::parse_int;
use ct_text::text::repr;

/// The status of an end nobody planned.
pub(crate) const UNPLANNED: u8 = 1;

/// Says why, after the program's name; what ends it, with the status 1.
pub(crate) fn unplanned(name: &str, why: &str) -> Failure {
    output::say(&format!("{name}: {why}"));
    Failure::Exit(UNPLANNED)
}

/// A failure in the words `str()` has for it: an `OSError` names its number first and its file
/// last.
pub(crate) fn words(failure: &Failure) -> String {
    match failure {
        Failure::File {
            path: Some(path),
            error,
        } => format!("{}: {}", numbered(error), repr(&path.to_string_lossy())),
        _ => failure.to_string(),
    }
}

/// The same after the name Python gives the class of such an error.
pub(crate) fn raised(failure: &Failure) -> String {
    let class = match failure {
        Failure::File { error, .. } => class(error),
        _ => "Error",
    };
    format!("{class}: {}", words(failure))
}

/// The class Python gives an error of the system.
pub(crate) fn class(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        io::ErrorKind::IsADirectory => "IsADirectoryError",
        io::ErrorKind::NotADirectory => "NotADirectoryError",
        _ => "OSError",
    }
}

/// `int(text)`, or its refusal.
pub(crate) fn integer(text: &str) -> Result<i64, String> {
    parse_int(text).ok_or_else(|| format!("invalid literal for int() with base 10: {}", repr(text)))
}

/// `str(value)` of a JSON value: a text as it is, anything else as Python writes it.
pub(crate) fn shown(value: &Json) -> String {
    value.as_str().map_or_else(|| value.repr(), str::to_owned)
}
