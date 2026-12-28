//! `units-kept`: what a host kept up before an upgrade that reboots it must be up after it.
//!
//! A full upgrade may remove packages and runs their scripts, and the reboot after it starts
//! every unit anew: a unit that ran before and does not after is a fault of the upgrade, and the
//! node must not take jobs until someone has looked. The program that upgrades and reboots a
//! node takes the snapshot; the node's health check verifies it on the new boot.
//!
//! It judges only once the host has booted again since the snapshot. One of systemd's that runs only
//! at a boot after an update of /usr, or at a machine's first, is not counted. A unit the boot has not
//! reached (its start is queued) is not judged yet: the snapshot stays for the next run. When
//! every unit runs the snapshot is retired, so a unit an administrator stops later is not held
//! against an upgrade long past. It starts nothing.

use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_sys::exits::{AT_RISK, CANNOT_RUN, Failure, OK};
use ct_sys::proc::{Call, Failed, How};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::json::{self, Style, dumps, object};
use ct_text::text::{repr, strip};

use crate::unit_guard::{
    self, Snapshot, Systemctl, activatable, expected, judge, moving, not_due, read_snapshot,
};
use crate::{ask, os_words};

const BOOT_ID: &str = "/proc/sys/kernel/random/boot_id";
const TIMEOUT: Duration = Duration::from_secs(30);

/// Why the snapshot cannot be taken or judged: not known to be as before, so whoever asked
/// takes it for a failure.
#[derive(Debug, thiserror::Error)]
enum Error {
    #[error("{0}")]
    Unanswered(#[from] Failed),
    #[error("{0}")]
    Json(#[from] json::Error),
    /// A key a snapshot has.
    #[error("{}", repr(.0))]
    Lacks(&'static str),
    #[error("{}", os_words(.0))]
    File(#[from] Failure),
}

struct Host;

impl Systemctl for Host {
    type Error = Failed;

    fn ask(&self, arguments: &[&str]) -> Result<String, Failed> {
        let mut argv = vec!["systemctl", "--no-pager"];
        argv.extend(arguments);
        ask::answer(&argv, TIMEOUT)
    }

    fn run(&self, argv: &[&str]) -> Result<(i32, String), Failed> {
        match Call::new(argv.iter().copied(), TIMEOUT).check() {
            Ok(raw)
            | Err(Failed {
                how: How::Ended(raw),
                ..
            }) => Ok((raw.status, raw.text().stdout)),
            Err(Failed {
                how: How::NotStarted(error),
                ..
            }) if error.kind() == ErrorKind::NotFound => Ok((127, String::new())),
            Err(failed) => Err(failed),
        }
    }
}

fn boot_id() -> Result<String, Error> {
    let text = fs::read_to_string(BOOT_ID).map_err(|error| Failure::file(BOOT_ID, error))?;
    Ok(strip(&text).to_owned())
}

/// Writes the units that run, with the boot they run in; how many.
fn snapshot(path: &Path) -> Result<usize, Error> {
    let boot = boot_id()?;
    let units = unit_guard::snapshot(&Host)?;
    let count = units.len();
    let units = units.iter().map(|(name, was)| (name.as_str(), was.json()));
    let record = object([
        ("boot_id", boot.into()),
        ("units", Json::Map(units.collect())),
        ("taken", time::seconds_now().into()),
    ]);
    let whole = std::path::absolute(path).map_err(|error| Failure::file(path, error))?;
    if let Some(directory) = whole.parent() {
        fs::create_dir_all(directory).map_err(|error| Failure::file(directory, error))?;
    }
    let style = Style {
        indent: Some(1),
        sort_keys: true,
        ..Style::default()
    };
    files::write_atomic(path, &(dumps(&record, style) + "\n"), 0o644)?;
    Ok(count)
}

/// Whether the snapshot's units run on this boot, and what to say of it.
fn verify(path: &Path) -> Result<(bool, String), Error> {
    let text = match fs::read_to_string(path) {
        Err(error) if error.kind() == ErrorKind::NotFound => {
            return Ok((true, "no snapshot: nothing to judge".to_owned()));
        }
        text => text.map_err(|error| Failure::file(path, error))?,
    };
    let record = json::parse(&text)?;
    let of = |key: &'static str| record.find(key).ok_or(Error::Lacks(key));
    if of("boot_id")?.text() == boot_id()? {
        let said = "not rebooted since the snapshot: nothing to judge yet";
        return Ok((true, said.to_owned()));
    }
    let before: Snapshot = of("units")?.as_map().map(read_snapshot).unwrap_or_default();
    let names: Vec<&str> = expected(&before).map(|(name, _)| name).collect();
    let now = unit_guard::read(&Host, &names)?;
    let undue = not_due(&Host, &before, &now)?;
    let found = judge(&before, &now, &activatable(), &undue);
    if !found.stopped.is_empty() || !found.disabled.is_empty() {
        let taken = of("taken")?.as_float().unwrap_or_default();
        let taken = time::minute(time::local(ct_text::number::truncate(taken)));
        let stopped = found
            .stopped
            .iter()
            .map(|(name, state)| format!("{name} {state}"));
        let disabled = found.disabled.iter().map(|name| format!("{name} disabled"));
        let units: Vec<String> = stopped.chain(disabled).collect();
        let units = units.join(", ");
        let said = format!("ran before the upgrade of {taken} and not now: {units}");
        return Ok((false, said));
    }
    let waiting = moving(&before, &now);
    if waiting > 0 {
        let said = format!("{waiting} units still starting: not judged yet");
        return Ok((true, said));
    }
    let mut retired = path.as_os_str().to_owned();
    retired.push(".verified");
    fs::rename(path, &retired).map_err(|error| Failure::file(path, error))?;
    let run = names.len() - undue.len();
    let said = format!("{run} units run as before the upgrade");
    Ok(match undue.len() {
        0 => (true, said),
        idle => (true, format!("{said}, {idle} not due at this boot")),
    })
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let (action, path) = match arguments {
        [action, path] if matches!(action.as_str(), "snapshot" | "verify") => (action, path),
        _ => {
            output::say("usage: units-kept snapshot|verify FILE");
            return ExitCode::from(CANNOT_RUN);
        }
    };
    let path = Path::new(path);
    run_main("units-kept", || {
        let done = if action == "snapshot" {
            snapshot(path).map(|count| (true, format!("{count} units run")))
        } else {
            verify(path)
        };
        match done {
            Ok((ok, said)) => {
                output::write(&(said + "\n"))?;
                Ok(if ok { OK } else { AT_RISK })
            }
            Err(error) => Err(Failure::CannotRun(error.to_string())),
        }
    })
}
