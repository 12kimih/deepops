//! One person's file: the times of their new sessions and refused attempts, and their block. It
//! is root's, in memory, and held by a lock from its reading to its writing.

use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{self, Read as _, Seek as _, Write as _};
use std::os::unix::fs::{DirBuilderExt as _, MetadataExt as _, OpenOptionsExt as _};
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::files;
use ct_text::Json;
use ct_text::json::{self, Style, dumps, object};
use ct_text::number::truncate;
use nix::fcntl::OFlag;

use super::config::Config;

/// The most of a file that is read.
const MOST: u64 = 1 << 20;
/// Later than any time of a clock: a number from here on is no time.
const NO_TIME: f64 = 1e12;

#[derive(Debug, Clone, Default, PartialEq)]
pub(super) struct Record {
    /// The times of the new sessions within the window.
    pub(super) sessions: Vec<f64>,
    /// Those of the refused attempts, while blocked.
    pub(super) refused: Vec<f64>,
    /// When the last block ends or ended; 0 for none yet.
    pub(super) blocked_until: f64,
    pub(super) block_start: f64,
    /// How many blocks in a row came soon after the one before.
    pub(super) repeats: i64,
}

impl Record {
    /// What a file holds, each part of its kind, an empty one for a part that is missing or of
    /// another. A file nobody can read counts as empty: it would else let its person in
    /// uncounted for good.
    fn read(bytes: Vec<u8>) -> Self {
        let text = String::from_utf8(bytes).unwrap_or_default();
        let data = json::parse(&text).unwrap_or_default();
        let time = |value: &Json| {
            value
                .as_float()
                .filter(|time| (0.0..NO_TIME).contains(time))
        };
        let times = |key: &str| data.get(key).items().iter().filter_map(time).collect();
        let number = |key: &str| time(data.get(key)).unwrap_or(0.0);
        Record {
            sessions: times("sessions"),
            refused: times("refused"),
            blocked_until: number("blocked_until"),
            block_start: number("block_start"),
            repeats: truncate(number("repeats")),
        }
    }

    fn to_json(&self) -> Json {
        object([
            ("sessions", self.sessions.clone().into()),
            ("refused", self.refused.clone().into()),
            ("blocked_until", self.blocked_until.into()),
            ("block_start", self.block_start.into()),
            ("repeats", self.repeats.into()),
        ])
    }
}

/// How long a login waits for another's count, written in no time: the gate lets it in then.
const WAIT: Duration = Duration::from_secs(5);

/// A person's file, locked until this is dropped.
pub(super) struct Held {
    pub(super) record: Record,
    file: File,
    path: PathBuf,
}

/// Makes a directory of root's own, and those above it that are missing.
fn make(directory: &Path) -> Result<(), Failure> {
    if let Some(above) = directory.parent()
        && !above.as_os_str().is_empty()
        && !above.exists()
    {
        fs::create_dir_all(above).map_err(|error| Failure::file(above, error))?;
    }
    match DirBuilder::new().mode(0o700).create(directory) {
        Err(error) if !directory.is_dir() => Err(Failure::file(directory, error)),
        _ => Ok(()),
    }
}

impl Held {
    pub(super) fn open(config: &Config, login: &str) -> Result<Self, Failure> {
        make(&config.state_dir)?;
        let path = config.state_dir.join(login);
        let unnamed = |error| Failure::File { path: None, error };
        loop {
            let mut file = OpenOptions::new()
                .read(true)
                .write(true)
                .create(true)
                .truncate(false)
                .custom_flags(OFlag::O_NOFOLLOW.bits())
                .mode(0o600)
                .open(&path)
                .map_err(|error| Failure::file(&path, error))?;
            if !files::lock(&file, &path, WAIT)? {
                let holder = "another login or the metrics run";
                return Err(files::still_held(&path, WAIT, holder));
            }
            // The metrics run removes an empty file under this lock: one opened before that and
            // locked after is no longer the file at the path, and what was written to it would
            // be lost.
            if is_at(&file, &path).map_err(|error| Failure::file(&path, error))? {
                let mut bytes = Vec::new();
                (&mut file)
                    .take(MOST)
                    .read_to_end(&mut bytes)
                    .map_err(unnamed)?;
                let record = Record::read(bytes);
                return Ok(Held { record, file, path });
            }
        }
    }

    fn write(&mut self, value: &Json) -> Result<(), Failure> {
        let text = dumps(value, Style::default());
        let written = self
            .file
            .rewind()
            .and_then(|()| self.file.set_len(0))
            .and_then(|()| self.file.write_all(text.as_bytes()));
        written.map_err(|error| Failure::File { path: None, error })
    }

    pub(super) fn save(&mut self) -> Result<(), Failure> {
        self.write(&self.record.to_json())
    }

    /// Takes the file away, emptied for whoever has it open: nothing is left to count, and the
    /// next session starts it again.
    pub(super) fn remove(mut self) -> Result<(), Failure> {
        self.write(&object([]))?;
        fs::remove_file(&self.path).map_err(|error| Failure::file(&self.path, error))
    }
}

/// Whether a file held open is the one at a path.
fn is_at(file: &File, path: &Path) -> io::Result<bool> {
    let there = match fs::symlink_metadata(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(false),
        there => there?,
    };
    let held = file.metadata()?;
    Ok((there.dev(), there.ino()) == (held.dev(), held.ino()))
}
