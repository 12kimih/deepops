//! What is done with an entry: asked for, downloaded, adopted, checked, removed.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write as _};
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::digest::{Algorithm, Digest};
use ct_sys::exits::{Failure, numbered};
use ct_sys::files::{sync_directory, write_atomic};
use ct_sys::proc::{Call, Error as CallError};
use ct_sys::{output, signals, time};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{parse_int, truncate};
use ct_text::text::repr;

use super::LIST_LIMIT;
use super::config::Config;
use super::ledger::{Ledger, is, oldest, settle, total, unit_name, whole};
use super::source::{Opened, check_public, file_name, open};
use crate::fault::Error;
use crate::handles::{make_directory, remove_quietly, remove_tree};
use crate::shared_data_adopt::{self as adoption, Manifest, Pace, Taken, VERIFY_RATE, Writer};
use crate::{logins, names};

const CHUNK: usize = 1 << 20;
const START_TIMEOUT: Duration = Duration::from_secs(60);
/// How many of the files that differ a refusal names.
const NAMED: usize = 5;

fn refused<T>(why: String) -> Result<T, Failure> {
    Err(Failure::CannotRun(why))
}

/// What a person asks for.
pub(super) struct Asked<'a> {
    pub(super) kind: &'a str,
    pub(super) name: &'a str,
    pub(super) requester: &'a str,
}

impl Asked<'_> {
    fn part(&self) -> String {
        format!("{}/{}", self.kind, self.name)
    }

    fn check_requester(&self) -> Result<(), Failure> {
        if logins::valid(self.requester) {
            return Ok(());
        }
        refused(format!("not a login: {}", repr(self.requester)))
    }

    /// Refuses a name that is taken: by an entry that did not fail, or by what lies there.
    fn check_free(&self, entries: &Map, place: &Path) -> Result<(), Failure> {
        let part = self.part();
        let recorded = entries.get(&part).filter(|entry| entry.truthy());
        let there = fs::symlink_metadata(place).is_ok();
        if there || recorded.is_some_and(|entry| !is(entry, "failed")) {
            return refused(format!("{part} exists already"));
        }
        Ok(())
    }
}

/// Refuses so many bytes more than the budget has left, the downloads still running counted
/// with what they may grow to.
fn check_budget(config: &Config, entries: &Map, used: i64, size: i64) -> Result<(), Failure> {
    let (coming, budget) = (Ledger::coming(entries), config.budget);
    if used.saturating_add(coming).saturating_add(size) > budget {
        return refused(format!(
            "{size} bytes do not fit the budget ({used} used, {coming} coming, of {budget})"
        ));
    }
    Ok(())
}

/// What runs as a unit of its own.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Task {
    Download,
    Verify,
}

/// Starts a task of an entry as a unit of its own, the writer's, in the services' slice.
fn start_unit(config: &Config, task: Task, kind: &str, name: &str) -> Result<(), Error> {
    let (operation, limit) = match task {
        Task::Download => ("download", "2d"),
        Task::Verify => ("verify", "7d"),
    };
    let mut argv = vec![
        "systemd-run".to_owned(),
        "--quiet".to_owned(),
        "--collect".to_owned(),
        format!("--unit={}", unit_name(kind, name)),
    ];
    if !config.slice.is_empty() {
        argv.push(format!("--slice={}", config.slice));
    }
    let writer = &config.writer;
    argv.extend([
        format!("--uid={writer}"),
        format!("--gid={writer}"),
        format!("--property=RuntimeMaxSec={limit}"),
        config.command.clone(),
        config.path.clone(),
        operation.to_owned(),
        kind.to_owned(),
        name.to_owned(),
    ]);
    match Call::new(argv.clone(), START_TIMEOUT).run() {
        Ok(done) if done.status == 0 => Ok(()),
        Ok(done) => Err(Error::Command {
            argv,
            status: done.status,
        }),
        Err(CallError::Timeout(limit)) => Err(Error::Timeout {
            argv,
            seconds: limit.as_secs(),
        }),
        Err(CallError::NotFound(program)) => Err(Error::at(&program, nix::errno::Errno::ENOENT)),
        Err(CallError::NotStarted { program, error }) => Err(Error::at(&program, error)),
        Err(error @ CallError::Stopped) => Err(Error::Broken(error.to_string())),
    }
}

