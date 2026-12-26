//! log-search-queue: how much waits in rsyslog's queue to the log search, for Prometheus.
//!
//! The search is fed through a queue of its own, which spills to disk while the search is away:
//! numbered files in rsyslog's work directory, so much at most together. Past that rsyslog drops
//! each new line from the search (never from the files) and says so nowhere.

use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output};
use ct_text::number::parse_int;
use ct_text::text::all_digits;

use crate::glob::{escaped, glob};
use crate::values::Values;

const NAME: &str = "log-search-queue";

/// The bytes of a queue's files; one rsyslog has just worked off is gone, and counts none. Its
/// .qi file, the queue's own state, is no line.
fn queued(queue: &str) -> Result<u64, Failure> {
    let mut total: u64 = 0;
    for path in glob(&format!("{}.[0-9]*", escaped(queue))) {
        match path.metadata() {
            Ok(file) => total = total.saturating_add(file.len()),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(Failure::file(path, error)),
        }
    }
    Ok(total)
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let most = |word: &String| parse_int(word).filter(|most| all_digits(word) && *most > 0);
    let (textfile, queue, most) = match arguments {
        [textfile, queue, last] => (textfile, queue, most(last)),
        _ => (&String::new(), &String::new(), None),
    };
    let Some(most) = most else {
        output::say("usage: log-search-queue TEXTFILE QUEUE MAX_BYTES");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        let mut values = Values::default();
        let held = i64::try_from(queued(queue)?).unwrap_or(i64::MAX);
        values.put("log_search_queue_bytes", &[], held);
        values.put("log_search_queue_max_bytes", &[], most);
        files::write_atomic(Path::new(textfile), &values.text(), 0o644)?;
        Ok(OK)
    })
}
