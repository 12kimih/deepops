//! Acting on one job, and no other.
//!
//! A bare job id selects more than its job: the last task of an array to start keeps the
//! array's own id, and to scancel and scontrol update that id is every task; a heterogeneous
//! job's first component has the whole job's id. So these functions are the only ones that name
//! a job to Slurm, and they take its record.

use ct_text::Json;

use crate::read::{Error, Kind, Slurm, num};

/// What Slurm answers for a job id: the job, or every task of the array or component of the
/// heterogeneous job that has it.
pub fn records(slurm: &Slurm, job_id: &str) -> Result<Vec<Json>, Error> {
    Ok(slurm.load_some(Kind::Jobs, &[job_id])?.records().to_vec())
}

/// The same, each with the GPUs it holds.
pub fn records_in_detail(slurm: &Slurm, job_id: &str) -> Result<Vec<Json>, Error> {
    let reply = slurm.load_some(Kind::JobsDetail, &[job_id])?;
    Ok(reply.records().to_vec())
}

/// The record whose own id this is.
pub fn with_id<'a>(job_id: &str, jobs: &'a [Json]) -> Option<&'a Json> {
    jobs.iter().find(|job| job.get("job_id").repr() == job_id)
}

/// The form that selects exactly the job of a record: `ARRAY_TASK`, JOB+OFFSET for a component of
/// a heterogeneous job, else its id.
pub fn address(job: &Json) -> Result<String, Error> {
    let known = |field: &str| num(job.get(field)).filter(|&n| n != 0);
    let id = job.get("job_id").repr();
    if let Some(array) = known("array_job_id") {
        return match num(job.get("array_task_id")) {
            Some(task) => Ok(format!("{array}_{task}")),
            None => Err(Error::NotOneJob(format!(
                "job {id} is the tasks of array {array} not started yet, not one job"
            ))),
        };
    }
    Ok(known("het_job_id").map_or(id, |het| {
        format!("{het}+{}", known("het_job_offset").unwrap_or(0))
    }))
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

/// Writes the `AdminComment` of the job of a record.
pub fn comment(slurm: &Slurm, job: &Json, text: &str) -> Result<String, Error> {
    let (id, comment) = (
        format!("JobId={}", address(job)?),
        format!("AdminComment={text}"),
    );
    slurm.run(&["scontrol", "update", &id, &comment])
}

/// Cancels the jobs of the records, and no other.
pub fn cancel(slurm: &Slurm, jobs: &[Json]) -> Result<String, Error> {
    let mut command = vec!["scancel".to_owned()];
    for job in jobs {
        command.push(address(job)?);
    }
    slurm.run(&command)
}
