//! What an IBM Storage Scale client counts of itself, where one is installed.

use std::path::Path;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Done, outcome};
use ct_sys::{output, signals};
use ct_text::number::parse_float;
use ct_text::text::{lines, strip, words};

use super::NAME;
use crate::said::head;

pub(super) const MMPMON: &str = "/usr/lpp/mmfs/bin/mmpmon";
pub(super) const MMDIAG: &str = "/usr/lpp/mmfs/bin/mmdiag";
const TIMEOUT: Duration = Duration::from_secs(10);

/// The fields of `fs_io_s` (Administration Guide, "Display I/O statistics per mounted file
/// system"), the series each is and what it says.
pub(super) const FIELDS: [(&str, &str, &str); 8] = [
    ("_br_", "read_bytes", "Bytes read"),
    ("_bw_", "written_bytes", "Bytes written"),
    ("_rdc_", "reads", "Read requests"),
    ("_wc_", "writes", "Write requests"),
    ("_oc_", "opens", "Files opened"),
    ("_cc_", "closes", "Files closed"),
    ("_dir_", "readdirs", "Directory reads"),
    ("_iu_", "inode_updates", "Inode updates"),
];

/// What this node asked of a mounted filesystem since its daemon started, by [`FIELDS`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Filesystem {
    pub(super) name: String,
    pub(super) counts: [Option<u64>; 8],
}

/// The threads of the daemon waiting now, and how long the longest has: IBM's first sign of a
/// filesystem keeping its clients waiting.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Waiters {
    pub(super) count: usize,
    pub(super) longest: f64,
}

/// Runs a program of Storage Scale's; None where no client is installed.
fn ask(program: &str, arguments: &[&str], input: &str) -> Result<Option<Done>, Failure> {
    if !Path::new(program).exists() {
        return Ok(None);
    }
    let argv = [program].into_iter().chain(arguments.iter().copied());
    let mut call = Call::new(argv, TIMEOUT);
    if !input.is_empty() {
        call = call.input(input);
    }
    let done = outcome(call);
    signals::check()?;
    Ok(Some(done))
}

/// The start of what a program said, its errors first.
fn why(done: &Done) -> &str {
    let said = if done.stderr.is_empty() {
        &done.stdout
    } else {
        &done.stderr
    };
    head(strip(said), 200)
}

/// Each mounted filesystem's counts; a monitor that does not answer is said.
pub(super) fn filesystems(mmpmon: &str) -> Result<Vec<Filesystem>, Failure> {
    let Some(done) = ask(mmpmon, &["-p"], "fs_io_s\n")? else {
        return Ok(Vec::new());
    };
    let filesystem = |line: &str| {
        let words = words(line);
        let (first, pairs) = words.split_first()?;
        let of = |key: &str| {
            let mut found = pairs.as_chunks::<2>().0.iter().rev();
            found.find_map(|&[own, value]| (own == key).then_some(value))
        };
        if *first != "_fs_io_s_" || of("_rc_") != Some("0") {
            return None;
        }
        Some(Filesystem {
            name: of("_fs_")?.to_owned(),
            counts: FIELDS.map(|(field, _, _)| of(field)?.parse().ok()),
        })
    };
    let found: Vec<Filesystem> = lines(&done.stdout)
        .into_iter()
        .filter_map(filesystem)
        .collect();
    if done.status != 0 || found.is_empty() {
        let why = match why(&done) {
            "" => "no filesystem mounted",
            why => why,
        };
        output::say(&format!("{NAME}: mmpmon: {why}"));
    }
    Ok(found)
}

/// The daemon's waiting threads; None where no client is installed or it does not answer, which
/// is said.
pub(super) fn waiters(mmdiag: &str) -> Result<Option<Waiters>, Failure> {
    let Some(done) = ask(mmdiag, &["--waiters", "-Y"], "")? else {
        return Ok(None);
    };
    // The column that holds the time, by the last header.
    let mut column = None;
    let mut times = Vec::new();
    for line in lines(&done.stdout) {
        let fields: Vec<&str> = line.split(':').collect();
        match (fields.as_slice(), column) {
            (["mmdiag", "waiters", "HEADER", ..], _) => {
                column = fields.iter().position(|field| *field == "waitTime");
            }
            (["mmdiag", "waiters", ..], Some(place)) => {
                times.extend(fields.get(place).and_then(|time| parse_float(time)));
            }
            _ => {}
        }
    }
    if done.status != 0 || column.is_none() {
        let why = match why(&done) {
            "" => format!("exit {}", done.status),
            why => why.to_owned(),
        };
        output::say(&format!("{NAME}: mmdiag --waiters: {why}"));
        return Ok(None);
    }
    let longest = times.iter().copied();
    let longest = longest.reduce(|longest, time| if time > longest { time } else { longest });
    Ok(Some(Waiters {
        count: times.len(),
        longest: longest.unwrap_or(0.0),
    }))
}
