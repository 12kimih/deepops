//! The four files of a host's own accounts and their subordinate IDs.

use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Write as _};
use std::os::unix::fs::{OpenOptionsExt as _, PermissionsExt as _};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use ct_sys::exits::{Failure, reason};
use ct_sys::files::write_atomic;
use ct_sys::signals;
use ct_text::text::repr;
use nix::errno::Errno;
use nix::fcntl::{FcntlArg, fcntl};
use nix::libc;

use super::plan::Moves;

const ETC: &str = "/etc";
/// What `lckpwdf(3)` locks, and how long it waits for another who has it.
const LOCK: &str = "/etc/.pwd.lock";
const LOCK_WAIT: Duration = Duration::from_secs(15);
const LOCK_LOOK: Duration = Duration::from_millis(100);
const PERMISSIONS: u32 = 0o7777;

/// One of the files.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Database {
    Passwd,
    Group,
    Subuid,
    Subgid,
}

const DATABASES: [Database; 4] = [
    Database::Passwd,
    Database::Group,
    Database::Subuid,
    Database::Subgid,
];

impl Database {
    pub(super) fn name(self) -> &'static str {
        match self {
            Database::Passwd => "passwd",
            Database::Group => "group",
            Database::Subuid => "subuid",
            Database::Subgid => "subgid",
        }
    }

    fn path(self) -> PathBuf {
        Path::new(ETC).join(self.name())
    }

    /// The fields of a line that are read as numbers.
    fn numbers(self) -> &'static [usize] {
        match self {
            Database::Passwd => &[2, 3],
            Database::Group => &[2],
            Database::Subuid | Database::Subgid => &[1, 2],
        }
    }
}

/// The number of a field.
pub(super) fn number(field: &str) -> Option<u32> {
    let value = ct_text::number::parse_int(field)?;
    u32::try_from(value).ok()
}

/// One entry of a file: its fields, and the numbers among them.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Entry {
    pub(super) fields: Vec<String>,
    /// In the order of [`Database::numbers`].
    pub(super) numbers: Vec<u32>,
}

impl Entry {
    pub(super) fn name(&self) -> &str {
        self.fields.first().map_or("", String::as_str)
    }

    /// The first number: the account's, the group's, or where the range starts.
    pub(super) fn first(&self) -> u32 {
        self.numbers.first().copied().unwrap_or_default()
    }

