//! The filesystem rule's enforcer: who holds a network or parallel filesystem while its clients are
//! slow is ended, after so many minutes in a row.
//!
//! Prometheus judges who holds one, the largest source on it by its share of the load. A job is
//! marked and cancelled ([`crate::ladder`]); of a person's logins on this host the one process that
//! did the most there. The kernel counts no stat or readdir by process, so a process that only
//! walks a tree weighs by the reads it does: an estimate, said as one. By its mode each kind acts,
//! only says what it would do, or does nothing.

mod host;

use std::cmp::Ordering;

use ct_prom::Prometheus;
use ct_prom::api::{At, Error, value};
use ct_site::enforcement::Mode;
use ct_slurm::Slurm;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::truncate;

use crate::ladder::{self, Target};

pub use host::Host;

const RULE: &str = "fs-heavy";
/// How long the record of an end, or of one it would make, is kept: a source acted on is not acted
/// on again while Prometheus' mean still has it.
const KEPT: f64 = 6.0 * 3600.0;

/// By what a login holds a filesystem.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Measure {
    /// What it reads and writes.
    Bytes,
    /// How often it asks.
    Metadata,
}

impl Measure {
    pub fn name(self) -> &'static str {
        match self {
            Measure::Bytes => "bytes",
            Measure::Metadata => "meta",
        }
    }
}

/// A login process that did the most on a filesystem.
#[derive(Debug, Clone)]
pub struct Process {
    /// The process itself, which its number alone does not name for long.
    pub key: String,
    pub pid: i64,
    pub comm: String,
}

/// The people and login processes of this host.
pub trait Logins {
    /// A person's number, None for one this host does not know.
    fn uid(&self, user: &str) -> Option<i64>;
    /// Their login process with a file on a filesystem that does the most there now.
    fn busiest(&mut self, uid: i64, mount: &str, measure: Measure) -> Option<Process>;
    /// Ends it; whether it is gone, or why it could not be asked to go.
    fn end(&mut self, key: &str, uid: i64) -> Result<bool, String>;
}

/// The rule as a site has it.
#[derive(Debug, Clone, Copy)]
pub struct Rule {
    pub minutes: i64,
    pub jobs: Mode,
    pub logins: Mode,
}

/// A source that holds a filesystem.
#[derive(Debug, Clone)]
struct Holder {
    source: String,
    job_id: String,
    host: String,
    user: String,
    mount: String,
    share: f64,
}

impl Holder {
    fn of(sample: &Json) -> Self {
        let label = |key: &str| sample.dig(&["metric", key]).text().to_owned();
        Holder {
            source: label("source"),
            job_id: label("job_id"),
            host: label("host"),
            user: label("user"),
            mount: label("mountpoint"),
            share: value(sample).unwrap_or(0.0),
        }
    }

    fn is_job(&self) -> bool {
        self.source == "job"
    }

    /// Its name in the state: a job by its number, a person's logins by host and person.
    fn key(&self) -> String {
        if self.is_job() {
            format!("job {}", self.job_id)
        } else {
            format!("login {} {} {}", self.host, self.user, self.mount)
        }
    }

    fn order(&self, other: &Self) -> Ordering {
        let largest = || other.share.total_cmp(&self.share);
        self.mount
            .cmp(&other.mount)
            .then_with(largest)
            .then_with(|| self.key().cmp(&other.key()))
    }

    fn percent(&self) -> String {
        format!("{:.0}%", self.share * 100.0)
    }
}

/// The sources Prometheus judged to hold a filesystem in each of the last minutes.
fn holders(prometheus: &Prometheus, minutes: i64) -> Result<Vec<Holder>, Error> {
    let expression = format!(
        "source_mount:fs_share:heavy and \
         count_over_time(source_mount:fs_share:heavy[{minutes}m:1m]) >= {minutes}"
    );
    let samples = prometheus.query(&expression, At::Now)?;
    let mut found: Vec<Holder> = samples.iter().map(Holder::of).collect();
    found.sort_by(Holder::order);
    Ok(found)
}

/// By which of its shares a login holds the filesystem: the larger now, bytes where Prometheus has
/// neither.
fn measure_of(prometheus: &Prometheus, holder: &Holder) -> Result<Measure, Error> {
    let expression = format!(
        "source_mount_measure:fs_share:ratio5m{{source=\"login\", host=\"{}\", user=\"{}\", \
         mountpoint=\"{}\"}}",
        holder.host, holder.user, holder.mount
    );
    let samples = prometheus.query(&expression, At::Now)?;
    let of = |measure: Measure| {
        let mut mine = samples.iter().rev();
        let mine = mine.find(|sample| sample.dig(&["metric", "measure"]).text() == measure.name());
        mine.and_then(value).unwrap_or(0.0)
    };
    Ok(if of(Measure::Metadata) > of(Measure::Bytes) {
        Measure::Metadata
    } else {
        Measure::Bytes
    })
}

