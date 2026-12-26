//! Values of a JSON answer and errors, as text.

use std::io;
use std::path::Path;

use ct_sys::exits::{Failure, numbered};
use ct_sys::{output, proc};
use ct_text::Json;
use ct_text::text::repr;

/// A value as a label or a message shows it: a text as it is, anything else as Python writes it.
pub(crate) fn said(value: &Json) -> String {
    value
        .as_str()
        .map_or_else(|| value.repr(), ToOwned::to_owned)
}

/// The value at a key as text, "" where the key is absent.
pub(crate) fn field(record: &Json, key: &str) -> String {
    record.find(key).map(said).unwrap_or_default()
}

/// The first so many characters.
pub(crate) fn head(text: &str, count: usize) -> &str {
    text.char_indices()
        .nth(count)
        .and_then(|(end, _)| text.get(..end))
        .unwrap_or(text)
}

/// An error of a file as one line: "[Errno 2] No such file or directory: 'x'".
pub(crate) fn of_file(path: &Path, error: &io::Error) -> String {
    format!("{}: {}", numbered(error), repr(&path.to_string_lossy()))
}

/// Why a program did not start or end, in the same form.
pub(crate) fn of_program(error: &proc::Error) -> String {
    let missing = || io::Error::from_raw_os_error(nix::libc::ENOENT);
    match error {
        proc::Error::NotFound(program) => of_file(Path::new(program), &missing()),
        proc::Error::NotStarted { program, error } => of_file(Path::new(program), error),
        proc::Error::Timeout(_) | proc::Error::Stopped => error.to_string(),
    }
}

/// Ends the program for a failure it has no words of its own for: one line, status 1.
pub(crate) fn died(name: &str, why: &str) -> Failure {
    output::say(&format!("{name}: {why}"));
    Failure::Exit(1)
}

/// The same for a file's failure in a program that has no word for one; any other failure as
/// it is.
pub(crate) fn unforeseen(name: &str, failure: Failure) -> Failure {
    match failure {
        Failure::File { path, error } => died(
            name,
            &path.map_or_else(|| numbered(&error), |path| of_file(&path, &error)),
        ),
        other => other,
    }
}

/// A whole number as `int()` reads it, or its refusal.
pub(crate) fn integer(text: &str) -> Result<i64, String> {
    ct_text::number::parse_int(text)
        .ok_or_else(|| format!("invalid literal for int() with base 10: {}", repr(text)))
}