    /// The second: an account's group, or how many IDs the range has.
    pub(super) fn second(&self) -> u32 {
        self.numbers.get(1).copied().unwrap_or_default()
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum Line {
    Entry(Entry),
    /// An empty one or a comment, kept as it is.
    Other(String),
}

/// The lines of the four files; a missing one has none.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Databases([(Database, Vec<Line>); 4]);

/// The lines of a file's text, or the first that is an entry without its numbers.
fn read_lines(database: Database, text: &str) -> Result<Vec<Line>, String> {
    let read = |line: &str| {
        if line.is_empty() || line.starts_with('#') {
            return Ok(Line::Other(line.to_owned()));
        }
        let fields: Vec<String> = line.split(':').map(str::to_owned).collect();
        let numbers = database.numbers().iter().map(|&at| number(fields.get(at)?));
        match numbers.collect() {
            Some(numbers) => Ok(Line::Entry(Entry { fields, numbers })),
            None => Err(line.to_owned()),
        }
    };
    // At a newline alone: other characters that end a line for Python may be in a name.
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let lines = text.strip_suffix('\n').unwrap_or(&text).split('\n');
    lines.filter(|_| !text.is_empty()).map(read).collect()
}

impl Databases {
    /// Reads them. An entry without its numbers refuses the whole, before anything changes.
    pub(super) fn read() -> Result<Self, Failure> {
        let mut out = Databases(DATABASES.map(|database| (database, Vec::new())));
        for (database, kept) in &mut out.0 {
            let path = database.path();
            let refused = |what: &str| Failure::CannotRun(format!("{}: {what}", path.display()));
            let bytes = match fs::read(&path) {
                Ok(bytes) => bytes,
                Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                Err(error) => return Err(Failure::file(path, error)),
            };
            let text = String::from_utf8(bytes)
                .map_err(|error| refused(&format!("not UTF-8: {error}")))?;
            *kept = read_lines(*database, &text).map_err(|line| {
                let line = repr(&line);
                refused(&format!("an entry without its numbers: {line}"))
            })?;
        }
        Ok(out)
    }

    pub(super) fn entries(&self, database: Database) -> impl Iterator<Item = &Entry> {
        let own = self.0.iter().filter(move |(each, _)| *each == database);
        own.flat_map(|(_, lines)| lines)
            .filter_map(|line| match line {
                Line::Entry(entry) => Some(entry),
                Line::Other(_) => None,
            })
    }

    /// The four files as they are once the moves are made.
    pub(super) fn renumbered(&self, moves: &Moves) -> Databases {
        let mut out = self.clone();
        for (database, lines) in &mut out.0 {
            for line in lines {
                if let Line::Entry(entry) = line {
                    let new = moves.renumbered(*database, entry);
                    for (&at, new) in database.numbers().iter().zip(new) {
                        if let (Some(field), Some(new)) = (entry.fields.get_mut(at), new) {
                            *field = new.to_string();
                        }
                    }
                }
            }
        }
        out
    }

    /// Writes the files, each replaced whole with its mode kept.
    pub(super) fn write(&self) -> Result<(), Failure> {
        for (database, lines) in &self.0 {
            let path = database.path();
            let mode = match fs::metadata(&path) {
                Ok(there) => there.permissions().mode() & PERMISSIONS,
                Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                Err(error) => return Err(Failure::file(path, error)),
            };
            let text: String = lines
                .iter()
                .map(|line| match line {
                    Line::Entry(entry) => entry.fields.join(":") + "\n",
                    Line::Other(line) => format!("{line}\n"),
                })
                .collect();
            write_atomic(&path, &text, mode)?;
        }
        Ok(())
    }
}

/// The account files kept from every other tool that changes them, by the lock each takes
/// (`lckpwdf(3)`: a record lock on [`LOCK`], waited for so long); it goes with the file.
pub(super) fn lock() -> Result<File, Failure> {
    let refused = |error: io::Error| Failure::CannotRun(format!("lckpwdf: {}", reason(&error)));
    let file = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(LOCK)
        .map_err(refused)?;
    let kind = |value: i32| libc::c_short::try_from(value).unwrap_or_default();
    let whole = libc::flock {
        l_type: kind(libc::F_WRLCK),
        l_whence: kind(libc::SEEK_SET),
        l_start: 0,
        l_len: 0,
        l_pid: 0,
    };
    let until = Instant::now() + LOCK_WAIT;
    loop {
        match fcntl(&file, FcntlArg::F_SETLK(&whole)) {
            Ok(_) => return Ok(file),
            Err(Errno::EAGAIN | Errno::EACCES) if Instant::now() < until => {
                signals::sleep(LOCK_LOOK)?;
            }
            // The alarm that ends the C library's own wait shows as this.
            Err(Errno::EAGAIN | Errno::EACCES) => return Err(refused(Errno::EINTR.into())),
            Err(error) => return Err(refused(error.into())),
        }
    }
}

/// Keeps a copy of each file in the record, with its mode and its times.
pub(super) fn keep(record: &Path) -> Result<(), Failure> {
    for database in DATABASES {
        let path = database.path();
        let failed = |error| Failure::file(&path, error);
        let text = match fs::read(&path) {
            Ok(text) => text,
            Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
            Err(error) => return Err(failed(error)),
        };
        let there = fs::metadata(&path).map_err(failed)?;
        let times = fs::FileTimes::new()
            .set_accessed(there.accessed().map_err(failed)?)
            .set_modified(there.modified().map_err(failed)?);
        let mode = Permissions::from_mode(there.permissions().mode() & PERMISSIONS);
        let copy = record.join(format!("{}.before", database.name()));
        File::create(&copy)
            .and_then(|mut file| {
                file.write_all(&text)?;
                file.set_permissions(mode)?;
                file.set_times(times)
            })
            .map_err(|error| Failure::file(&copy, error))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_entry_without_its_numbers_is_refused_and_a_comment_is_none() {
        let read = |text: &str| read_lines(Database::Passwd, text);
        assert_eq!(read("# x\n\na:x:1:2:::\n").map(|lines| lines.len()), Ok(3));
        for wrong in [
            "a",
            "a:x:1",
            "a:x::2:::",
            "+::::::",
            "a:x:-1:2:::",
            "a:x:1:4294967296:::",
        ] {
            assert_eq!(read(wrong), Err(wrong.to_owned()));
        }
    }
}
