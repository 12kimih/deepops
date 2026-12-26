//! journal-retention: how far back this host's system journal reaches, and each age rule of the
//! tmpfiles.d files deepops writes ([`crate::tmpfiles_age`]).
//!
//! journald deletes its oldest file when the journal passes its size, whatever its age; nobody
//! sees it until a look back finds nothing. This reads the head entry of each file, never the
//! entries. The rules in the same textfile are the opposite failure: a retention that removes
//! nothing.

use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::proc::{Call, outcome};
use ct_sys::{files, output, time};
use ct_text::number::{float, parse_float, truncate};

use crate::glob::glob;
use crate::said::died;
use crate::tmpfiles_age;
use crate::values::Values;

const NAME: &str = "journal-retention";
const TIMEOUT: Duration = Duration::from_mins(1);

pub(crate) fn main(words: &[String]) -> ExitCode {
    let (textfile, days, rules) = match words {
        [textfile, days] => (textfile, days, None),
        [textfile, days, rules] => (textfile, days, Some(rules)),
        _ => return usage(),
    };
    match parse_float(days) {
        Some(days) if days > 0.0 || days.is_nan() => run_main(NAME, || {
            run(Path::new(textfile), days, rules.map(String::as_str))
        }),
        _ => usage(),
    }
}

fn usage() -> ExitCode {
    output::say("usage: journal-retention TEXTFILE DAYS [TMPFILES_GLOB]");
    ExitCode::from(CANNOT_RUN)
}

fn run(textfile: &Path, days: f64, rules: Option<&str>) -> Result<u8, Failure> {
    let done = outcome(Call::new(
        ["journalctl", "--system", "--header", "--no-pager"],
        TIMEOUT,
    ));
    ct_sys::signals::check()?;
    if done.status != 0 {
        let why = if done.stderr.is_empty() {
            done.status.to_string()
        } else {
            done.stderr
        };
        return Err(Failure::NoAnswer(format!("journalctl --header: {why}")));
    }
    let mut measured = Values::default();
    if let Some(rules) = rules {
        tmpfiles_age::measure(glob(rules), &mut measured).map_err(|why| died(NAME, &why))?;
    }
    if !days.is_finite() {
        // BUG(port): a retention of no number of days is told only here, in Python's own words.
        let why = if days.is_nan() {
            "cannot convert float NaN to integer"
        } else {
            "cannot convert float infinity to integer"
        };
        return Err(died(NAME, why));
    }
    let mut values = Values::default();
    values.put(
        "journald_retention_target_seconds",
        &[],
        truncate(days * 86_400.0),
    );
    values.put(
        "journald_retention_last_success_timestamp_seconds",
        &[],
        time::seconds_now(),
    );
    if let Some(oldest) = oldest(&done.stdout) {
        values.put("journald_entries_since_seconds", &[], truncate(oldest));
    }
    files::write_atomic(textfile, &(values.text() + &measured.text()), 0o644)?;
    Ok(OK)
}

/// The Unix time of the oldest head entry of a `journalctl --header`; None for a journal without
/// entries.
fn oldest(header: &str) -> Option<f64> {
    let files = header.split("File path: ").skip(1);
    files.filter_map(head_entry).reduce(f64::min)
}

/// When the first entry of a journal file was written: its line ends with the microseconds in
/// hexadecimal, in parentheses.
fn head_entry(file: &str) -> Option<f64> {
    let hexadecimal = file.split('\n').find_map(|line| {
        let (_, digits) = line
            .strip_prefix("Head realtime timestamp: ")?
            .strip_suffix(')')?
            .rsplit_once('(')?;
        let small = |byte: u8| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte);
        (!digits.is_empty() && digits.bytes().all(small)).then_some(digits)
    })?;
    let microseconds = i64::from_str_radix(hexadecimal, 16).ok()?;
    (microseconds != 0).then(|| float(microseconds) / 1e6)
}
