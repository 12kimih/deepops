//! The end of a program on a failure it has no status of its own for, and the words of values
//! nobody planned for.

use ct_sys::exits::{Failure, numbered};
use ct_sys::output;
use ct_text::Json;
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

/// `str(value)` of a JSON value: a text as it is, anything else as Python writes it.
pub(crate) fn shown(value: &Json) -> String {
    value.as_str().map_or_else(|| value.repr(), str::to_owned)
}
