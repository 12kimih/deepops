//! A bpftrace program that prints its maps' totals every 30 seconds until it is stopped.

use std::io;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{self, Stream};
use ct_sys::{output, signals};
use ct_text::Json;
use ct_text::text::{all_digits, strip};

/// How many seconds such a program may print nothing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Silence(u64);

impl Silence {
    /// Three missed prints, and it is stuck.
    const USUAL: Self = Self(90);

    /// The one a config gives.
    pub(crate) fn of(path: &str, config: &Json) -> Result<Self, Failure> {
        let Some(seconds) = config.find("stall_seconds") else {
            return Ok(Self::USUAL);
        };
        let seconds = seconds.as_int().and_then(|seconds| seconds.try_into().ok());
        let bound = seconds.filter(|&seconds| seconds > 0).map(Self);
        bound.ok_or_else(|| Failure::CannotRun(format!("{path}: stall_seconds must be 1 or more")))
    }
}

/// A program that did not start, or whose output could not be read, as the file it is.
fn failed(error: proc::Error) -> Failure {
    match error {
        proc::Error::NotFound(program) => {
            Failure::file(program, io::Error::from_raw_os_error(nix::libc::ENOENT))
        }
        proc::Error::NotStarted { program, error } => Failure::file(program, error),
        proc::Error::Timeout(_) | proc::Error::Stopped => Failure::NoAnswer(error.to_string()),
    }
}

/// The running program, read print by print.
pub(crate) struct Probe {
    /// What the messages and the end of a print begin with.
    name: &'static str,
    stream: Stream,
    silence: Silence,
}

impl Probe {
    /// Starts bpftrace with these arguments.
    pub(crate) fn start(
        name: &'static str,
        bpftrace: &str,
        arguments: &[&str],
        silence: Silence,
    ) -> Result<Self, Failure> {
        let argv: Vec<&str> = [bpftrace, "-q", "-B", "line"]
            .into_iter()
            .chain(arguments.iter().copied())
            .collect();
        let stream = Stream::start(&argv, Duration::from_secs(silence.0));
        Ok(Probe {
            name,
            stream: stream.map_err(failed)?,
            silence,
        })
    }

    /// The lines of the next print, up to the one that ends it. An end of the program, or too
    /// long a silence, is said and ends the run: the unit starts it again.
    pub(crate) fn next_print(&mut self) -> Result<Vec<String>, Failure> {
        let mut lines = Vec::new();
        loop {
            match self.stream.next_line() {
                Ok(Some(line)) if self.is_end(&line) => return Ok(lines),
                Ok(Some(line)) => lines.push(line),
                Ok(None) => {
                    let ending = self.stream.ending();
                    let ending = ending.map_err(|error| Failure::File { path: None, error })?;
                    output::say(&format!("{}: bpftrace {ending}", self.name));
                    return Err(Failure::Exit(1));
                }
                Err(proc::Error::Timeout(_)) => {
                    output::say(&format!(
                        "{}: bpftrace printed nothing for {} s: stopped",
                        self.name, self.silence.0
                    ));
                    return Err(Failure::Exit(1));
                }
                Err(proc::Error::Stopped) => {
                    return Err(signals::check().err().unwrap_or(Failure::Closed));
                }
                Err(error) => return Err(failed(error)),
            }
        }
    }

    /// Whether a line ends a print: "fs-usage end 12345".
    fn is_end(&self, line: &str) -> bool {
        strip(line)
            .strip_prefix(self.name)
            .and_then(|rest| rest.strip_prefix(" end "))
            .is_some_and(all_digits)
    }
}

/// A row of a map: "@ops[12, 52, 1]: 34".
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct MapRow<'l> {
    pub(crate) map: &'l str,
    pub(crate) key: Vec<i64>,
    pub(crate) value: i64,
}

/// The row a line is; None for any other line.
pub(crate) fn map_row(line: &str) -> Option<MapRow<'_>> {
    let number = |text: &str| ct_text::number::parse_int(text).filter(|_| all_digits(text));
    let (map, rest) = strip(line).strip_prefix('@')?.split_once('[')?;
    let (key, value) = rest.split_once("]: ")?;
    Some(MapRow {
        map,
        key: key.split(", ").map(number).collect::<Option<_>>()?,
        value: number(value)?,
    })
}

/// MAJ:MIN of a kernel's `dev_t`: the major number in the bits above 20.
pub(crate) fn device(number: i64) -> String {
    format!("{}:{}", number >> 20, number & 0xf_ffff)
}

/// What the command line of such a program asks for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Asked<'w> {
    /// Its counts written at every print, until it is stopped.
    Daemon(&'w str),
    /// So many seconds of it, and the totals printed.
    Once(&'w str, i64),
}

impl<'w> Asked<'w> {
    pub(crate) fn read(words: &'w [String]) -> Option<Self> {
        match words {
            [config] => Some(Asked::Daemon(config)),
            [config, once, seconds] if once == "--once" && all_digits(seconds) => {
                let seconds = ct_text::number::parse_int(seconds).unwrap_or(i64::MAX);
                Some(Asked::Once(config, seconds))
            }
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_row_is_read_whole_or_not_at_all() {
        let row = map_row(" @ops[1, 52, 5]: 9 ").unwrap();
        assert_eq!((row.map, row.key, row.value), ("ops", vec![1, 52, 5], 9));
        for line in [
            "@ops[1,2]: 3",
            "@ops[1, 2]: -3",
            "@ops[]: 3",
            "ops[1]: 2",
            "@ops[1]: 2 x",
        ] {
            assert_eq!(map_row(line), None, "{line}");
        }
    }

    #[test]
    fn a_device_number_splits_at_its_twentieth_bit() {
        assert_eq!(device((8 << 20) + 17), "8:17");
        assert_eq!(device(52), "0:52");
    }
}
