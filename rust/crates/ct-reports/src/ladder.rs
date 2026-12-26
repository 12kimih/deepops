//! The one rule every rule that cancels a job keeps: a record (a job, or a person on a disk)
//! enters when its condition first holds, and is cancelled in the run that finds so much time
//! passed since then. Nothing else gates it; the person is told afterwards.
//!
//! The clock is one of two. A condition that must hold without a break counts from when it began,
//! and one missed run does not begin it again; one that comes and goes counts the time it held,
//! added up by its measure.

use std::collections::BTreeMap;

use ct_slurm::acting::{self, On};
use ct_slurm::jobs::label;
use ct_slurm::states::{JobState, rule_cancel_comment};
use ct_slurm::{Error, Slurm};
use ct_sys::accounts;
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
#[derive(Clone, Copy)]
pub struct Target<'a> {
    /// Its own number, or what every series calls it ([`acting::named`]).
    pub id: &'a str,
    /// What Slurm calls it, where the caller knows.
    pub label: Option<&'a str>,
    /// The person the rule judged, where it judged one.
    pub user: Option<&'a str>,
    /// Whether its record, with the GPUs it holds, still is what was judged, where the caller can
    /// tell: a job requeued keeps its number, its name and its person.
    pub same: Option<&'a dyn Fn(&Json) -> bool>,
    /// Whether the rule is on jobs that run or on those that wait.
    pub on: On,
}

impl<'a> Target<'a> {
    /// A running job of a person, by its number.
    pub fn of(id: &'a str, user: &'a str) -> Self {
        Target {
            id,
            label: None,
            user: Some(user),
            same: None,
            on: On::Running,
        }
    }
}

/// What came of a cancel.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// Slurm's record of the job says so.
    Cancelled,
    /// It had ended, is not what was judged, or goes on.
    Left,
    /// It was asked for, and Slurm does not say what came of it.
    Unknown,
}

/// The record of the job meant, read here just before; None for one that is left alone, since it no
/// longer runs (or waits) or is not what was judged. An error for one Slurm does not have, names
/// otherwise or says is not the person's, for a person without a name (nobody could be told), and
/// for one that would take others with it.
fn found(slurm: &Slurm, target: Target<'_>) -> Result<Option<Json>, Error> {
    let not = |why: String| Error::NotOneJob(why);
    let jobs = if target.same.is_some() {
        acting::records_in_detail(slurm, target.id)?
    } else {
        acting::records(slurm, target.id)?
    };
    let job = acting::named(target.id, &jobs)
        .ok_or_else(|| not("Slurm has no record of it".to_owned()))?;
    let now = label(job);
    if let Some(label) = target.label.filter(|label| *label != now) {
        return Err(not(format!("it is {now} now, not {label}")));
    }
    if let Some(judged) = target.user.filter(|user| accounts::is_unnamed(user)) {
        let judged = if judged.is_empty() {
            "none given"
        } else {
            judged
        };
        return Err(not(format!(
            "whose it is has no name ({judged}): the directory did not answer"
        )));
    }
    let user = job.get("user_name").text();
    if let Some(judged) = target.user.filter(|judged| *judged != user) {
        let user = if user.is_empty() { "nobody" } else { user };
        return Err(not(format!("it is {user}'s, not {judged}'s")));
    }
    // Refuses the record of tasks not started.
    acting::address(job, target.on)?;
    let state = JobState::of(job.get("job_state"));
    let judged = match target.on {
        On::Running => state.has("RUNNING") || state.has("SUSPENDED"),
        On::Waiting => state.has("PENDING"),
    };
    if !judged || !target.same.is_none_or(|same| same(job)) {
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

/// Cancels a job under a rule, marked by the same request, so that none is marked and left and none
/// changes between the look and the mark. What came of it is what Slurm's record says afterwards,
/// whatever scancel said: it succeeds for a job that had ended by itself, and one that timed out
/// may have been done. What went wrong is added to `failures`.
pub fn cancel(
    slurm: &Slurm,
    target: Target<'_>,
    rule: &str,
    failures: &mut Vec<String>,
) -> Outcome {
    let id = target.id;
    let job = match found(slurm, target) {
        Ok(Some(job)) => job,
        Ok(None) => return Outcome::Left,
        Err(error) => {
            failures.push(format!("{id} is not cancelled: {error}"));
            return Outcome::Left;
        }
    };
    let asked = acting::cancel_marked(slurm, &job, &rule_cancel_comment(rule), target.on);
    let refused = asked.err().map(|error| format!("scancel {id}: {error}"));
    let own = job.get("job_id").repr();
    let read = acting::records(slurm, id).and_then(|jobs| {
        // Slurm forgets no job this soon after its end: no record is no answer.
        let after = acting::with_id(&own, &jobs).cloned();
        after.ok_or_else(|| Error::NotOneJob("Slurm has no record of it".to_owned()))
    });
    let after = match read {
        Ok(after) => after,
        Err(error) => {
            failures.extend(refused);
            failures.push(format!(
                "reading {id} after its scancel, so it is not counted as cancelled: {error}"
            ));
            return Outcome::Unknown;
        }
    };
    let said = after.get("job_state");
    let state = JobState::of(said);
    if state.has("CANCELLED") {
        return Outcome::Cancelled;
    }
    if state.holds() || state.has("PENDING") {
        let flags: Vec<&str> = said.items().iter().map(Json::text).collect();
        let flags = flags.join("+");
        let goes_on = || format!("scancel {id} exited 0 and the job is {flags}");
        failures.push(refused.unwrap_or_else(goes_on));
    }
    Outcome::Left
}
