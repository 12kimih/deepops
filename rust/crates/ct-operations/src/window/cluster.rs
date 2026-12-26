//! What a window asks of Slurm: its jobs read and cancelled, and the reservation that keeps the
//! cluster closed moved and removed.

use std::collections::HashSet;
use std::time::Duration;

use ct_slurm::acting::On;
use ct_slurm::states::rule_cancel_comment;
use ct_slurm::{Kind, acting};
use ct_sys::exits::Failure;
use ct_sys::proc::Done;
use ct_sys::signals;
use ct_text::text::{lines, strip, words};

use super::host;
use super::jobs::{Job, Need, by_owner, covered, in_order};
use super::moment::Moment;
use super::run::{Leave, Run};
use super::state::Key;
use super::stop::Stop;

/// The rule the `AdminComment` of a cancelled job names: Slurm's end mail then stays out of it.
const RULE: &str = "maintenance-window";
/// Between two looks at jobs that are ending.
const POLL: Duration = Duration::from_secs(5);
/// The most ids a line lists.
const LISTED: usize = 10;

/// The window's reservation, as Slurm says it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Reservation {
    None,
    /// Its start and end, to the minute.
    There {
        start: String,
        end: String,
    },
    /// Slurm does not say. Read as none, a silent Slurm had the cluster said open behind a
    /// reservation that stood.
    Unknown,
}

/// Why a command failed, by what it said, or by its status.
fn why(done: &Done) -> String {
    if done.stderr.is_empty() {
        format!("exit {}", done.status)
    } else {
        done.stderr.clone()
    }
}

