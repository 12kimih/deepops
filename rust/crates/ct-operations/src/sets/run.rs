//! A run of a producer's backup or restore test, from its lock to its metrics.

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{output, signals, time};
use ct_text::Json;
use signal_hook::low_level::emulate_default_handler;

use super::days::weekly_since;
use super::delivery::{Due, deliver};
use super::destination::Destination;
use super::fetch::fetch_newest;
use super::publish::{Places, Values, publish};
use super::work::{Command, workspace};
use super::{Error, Producer};
use crate::ended::{UNPLANNED, unplanned};

/// What the runs of every producer go by, as its config has it.
#[derive(Debug, Clone)]
pub(crate) struct Plan {
    pub(crate) producer: Producer,
    pub(crate) places: Places,
    pub(crate) destinations: Vec<Destination>,
    /// The day of the week's set, 1 (Monday) to 7.
    pub(crate) weekly_day: i64,
    /// How long one step may take.
    pub(crate) time: Duration,
}

/// Why a program does nothing.
#[derive(Debug, thiserror::Error)]
pub(crate) enum Refused {
    /// Its config names no work it could do.
    #[error("{0}")]
    Config(String),
    #[error(transparent)]
    Failed(#[from] Error),
}

impl From<ct_site::config::Error> for Refused {
    fn from(error: ct_site::config::Error) -> Self {
        Refused::Config(error.to_string())
    }
}

/// Runs a program to its exit status. Ctrl-C and SIGTERM end it as any program, once what it had
/// begun is cleared away.
pub(crate) fn run(name: &str, body: impl FnOnce() -> Result<u8, Refused>) -> ExitCode {
    let done = signals::catch_interrupt()
        .and_then(|()| signals::catch_terminate())
        .map_err(|error| Error::from(Failure::File { path: None, error }).into())
        .and_then(|()| body());
    ExitCode::from(match done {
        Ok(status) => status,
        Err(Refused::Config(why)) => {
            output::say(&format!("{name}: {why}"));
            CANNOT_RUN
        }
        Err(Refused::Failed(Error::File(Failure::Stopped { signal }))) => {
            // It does not come back, and nothing is left to do where it does.
            drop(emulate_default_handler(signal.into()));
            UNPLANNED
        }
        // The other of the two had the work for as long as this one waits.
        Err(Refused::Failed(Error::File(failure @ Failure::NoAnswer(_)))) => {
            output::say(&format!("{name}: {failure}"));
            failure.status().0
        }
        Err(Refused::Failed(error)) => unplanned(name, &error.to_string()).status().0,
    })
}

/// The texts a config must have and has none of.
pub(crate) fn unset(config: &Json, needed: &[&str]) -> Vec<String> {
    let empty = needed
        .iter()
        .filter(|key| config.get(key).text().is_empty());
    empty.map(|key| format!("{key} is not set")).collect()
}

impl Plan {
    /// What is wrong with the weekly day and the time of a step in a config.
    pub(crate) fn problems(config: &Json) -> Vec<String> {
        let whole = |key: &str| config.get(key).as_int();
        let mut found = Vec::new();
        if !whole("weekly_day").is_some_and(|day| (1..=7).contains(&day)) {
            found.push("weekly_day must be 1 (Monday) to 7 (Sunday)".to_owned());
        }
        if whole("step_timeout").is_none_or(|time| time <= 0) {
            found.push("step_timeout must be positive".to_owned());
        }
        found
    }

    /// The plan in a config whose keys were checked and in which neither [`Plan::problems`] nor
    /// those of its destinations are any.
    pub(crate) fn of(producer: Producer, config: &Json) -> Self {
        let path = |key: &str| super::destination::tidy(config.get(key).text());
        let whole = |key: &str| config.get(key).as_int().unwrap_or_default();
        let destinations = config.get("destinations").items();
        Plan {
            producer,
            places: Places {
                work: path("work_dir"),
                textfile: path("textfile_dir").join(config.get("textfile").text()),
                kept: path("metrics_file"),
            },
            destinations: destinations.iter().map(Destination::of).collect(),
            weekly_day: whole("weekly_day"),
            time: Duration::from_secs(u64::try_from(whole("step_timeout")).unwrap_or_default()),
        }
    }