/// Records an entry and starts its download.
pub(super) fn fetch(
    config: &Config,
    asked: &Asked<'_>,
    (url, sha256, most): (&str, &str, &str),
    now: f64,
) -> Result<Json, Failure> {
    let place = config.place(asked.kind, asked.name)?;
    check_public(url, &config.hosts)?;
    let digit = |b: u8| matches!(b, b'0'..=b'9' | b'a'..=b'f');
    if sha256 != "-" && !(sha256.len() == 64 && sha256.bytes().all(digit)) {
        return refused("the checksum is a sha256 in hex, or -".to_owned());
    }
    asked.check_requester()?;
    let Some(limit) = parse_int(most) else {
        return refused(format!("not a size in bytes: {}", repr(most)));
    };
    if limit < 1 {
        return refused("the size is 1 byte or more".to_owned());
    }
    settle(config, now)?;
    let measured = Ledger::read(config)?.measured(config, Some(oldest(now)))?;
    let part = asked.part();
    Ledger::change_within(config, LIST_LIMIT, |entries| {
        check_budget(config, entries, total(&measured), limit)?;
        asked.check_free(entries, &place)?;
        if fs::symlink_metadata(config.adopting(asked.kind, asked.name)).is_ok() {
            return refused(format!(
                "{part} is being adopted: run the same adopt again to finish it"
            ));
        }
        let entry = object([
            ("kind", asked.kind.into()),
            ("name", asked.name.into()),
            ("url", url.into()),
            ("sha256", sha256.into()),
            ("max_bytes", limit.into()),
            ("requester", asked.requester.into()),
            ("asked", whole(now).into()),
            ("state", "fetching".into()),
        ]);
        entries.insert(part.as_str(), entry);
        Ok(())
    })?;
    if let Err(error) = start_unit(config, Task::Download, asked.kind, asked.name) {
        let why = format!("the download did not start: {error}");
        let values = [("state", "failed".into()), ("error", why.as_str().into())];
        Ledger::update(config, &part, values)?;
        return refused(why);
    }
    let started = unit_name(asked.kind, asked.name);
    Ok(object([("started", started.into())]))
}

/// What a person has below a folder of the published manifest becomes an entry, recorded as
/// theirs; its contents are then read and compared by a unit of its own.
pub(super) fn adopt(
    config: &Config,
    asked: &Asked<'_>,
    (source, manifest): (&str, &str),
    taken: Taken,
    now: f64,
) -> Result<Json, Failure> {
    let (kind, name) = (asked.kind, asked.name);
    let (place, partial) = (config.place(kind, name)?, config.adopting(kind, name));
    asked.check_requester()?;
    let writer = adoption::account_of(&config.writer)?;
    let request = adoption::Request {
        place: &place,
        partial: &partial,
        source,
        requester: asked.requester,
        writer: Writer {
            uid: writer.uid.as_raw(),
            gid: writer.gid.as_raw(),
        },
    };
    let published = Manifest::load(&names::path(manifest))?;
    settle(config, now)?;
    let measured = Ledger::read(config)?.measured(config, Some(oldest(now)))?;
    let part = asked.part();
    let moved = Ledger::change(config, |entries| {
        asked.check_free(entries, &place)?;
        let found = adoption::survey(&request, &published, taken)?;
        let size = found.bytes();
        check_budget(config, entries, total(&measured), size)?;
        let moved = adoption::adopt(&request, &found)?;
        write_atomic(&config.manifest(kind, name), &found.to_text(), 0o644)?;
        let mut entry: Map = [
            ("kind", Json::from(kind)),
            ("name", name.into()),
            ("url", found.url.as_str().into()),
            ("revision", found.revision.as_str().into()),
            ("sha256", "-".into()),
            ("max_bytes", size.into()),
            ("bytes", size.into()),
            ("files", moved.files.into()),
            ("requester", asked.requester.into()),
            ("asked", whole(now).into()),
            ("ended", whole(now).into()),
            ("state", "done".into()),
        ]
        .into_iter()
        .collect();
        if let Some(of) = found.of {
            entry.insert("of", of.into());
        }
        entries.insert(part.as_str(), Json::Map(entry));
        Ok(moved)
    })?;
    if let Err(error) = start_unit(config, Task::Verify, kind, name) {
        return refused(format!(
            "{part} is in place, and its check did not start: {error}"
        ));
    }
    Ok(object([
        ("adopted", part.into()),
        ("files", moved.files.into()),
        ("bytes", moved.bytes.into()),
        ("verifying", unit_name(kind, name).into()),
    ]))
}

