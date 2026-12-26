//! The one rule every rule that cancels a job keeps: a record (a job, or a person on a disk)
//! enters when its condition first holds, and is cancelled in the run that finds so much time
//! passed since then. Nothing else gates it; the person is told afterwards.
//!
//! The clock is one of two. A condition that must hold without a break counts from when it began,
//! and one missed run does not begin it again; one that comes and goes counts the time it held,
//! added up by its measure.

use std::collections::BTreeMap;

use ct_slurm::jobs::label;
use ct_slurm::states::{JobState, rule_cancel_comment};
use ct_slurm::{Error, Slurm, acting};
use ct_text::Json;
use ct_text::json::{Map, object};

/// How long a record outlives its condition.
#[derive(Debug, Clone, Copy)]
pub struct Memory {
    /// Seconds after it was last seen that a record goes.
    pub forget: f64,
    /// Seconds without being seen after which one begins afresh.
    pub stale: f64,
}

/// How the time of a condition is counted.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Clock {
    /// From its beginning: the seconds given are how long it held before its record.
    Unbroken,
    /// Added up: the seconds given are all the time it held.
    AddedUp,
}

fn number(record: &Json, key: &str) -> Option<f64> {
    record.get(key).as_float()
}

/// Brings the state's records up to date with those whose condition holds this run, each with
/// its seconds ([`Clock`]): when it began (`since`), when it was last seen (`seen`). Whatever else
/// a record holds stays.
pub fn track(
    holding: &BTreeMap<String, f64>,
    state: &mut Map,
    now: f64,
    memory: Memory,
    clock: Clock,
) {
    let away = |record: &Json| now - number(record, "seen").unwrap_or(f64::NEG_INFINITY);
    state.retain(|key, record| holding.contains_key(key) || away(record) <= memory.forget);
    for (key, seconds) in holding {
        let known = state.get(key).filter(|record| away(record) <= memory.stale);
        let mut record = known.cloned().unwrap_or_else(|| {
            let already = if clock == Clock::Unbroken {
                *seconds
            } else {
                0.0
            };
            object([("since", (now - already).into())])
        });
        if let Json::Map(record) = &mut record {
            if clock == Clock::AddedUp {
                record.insert("since", (now - seconds).into());
            }
            record.insert("seen", now.into());
        }
        state.insert(key.clone(), record);
    }
}

/// Whether what began at a time is cancelled now, so many seconds later at the latest (0: never).
pub fn is_due(since: f64, now: f64, after: f64) -> bool {
    after > 0.0 && now - since >= after
}

/// The job a rule means: a number alone may be another's by now.
#[derive(Debug, Clone, Copy)]
pub struct Target<'a> {
    /// Its own number.
    pub id: &'a str,
    /// What Slurm calls it, where the caller knows.
    pub label: Option<&'a str>,
    /// The person the rule judged, where it judged one.
    pub user: Option<&'a str>,
}

/// The record of the job meant, read here just before; None for one that no longer runs. An error
/// for one Slurm does not have, names otherwise or says is not the person's, and for one that
/// would take others with it.
fn found(slurm: &Slurm, target: Target<'_>) -> Result<Option<Json>, Error> {
    let not = |why: String| Error::NotOneJob(why);
    let jobs = acting::records(slurm, target.id)?;
    let job = acting::with_id(target.id, &jobs)
        .ok_or_else(|| not("Slurm has no record of it".to_owned()))?;
    let now = label(job);
    if let Some(label) = target.label.filter(|label| *label != now) {
        return Err(not(format!("it is {now} now, not {label}")));
    }
    let user = job.get("user_name").text();
    if let Some(judged) = target.user.filter(|judged| *judged != user) {
        let user = if user.is_empty() { "nobody" } else { user };
        return Err(not(format!("it is {user}'s, not {judged}'s")));
    }
    // Refuses the record of tasks not started.
    acting::address(job)?;
    let state = JobState::of(job.get("job_state"));
    if !state.has("RUNNING") && !state.has("SUSPENDED") {
        return Ok(None);
    }
    let more = acting::cancel_takes(slurm, job)?;
    if !more.is_empty() {
        let more = more.join(", ");
        return Err(not(format!(
            "Slurm would end {more} of the same heterogeneous job with it"
        )));
    }
    Ok(Some(job.clone()))
}

/// Marks a job as cancelled under a rule, then cancels it; whether this cancel ended it: Slurm's
/// record of it says CANCELLED afterwards, since scancel succeeds for one that had ended by itself
/// too. What went wrong is added to `failures`. A mark that fails is said and the cancel goes on.
pub fn cancel(slurm: &Slurm, target: Target<'_>, rule: &str, failures: &mut Vec<String>) -> bool {
    let id = target.id;
    let job = match found(slurm, target) {
        Ok(Some(job)) => job,
        Ok(None) => return false,
        Err(error) => {
            failures.push(format!("{id} is not cancelled: {error}"));
            return false;
        }
    };
    if let Err(error) = acting::comment(slurm, &job, &rule_cancel_comment(rule)) {
        failures.push(format!("marking {id} before its cancel: {error}"));
    }
    if let Err(error) = acting::cancel(slurm, std::slice::from_ref(&job)) {
        failures.push(format!("scancel {id}: {error}"));
        return false;
    }
    let jobs = match acting::records(slurm, id) {
        Ok(jobs) => jobs,
        Err(error) => {
            failures.push(format!(
                "reading {id} after its scancel, so it is not counted as cancelled: {error}"
            ));
            return false;
        }
    };
    let said = acting::with_id(id, &jobs).map_or(&Json::Null, |job| job.get("job_state"));
    let state = JobState::of(said);
    if state.has("CANCELLED") {
        return true;
    }
    if state.holds() {
        let flags: Vec<&str> = said.items().iter().map(Json::text).collect();
        let flags = flags.join("+");
        failures.push(format!("scancel {id} exited 0 and the job is {flags}"));
    }
    false
}
