//! The state of a program that runs on one host at a time: small JSON documents read whole and
//! replaced at once, in files or in the database every failover host has a copy of.

use std::collections::{BTreeMap, HashMap};
use std::fs::{self, File, OpenOptions};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, How};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps};
use ct_text::text::{lines, of_file, repr, strip};

/// How long the database may take over a statement.
pub const TIMEOUT: Duration = Duration::from_secs(30);
const TABLE: &str = "documents";

/// The state could not be read or written.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// The database did not answer as it should: the same call later may work.
    #[error("state database {0}")]
    Database(String),
    /// What the config says of the state cannot be.
    #[error("{0}")]
    Config(String),
    #[error(transparent)]
    File(#[from] Failure),
}

impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        match error {
            Error::Database(_) => Failure::NoAnswer(error.to_string()),
            Error::Config(why) => Failure::CannotRun(why),
            Error::File(failure) => failure,
        }
    }
}

/// The host's `MariaDB` server, through its client as this process's own account: no password
/// anywhere.
#[derive(Debug, Clone)]
pub struct Database {
    pub name: String,
    pub socket: String,
}

impl Database {
    /// The rows of a statement. It goes on the client's standard input: an argument is bounded,
    /// and any account of the host reads it.
    pub fn run(&self, statement: &str) -> Result<Vec<Vec<String>>, String> {
        self.run_within(statement, TIMEOUT)
    }

    /// The same for a caller who has less time than that.
    pub fn run_within(&self, statement: &str, time: Duration) -> Result<Vec<Vec<String>>, String> {
        let socket = format!("--socket={}", self.socket);
        let argv = [
            "mariadb",
            "--batch",
            "--skip-column-names",
            &socket,
            &self.name,
        ];
        let done = Call::new(argv, time)
            .input(format!("{statement};\n"))
            .check();
        let why = match done {
            Ok(raw) => {
                let row = |line: &str| line.split('\t').map(str::to_owned).collect();
                return Ok(lines(&raw.text().stdout).into_iter().map(row).collect());
            }
            Err(failed) => match failed.how {
                How::Ended(raw) if !raw.stderr.is_empty() => raw.text().stderr,
                _ => failed.to_string(),
            },
        };
        Err(format!("{}: {}", self.name, strip(&why)))
    }
}

/// A text as a literal of a statement: hex, so none of it is ever SQL.
pub fn hexed(text: &str) -> String {
    let digits: String = text
        .bytes()
        .flat_map(|b| [b >> 4, b & 15])
        .filter_map(|half| char::from_digit(half.into(), 16))
        .collect();
    format!("UNHEX('{digits}')")
}

fn unhexed(digits: &str) -> Option<String> {
    let pairs = digits
        .as_bytes()
        .chunks(2)
        .map(|pair| u8::from_str_radix(std::str::from_utf8(pair).ok()?, 16).ok());
    String::from_utf8(pairs.collect::<Option<Vec<u8>>>()?).ok()
}

/// Where a program's documents are kept, each named by the path of its file.
#[derive(Debug, Default)]
pub struct Store {
    database: Option<Database>,
    /// The paths whose documents are the database's.
    kept: Vec<PathBuf>,
    /// One change of a document at a time in this process; the lock beside its file keeps other
    /// processes out. A change of one document may change another.
    changing: Mutex<HashMap<PathBuf, Arc<Mutex<()>>>>,
}

/// What a change leaves when it fails.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OnFailure {
    /// The document as it was.
    Forget,
    /// What was changed so far: each change records what was already done elsewhere, which a
    /// failure later in the round does not undo.
    Keep,
}

fn name_of(path: &Path) -> String {
    path.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned()
}

impl Store {
    /// Documents in their files alone.
    pub fn in_files() -> Self {
        Store::default()
    }

    /// The documents of these paths in a database, any other in its file. The file of one the
    /// database lacks is moved in first.
    pub fn in_database(database: Database, paths: &[PathBuf]) -> Result<Self, Error> {
        if database.name.is_empty()
            || !database
                .name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_')
        {
            return Err(Error::Config(format!(
                "state database {} is no plain name",
                repr(&database.name)
            )));
        }
        let mut names = BTreeMap::new();
        for path in paths {
            if names.insert(name_of(path), path).is_some() {
                let mut all: Vec<String> = paths
                    .iter()
                    .map(|path| repr(&path.to_string_lossy()))
                    .collect();
                all.sort();
                return Err(Error::Config(format!(
                    "two state documents share a file name: [{}]",
                    all.join(", ")
                )));
            }
        }
        let store = Store {
            database: Some(database),
            kept: paths
                .iter()
                .filter_map(|p| std::path::absolute(p).ok())
                .collect(),
            changing: Mutex::default(),
        };
        let have = store.sql(&format!("SELECT name FROM {TABLE}"))?;
        for (name, path) in names {
            if have.iter().any(|row| row.first() == Some(&name)) {
                continue;
            }
            match fs::read_to_string(path).map(|text| json::parse(&text)) {
                Ok(Ok(document)) => store.put(&name, &document)?,
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Ok(Err(error)) => output::say(&format!(
                    "state: {} not moved into the database: {error}",
                    path.display()
                )),
                Err(error) => output::say(&format!(
                    "state: {} not moved into the database: {error}",
                    path.display()
                )),
            }
        }
        Ok(store)
    }

    fn sql(&self, statement: &str) -> Result<Vec<Vec<String>>, Error> {
        self.database.as_ref().map_or(Ok(Vec::new()), |database| {
            database.run(statement).map_err(Error::Database)
        })
    }