/// Reads an adopted entry's files and compares them with what was published (as the writer); the
/// ledger gets what was found. A file that differs or fails its own checks is a refusal.
pub(super) fn verify(config: &Config, kind: &str, name: &str) -> Result<Json, Failure> {
    let place = config.place(kind, name)?;
    let manifest = Manifest::load(&config.manifest(kind, name))?;
    let mut pace = Pace::new(VERIFY_RATE);
    let found = adoption::verify(&place, &manifest, &config.found(kind, name), &mut pace)?;
    let part = format!("{kind}/{name}");
    let mut said = found.to_json();
    if let Json::Map(said) = &mut said {
        said.insert("at", truncate(time::now()).into());
    }
    Ledger::update(config, &part, [("verified", said)])?;
    if !found.bad.is_empty() {
        let named: Vec<&str> = found.bad.iter().take(NAMED).map(String::as_str).collect();
        return refused(format!(
            "{part}: {} files differ from what was published or fail their own checks: {}",
            found.bad.len(),
            crate::fault::listed(&named)
        ));
    }
    Ok(object([
        ("verified", part.into()),
        ("files", found.files.into()),
    ]))
}

/// What a download brought.
struct Brought {
    bytes: i64,
    sha256: String,
    file: String,
}

fn number(n: usize) -> i64 {
    i64::try_from(n).unwrap_or(i64::MAX)
}

/// Writes a source into the hidden directory, checked by its size and its sha256.
fn bring(config: &Config, entry: &Json, partial: &Path) -> Result<Brought, Failure> {
    let bare = |error: io::Error| Failure::NoAnswer(numbered(&error));
    let mut source: Opened = open(entry.get("url").text(), &config.hosts)?;
    let file = file_name(&source.url);
    let target = partial.join(&file);
    let mut out: File = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&target)
        .map_err(|error| {
            Failure::NoAnswer(Error::at(&names::text(target.as_os_str()), error).to_string())
        })?;
    let most = entry.get("max_bytes").as_int().unwrap_or(0);
    let mut digest = Digest::new(Algorithm::Sha256);
    let mut buffer = vec![0; CHUNK];
    let mut size = 0;
    loop {
        signals::check()?;
        let read = match source.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => read,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(bare(error)),
        };
        size += number(read);
        if size > most {
            return refused(format!("larger than the {most} bytes asked for"));
        }
        let data = buffer.get(..read).unwrap_or_default();
        digest.update(data);
        out.write_all(data).map_err(bare)?;
    }
    // A connection that ends early reads as the end of the body.
    let whole = source.answer.length;
    if let Some(whole) = whole.filter(|&whole| i64::try_from(whole) != Ok(size)) {
        return Err(Failure::NoAnswer(format!(
            "the download broke off at {size} of {whole} bytes"
        )));
    }
    out.sync_all().map_err(bare)?;
    let hex = digest.hex();
    let wanted = entry.get("sha256").text();
    if wanted != "-" && hex != wanted {
        return refused(format!("the sha256 is {hex}, not the {wanted} given"));
    }
    Ok(Brought {
        bytes: size,
        sha256: hex,
        file,
    })
}

