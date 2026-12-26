//! The records a service deletes by age, kept compressed on a larger disk first.
//!
//! Each record's files go to a directory of their own: every file last written long enough ago,
//! packed by itself, or every block of a Prometheus data directory whose newest sample is old
//! enough, as one archive. Nothing is ever deleted, there or at the source. A copy is written
//! beside its final name, read back whole and compared with the source, then renamed: a name in
//! the archive is a complete copy. An item that cannot be kept fails the run and keeps none of
//! the others back: they are deleted by age whether kept or not. The archive's own directory is
//! never made here: where its filesystem is not mounted the copies would fill the disk under it.

mod copy;
mod tar;

use std::fs;
use std::io;
use std::ops::ControlFlow;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{AT_RISK, Failure, OK};
use ct_sys::{files, output, shares, signals, time};
use ct_text::Json;
use ct_text::json::parse;
use ct_text::number::{ceil, float};
use ct_text::text::repr;
use nix::errno::Errno;

use crate::words;

const PROGRAM: &str = "record-archive";
const KEYS: Keys<'static> = Keys {
    needed: &[("dir", Kind::Text), ("records", Kind::Map)],
    optional: &[],
    retired: &[],
};
const DAY: f64 = 86400.0;
/// What one run at a time holds.
const LOCK: &str = "/run/record-archive";
/// For another run, a person's beside the timer's.
const LOCK_WAIT: Duration = Duration::from_secs(3600);
/// How many of the items that could not be kept are named.
const NAMED: usize = 5;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Of {
    /// Every file under the path, by itself.
    Files,
    /// A Prometheus data directory, block by block.
    Blocks,
}

struct Record {
    name: String,
    of: Of,
    path: PathBuf,
    min_age_days: i64,
}

struct Config {
    directory: PathBuf,
    records: Vec<Record>,
}

fn record(name: &str, given: &Json) -> Result<Record, String> {
    let shape =
        || format!("records.{name}: needs kind, path, min_age_days; kind is files or blocks");
    let known = given.as_map().is_some_and(|given| given.len() == 3);
    let path = given.get("path").as_str();
    // A flag is a number to Python.
    let days = match given.get("min_age_days") {
        Json::Bool(flag) => Some(i64::from(*flag)),
        Json::Int(days) => Some(*days),
        _ => None,
    };
    let of = match given.get("kind").as_str() {
        Some("files") => Some(Of::Files),
        Some("blocks") => Some(Of::Blocks),
        _ => None,
    };
    let (Some(of), Some(path), Some(min_age_days), true, false) =
        (of, path, days, known, name.contains('/'))
    else {
        return Err(shape());
    };
    let path = PathBuf::from(path);
    if min_age_days < 1 || !path.is_absolute() {
        return Err(format!(
            "records.{name}: an absolute path and at least one day"
        ));
    }
    Ok(Record {
        name: name.to_owned(),
        of,
        path,
        min_age_days,
    })
}

fn load(path: &str) -> Result<Config, String> {
    let given = Json::Map(require(path, KEYS).map_err(|error| error.to_string())?);
    let directory = given.get("dir").text();
    if !directory.starts_with('/') {
        let shown = repr(directory);
        return Err(format!("{path}: dir: {shown} is no absolute path"));
    }
    let mut records = Vec::new();
    for (name, one) in given
        .get("records")
        .as_map()
        .into_iter()
        .flat_map(|map| map.iter())
    {
        records.push(record(name, one).map_err(|why| format!("{path}: {why}"))?);
    }
    Ok(Config {
        directory: directory.into(),
        records,
    })
}

/// The regular files under a directory with what they were at the look, by path.
fn files_under(top: &Path) -> Result<Vec<(PathBuf, fs::Metadata)>, Failure> {
    let own = top
        .symlink_metadata()
        .map_err(|error| Failure::file(top, error))?;
    let mut found = Vec::new();
    let mut unbounded = u64::MAX;
    ct_walk::walk(top, own.dev(), &[], &mut unbounded, |path, entry| {
        if entry.is_file() {
            found.push((path.to_owned(), entry.clone()));
        }
        ControlFlow::Continue(())
    });
    found.sort_by(|a, b| a.0.cmp(&b.0));
    Ok(found)
}