impl Run<'_> {
    /// Every job; None when Slurm gives no answer.
    pub(super) fn jobs(&self) -> Result<Option<Vec<Job>>, Failure> {
        match self.slurm.load(Kind::Jobs) {
            Ok(reply) => Ok(Some(reply.into_records().map(Job::of).collect())),
            Err(error) => {
                signals::check()?;
                self.log(&format!("slurm: {error}"))?;
                Ok(None)
            }
        }
    }

    /// Cancels the jobs a need covers, and waits for them to be gone.
    pub(super) fn cancel_jobs(&mut self, need: &Need) -> Result<(), Stop> {
        if need.is_none() {
            return Ok(());
        }
        let Some(jobs) = self.jobs()? else {
            return Ok(self.note("Slurm did not answer: no job was cancelled")?);
        };
        let targets = covered(&jobs, need);
        let ids = in_order(targets.iter().map(|job| job.id.clone()));
        if ids.is_empty() {
            return Ok(());
        }
        let what = format!("{} jobs{}", ids.len(), need.place("working under"));
        if !self.config.acts() {
            let (mode, ids) = (self.config.mode, ids.join(", "));
            let note = format!("on {mode}: {what} would be cancelled ({ids}); none was");
            return Ok(self.note(&note)?);
        }
        let leave = self.take(&format!("cancel {what}"), Some("scontrol"))?;
        self.step(&format!("cancel {what}"))?;
        // Each marked first, as every cancel of the cluster's: the person's message after is the
        // one notice of it. A mark that fails is said; the cancel goes on.
        for job in &targets {
            if let Err(why) = mark(job, &leave) {
                let id = &job.id;
                self.note(&format!("marking job {id} before its cancel failed: {why}"))?;
            }
            signals::check()?;
        }
        // The marks may have taken a while.
        let leave = self.take(&format!("cancel {what}"), Some("scancel"))?;
        let addresses = targets
            .iter()
            .map(|job| acting::address(&job.record, On::Running));
        let addresses: Result<Vec<String>, _> = addresses.collect();
        let addresses = addresses.map_err(Failure::from)?;
        let mut argv = vec!["scancel"];
        argv.extend(addresses.iter().map(String::as_str));
        let done = host::taking(&leave, &argv);
        signals::check()?;
        if done.status != 0 {
            let why = why(&done);
            let last = lines(&why).last().copied().unwrap_or_default().to_owned();
            self.note(&format!(
                "scancel failed ({last}): the jobs still running are waited for"
            ))?;
        }
        self.wait_for(&ids)?;
        let owners = by_owner(targets.into_iter());
        Ok(self.tell_cancelled(&owners)?)
    }

    fn wait_for(&mut self, ids: &[String]) -> Result<(), Failure> {
        let until = Moment::now().plus(self.config.job_wait);
        let ids: HashSet<&str> = ids.iter().map(String::as_str).collect();
        while Moment::now() < until {
            let left = self.jobs()?;
            let going = |job: &Job| job.is_running() && ids.contains(job.id.as_str());
            if left.is_some_and(|left| !left.iter().any(going)) {
                return Ok(());
            }
            signals::sleep(POLL)?;
        }
        self.note("jobs were still ending when the works began")
    }

    /// Why the jobs a need covers are not known to be gone, None when they are: Slurm read now and
    /// listing none of them running. A rehearsal has no jobs.
    pub(super) fn unstopped(&self, need: &Need) -> Result<Option<String>, Failure> {
        if need.is_none() || self.config.rehearsal {
            return Ok(None);
        }
        let Some(jobs) = self.jobs()? else {
            let silent = "Slurm did not answer: whether its jobs still run is not known";
            return Ok(Some(silent.to_owned()));
        };
        let ids = in_order(covered(&jobs, need).into_iter().map(|job| job.id.clone()));
        if ids.is_empty() {
            return Ok(None);
        }
        let listed: Vec<&str> = ids.iter().take(LISTED).map(String::as_str).collect();
        let mut listed = listed.join(", ");
        if let Some(more) = ids.len().checked_sub(LISTED).filter(|&more| more > 0) {
            listed = format!("{listed} and {more} more");
        }
        Ok(Some(format!(
            "{} jobs still run{} ({listed})",
            ids.len(),
            need.place("under")
        )))
    }

    pub(super) fn reservation(&self) -> Reservation {
        if self.config.rehearsal {
            return Reservation::None;
        }
        let name = &self.config.name;
        let done = host::look(&["scontrol", "show", "reservation", name, "--oneliner"]);
        if done.status != 0 {
            let none = done
                .stdout
                .contains(&format!("Reservation {name} not found"));
            return if none {
                Reservation::None
            } else {
                Reservation::Unknown
            };
        }
        let value = |key: &str| {
            let values = words(&done.stdout).into_iter();
            let mut values = values.filter_map(|word| word.split_once('='));
            values.rfind(|(own, _)| *own == key).map(|(_, value)| value)
        };
        if value("ReservationName").is_none_or(str::is_empty) {
            return Reservation::Unknown;
        }
        let minute = |key: &str| {
            let at = value(key).unwrap_or_default();
            at.chars().take("2026-12-09T02:00".len()).collect()
        };
        Reservation::There {
            start: minute("StartTime"),
            end: minute("EndTime"),
        }
    }

    /// Moves the window's end, and the reservation's when there is one; whether it moved: an end
    /// the reservation does not have is none.
    pub(super) fn extend(&mut self, until: Moment) -> Result<bool, Stop> {
        let until = until.minute();
        let leave = self.take(
            &format!("keep the cluster closed until {until}"),
            Some("scontrol"),
        )?;
        if self.reservation() != Reservation::None {
            let name = format!("ReservationName={}", self.config.name);
            let done = host::taking(
                &leave,
                &["scontrol", "update", &name, &format!("EndTime={until}")],
            );
            signals::check()?;
            if done.status != 0 {
                let (name, why) = (&self.config.name, &done.stderr);
                self.note(&format!("the reservation {name} was not extended: {why}"))?;
                return Ok(false);
            }
        }
        self.state.set(Key::End, until);
        self.save()?;
        Ok(true)
    }

    /// The reservation gone, as Slurm says it: nothing else is an open cluster.
    pub(super) fn open(&mut self) -> Result<(), Stop> {
        let name = self.config.name.clone();
        let (mut there, mut why) = (self.reservation(), String::new());
        if matches!(there, Reservation::There { .. }) {
            let done = host::command(&["scontrol", "delete", &format!("ReservationName={name}")]);
            signals::check()?;
            there = if done.status == 0 {
                Reservation::None
            } else {
                self.reservation()
            };
            why = done.stderr;
            if there == Reservation::None {
                self.step("reservation removed")?;
            }
        }
        match there {
            Reservation::None => Ok(()),
            Reservation::Unknown => Err(Stop::Unanswered(format!(
                "Slurm does not say whether the reservation {name} stands"
            ))),
            Reservation::There { .. } => Err(Stop::Hold(format!(
                "the reservation {name} could not be removed: {why}"
            ))),
        }
    }
}

/// Writes into a job that a rule of the cluster's cancelled it.
fn mark(job: &Job, leave: &Leave) -> Result<(), String> {
    let address = acting::address(&job.record, On::Running).map_err(|error| error.to_string())?;
    let (id, comment) = (
        format!("JobId={address}"),
        format!("AdminComment={}", rule_cancel_comment(RULE)),
    );
    let done = host::taking(leave, &["scontrol", "update", &id, &comment]);
    if done.status == 0 {
        Ok(())
    } else {
        Err(strip(&why(&done)).to_owned())
    }
}
