//! log-search-queue: how much waits in rsyslog's queue to the log search.
//!
//! The search is fed through a queue that spills to files while it is away. Past its bound
//! rsyslog drops each new line from the search, and says so nowhere.

use std::ffi::OsStr;
use std::fs;
use std::io::ErrorKind;
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output};
use ct_text::chars::decimal;
use ct_walk::names_in;

use crate::values::Values;

const NAME: &str = "log-search-queue";

/// The bytes of the queue's files, QUEUE.00000001 and on. One rsyslog has just worked off is
/// gone, and counts none; its .qi file, the queue's own state, is no line. A directory that cannot
/// be read is an error, never a queue that holds nothing.
fn queued(queue: &str) -> Result<u64, Failure> {
    let (directory, prefix) = match queue.rsplit_once('/') {
        Some(("", prefix)) => ("/", prefix),
        Some((directory, prefix)) => (directory, prefix),
        None => (".", queue),
    };
    let is_line = |name: &OsStr| {
        let rest = name.as_bytes().strip_prefix(prefix.as_bytes());
        let rest = rest.and_then(|rest| rest.strip_prefix(b"."));
        rest.is_some_and(|rest| rest.first().is_some_and(u8::is_ascii_digit))
    };
    let mut total = 0;
    // Without the directory there is no queue on disk.
    let mut names = names_in(Path::new(directory))?;
    names.retain(|name| is_line(name.as_os_str()));
    for name in names {
        let path = Path::new(directory).join(name);
        match fs::metadata(&path) {
            Ok(found) => total += found.len(),
            Err(error) if error.kind() == ErrorKind::NotFound => {}
            Err(error) => return Err(Failure::file(&path, error)),
        }
    }
    Ok(total)
}

/// A whole number above 0 as it is written; None for any other text.
fn whole(text: &str) -> Option<String> {
    let digits: Option<String> = text
        .chars()
        .map(|c| decimal(c).and_then(|digit| char::from_digit(digit, 10)))
        .collect();
    let digits = digits?.trim_start_matches('0').to_owned();
    (!digits.is_empty()).then_some(digits)
}

pub(crate) fn main(words: &[String]) -> ExitCode {
    let asked = match words {
        [textfile, queue, most] => whole(most).map(|most| (textfile, queue, most)),
        _ => None,
    };
    let Some((textfile, queue, most)) = asked else {
        output::say("usage: log-search-queue TEXTFILE QUEUE MAX_BYTES");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        let mut values = Values::default();
        values.said("log_search_queue_bytes", &[], queued(queue)?);
        values.said("log_search_queue_max_bytes", &[], &most);
        files::write_atomic(Path::new(textfile), &values.text(), 0o644)?;
        Ok(OK)
    })
}