    pub(crate) fn publish(&self, values: Values) -> Result<(), Error> {
        publish(&self.producer, &self.places, &self.destinations, values)
    }

    /// Builds a set (`build` gives the names of its files) and copies it to each destination,
    /// those of its files that `gets` gives it; the exit status.
    pub(crate) fn backup(
        &self,
        build: impl FnOnce(&Path) -> Result<Vec<&'static str>, Error>,
        gets: impl Fn(&Destination, &str) -> bool,
    ) -> Result<u8, Error> {
        let stamp = time::seconds_now();
        let now = time::local(stamp);
        let due = Due {
            day: time::day(now),
            since: weekly_since(now, self.weekly_day),
        };
        let series = |name, destination| self.producer.series(name, destination);
        let mut values = Values::new();
        values.insert(
            series("last_run_timestamp_seconds", None),
            stamp.to_string(),
        );
        let mut failed = false;
        let (_turn, staging) = workspace(&self.places.work, Command::Backup)?;
        let files = build(&staging.path);
        signals::check()?;
        if let Err(error) = &files {
            output::say(&format!("building the backup: {error}"));
        }
        for destination in &self.destinations {
            let copied = files.as_ref().ok().map(|files| {
                let wanted: Vec<&str> = files
                    .iter()
                    .copied()
                    .filter(|name| gets(destination, name))
                    .collect();
                let staging = &staging.path;
                deliver(
                    destination,
                    &self.producer,
                    staging,
                    &wanted,
                    &due,
                    self.time,
                )
            });
            signals::check()?;
            let mut put = |name, value: String| {
                values.insert(series(name, Some(destination)), value);
            };
            if let Some(Ok(size)) = copied {
                put("last_success_timestamp_seconds", stamp.to_string());
                put("last_size_bytes", size.to_string());
                put("last_status", "1".to_owned());
                continue;
            }
            // One that was not built has been said.
            if let Some(Err(error)) = copied {
                output::say(&format!("{}: {error}", destination.path));
            }
            put("last_status", "0".to_owned());
            failed = true;
        }
        self.publish(values)?;
        Ok(if failed { UNPLANNED } else { OK })
    }

    /// Fetches the first destination's newest set, checks it and has `restore` read it back,
    /// which gives what is wrong with it; the exit status. `prepare` gives the directory for the
    /// set, in the one it is given.
    pub(crate) fn restore_test(
        &self,
        required: &[&str],
        prepare: impl FnOnce(&Path) -> Result<PathBuf, Error>,
        restore: impl FnOnce(&Path) -> Result<Vec<String>, Error>,
    ) -> Result<u8, Error> {
        let Some(destination) = self.destinations.first() else {
            return Err(Error::Said("no destinations".to_owned()));
        };
        let mut from = destination.path.clone();
        let (turn, place) = workspace(&self.places.work, Command::Restore)?;
        let set = prepare(&place.path)?;
        let fetched = fetch_newest(destination, &self.producer, required, &set, self.time);
        let problems = fetched.and_then(|fetched| {
            from = fetched.from;
            if fetched.problems.is_empty() {
                restore(&set)
            } else {
                Ok(fetched.problems)
            }
        });
        signals::check()?;
        let problems = match problems {
            Err(Error::File(stopped @ Failure::Stopped { .. })) => return Err(stopped.into()),
            Err(error) => vec![error.to_string()],
            Ok(problems) => problems,
        };
        let now = time::seconds_now().to_string();
        let good = problems.is_empty();
        let mut values = Values::new();
        let mut put = |name, value: &str| {
            values.insert(self.producer.series(name, None), value.to_owned());
        };
        put("restore_test_last_run_timestamp_seconds", &now);
        put("restore_test_status", if good { "1" } else { "0" });
        if good {
            put("restore_test_last_success_timestamp_seconds", &now);
        }
        self.publish(values)?;
        drop(place);
        drop(turn);
        for problem in &problems {
            output::say(&format!("{from}: {problem}"));
        }
        let word = if good { "ok" } else { "FAILED" };
        output::write(&format!("restore test of {from}: {word}\n"))?;
        Ok(if good { OK } else { UNPLANNED })
    }
}
