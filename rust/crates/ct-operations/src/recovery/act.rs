//! What is done with what a look found.

use std::collections::BTreeMap;

use ct_site::enforcement::Mode;
use ct_slurm::Slurm;
use ct_sys::exits::Failure;
use ct_sys::signals;
use ct_text::number;

use super::config::Config;
use super::look::{Found, Node};
use super::probe::{Ask, ask};
use super::state::{self, Kept, Record, Status};
use super::{Run, log, stop};
use crate::stamp::Stamp;

/// What the reasons this tool sets begin with.
pub(super) const REASON: &str = "node-recovery: ";
/// The reason of a node it leaves for a person.
pub(super) const CAPPED: &str = "node-recovery: left for a person: ";

/// Cycles each due node (enforce), says what report would, and leaves each capped node DOWN with
/// its reason; each record gets what was done.
pub(super) fn act(
    found: BTreeMap<String, Found>,
    nodes: &[Node],
    kept: &mut Kept,
    config: &Config,
    now: f64,
    mode: Run,
) -> Result<(), Failure> {
    let acting = config.mode == Mode::Enforce && mode == Run::Real;
    let mut done = Vec::with_capacity(found.len());
    for (name, found) in found {
        let Some(record) = kept.get(&name) else {
            continue;
        };
        let minutes = minutes(record, now)?;
        let status = match found {
            Found::Due if acting => cycle(&name, kept, config, now, minutes)?,
            Found::Due => {
                log(&format!(
                    "{name}: would power-cycle it (not responding {minutes} min, no answer, power on; mode {})",
                    config.mode
                ))?;
                Status::WouldCycle
            }
            Found::Left(Status::Capped) => {
                // The last of a name counts, as the later record of two does.
                let reason = nodes
                    .iter()
                    .rfind(|node| node.name == name)
                    .map_or("", |node| &node.reason);
                leave(&name, record, reason, config, acting)?;
                Status::Capped
            }
            Found::Left(status) => status,
        };
        done.push((name, status));
    }
    for (name, status) in done {
        if let Some(record) = kept.get_mut(&name) {
            record.status = Some(status);
        }
    }
    Ok(())
}

/// The whole minutes a node has not responded.
fn minutes(record: &Record, now: f64) -> Result<i64, Failure> {
    let seconds = now - record.since.map_or(now, Stamp::seconds);
    if seconds.is_nan() {
        return Err(stop("cannot convert float NaN to integer"));
    }
    if seconds.is_infinite() {
        return Err(stop("cannot convert float infinity to integer"));
    }
    Ok(number::truncate(seconds).div_euclid(60))
}

fn set_down(name: &str, reason: &str) -> Result<(), ct_slurm::Error> {
    let (name, reason) = (format!("nodename={name}"), format!("reason={reason}"));
    Slurm::from_env()
        .run(&["scontrol", "update", &name, "state=down", &reason])
        .map(|_| ())
}

/// Cycles a node: the cycle is written to the state, the node set DOWN, then its BMC asked, and
/// none of them without the one before. A cycle nobody would remember is repeated at every run,
/// on a node that is booting.
fn cycle(
    name: &str,
    kept: &mut Kept,
    config: &Config,
    now: f64,
    minutes: i64,
) -> Result<Status, Failure> {
    let (Some(bmc), Some(record)) = (config.targets.get(name), kept.get_mut(name)) else {
        return Ok(Status::BmcError);
    };
    let before = (record.cycles.clone(), record.last);
    record.last = Stamp::Whole(number::truncate(now));
    record.cycles.push(record.last);
    state::keep(kept, config, now)?;
    let Some(record) = kept.get_mut(name) else {
        return Ok(Status::BmcError);
    };
    let reason = format!("{REASON}power cycle: not responding {minutes} min, no answer");
    let down = set_down(name, &reason);
    // Ctrl-C ends the run here; that the cycle was begun stays in the state.
    signals::check()?;
    if let Err(error) = down {
        // Its BMC was not asked.
        (record.cycles, record.last) = before;
        log(&format!("{name}: not set DOWN, so not cycled: {error}"))?;
        return Ok(Status::BmcError);
    }
    let asked = ask(bmc, config, Ask::Cycle);
    signals::check()?;
    if let Err(text) = asked {
        // The node may be booting all the same: the cycle stays, for the cooldown and the cap.
        log(&format!(
            "{name}: set DOWN, but its BMC did not confirm the power cycle: {text}"
        ))?;
        return Ok(Status::BmcError);
    }
    record.total = record.total.saturating_add(1);
    log(&format!(
        "{name}: power-cycled through its BMC (not responding {minutes} min, cycle {} of {} within the window)",
        record.recent(now, config.window).len(),
        config.max_cycles
    ))?;
    Ok(Status::Cycled)
}

/// Leaves a node that was cycled too often DOWN, with a reason that says so.
fn leave(
    name: &str,
    record: &Record,
    reason: &str,
    config: &Config,
    acting: bool,
) -> Result<(), Failure> {
    let hours = number::general(config.window / 3600.0, 6);
    if record.status != Some(Status::Capped) {
        log(&format!(
            "{name}: cycled {} times within the window: left DOWN",
            config.max_cycles
        ))?;
    }
    if acting && !reason.starts_with(CAPPED) {
        let own = format!(
            "{CAPPED}{} power cycles within {hours} h",
            config.max_cycles
        );
        if let Err(error) = set_down(name, &own) {
            log(&format!("{name}: its reason not set: {error}"))?;
        }
    }
    Ok(())
}