/// The records of a state that are still kept.
fn kept(state: &Map, key: &str, now: f64) -> Map {
    let mut kept = state
        .get(key)
        .and_then(Json::as_map)
        .cloned()
        .unwrap_or_default();
    kept.retain(|_, record| {
        let at = record.get("t").as_float().unwrap_or(0.0);
        matches!(record, Json::Map(_)) && now - at < KEPT
    });
    kept
}

/// What a run did: lines for the journal, and what failed.
#[derive(Debug, Clone, Default)]
pub struct Done {
    pub lines: Vec<String>,
    pub failures: Vec<String>,
}

/// What of a source is to be ended.
enum End<'a> {
    Job(&'a Holder),
    Login(Process, i64),
}

/// One run of the rule.
pub struct Run<'a, L> {
    pub rule: Rule,
    pub prometheus: &'a Prometheus,
    pub slurm: &'a Slurm,
    pub logins: &'a mut L,
    /// This host's name among Prometheus' series: a login is ended only there.
    pub here: &'a str,
    /// End and record nothing.
    pub preview: bool,
    pub now: f64,
}

impl<L: Logins> Run<'_, L> {
    /// Acts on every source held long enough, whatever failed before it; the state's own records
    /// of what was done, and of what would be, are brought up to date.
    pub fn act(&mut self, state: &mut Map) -> Result<Done, Error> {
        let (mut done, mut would) = (
            kept(state, "done", self.now),
            kept(state, "would", self.now),
        );
        let mut out = Done::default();
        for holder in holders(self.prometheus, self.rule.minutes)? {
            let key = holder.key();
            let mode = if holder.is_job() {
                self.rule.jobs
            } else {
                self.rule.logins
            };
            if done.contains_key(&key) || mode == Mode::Off {
                continue;
            }
            let Some((end, what)) = self.meant(&holder, &mut out)? else {
                continue;
            };
            let why = format!(
                "{RULE}: {} of {} while it was slow, {} minutes",
                holder.percent(),
                holder.mount,
                self.rule.minutes
            );
            let record = || {
                object([
                    ("t", truncate(self.now).into()),
                    ("what", what.as_str().into()),
                    ("why", why.as_str().into()),
                ])
            };
            if self.preview || mode != Mode::Enforce {
                if !would.contains_key(&key) {
                    out.lines.push(format!("would end {what} ({why})"));
                    if !self.preview {
                        would.insert(key, record());
                    }
                }
                continue;
            }
            let record = record();
            if self.end(&end, &what, &mut out.failures) {
                done.insert(key, record);
                out.lines.push(format!("ended {what} ({why})"));
            }
        }
        if !self.preview {
            state.insert("done", Json::Map(done));
            state.insert("would", Json::Map(would));
        }
        Ok(out)
    }

    /// What of a source is ended, and what it is called; None for nothing, said where a person
    /// would ask why.
    fn meant<'h>(
        &mut self,
        holder: &'h Holder,
        out: &mut Done,
    ) -> Result<Option<(End<'h>, String)>, Error> {
        let Holder {
            user, host, mount, ..
        } = holder;
        if holder.is_job() {
            let what = format!("job {} of {user}", holder.job_id);
            return Ok(Some((End::Job(holder), what)));
        }
        let mut left = |why: &str| {
            let share = holder.percent();
            out.lines.push(format!(
                "{user}'s logins on {host} hold {mount} ({share}): {why}"
            ));
            Ok(None)
        };
        if self.here.is_empty() || host != self.here {
            return left("not ended, they are on another host");
        }
        let Some(uid) = self.logins.uid(user) else {
            return Ok(None);
        };
        let measure = measure_of(self.prometheus, holder)?;
        let Some(process) = self.logins.busiest(uid, mount, measure) else {
            return left("no process of theirs there did any I/O in the sample");
        };
        let what = format!(
            "process {} ({}) of {user} on {host}",
            process.pid, process.comm
        );
        Ok(Some((End::Login(process, uid), what)))
    }

    fn end(&mut self, end: &End<'_>, what: &str, failures: &mut Vec<String>) -> bool {
        match end {
            End::Job(holder) => {
                let target = Target {
                    id: &holder.job_id,
                    label: None,
                    user: Some(&holder.user),
                };
                ladder::cancel(self.slurm, target, RULE, failures)
            }
            End::Login(process, uid) => match self.logins.end(&process.key, *uid) {
                Ok(true) => true,
                Ok(false) => {
                    failures.push(format!("ending {what}: still there after SIGKILL"));
                    false
                }
                Err(why) => {
                    failures.push(format!("ending {what}: {why}"));
                    false
                }
            },
        }
    }
}
