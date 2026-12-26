//! Job runs from Slurm's accounting.

use std::collections::{BTreeMap, BTreeSet};

use ct_sys::output;
use ct_sys::time::{iso_second, local};
use ct_text::Json;

use crate::jobs::accounting_label;
use crate::read::{Error, Kind, Slurm, num};

/// sacct's options for the job runs in a span of Unix times.
pub fn window(start: i64, end: i64) -> [String; 2] {
    let at = |seconds| iso_second(local(seconds));
    [
        format!("--starttime={}", at(start)),
        format!("--endtime={}", at(end)),
    ]
}

/// A job by its label or own id, its user and its account.
pub type JobKey = (String, String, String);

/// One run of a job. A job requeued may run again under another QoS, so each keeps its own.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct Run {
    pub start: i64,
    /// 0 for a run still going.
    pub end: i64,
    pub qos: String,
}

/// The runs of the jobs in a span of time, the earliest first. A job whose QoS differs between
/// the clusters of one database is left out, as is one no record answers for. The window's read
/// misses a job whose record has no eligible time: those are read again by id, in as many reads as
/// their list needs. A database
/// that does not answer leaves all out, said on standard error.
pub fn runs(
    slurm: &Slurm,
    jobs: &BTreeSet<JobKey>,
    start: i64,
    end: i64,
) -> BTreeMap<JobKey, Vec<Run>> {
    if jobs.is_empty() {
        return BTreeMap::new();
    }
    read(slurm, jobs, start, end).unwrap_or_else(|error| {
        output::say(&format!("the QoS of jobs recorded without it: {error}"));
        BTreeMap::new()
    })
}

/// The runs of each job found, with the cluster of each.
type Found = BTreeMap<JobKey, Vec<(String, Run)>>;

fn add(found: &mut Found, slurm: &Slurm, selection: &[String]) -> Result<(), Error> {
    for record in slurm.load_some(Kind::Usage, selection)?.records() {
        let at = |key: &str| num(record.get("time").get(key)).unwrap_or(0);
        let text = |key: &str| record.get(key).text().to_owned();
        let run = Run {
            start: at("start"),
            end: at("end"),
            qos: text("qos"),
        };
        for job in BTreeSet::from([accounting_label(record), record.get("job_id").repr()]) {
            found
                .entry((job, text("user"), text("account")))
                .or_default()
                .push((text("cluster"), run.clone()));
        }
    }
    Ok(())
}

/// What one list of job ids in an argument holds at most, in bytes: the kernel starts no program
/// with an argument past 128 KiB (`MAX_ARG_STRLEN`, execve(2)).
const ID_LIST: usize = 100_000;

/// The ids in comma-separated lists of [`ID_LIST`] bytes at most, in their order.
pub fn id_lists<'i>(ids: impl IntoIterator<Item = &'i str>) -> Vec<String> {
    let mut lists: Vec<String> = Vec::new();
    for id in ids {
        match lists.last_mut() {
            Some(list) if list.len() + 1 + id.len() < ID_LIST => {
                list.push(',');
                list.push_str(id);
            }
            _ => lists.push(id.to_owned()),
        }
    }
    lists
}

fn read(
    slurm: &Slurm,
    jobs: &BTreeSet<JobKey>,
    start: i64,
    end: i64,
) -> Result<BTreeMap<JobKey, Vec<Run>>, Error> {
    let mut found = Found::new();
    add(&mut found, slurm, &window(start, end))?;
    let known: BTreeSet<&String> = found.keys().map(|(job, ..)| job).collect();
    let missed: BTreeSet<&str> = jobs
        .iter()
        .map(|(job, ..)| job)
        .filter(|job| !known.contains(job))
        .map(String::as_str)
        .collect();
    for missed in id_lists(missed) {
        add(&mut found, slurm, &[format!("--jobs={missed}")])?;
    }
    let told = |key: &JobKey| {
        let records = found.get(key)?;
        let qos: BTreeSet<&str> = records.iter().map(|(_, run)| run.qos.as_str()).collect();
        let clusters: BTreeSet<&str> = records
            .iter()
            .map(|(cluster, _)| cluster.as_str())
            .collect();
        if qos.contains("") || (qos.len() > 1 && clusters.len() > 1) {
            return None;
        }
        let runs: BTreeSet<Run> = records.iter().map(|(_, run)| run.clone()).collect();
        Some((key.clone(), runs.into_iter().collect()))
    };
    Ok(jobs.iter().filter_map(told).collect())
}

/// What a job of the accounting query used, a step at a time ([`crate::tres::step_usage`]).
pub fn steps(job: &Json) -> &[Json] {
    job.get("steps").items()
}
