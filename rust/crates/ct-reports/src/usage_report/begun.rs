//! What a run began to cancel and has not told yet: in its state before the cancel, and out of it
//! right before its own person's message is tried. A run that is killed in between leaves it to the
//! next, which asks whether it went and tells then; nobody is told twice, and everybody a run did
//! not come to is told by the next.

use std::collections::BTreeSet;

use ct_slurm::acting;
use ct_slurm::jobs::{accounting_label, label};
use ct_slurm::read::{Kind, num};
use ct_slurm::states::{JobState, rule_cancel_comment};
use ct_sys::time;
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::{float, truncate};

use super::kept::Kept;
use super::{Reports, journal};

/// How many days a cancel nobody can tell the outcome of is asked about.
pub(super) const DAYS: f64 = 2.0;
const DAY: f64 = 86400.0;

/// A cancel about to be asked for, and what its owner is to be told of it.
pub(super) struct Begun<'a> {
    pub user: &'a str,
    pub rule: &'a str,
    /// What an hour's record calls it.
    pub label: &'a str,
    pub said: String,
    /// Its key among the notices, for a run that keeps a record of them.
    pub key: Option<String>,
    /// Whether its person is told, or the administrators' record alone, for a run that tells some.
    pub is_told: Option<bool>,
    /// A login process: no record but its own run's says who ended it.
    pub is_process: bool,
}

impl Begun<'_> {
    pub(super) fn record(self, now: f64) -> Json {
        let mut record = Map::from_iter([
            ("t", Json::from(truncate(now))),
            ("user", self.user.into()),
            ("rule", self.rule.into()),
            ("label", self.label.into()),
            ("said", self.said.into()),
        ]);
        if let Some(key) = self.key {
            record.insert("key", key.into());
        }
        if let Some(is_told) = self.is_told {
            record.insert("told", is_told.into());
        }
        if self.is_process {
            record.insert("process", true.into());
        }
        Json::Map(record)
    }
}

/// Notes of a cancel begun that it went.
pub(super) fn went(begun: &mut Map, key: &str) {
    if let Some(Json::Map(record)) = begun.get_mut(key) {
        record.insert("went", true.into());
    }
}

/// Takes out those that went and that nobody is to be told of, all but these.
pub(super) fn told_but(begun: &mut Map, left: &BTreeSet<&str>) {
    begun.retain(|key, record| !record.get("went").truthy() || left.contains(key));
}

/// Takes out what one person is told of now; whether any was there, for the state to be saved. Again
/// after the message, for a person who could not be looked up: that is not tried again.
pub(super) fn telling<'k>(begun: &mut Map, keys: impl IntoIterator<Item = &'k str>) -> bool {
    let mut any = false;
    for key in keys {
        any |= begun.remove(key).is_some();
    }
    any
}

/// What a state has of cancels begun, without a damaged record: one that lacks a text, those of
/// `more` too.
pub(super) fn of(kept: &Kept, more: &[&str]) -> Map {
    let mut begun = kept.map("begun");
    begun.retain(|_, record| {
        let text = |key: &&str| record.get(key).as_str().is_some();
        matches!(
            record.get("t"),
            Json::Int(_) | Json::Float(_) | Json::Bool(_)
        ) && ["user", "rule", "label", "said"]
            .iter()
            .chain(more)
            .all(text)
    });
    begun
}

/// A cancel of an earlier run, as the state's own list of those has it.
pub(super) fn as_cancelled(record: &Json) -> Map {
    let at = record.get("t").as_float().unwrap_or(0.0);
    Map::from_iter([
        ("t", Json::from(truncate(at))),
        ("user", record.get("user").clone()),
        ("label", record.get("label").clone()),
    ])
}

impl Reports<'_> {
    /// Whether a rule cancelled a job, whose mark it carries then: by Slurm's own record, or its
    /// accounting's once Slurm forgot it; with a start, that run of it alone. The job goes by its
    /// number or by what every series calls it. Tasks not started are named by their list, which a
    /// cancel empties: any the mark stands on is them.
    pub(super) fn went(
        &self,
        name: &str,
        rule: &str,
        start: Option<f64>,
    ) -> Result<bool, ct_slurm::Error> {
        let (mark, tasks) = (rule_cancel_comment(rule), name.contains('['));
        let by_the_rule = |own: String, id: &Json, state: &Json, at: &Json, comment: &Json| {
            (tasks || own == name || id.repr() == name)
                && JobState::of(state).has("CANCELLED")
                && comment.text() == mark
                && start.is_none_or(|start| num(at).map(float) == Some(start))
        };
        let jobs = acting::records(self.slurm, name)?;
        let is_known = if tasks {
            !jobs.is_empty()
        } else {
            acting::named(name, &jobs).is_some()
        };
        if is_known {
            return Ok(jobs.iter().any(|job| {
                let get = |key: &str| job.get(key);
                let (state, at) = (get("job_state"), get("start_time"));
                by_the_rule(label(job), get("job_id"), state, at, get("admin_comment"))
            }));
        }
        // sacct reads no list of tasks either.
        let asked = if tasks {
            name.split('_').next().unwrap_or(name)
        } else {
            name
        };
        let kept = self.slurm.load_some(Kind::Accounting, &[asked])?;
        Ok(kept.records().iter().any(|run| {
            by_the_rule(
                accounting_label(run),
                run.get("job_id"),
                run.dig(&["state", "current"]),
                run.dig(&["time", "start"]),
                run.dig(&["comment", "administrator"]),
            )
        }))
    }

    /// What an earlier run began and did not come to tell that did go, in the order of its keys.
    /// What Slurm does not answer for stays for some days, and what went until its person is told.
    pub(super) fn left_over(
        &self,
        begun: &mut Map,
        now: f64,
        failures: &mut Vec<String>,
    ) -> Vec<(String, Json)> {
        let mut records: Vec<(String, Json)> = begun
            .iter()
            .map(|(key, record)| (key.to_string(), record.clone()))
            .collect();
        records.sort_by(|a, b| a.0.cmp(&b.0));
        let mut out = Vec::new();
        for (key, record) in records {
            let text = |key: &str| record.get(key).text();
            let at = record.get("t").as_float().unwrap_or(0.0);
            let when = time::minute(time::local(truncate(at)));
            let what = format!(
                "{} of {} ({}) at {when}",
                text("label"),
                text("user"),
                text("rule")
            );
            let is_process = record.get("process").truthy();
            let gone = if record.get("went").truthy() {
                Ok(true)
            } else if is_process {
                Ok(false)
            } else {
                self.went(&key, text("rule"), None)
            };
            let gone = match gone {
                Ok(gone) => gone,
                Err(why) => {
                    let label = text("label");
                    failures.push(format!("asking whether {label} was cancelled: {why}"));
                    if now - at < DAYS * DAY {
                        continue;
                    }
                    false
                }
            };
            if gone {
                went(begun, &key);
                journal(&format!("cancelled {what}: told now"));
                out.push((key, record));
                continue;
            }
            begun.remove(&key);
            if is_process {
                journal(&format!(
                    "nobody can tell whether the rule ended {what}: its run was killed"
                ));
            }
        }
        out
    }
}
