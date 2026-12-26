//! Acting on one job, and no other.
//!
//! A bare job id selects more than its job: the last task of an array to start keeps the
//! array's own id, and to scancel and scontrol update that id is every task; a heterogeneous
//! job's first component has the whole job's id. So these functions are the only ones that name
//! a job to Slurm, and they take its record.

use ct_text::Json;

use crate::jobs::label;
use crate::read::{Error, Kind, Slurm, num};

/// The number a job's name starts with: scontrol reads no list of tasks, and answers with every
/// task to any form.
fn number(job: &str) -> &str {
    let number = job.split(|c: char| !c.is_ascii_digit()).next();
    number.filter(|number| !number.is_empty()).unwrap_or(job)
}

/// What Slurm answers for a job id: the job, or every task of the array or component of the
/// heterogeneous job that has it.
pub fn records(slurm: &Slurm, job_id: &str) -> Result<Vec<Json>, Error> {
    let reply = slurm.load_some(Kind::Jobs, &[number(job_id)])?;
    Ok(reply.into_records().collect())
}

/// The same, each with the GPUs it holds.
pub fn records_in_detail(slurm: &Slurm, job_id: &str) -> Result<Vec<Json>, Error> {
    let reply = slurm.load_some(Kind::JobsDetail, &[number(job_id)])?;
    Ok(reply.into_records().collect())
}

/// The record whose own id this is.
pub fn with_id<'a>(job_id: &str, jobs: &'a [Json]) -> Option<&'a Json> {
    jobs.iter().find(|job| job.get("job_id").repr() == job_id)
}

/// The record a job's name leads to: its own id, or what every message and series calls it
/// ([`label`]), which for a task of an array is `ARRAY_TASK`.
pub fn named<'a>(name: &str, jobs: &'a [Json]) -> Option<&'a Json> {
    with_id(name, jobs).or_else(|| jobs.iter().find(|job| label(job) == name))
}

/// Which jobs a rule is on.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum On {
    #[default]
    Running,
    /// Those that wait: the tasks of an array not started are one of them, together.
    Waiting,
}

/// The form that selects exactly the job of a record: `ARRAY_TASK`, JOB+OFFSET for a component of
/// a heterogeneous job, else its id. The record of tasks not started is not one job, but for a
/// rule on what waits, unless Slurm cut their list short.
pub fn address(job: &Json, on: On) -> Result<String, Error> {
    let known = |field: &str| num(job.get(field)).filter(|&n| n != 0);
    let id = job.get("job_id").repr();
    let tasks = job.get("array_task_string").text();
    let tasks = tasks.split('%').next().unwrap_or_default();
    if let Some(array) = known("array_job_id") {
        return match num(job.get("array_task_id")) {
            Some(task) => Ok(format!("{array}_{task}")),
            None if on == On::Waiting && is_whole(tasks) => Ok(format!("{array}_[{tasks}]")),
            None => Err(Error::NotOneJob(format!(
                "job {id} is the tasks of array {array} not started yet, not one job"
            ))),
        };
    }
    Ok(known("het_job_id").map_or(id, |het| {
        format!("{het}+{}", known("het_job_offset").unwrap_or(0))
    }))
}

/// Whether a list of tasks names them all: a long one ends in dots.
fn is_whole(tasks: &str) -> bool {
    let listed = |c: char| c.is_ascii_digit() || matches!(c, ',' | ':' | '-');
    !tasks.is_empty() && tasks.chars().all(listed)
}

/// The ids of the jobs a cancel of a record ends with it: none, but for a heterogeneous job,
/// whose component 0 cannot be cancelled alone, nor any with `whole_hetjob` set.
pub fn cancel_takes(slurm: &Slurm, job: &Json) -> Result<Vec<String>, Error> {
    let Some(het) = num(job.get("het_job_id")).filter(|&het| het != 0) else {
        return Ok(Vec::new());
    };
    if num(job.get("het_job_offset")).is_some_and(|offset| offset != 0) {
        let config = slurm.run(&["scontrol", "show", "config"])?;
        if !config.contains("whole_hetjob") && !config.contains("whole_pack") {
            return Ok(Vec::new());
        }
    }
    let lives = |other: &Json| {
        other
            .get("job_state")
            .items()
            .iter()
            .any(|flag| matches!(flag.text(), "RUNNING" | "SUSPENDED" | "PENDING"))
    };
    let others = records(slurm, &het.to_string())?.into_iter();
    let taken = others.filter(|other| {
        num(other.get("het_job_id")) == Some(het) && other.get("job_id") != job.get("job_id")
    });
    Ok(taken
        .filter(lives)
        .map(|other| other.get("job_id").repr())
        .collect())
}

/// Has Slurm judge anew the job of a record it judged never to run: that left it at priority 0,
/// which no scheduling pass looks at. Any update of such a job drops the reason and gives its
/// priority back; this one writes its comment as it is, and releases no hold.
pub fn judge_again(slurm: &Slurm, job: &Json) -> Result<String, Error> {
    let id = format!("JobId={}", address(job, On::Waiting)?);
    let comment = format!("AdminComment={}", job.get("admin_comment").text());
    slurm.run(&["scontrol", "update", &id, &comment])
}

/// Offers the waiting job of a record to other partitions ([`crate::placing::elsewhere`]): the
/// update has Slurm judge it anew too. root's, which the submit policy leaves as it is.
pub fn offer(slurm: &Slurm, job: &Json, to: &str) -> Result<String, Error> {
    let id = format!("JobId={}", address(job, On::Waiting)?);
    slurm.run(&["scontrol", "update", &id, &format!("Partition={to}")])
}

/// Gives the waiting job of a record settings, as root, whose updates the submit policy leaves as
/// they are.
pub fn update_waiting(
    slurm: &Slurm,
    job: &Json,
    settings: &[(&str, String)],
) -> Result<String, Error> {
    let id = format!("JobId={}", address(job, On::Waiting)?);
    let settings: Vec<String> = settings
        .iter()
        .map(|(key, value)| format!("{key}={value}"))
        .collect();
    let mut command = vec!["scontrol", "update", &id];
    command.extend(settings.iter().map(String::as_str));
    slurm.run(&command)
}

/// Cancels the job of a record, a text in its `AdminComment` by the same request.
pub fn cancel_marked(slurm: &Slurm, job: &Json, text: &str, on: On) -> Result<String, Error> {
    let mark = format!("--admin-comment={text}");
    slurm.run(&["scancel", &mark, &address(job, on)?])
}

/// Cancels the jobs of the records, and no other.
pub fn cancel(slurm: &Slurm, jobs: &[Json]) -> Result<String, Error> {
    let mut command = vec!["scancel".to_owned()];
    for job in jobs {
        command.push(address(job, On::Running)?);
    }
    slurm.run(&command)
}
