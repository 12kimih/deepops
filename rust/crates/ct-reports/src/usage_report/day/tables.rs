//! The tables of an hour's record: the nodes that are out, the jobs that wait, each person's GPUs.

use std::collections::BTreeMap;

use ct_notify::cards::{self, Column};
use ct_notify::slack::text::bar;
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_term::measure::span;
use ct_text::Json;
use ct_text::number::{float, truncate};
use ct_usage::idle::Waiting;
use indexmap::IndexMap;

use super::super::{OutNode, Seen, label};
use super::{BAR, ENGLISH, mean_use, title};

/// How much of a reason a table shows.
const REASON: usize = 32;

/// The nodes that run no job, with why.
pub(super) fn nodes_part(out: &[OutNode]) -> Result<Vec<Json>, Failure> {
    if out.is_empty() {
        return Ok(Vec::new());
    }
    let rows = out.iter().map(|node| {
        let since = node.since.map(|since| time::minute(time::local(since)));
        vec![
            node.name.clone(),
            node.state.to_owned(),
            since.unwrap_or_default(),
            node.by.clone(),
            node.reason.clone(),
        ]
    });
    let columns = ["node", "state", "since", "by", "reason"].map(Column::Of);
    let table = cards::grid(&columns, &rows.collect::<Vec<_>>());
    cards::part(&title("down_nodes"), &[table]).map_err(label)
}

/// The jobs that wait by person, the most GPUs first: the longest wait, and why.
pub(super) fn pending_part(pending: &IndexMap<String, Waiting>) -> Result<Vec<Json>, Failure> {
    if pending.is_empty() {
        return Ok(Vec::new());
    }
    let mut people: Vec<(&String, &Waiting)> = pending.iter().collect();
    people.sort_by_key(|(_, waiting)| std::cmp::Reverse(waiting.gpus));
    let rows = people.into_iter().map(|(user, waiting)| {
        let mut reasons: Vec<(&String, &i64)> = waiting.reasons.iter().collect();
        reasons.sort_by_key(|(_, jobs)| std::cmp::Reverse(**jobs));
        let reasons = reasons.into_iter().map(|(reason, jobs)| {
            let first = reason.split(',').next().unwrap_or_default();
            let first: String = first.chars().take(REASON).collect();
            format!("{first} ({jobs})")
        });
        vec![
            user.clone(),
            waiting.jobs.to_string(),
            waiting.gpus.to_string(),
            span(truncate(waiting.wait), ENGLISH),
            reasons.collect::<Vec<_>>().join(", "),
        ]
    });
    let columns = ["user", "jobs", "gpus", "wait", "reason"].map(Column::Of);
    let table = cards::grid(&columns, &rows.collect::<Vec<_>>());
    cards::part(&title("pending_jobs"), &[table]).map_err(label)
}

/// Each person's running GPU jobs, the most GPUs first.
pub(super) fn people_part(jobs: &[Seen], all: i64) -> Result<Vec<Json>, Failure> {
    let mut people: BTreeMap<&str, Vec<&Seen>> = BTreeMap::new();
    for seen in jobs.iter().filter(|seen| !seen.job.gpus.is_empty()) {
        people.entry(&seen.job.user).or_default().push(seen);
    }
    if people.is_empty() {
        return Ok(Vec::new());
    }
    let gpus = |jobs: &[&Seen]| -> usize { jobs.iter().map(|seen| seen.job.gpus.len()).sum() };
    let mut people: Vec<(&str, Vec<&Seen>)> = people.into_iter().collect();
    people.sort_by_key(|(_, jobs)| std::cmp::Reverse(gpus(jobs)));
    let rows = people.into_iter().map(|(user, jobs)| {
        let held = i64::try_from(gpus(&jobs)).unwrap_or(i64::MAX);
        let idle: usize = jobs.iter().map(|seen| seen.found.idle_on.len()).sum();
        vec![
            user.to_owned(),
            format!("{held} ({:.1}%)", 100.0 * float(held) / float(all)),
            jobs.len().to_string(),
            if idle == 0 {
                "-".to_owned()
            } else {
                idle.to_string()
            },
            bar(mean_use(jobs.iter().copied()), BAR),
        ]
    });
    let columns = ["user", "gpus", "jobs", "idle", "util"].map(Column::Of);
    let table = cards::grid(&columns, &rows.collect::<Vec<_>>());
    cards::part(&title("running_jobs"), &[table]).map_err(label)
}
