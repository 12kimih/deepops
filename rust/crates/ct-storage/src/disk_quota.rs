//! disk-quota: per-user and per-directory (project) disk quotas, and their usage as metrics.
//!
//! The kernel gets hard limits only: a write past one fails on the file system itself. Each
//! has a warn level, exported with the usage and never sent to the kernel, so there is no
//! grace period that turns into a refusal later. The program sets and lifts the limits of the
//! people it is given and of nobody else: any other account that holds one keeps it, named
//! once a run.
//!
//! User quotas are on ext4 and XFS, whose mount options another role writes, and on IBM
//! Storage Scale, whose own quotas its administrators turn on. Every step is said as it is
//! taken, or would be.

mod commands;
mod config;
mod levels;
mod measure;
mod projects;
mod report;
mod scale;
mod scan;
mod steps;

use std::collections::BTreeMap;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::{Series, render};
use ct_state::Store;
use ct_sys::exits::{AT_RISK, CANNOT_RUN, OK};
use ct_sys::shares::require;
use ct_sys::{files, output, time};
use ct_text::json::{Style, dumps};

use crate::bot_serve::asked;
use crate::fault::Error;
use crate::names;
use crate::quota_increase::{self, Disk, Document};
use commands::{Step, space};
use config::Config;

const PROGRAM: &str = "disk-quota";
const USAGE: &str = "usage: disk-quota CONFIG.json apply|remove [--check] | metrics | scan | serve";

/// Metrics, each figure as it is written.
type Values = BTreeMap<Series, String>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Action {
    /// Sets the quotas up.
    Apply,
    /// Undoes it: the limits, the quotas, the quota file.
    Remove,
    /// Usage and limits, and the limits come due.
    Metrics,
    /// The folders worth cleaning, weekly.
    Scan,
    /// The bot's requests about the temporary increases.
    Serve,
}

impl Action {
    /// The action the arguments ask for, and whether its steps are only said.
    fn of(arguments: &[String]) -> Option<(&str, Action, bool)> {
        let words: Vec<&str> = arguments.iter().map(String::as_str).collect();
        let (path, name, check) = match *words.as_slice() {
            [path, name] => (path, name, false),
            [path, name, "--check"] => (path, name, true),
            _ => return None,
        };
        let action = match name {
            "apply" => Action::Apply,
            "remove" => Action::Remove,
            "metrics" => Action::Metrics,
            "scan" => Action::Scan,
            "serve" => Action::Serve,
            _ => return None,
        };
        let steps = matches!(action, Action::Apply | Action::Remove);
        (steps || !check).then_some((path, action, check))
    }
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "every program's main is given its arguments"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || {
        let Some((path, action, check)) = Action::of(&arguments) else {
            output::say(USAGE);
            return Ok(CANNOT_RUN);
        };
        let done = Config::load(path).and_then(|config| {
            require(config.mounts())?;
            match action {
                Action::Serve => serve(&config),
                Action::Metrics => metrics(&config),
                Action::Scan => scan(&with_increases(config, time::now())?),
                Action::Apply | Action::Remove => {
                    take_steps(&with_increases(config, time::now())?, action, check)
                }
            }
        });
        done.map_err(|error| error.ends(PROGRAM))
    })
}

fn print(line: &str) -> Result<(), Error> {
    Ok(output::write(&format!("{line}\n"))?)
}

/// The config with what the temporary increases held now add to each person's limit.
fn with_increases(mut config: Config, now: f64) -> Result<Config, Error> {
    let Some(settings) = &config.increase else {
        return Ok(config);
    };
    let document = Store::in_files().read(Path::new(&settings.state))?;
    let held = Document::read(&document.unwrap_or_default())?.held(now);
    if let Some(people) = config.filesystems.get_mut(&settings.filesystem) {
        for (user, limit) in people {
            if let Some(&held) = held.get(user) {
                limit.increase = Some(held);
            }
        }
    }
    Ok(config)
}

