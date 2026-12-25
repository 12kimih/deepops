//! Standard output and standard error: the one place that writes to them.

use std::io::{self, IsTerminal as _, Write as _};

use crate::exits::Failure;

/// Writes the text to standard output, whole. A reader that has gone is [`Failure::Closed`].
pub fn write(text: &str) -> Result<(), Failure> {
    let mut stdout = io::stdout().lock();
    stdout
        .write_all(text.as_bytes())
        .and_then(|()| stdout.flush())
        .map_err(|error| {
            if error.kind() == io::ErrorKind::BrokenPipe {
                Failure::Closed
            } else {
                Failure::File { path: None, error }
            }
        })
}

/// A line on standard error, for the person who runs the program or the journal.
pub fn say(line: &str) {
    // Nobody is left to tell where standard error is closed.
    drop(writeln!(io::stderr().lock(), "{line}"));
}

pub fn is_terminal() -> bool {
    io::stdout().is_terminal()
}