    fn in_db(&self, path: &Path) -> bool {
        self.database.is_some()
            && std::path::absolute(path).is_ok_and(|path| self.kept.contains(&path))
    }

    /// The document the database holds, None for none; or why what it holds is no JSON.
    fn stored(&self, name: &str) -> Result<Result<Option<Json>, String>, Error> {
        let rows = self.sql(&format!(
            "SELECT HEX(doc) FROM {TABLE} WHERE name = {}",
            hexed(name)
        ))?;
        let Some(digits) = rows.first().and_then(|row| row.first()) else {
            return Ok(Ok(None));
        };
        let text = unhexed(digits).ok_or_else(|| "not text in hex".to_owned());
        Ok(text.and_then(|text| {
            json::parse(&text)
                .map(Some)
                .map_err(|error| error.to_string())
        }))
    }

    fn put(&self, name: &str, document: &Json) -> Result<(), Error> {
        let document = hexed(&dumps(document, Style::default()));
        self.sql(&format!(
            "REPLACE INTO {TABLE} (name, doc) VALUES ({}, {document})",
            hexed(name)
        ))
        .map(|_| ())
    }

    /// The document of a path; None for none, or a file that cannot be read. A database that
    /// does not answer is an error: read as empty, what was posted would be posted again.
    pub fn read(&self, path: &Path) -> Result<Option<Json>, Error> {
        if self.in_db(path) {
            return Ok(self.stored(&name_of(path))?.unwrap_or_default());
        }
        Ok(fs::read_to_string(path)
            .ok()
            .and_then(|text| json::parse(&text).ok()))
    }

    /// Replaces the document of a path; its directory is made, private, when missing.
    pub fn write(&self, path: &Path, document: &Json, mode: u32) -> Result<(), Error> {
        if self.in_db(path) {
            return self.put(&name_of(path), document);
        }
        private_parent(path)?;
        Ok(files::write_atomic(
            path,
            &dumps(document, Style::default()),
            mode,
        )?)
    }

    /// Changes a document in place under one lock for the whole read, change and write, and
    /// gives what the change gives. Two such rounds that interleaved would lose one.
    pub fn change<T, E: From<Error>>(
        &self,
        path: &Path,
        mode: u32,
        on_failure: OnFailure,
        change: impl FnOnce(&mut Map) -> Result<T, E>,
    ) -> Result<T, E> {
        let whole = std::path::absolute(path).unwrap_or_else(|_| path.to_owned());
        // A thread that panicked in a change ended the process; there is no half-changed state.
        let mut each = self.changing.lock().unwrap_or_else(PoisonError::into_inner);
        let own = Arc::clone(each.entry(whole).or_default());
        drop(each);
        let _here = own.lock().unwrap_or_else(PoisonError::into_inner);
        let _elsewhere = lock_beside(path)?;
        let mut document = self.current(path)?;
        let done = change(&mut document);
        if done.is_ok() || on_failure == OnFailure::Keep {
            self.write(path, &Json::Map(document), mode)?;
        }
        done
    }

    /// The document for a change. One that is damaged is set aside and said, never written
    /// over, so what it holds can be read back.
    fn current(&self, path: &Path) -> Result<Map, Error> {
        if self.in_db(path) {
            // A damaged document is never written over: there is no file to set aside.
            let damaged = |why| Error::Database(format!("{}: {why}", name_of(path)));
            return match self.stored(&name_of(path))?.map_err(damaged)? {
                None => Ok(Map::new()),
                Some(Json::Map(map)) => Ok(map),
                Some(_) => Err(damaged("not a JSON object".to_owned())),
            };
        }
        let failed = |error| Error::File(Failure::file(path, error));
        let bytes = match fs::read(path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Map::new()),
            Err(error) => return Err(failed(error)),
        };
        let why = match of_file(bytes).map(|text| json::parse(&text)) {
            Ok(Ok(Json::Map(map))) => return Ok(map),
            Ok(Ok(_)) => "not a JSON object".to_owned(),
            Ok(Err(error)) => format!("not JSON ({error})"),
            Err(error) => format!("not JSON ({error})"),
        };
        let aside = format!("{}.bad.{}", path.display(), time::seconds_now());
        fs::rename(path, &aside).map_err(failed)?;
        output::say(&format!(
            "cluster-bot: {}: {why}; set aside as {aside}, starting afresh",
            path.display()
        ));
        Ok(Map::new())
    }
}

fn private_parent(path: &Path) -> Result<(), Error> {
    use std::os::unix::fs::DirBuilderExt as _;
    let Some(directory) = path
        .parent()
        .filter(|directory| !directory.as_os_str().is_empty())
    else {
        return Ok(());
    };
    // The directory itself is private; those above it are made as any other.
    let above = directory.parent().unwrap_or(directory);
    let made = fs::create_dir_all(above).and_then(|()| {
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(directory)
    });
    made.map_err(|error| Error::File(Failure::file(directory, error)))
}

/// The lock file beside a document, locked until it is dropped.
fn lock_beside(path: &Path) -> Result<File, Error> {
    private_parent(path)?;
    let mut name = path.as_os_str().to_owned();
    name.push(".lock");
    let name = PathBuf::from(name);
    let failed = |error| Error::File(Failure::file(&name, error));
    let lock = OpenOptions::new()
        .append(true)
        .create(true)
        .open(&name)
        .map_err(failed)?;
    lock.lock().map_err(failed)?;
    Ok(lock)
}