/// Whether something is at a path, a link followed.
fn exists(path: &Path) -> Result<Option<fs::Metadata>, Failure> {
    match fs::metadata(path) {
        Ok(found) => Ok(Some(found)),
        Err(error) => match error.raw_os_error().map(Errno::from_raw) {
            Some(Errno::ENOENT | Errno::ENOTDIR | Errno::EBADF | Errno::ELOOP) => Ok(None),
            _ => Err(Failure::file(path, error)),
        },
    }
}

/// The items of one record on their way into the archive.
#[derive(Default)]
struct Kept {
    count: usize,
    /// What could not be kept, each with why.
    failed: Vec<String>,
}

impl Kept {
    /// Counts an item that was kept (true), or notes why it could not be. One removed or renamed
    /// since the look is not here to keep.
    fn note(&mut self, source: &Path, kept: Result<bool, Failure>) -> Result<(), Failure> {
        match kept {
            Ok(kept) => self.count += usize::from(kept),
            Err(stopped @ Failure::Stopped { .. }) => return Err(stopped),
            Err(failure) => {
                if matches!(exists(source), Ok(Some(_))) {
                    let why = words::with_kind(&failure);
                    self.failed.push(format!("{}: {why}", source.display()));
                }
            }
        }
        Ok(())
    }
}

/// A block that is old enough: its directory, its name in the archive, its newest sample's time.
struct Block {
    path: PathBuf,
    target: String,
    last: i64,
}

/// What a block's description says, or why it says nothing, with the Python's name of the fault.
fn described(meta: &Path) -> Result<Block, String> {
    let read = || -> Result<Json, Failure> {
        let bytes = fs::read(meta).map_err(|error| Failure::file(meta, error))?;
        let text = String::from_utf8_lossy(&bytes);
        parse(&text).map_err(|error| Failure::CannotRun(format!("JSONDecodeError: {error}")))
    };
    let about = read().map_err(|failure| match failure {
        Failure::File { .. } => words::with_kind(&failure),
        failure => failure.to_string(),
    })?;
    if !matches!(about, Json::Map(_)) {
        let why = "list indices must be integers or slices, not str";
        return Err(format!("TypeError: {why}"));
    }
    let time = |key: &str| {
        let time = about
            .find(key)
            .ok_or_else(|| format!("KeyError: '{key}'"))?;
        let time = time
            .as_int()
            .ok_or_else(|| "TypeError: it is no number".to_owned())?;
        Ok::<i64, String>(time.div_euclid(1000))
    };
    let (first, last) = (time("minTime")?, time("maxTime")?);
    let id = about.find("ulid").ok_or("KeyError: 'ulid'")?.text();
    let day = |seconds| time::day(time::local(seconds));
    Ok(Block {
        path: meta.parent().unwrap_or(meta).to_owned(),
        target: format!("{}_{}_{id}.tar.gz", day(first), day(last)),
        last,
    })
}

/// The blocks of a data directory that end before a time; one that does not say when has failed.
fn due_blocks(path: &Path, before: i64, kept: &mut Kept) -> Result<Vec<Block>, Failure> {
    let entries = fs::read_dir(path).map_err(|error| Failure::file(path, error))?;
    let mut described_by: Vec<PathBuf> = entries
        .filter_map(|entry| Some(entry.ok()?.path().join("meta.json")))
        .filter(|meta| matches!(exists(meta), Ok(Some(_))))
        .collect();
    described_by.sort();
    let mut due = Vec::new();
    for meta in described_by {
        match described(&meta) {
            Ok(block) if block.last < before => due.push(block),
            Ok(_) => {}
            // One removed by age since the look has nothing to say.
            Err(why) => {
                if matches!(exists(&meta), Ok(Some(_))) {
                    kept.failed.push(format!("{}: {why}", meta.display()));
                }
            }
        }
    }
    Ok(due)
}

