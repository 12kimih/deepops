//! raid-policy: each Broadcom `MegaRAID` virtual drive set to its declared cache policy, and the
//! controller's two background checks to their declared schedules.
//!
//! A virtual drive keeps the policy it was created with until someone sets another by hand;
//! here it is declared. `one-check` pauses the patrol read while a consistency check runs:
//! starts kept apart cannot keep two runs apart once one outlasts the gap. It is paused, never
//! stopped: a stopped patrol read cannot be resumed. A row read differently than expected stops
//! the run, never a guess.

mod config;
mod drives;
mod patrol;
mod schedule;

use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{AT_RISK, CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_text::Json;

use crate::storcli::{Storcli, at};
use config::Config;
use drives::{Drive, Off, wanted};
use schedule::{Differs, differing};

const NAME: &str = "raid-policy";
const USAGE: &str =
    "    raid-policy check CONFIG.json     each setting that differs, one line; exit 1 if any
    raid-policy apply CONFIG.json     sets each that differs (storcli), then checks again
    raid-policy one-check CONFIG.json pauses the patrol read while a consistency check
                                      runs, resumes it otherwise (one_at_a_time)
    raid-policy release CONFIG.json   resumes a paused patrol read, whatever else runs
    raid-policy released CONFIG.json  exit 1 while a patrol read is paused";

type Action = fn(&Config) -> Result<u8, Failure>;

pub(crate) fn main(words: &[String]) -> ExitCode {
    let asked = match words {
        [action, path] => action_of(action).map(|action| (action, path)),
        _ => None,
    };
    let Some((action, path)) = asked else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || action(&Config::load(path)?))
}

fn action_of(word: &str) -> Option<Action> {
    Some(match word {
        "apply" => apply,
        "check" => check,
        "one-check" => patrol::one_check,
        "release" => patrol::release,
        "released" => patrol::released,
        _ => return None,
    })
}

/// What a controller answers to a command, which must have done it.
fn answered(storcli: &Storcli, place: &str, words: &[&str]) -> Result<Json, Failure> {
    let said = || format!("storcli {} {}", at(place, ""), words.join(" "));
    let own = at(place, "");
    let argv: Vec<&str> = [own.as_str()]
        .into_iter()
        .chain(words.iter().copied())
        .collect();
    match storcli.ask(&argv)?.into_iter().next() {
        Some(answer) => answer
            .data
            .ok_or_else(|| Failure::CannotRun(format!("{}: {}", said(), answer.error))),
        None => Err(Failure::NoAnswer(format!(
            "{}: no controller answered",
            said()
        ))),
    }
}

/// The controllers of the drives, in order, each once.
fn controllers(drives: &[Drive]) -> Vec<String> {
    let mut found: Vec<String> = drives
        .iter()
        .map(|drive| drive.controller.clone())
        .collect();
    found.sort();
    found.dedup();
    found
}

/// The status of a look that found these differences.
fn judged(off: &[Off], differ: &[Differs]) -> u8 {
    if off.is_empty() && differ.is_empty() {
        OK
    } else {
        AT_RISK
    }
}

/// Says each setting that differs.
fn check(config: &Config) -> Result<u8, Failure> {
    let found = drives::all(&config.storcli)?;
    let off = wanted(config, &found)?;
    let differ = differing(config, &controllers(&found))?;
    for one in &off {
        output::write(&format!("{one}\n"))?;
    }
    for one in &differ {
        output::write(&format!("{one}\n"))?;
    }
    Ok(judged(&off, &differ))
}

/// Sets each setting that differs, saying each, then looks again: a set storcli took may not
/// show on the drive.
fn apply(config: &Config) -> Result<u8, Failure> {
    let storcli = &config.storcli;
    for off in wanted(config, &drives::all(storcli)?)? {
        off.set(storcli)?;
        output::write(&format!("set {off}\n"))?;
    }
    let found = drives::all(storcli)?;
    let controllers = controllers(&found);
    for (controller, check, settings) in schedule::by_check(&differing(config, &controllers)?) {
        for words in config.schedule(check).commands(check, &settings)? {
            let words: Vec<&str> = words.iter().map(String::as_str).collect();
            answered(storcli, &controller, &words)?;
            output::write(&format!(
                "set {} {}\n",
                at(&controller, ""),
                words.join(" ")
            ))?;
        }
    }
    let off = wanted(config, &found)?;
    let differ = differing(config, &controllers)?;
    for one in &off {
        output::say(&format!("still {one}"));
    }
    for one in &differ {
        output::say(&format!("still {one}"));
    }
    Ok(judged(&off, &differ))
}
