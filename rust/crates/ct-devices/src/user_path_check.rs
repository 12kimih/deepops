//! user-path-check: the user-path suite run by itself, as an ordinary account, whenever what it
//! proves may have changed.
//!
//! A deploy, a package update and a reboot each run as root and prove nothing about what a
//! person's command does afterwards. Each look compares the host with the one of the last run;
//! the suite runs when something changed and nothing further since the last look (a deploy still
//! under way is not judged half done), when the last run failed (the alert speaks when a step
//! fails twice in a row, so one lost answer is not a page), or when the last run is old. A suite
//! that gives no result proves nothing: the look fails, and the next one runs it again.

use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_state::Store;
use ct_sys::digest::{Algorithm, Digest};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::proc::{Call, outcome};
use ct_sys::{files, output, signals, time};
use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::number::{general, truncate};
use ct_text::text::strip;
use nix::errno::Errno;

use crate::declared::written;
use crate::said::{field, said};
use crate::values::Values;

const NAME: &str = "user-path-check";
/// The suite's own metrics, in the state directory.
const SUITE_TEXTFILE: &str = "suite.prom";
const BOOT_ID: &str = "/proc/sys/kernel/random/boot_id";
const DAY: f64 = 86_400.0;
/// A file up to this size is judged by its content, a larger one (a package database) by when
/// it changed.
const SMALL: u64 = 1 << 20;

pub(crate) fn main(words: &[String]) -> ExitCode {
    let [path] = words else {
        output::say("usage: user-path-check CONFIG.json");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        let config = Config::load(path)?;
        let now = time::now();
        let state = config.look(now)?;
        let suite = files::read_textfile(&config.place(SUITE_TEXTFILE), None)?;
        let text = suite + &metrics(&state, now);
        files::write_textfile(Path::new(&config.textfile), &text, None)?;
        Ok(OK)
    })
}

struct Config {
    /// The suite's own command line.
    suite: Vec<String>,
    state_dir: String,
    textfile: String,
    /// The files whose content or change tells a deploy or an update.
    watched: Vec<String>,
    period_days: f64,
    /// Of one run of the suite.
    timeout: Duration,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[
                    ("suite", Kind::List),
                    ("state_dir", Kind::Text),
                    ("textfile", Kind::Text),
                    ("watched", Kind::List),
                    ("period_days", Kind::Number),
                    ("timeout", Kind::Whole),
                ],
                ..Keys::default()
            },
        )?;
        let config = Json::Map(config);
        let texts = |key| config.get(key).items().iter().map(said).collect();
        let seconds = config.get("timeout").as_int().unwrap_or(0);
        Ok(Config {
            suite: texts("suite"),
            state_dir: config.get("state_dir").text().to_owned(),
            textfile: config.get("textfile").text().to_owned(),
            watched: texts("watched"),
            period_days: config.get("period_days").as_float().unwrap_or(0.0),
            timeout: Duration::from_secs(u64::try_from(seconds).unwrap_or(0)),
        })
    }

    /// A file in the state directory.
    fn place(&self, name: &str) -> PathBuf {
        PathBuf::from(written(&format!("{}/{name}", self.state_dir)))
    }

    /// One look: the state after it, the suite run where it was due.
    fn look(&self, now: f64) -> Result<Map, Failure> {
        let (path, store) = (self.place("state.json"), Store::in_files());
        let mut state = match store.read(&path)? {
            Some(Json::Map(state)) => state,
            _ => Map::new(),
        };
        let seen = fingerprint(&self.watched);
        if let Some(why) = self.due(&state, now, &seen) {
            let before = state.get("steps").cloned().unwrap_or(Json::Null);
            let mut steps = Map::new();
            let mut each = Vec::new();
            for (step, fault) in &self.run_suite()? {
                each.push(format!("{step}: {}", field(fault, "why")));
                let runs = before.dig(&[step, "runs"]).as_int().unwrap_or(0) + 1;
                let [what, why] = ["what", "why"].map(|key| fault.get(key).clone());
                let kept = json::object([("what", what), ("why", why), ("runs", runs.into())]);
                steps.insert(step, kept);
            }
            let result = if each.is_empty() {
                "every step passed".to_owned()
            } else {
                each.join("; ")
            };
            state = Map::new();
            state.insert("ran_on", seen.as_str().into());
            state.insert("ran_at", truncate(now).into());
            state.insert("steps", Json::Map(steps));
            output::write(&format!("ran ({why}): {result}\n"))?;
        }
        state.insert("seen", seen.into());
        store.write(&path, &Json::Map(state.clone()), 0o600)?;
        Ok(state)
    }

    /// Why the suite runs now; None when it does not.
    fn due(&self, state: &Map, now: f64, seen: &str) -> Option<String> {
        let text = |key| state.get(key).and_then(Json::as_str);
        if state.get("steps").is_some_and(Json::truthy) {
            return Some("the last run failed".to_owned());
        }
        if text("ran_on") != Some(seen) {
            return (text("seen") == Some(seen)).then(|| "the host changed".to_owned());
        }
        let ran_at = state.get("ran_at").and_then(Json::as_float).unwrap_or(0.0);
        (now - ran_at >= self.period_days * DAY)
            .then(|| format!("the last run is {} days old", general(self.period_days, 6)))
    }

    /// The steps that failed in one run, each with what people cannot use for it and why.
    fn run_suite(&self) -> Result<Map, Failure> {
        let textfile = self.place(SUITE_TEXTFILE).to_string_lossy().into_owned();
        let more = ["--json", "--textfile", &textfile].map(str::to_owned);
        let argv = self.suite.iter().cloned().chain(more);
        let done = outcome(Call::new(argv, self.timeout));
        signals::check()?;
        let result = json::parse(&done.stdout).ok();
        result.as_ref().and_then(faults).ok_or_else(|| {
            let said = if done.stderr.is_empty() {
                &done.stdout
            } else {
                &done.stderr
            };
            Failure::NoAnswer(format!(
                "the suite gave no result, exit {}: {}",
                done.status,
                tail(strip(said), 300)
            ))
        })
    }
}