/// Keeps what a record has for the archive, and says how much.
fn archive(root: &Path, record: &Record, now: f64) -> Result<(), Failure> {
    let path = &record.path;
    let none = |why: String| Failure::File {
        path: None,
        error: io::Error::other(why),
    };
    shares::require([path])?;
    if !shares::is_dir(path)? {
        let (name, path) = (&record.name, path.display());
        return Err(none(format!("{name}: {path} is no directory")));
    }
    let before = now - float(record.min_age_days) * DAY;
    let place = root.join(&record.name);
    let mut kept = Kept::default();
    match record.of {
        Of::Blocks => {
            let whole = ceil(before);
            for block in due_blocks(path, whole, &mut kept)? {
                signals::check()?;
                let copy = place.join(&block.target);
                let done = exists(&copy).and_then(|there| {
                    there
                        .is_none()
                        .then(|| copy::keep_tree(&block.path, &copy, block.last))
                        .transpose()
                });
                kept.note(&block.path, done.map(|done| done.is_some()))?;
            }
        }
        Of::Files => {
            for (file, look) in files_under(path)? {
                if tar::written(&look) >= before {
                    continue;
                }
                signals::check()?;
                let mut name = file
                    .strip_prefix(path)
                    .unwrap_or(&file)
                    .as_os_str()
                    .to_owned();
                name.push(".gz");
                let copy = place.join(name);
                let keep = || -> Result<bool, Failure> {
                    if let Some(there) = exists(&copy)? {
                        let own =
                            fs::metadata(&file).map_err(|error| Failure::file(&file, error))?;
                        if there.mtime() >= own.mtime() {
                            return Ok(false);
                        }
                    }
                    copy::keep_file(&file, &copy)?;
                    Ok(true)
                };
                kept.note(&file, keep())?;
            }
        }
    }
    output::write(&format!(
        "record archive: {}: {} kept\n",
        record.name, kept.count
    ))?;
    if kept.failed.is_empty() {
        return Ok(());
    }
    let count = kept.failed.len();
    let more = match count.checked_sub(NAMED) {
        Some(more) if more > 0 => format!(" and {more} more"),
        _ => String::new(),
    };
    kept.failed.truncate(NAMED);
    let named = kept.failed.join("; ");
    Err(none(format!("{count} not kept: {named}{more}")))
}

/// Every record in turn; whether all came through. One that fails stops no other.
fn run(config: &Config) -> Result<bool, Failure> {
    let root = &config.directory;
    shares::require([root])?;
    if !shares::is_dir(root)? {
        return Err(Failure::File {
            path: None,
            error: io::Error::other(format!(
                "{} is no directory: is its filesystem mounted?",
                root.display()
            )),
        });
    }
    let now = time::now();
    let mut all = true;
    for record in &config.records {
        match archive(root, record, now) {
            Ok(()) => {}
            Err(ended @ (Failure::Stopped { .. } | Failure::Closed)) => return Err(ended),
            Err(failure) => {
                all = false;
                let why = words::with_kind(&failure);
                output::say(&format!("{PROGRAM}: {}: {why}", record.name));
            }
        }
    }
    Ok(all)
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || {
        let about = "record_archive: the records a service deletes by age, kept compressed on a larger disk first.";
        let given = Parser::new(PROGRAM, about, vec![Arg::word("config")]).parse(&arguments)?;
        let config = match load(given.text("config").unwrap_or_default()) {
            Ok(config) => config,
            Err(why) => {
                output::say(&format!("{PROGRAM}: ConfigError: {why}"));
                return Ok(AT_RISK);
            }
        };
        let done = match files::alone(Path::new(LOCK), PROGRAM, LOCK_WAIT) {
            Err(Failure::NoAnswer(why)) => {
                output::say(&format!("{PROGRAM}: StillHeld: {why}"));
                return Ok(AT_RISK);
            }
            held => held.and_then(|_held| run(&config)),
        };
        match done {
            Ok(all) => Ok(if all { OK } else { AT_RISK }),
            Err(ended @ (Failure::Stopped { .. } | Failure::Closed)) => Err(ended),
            Err(failure) => {
                output::say(&format!("{PROGRAM}: {}", words::with_kind(&failure)));
                Ok(AT_RISK)
            }
        }
    })
}
