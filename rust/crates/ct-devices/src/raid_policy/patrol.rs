//! One background check at a time: the patrol read pauses while a consistency check runs.
//!
//! It acts on what runs now and keeps no state of its own. A state not read as expected, or a
//! pause or resume that does not show, fails the run; an unread state changes nothing.

use std::time::{Duration, Instant};

use ct_sys::exits::{AT_RISK, Failure, OK};
use ct_sys::{output, signals};
use ct_text::text::{repr, words};

use super::answered;
use super::config::Config;
use super::schedule::{lower, mode_of, shown};
use crate::raid_metrics::rows::{operations, properties};
use crate::said::field;
use crate::storcli::{Storcli, at};

/// How long a pause or a resume may take to show, and between two looks.
const SETTLE: Duration = Duration::from_mins(1);
const LOOK: Duration = Duration::from_secs(5);

/// What a patrol read does, as storcli's `show patrolread` says; its Unknown is no state to act
/// on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum State {
    Active,
    Paused,
    /// Ready, aborted or stopped: nothing to pause or resume.
    Idle,
}

impl State {
    fn word(self) -> &'static str {
        match self {
            State::Active => "active",
            State::Paused => "paused",
            State::Idle => "idle",
        }
    }
}

struct Patrol {
    state: State,
    scheduled: bool,
}

fn patrol_read(storcli: &Storcli, controller: &str) -> Result<Patrol, Failure> {
    let rows = properties(Some(&answered(
        storcli,
        controller,
        &["show", "patrolread"],
    )?));
    let text = lower(&rows, "PR Current State");
    let state = match words(&text).first().copied() {
        Some("active") => Some(State::Active),
        Some("paused") => Some(State::Paused),
        Some("ready" | "aborted" | "stopped") => Some(State::Idle),
        _ => None,
    };
    let mode = mode_of(&field(&rows, "PR Mode"));
    let (state, mode) = state.zip(mode).ok_or_else(|| {
        Failure::CannotRun(format!(
            "storcli {} show patrolread: 'PR Current State' {}, 'PR Mode' {}: not read as expected, nothing changed",
            at(controller, ""),
            shown(&rows, "PR Current State"),
            shown(&rows, "PR Mode")
        ))
    })?;
    Ok(Patrol {
        state,
        scheduled: mode != "off",
    })
}

/// Whether a consistency check runs: the scheduled one, or one on a virtual drive, which a check
/// started by hand also shows.
fn check_runs(storcli: &Storcli, controller: &str) -> Result<bool, Failure> {
    let rows = properties(Some(&answered(storcli, controller, &["show", "cc"])?));
    let drives = answered(storcli, &format!("{controller}/vall"), &["show", "cc"])?;
    let statuses: Option<Vec<String>> = operations(Some(&drives)).map(|rows| {
        let status = |row| field(row, "Status").to_lowercase();
        rows.iter().map(status).collect()
    });
    let known = |status: &String| {
        ["in progress", "not ", "paused", "suspended"]
            .iter()
            .any(|word| status.starts_with(word))
    };
    let whole = lower(&rows, "CC Current State");
    match statuses {
        Some(statuses) if !whole.is_empty() && statuses.iter().all(known) => {
            let on_a_drive = |status: &String| status.starts_with("in progress");
            Ok(whole.starts_with("active") || statuses.iter().any(on_a_drive))
        }
        statuses => {
            let said = statuses.map_or_else(
                || "None".to_owned(),
                |statuses| {
                    let each: Vec<String> = statuses.iter().map(|status| repr(status)).collect();
                    format!("[{}]", each.join(", "))
                },
            );
            Err(Failure::CannotRun(format!(
                "storcli {} show cc, {} show cc: 'CC Current State' {}, statuses {said}: not read as expected, nothing changed",
                at(controller, ""),
                at(controller, "/vall"),
                shown(&rows, "CC Current State")
            )))
        }
    }
}

/// Pauses or resumes the patrol read, then waits until its state is no longer the one left.
fn change(storcli: &Storcli, controller: &str, verb: &str, left: State) -> Result<(), Failure> {
    answered(storcli, controller, &[verb, "patrolread"])?;
    let until = Instant::now() + SETTLE;
    while patrol_read(storcli, controller)?.state == left {
        if Instant::now() >= until {
            return Err(Failure::CannotRun(format!(
                "storcli {} {verb} patrolread: taken, yet still {} after {} s",
                at(controller, ""),
                left.word(),
                SETTLE.as_secs()
            )));
        }
        signals::sleep(LOOK)?;
    }
    Ok(())
}

fn controllers(storcli: &Storcli) -> Result<Vec<String>, Failure> {
    let answers = storcli.ask(&["/call", "show", "patrolread"])?;
    if answers.is_empty() || answers.iter().any(|answer| answer.data.is_none()) {
        let errors: Vec<&str> = answers.iter().map(|answer| answer.error.as_str()).collect();
        let why = match errors.join("; ") {
            why if why.is_empty() => "no controller".to_owned(),
            why => why,
        };
        return Err(Failure::NoAnswer(format!(
            "storcli /call show patrolread: {why}"
        )));
    }
    Ok(answers
        .into_iter()
        .map(|answer| answer.controller)
        .collect())
}

/// On each controller the patrol read paused while a consistency check runs, resumed once none
/// does; one whose schedule is off stays as it is.
pub(super) fn one_check(config: &Config) -> Result<u8, Failure> {
    if !config.one_at_a_time {
        return Err(Failure::CannotRun(
            "one_at_a_time is not declared (raid_policy_one_check_at_a_time): nothing done"
                .to_owned(),
        ));
    }
    let storcli = &config.storcli;
    for controller in controllers(storcli)? {
        let patrol = patrol_read(storcli, &controller)?;
        if patrol.state == State::Idle {
            continue;
        }
        let checking = check_runs(storcli, &controller)?;
        if checking && patrol.state == State::Active {
            change(storcli, &controller, "pause", State::Active)?;
            output::write(&format!(
                "{}: patrol read paused, a consistency check runs\n",
                at(&controller, "")
            ))?;
        } else if !checking && patrol.state == State::Paused && patrol.scheduled {
            change(storcli, &controller, "resume", State::Paused)?;
            output::write(&format!(
                "{}: patrol read resumed, no consistency check runs\n",
                at(&controller, "")
            ))?;
        }
    }
    Ok(OK)
}

/// The controllers whose patrol read is paused, its schedule not off.
fn paused(config: &Config) -> Result<Vec<String>, Failure> {
    let mut found = Vec::new();
    for controller in controllers(&config.storcli)? {
        let patrol = patrol_read(&config.storcli, &controller)?;
        if patrol.state == State::Paused && patrol.scheduled {
            found.push(controller);
        }
    }
    Ok(found)
}

pub(super) fn release(config: &Config) -> Result<u8, Failure> {
    for controller in paused(config)? {
        change(&config.storcli, &controller, "resume", State::Paused)?;
        output::write(&format!("{}: patrol read resumed\n", at(&controller, "")))?;
    }
    Ok(OK)
}

pub(super) fn released(config: &Config) -> Result<u8, Failure> {
    Ok(if paused(config)?.is_empty() {
        OK
    } else {
        AT_RISK
    })
}