/// The download a fetch started (as the writer): into a hidden directory beside its place,
/// checked, then moved there in one rename; the ledger says how it ended.
pub(super) fn download(config: &Config, kind: &str, name: &str) -> Result<Json, Failure> {
    let place = config.place(kind, name)?;
    let part = format!("{kind}/{name}");
    let entry = Ledger::read(config)?
        .0
        .get(&part)
        .cloned()
        .unwrap_or_default();
    if !is(&entry, "fetching") {
        return refused(format!("{part} is not waiting for a download"));
    }
    let partial = config.partial(kind, name);
    remove_quietly(&partial);
    make_directory(&partial, 0o755).map_err(|error| Failure::file(&partial, error))?;
    let brought = bring(config, &entry, &partial).and_then(|brought| {
        let failed = |paths: &[&PathBuf], error| {
            let paths = paths.iter().map(|path| names::text(path.as_os_str()));
            let paths = paths.collect();
            Failure::NoAnswer(Error::System { paths, error }.to_string())
        };
        sync_directory(&partial).map_err(|error| failed(&[&partial], error))?;
        fs::rename(&partial, &place).map_err(|error| failed(&[&partial, &place], error))?;
        // Before the ledger, which is synced, says so.
        let kind = config.root.join(kind);
        sync_directory(&kind).map_err(|error| failed(&[&kind], error))?;
        Ok(brought)
    });
    let ended = || Json::from(truncate(time::now()));
    match brought {
        Ok(brought) => {
            let values = [
                ("state", "done".into()),
                ("bytes", brought.bytes.into()),
                ("sha256_got", brought.sha256.into()),
                ("file", brought.file.into()),
                ("ended", ended()),
            ];
            Ledger::update(config, &part, values)?;
            Ok(object([
                ("done", part.into()),
                ("bytes", brought.bytes.into()),
            ]))
        }
        Err(failure @ (Failure::Stopped { .. } | Failure::Exit(_))) => Err(failure),
        Err(failure) => {
            remove_quietly(&partial);
            let why = failure.to_string();
            let values = [
                ("state", "failed".into()),
                ("error", why.as_str().into()),
                ("ended", ended()),
            ];
            Ledger::update(config, &part, values)?;
            let why = format!("{part}: {why}");
            Err(match failure {
                Failure::CannotRun(_) => Failure::CannotRun(why),
                _ => Failure::NoAnswer(why),
            })
        }
    }
}

/// An entry's directory and its ledger line go: the cleanup's removal, refused but on enforce.
pub(super) fn remove(config: &Config, kind: &str, name: &str) -> Result<Json, Failure> {
    let place = config.place(kind, name)?;
    let part = format!("{kind}/{name}");
    config.cleanup.require(&format!("remove {part}"))?;
    let recorded = Ledger::change(config, |entries| {
        // What is below is unlinked, never followed.
        remove_tree(&place)?;
        let recorded = entries.remove(&part).is_some();
        for kept in [config.manifest(kind, name), config.found(kind, name)] {
            match fs::remove_file(&kept) {
                Err(error) if error.kind() != io::ErrorKind::NotFound => {
                    return Err(Failure::file(kept, error));
                }
                _ => {}
            }
        }
        Ok(recorded)
    })?;
    Ok(object([
        ("removed", part.into()),
        ("recorded", recorded.into()),
    ]))
}

/// Says an answer on standard output, its keys in order.
pub(super) fn say(answer: &Json) -> Result<(), Failure> {
    let style = ct_text::json::Style {
        sort_keys: true,
        ..Default::default()
    };
    output::write(&(names::to_json(&ct_text::json::dumps(answer, style)) + "\n"))
}