/// What the increases' file system has now.
fn disk(config: &Config, filesystem: &str, now: f64) -> Result<Disk, Error> {
    let (size, used) = space(filesystem)?;
    let people = report::held(filesystem, config)?
        .into_iter()
        .map(|(user, account)| (user, account.row.blocks.saturating_mul(1024)))
        .collect();
    let limits = levels::wanted(config.people(filesystem), config, Some(now), 1)?
        .into_iter()
        .map(|(user, levels)| (user, levels.block_hard.saturating_mul(1024)))
        .collect();
    Ok(Disk {
        size,
        used,
        people,
        limits,
    })
}

/// The answer to the bot's request; what it changed is in the kernel after it.
fn serve(config: &Config) -> Result<u8, Error> {
    let now = time::now();
    let Some(settings) = &config.increase else {
        return Err(Error::Refused(
            "this host gives no increases (cluster_quota_increase)".to_owned(),
        ));
    };
    let has = || disk(config, &settings.filesystem, now);
    let answer = quota_increase::serve(settings, asked().as_deref(), now, has)?;
    let raised = with_increases(config.clone(), now)?;
    for step in steps::due(&raised, now)? {
        step.action.take()?;
    }
    print(&dumps(&answer, Style::default()))?;
    Ok(OK)
}

/// Whether an error ends the run even where a round or a step may fail by itself.
fn ends_all(error: &Error) -> bool {
    matches!(error, Error::Other(failure) if !matches!(failure, ct_sys::exits::Failure::NoAnswer(_)))
}

fn metrics(config: &Config) -> Result<u8, Error> {
    let mut refused = false;
    if let Some(settings) = &config.increase {
        let now = time::now();
        let has = || disk(config, &settings.filesystem, now);
        let round = quota_increase::change(settings, now, |_, _| Ok(()), has, |_, _| ());
        if let Err(error) = round {
            if ends_all(&error) {
                return Err(error);
            }
            // The limits and the usage still follow.
            output::say(&format!("{PROGRAM}: the increases' round: {error}"));
            refused = true;
        }
    }
    let config = with_increases(config.clone(), time::now())?;
    for step in steps::due(&config, time::now())? {
        print(&step.text)?;
        if let Err(error) = step.action.take() {
            if ends_all(&error) {
                return Err(error);
            }
            // The usage is still written.
            output::say(&format!("{PROGRAM}: {}: {error}", step.text));
            refused = true;
        }
    }
    if !config.textfile.is_empty() {
        let measured = measure::measure(&config, time::now())?;
        files::write_atomic(
            &names::path(&config.textfile),
            &render(&measured.values),
            0o644,
        )?;
        for (mount, logins) in &measured.left {
            print(&report::left_line(mount, logins))?;
        }
    }
    // A limit not set fails the unit, which an alert names.
    Ok(if refused { AT_RISK } else { OK })
}

fn scan(config: &Config) -> Result<u8, Error> {
    if !config.scan.is_empty() {
        let values = scan::scan(config, time::now())?;
        let kept = Some(config.scan_textfile_kept.as_str()).filter(|kept| !kept.is_empty());
        files::write_textfile(
            &names::path(&config.scan_textfile),
            &names::metrics(&render(&values)),
            kept.map(names::path).as_deref(),
        )?;
    }
    Ok(OK)
}

fn take_steps(config: &Config, action: Action, check: bool) -> Result<u8, Error> {
    let now = time::now();
    let steps = if action == Action::Remove {
        steps::remove(config)?
    } else {
        steps::apply(config, now)?
    };
    let whole = say_and_take(&steps, check)?;
    if action == Action::Apply {
        for line in steps::left_lines(config)? {
            print(&line)?;
        }
    }
    Ok(if whole { OK } else { AT_RISK })
}

/// Says each step and, unless `check`, takes it: whether all of them were. One that fails is said
/// and the others are taken all the same, so one person's refused limit leaves nobody else
/// without theirs; one that later steps stand on ends them.
fn say_and_take(steps: &[Step], check: bool) -> Result<bool, Error> {
    let mut whole = true;
    for step in steps {
        print(&step.text)?;
        if check {
            continue;
        }
        if let Err(error) = step.action.take() {
            if ends_all(&error) {
                return Err(error);
            }
            output::say(&format!("{PROGRAM}: {}: {error}", step.text));
            if step.is_needed() {
                return Ok(false);
            }
            whole = false;
        }
    }
    Ok(whole)
}