/// The steps that failed, of a suite's result; None where it is not one.
fn faults(result: &Json) -> Option<Map> {
    let mut found = Map::new();
    for check in result.find("checks")?.items() {
        if check.find("status")?.as_str() == Some("fail") {
            let [step, what, why] = [
                check.find("name")?,
                check.find("what")?,
                check.find("reason")?,
            ];
            let fault = json::object([("what", what.clone()), ("why", why.clone())]);
            found.insert(said(step), fault);
        }
    }
    Some(found)
}

/// The last so many characters.
fn tail(text: &str, count: usize) -> &str {
    let start = text.char_indices().rev().take(count).last();
    start.and_then(|(at, _)| text.get(at..)).unwrap_or_default()
}

/// What a run judged, as one digest: this boot, and each watched file.
fn fingerprint(watched: &[String]) -> String {
    let mut whole = Digest::new(Algorithm::Sha256);
    for path in [BOOT_ID]
        .into_iter()
        .chain(watched.iter().map(String::as_str))
    {
        whole.update(path.as_bytes());
        whole.update(b"\0");
        let said = file_says(path).unwrap_or_else(|error| failure_name(&error).into());
        let mut own = Digest::new(Algorithm::Sha256);
        own.update(&said);
        whole.update(&own.bytes());
    }
    whole.hex()
}

/// A small file's content, or when a large one changed, in nanoseconds.
fn file_says(path: &str) -> io::Result<Vec<u8>> {
    let entry = fs::metadata(path)?;
    if entry.size() < SMALL {
        return fs::read(path);
    }
    let changed = i128::from(entry.mtime()) * 1_000_000_000 + i128::from(entry.mtime_nsec());
    Ok(changed.to_string().into_bytes())
}

/// What stands for a file that cannot be read: the name Python has for the failure, which the
/// digests of earlier runs hold.
fn failure_name(error: &io::Error) -> &'static str {
    match Errno::from_raw(error.raw_os_error().unwrap_or(0)) {
        Errno::ENOENT => "FileNotFoundError",
        Errno::EACCES | Errno::EPERM => "PermissionError",
        Errno::EISDIR => "IsADirectoryError",
        Errno::ENOTDIR => "NotADirectoryError",
        Errno::ETIMEDOUT => "TimeoutError",
        _ => "OSError",
    }
}

fn metrics(state: &Map, now: f64) -> String {
    let mut values = Values::default();
    let steps = state.get("steps").and_then(Json::as_map);
    for (step, fault) in steps.into_iter().flatten() {
        let what = field(fault, "what");
        let labels = [("step", step), ("what", &*what)];
        values.said("deepops_user_path_failed", &labels, field(fault, "runs"));
    }
    values.put(
        "deepops_user_path_check_last_success_timestamp_seconds",
        &[],
        truncate(now),
    );
    values.text()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tail_is_counted_in_characters() {
        assert_eq!(tail("가나다", 2), "나다");
        assert_eq!(tail("가", 2), "가");
        assert_eq!(tail("", 2), "");
    }
}
