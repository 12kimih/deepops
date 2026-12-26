//! The jobs that leave their GPUs idle: found every hour, cancelled in the run that finds one idle
//! so many hours, and told once afterwards.
//!
//! What is cancelled is what was judged: the same run of the job, computing, on the GPUs found
//! idle. A cancel is in the state before it is asked for and out of it before its message is tried,
//! so a run that is killed leaves it to the next, and nobody is told twice.

use std::collections::BTreeMap;

use ct_notify::cards;
use ct_notify::slack::Slack;
use ct_notify::slack::text::escape;
use ct_prom::Prometheus;
use ct_site::enforcement::Mode;
use ct_slurm::acting::{self, On};
use ct_slurm::read::{Kind, num};
use ct_slurm::states::{JobState, rule_cancelled};
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_term::measure::span;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Map, object};
use ct_text::number::{float, general, truncate};
use ct_usage::idle::{self, Found, Gpu, Job, Measured, judge};
use indexmap::IndexMap;

use super::kept::Kept;
use super::{Reports, Seen, journal, label, went_on};
use crate::ladder::{self, Clock, Memory, Outcome, Target};

const RULE: &str = "gpu-idle";
/// What a cancel begun is remembered by: when, and what of the job its message and the hour's
/// record name.
const BEGUN: [&str; 10] = [
    "t",
    "id",
    "label",
    "user",
    "run",
    "runtime",
    "gpus",
    "idle_on",
    "util_peak",
    "since",
];
/// How many days a cancel nobody could tell the outcome of is asked about.
const BEGUN_DAYS: f64 = 2.0;
const DAY: f64 = 86400.0;
const HOUR: f64 = 3600.0;

/// A job that was cancelled, as its person and the hour's record are told of it.
#[derive(Debug, Clone, Default)]
pub(super) struct Gone {
    pub id: String,
    pub label: String,
    pub user: String,
    pub runtime: f64,
    pub gpus: Vec<Gpu>,
    pub idle_on: Vec<Gpu>,
    pub highest: Option<f64>,
    /// When its GPUs turned idle, by the rule's clock.
    pub since: f64,
}

/// Whether a record of the state is of a cancel begun.
pub(super) fn is_begun(record: &Json) -> bool {
    let keys = record.as_map().map_or(0, Map::len);
    keys == BEGUN.len() && BEGUN.iter().all(|key| record.find(key).is_some())
}

fn listed(gpus: &[Gpu]) -> Json {
    let each = gpus
        .iter()
        .map(|gpu| Json::List(vec![gpu.host.as_str().into(), gpu.index.into()]));
    Json::List(each.collect())
}

fn read_gpus(list: &Json) -> Vec<Gpu> {
    let each = list.items().iter().filter_map(|pair| {
        let [host, index] = pair.items() else {
            return None;
        };
        Some(Gpu {
            host: host.text().to_owned(),
            index: index.as_int()?,
        })
    });
    each.collect()
}

impl Gone {
    fn of(seen: &Seen, since: f64) -> Self {
        let (job, found) = (&seen.job, &seen.found);
        Gone {
            id: job.id.clone(),
            label: job.label.clone(),
            user: job.user.clone(),
            runtime: job.runtime,
            gpus: job.gpus.clone(),
            idle_on: found.idle_on.clone(),
            highest: found.highest,
            since,
        }
    }

    fn begun(&self, seen: &Seen, now: f64) -> Json {
        let start = seen.job.start.map_or(now.into(), Json::from);
        object([
            ("t", truncate(now).into()),
            ("id", self.id.as_str().into()),
            ("label", self.label.as_str().into()),
            ("user", self.user.as_str().into()),
            ("run", Json::List(vec![start, seen.job.resumed.into()])),
            ("runtime", self.runtime.into()),
            ("gpus", listed(&self.gpus)),
            ("idle_on", listed(&self.idle_on)),
            ("util_peak", self.highest.map_or(Json::Null, Json::from)),
            ("since", self.since.into()),
        ])
    }

    /// What was cancelled at the time of a record, its clock as it stood then.
    fn earlier(record: &Json, now: f64) -> Self {
        let text = |key: &str| record.get(key).text().to_owned();
        let number = |key: &str| record.get(key).as_float();
        let then = number("t").unwrap_or(now);
        Gone {
            id: text("id"),
            label: text("label"),
            user: text("user"),
            runtime: number("runtime").unwrap_or(0.0),
            gpus: read_gpus(record.get("gpus")),
            idle_on: read_gpus(record.get("idle_on")),
            highest: number("util_peak"),
            since: number("since").unwrap_or(now) + now - then,
        }
    }

    /// How many of its GPUs were idle, which and how long, for the journal.
    fn idle(&self, now: f64) -> String {
        let since = span(truncate((now - self.since).max(0.0)), Language::Korean);
        format!(
            "{} of its {} GPUs ({}) idle {since}",
            self.idle_on.len(),
            self.gpus.len(),
            places(&self.idle_on)
        )
    }
}

/// GPUs by host: "node1 GPU 0, 1; node2 GPU 3".
fn places(gpus: &[Gpu]) -> String {
    let mut hosts: IndexMap<&str, Vec<String>> = IndexMap::new();
    for gpu in gpus {
        let on = hosts.entry(&gpu.host).or_default();
        on.push(gpu.index.to_string());
    }
    let each = hosts
        .iter()
        .map(|(host, indexes)| format!("{} GPU {}", escape(host), indexes.join(", ")));
    each.collect::<Vec<_>>().join("; ")
}

/// What a person is told of by the jobs they own.
pub(super) trait Owned {
    fn user(&self) -> &str;
    fn label(&self) -> &str;
    fn gpus(&self) -> &[Gpu];
}

impl Owned for Gone {
    fn user(&self) -> &str {
        &self.user
    }

    fn label(&self) -> &str {
        &self.label
    }

    fn gpus(&self) -> &[Gpu] {
        &self.gpus
    }
}

impl Owned for Seen {
    fn user(&self) -> &str {
        &self.job.user
    }

    fn label(&self) -> &str {
        &self.job.label
    }

    fn gpus(&self) -> &[Gpu] {
        &self.job.gpus
    }
}

/// Jobs by the person they are of, each person's with the most GPUs first.
pub(super) fn by_owner<'j, J: Owned>(
    jobs: impl IntoIterator<Item = &'j J>,
) -> BTreeMap<&'j str, Vec<&'j J>> {
    let mut owners: BTreeMap<&str, Vec<&J>> = BTreeMap::new();
    for job in jobs {
        owners.entry(job.user()).or_default().push(job);
    }
    for own in owners.values_mut() {
        own.sort_by(|a, b| {
            let most = b.gpus().len().cmp(&a.gpus().len());
            most.then_with(|| a.label().cmp(b.label()))
        });
    }
    owners
}

/// Whether Slurm's record of a job is still the run that was judged, computing, on the GPUs found
/// idle. What it is now nobody measured: the next run judges it.
fn is_as_judged(seen: &Seen, record: &Json) -> bool {
    let (now, _) = idle::jobs(std::slice::from_ref(record), 0.0);
    let job = &seen.job;
    let is_same = now.iter().any(|now| {
        now.running
            && now.start.is_some()
            && now.start == job.start
            && now.resumed == job.resumed
            && seen.found.idle_on.iter().all(|gpu| now.gpus.contains(gpu))
    });
    if !is_same {
        journal(&format!(
            "left {} of {} alone ({RULE}): it is not the run or the GPUs judged",
            job.label, job.user
        ));
    }
    is_same
}

impl Reports<'_> {
    /// Judges the jobs that hold an allocation; each with when it turned idle where it is.
    pub(super) fn judged(
        &self,
        jobs: Vec<Job>,
        clocks: &mut Map,
        now: f64,
    ) -> Result<Vec<Seen>, Failure> {
        let (rule, prometheus) = (self.config.idle_rule(), self.prometheus());
        let measured = Measured::collect(&prometheus, rule.window)?;
        let seen = jobs.into_iter().map(|job| {
            let found = judge(&job, &measured, rule, self.site);
            Seen {
                job,
                found,
                since: now,
            }
        });
        let mut seen: Vec<Seen> = seen.collect();
        self.clocked(&mut seen, clocks, &prometheus, now)?;
        Ok(seen)
    }

    /// Sets when each job that leaves its GPUs idle began to. One that uses them in one run keeps
    /// its record for a window, so one missed scrape does not begin its clock again; one no run
    /// has seen for a window begins afresh, since nobody knows whether it was busy meanwhile.
    fn clocked(
        &self,
        seen: &mut [Seen],
        clocks: &mut Map,
        prometheus: &Prometheus,
        now: f64,
    ) -> Result<(), Failure> {
        let rule = self.config.idle_rule();
        let window = float(rule.window);
        let idle: Vec<(&Job, &Found)> = seen
            .iter()
            .filter(|seen| seen.found.idle)
            .map(|seen| (&seen.job, &seen.found))
            .collect();
        let last = |job: &Job| {
            let record = clocks.get(&job.id).unwrap_or(&Json::Null);
            record.get("seen").as_float().unwrap_or(0.0)
        };
        // While every one has its clock already, nothing more is asked.
        let is_new = idle.iter().any(|(job, _)| now - last(job) > window);
        let reach = if is_new {
            idle::reach(self.config.idle_hours)
        } else {
            rule.window
        };
        let held = idle::idle_for(&idle, prometheus, rule, reach)?;
        let held = held.into_iter().map(|(id, seconds)| (id, float(seconds)));
        let memory = Memory {
            forget: window,
            stale: window,
        };
        ladder::track(&held.collect(), clocks, now, memory, Clock::Unbroken);
        for one in seen.iter_mut().filter(|seen| seen.found.idle) {
            let record = clocks.get(&one.job.id).unwrap_or(&Json::Null);
            one.since = record.get("since").as_float().unwrap_or(now);
        }
        Ok(())
    }

    /// Whether a job is due its cancel this run.
    pub(super) fn is_due(&self, seen: &Seen, now: f64) -> bool {
        let after = self.config.idle_hours * HOUR;
        seen.found.idle
            && self.config.idle_cancel != Mode::Off
            && ladder::is_due(seen.since, now, after)
    }

    /// Whether the rule cancelled the run of a job that a record of a cancel begun names, whose
    /// mark it carries then: by Slurm's own record, or its accounting's once Slurm forgot it.
    fn went(&self, begun: &Json) -> Result<bool, ct_slurm::Error> {
        let id = begun.get("id").text();
        let start = begun.get("run").items().first().and_then(Json::as_float);
        let by_the_rule = |state: &Json, at: &Json, comment: &Json| {
            JobState::of(state).has("CANCELLED")
                && num(at).map(float) == start
                && rule_cancelled(comment.text())
        };
        let jobs = acting::records(self.slurm, id)?;
        if let Some(job) = acting::with_id(id, &jobs) {
            let get = |key: &str| job.get(key);
            let (state, at) = (get("job_state"), get("start_time"));
            return Ok(by_the_rule(state, at, get("admin_comment")));
        }
        let kept = self.slurm.load_some(Kind::Accounting, &[id])?;
        let mut own = kept
            .records()
            .iter()
            .filter(|run| run.get("job_id").repr() == id);
        Ok(own.any(|run| {
            by_the_rule(
                run.dig(&["state", "current"]),
                run.dig(&["time", "start"]),
                run.dig(&["comment", "administrator"]),
            )
        }))
    }

    /// The jobs an earlier run cancelled and did not come to tell of. One that was not cancelled
    /// leaves the record; one Slurm does not answer for stays for some days.
    fn unfinished(&self, cancels: &mut Map, now: f64, failures: &mut Vec<String>) -> Vec<Gone> {
        let mut begun: Vec<(String, Json)> = cancels
            .iter()
            .map(|(key, record)| (key.to_string(), record.clone()))
            .collect();
        begun.sort_by(|a, b| a.0.cmp(&b.0));
        let mut out = Vec::new();
        for (key, record) in begun {
            let at = record.get("t").as_float().unwrap_or(0.0);
            let gone = Gone::earlier(&record, now);
            match self.went(&record) {
                Ok(true) => {
                    let when = time::minute(time::local(truncate(at)));
                    journal(&format!(
                        "cancelled {} of {} ({RULE}) at {when}: told now",
                        gone.label, gone.user
                    ));
                    out.push(gone);
                    continue;
                }
                Ok(false) => {}
                Err(why) => {
                    let label = &gone.label;
                    failures.push(format!("asking whether {label} was cancelled: {why}"));
                    if now - at < BEGUN_DAYS * DAY {
                        continue;
                    }
                }
            }
            cancels.remove(&key);
        }
        out
    }

    /// Cancels the jobs idle so long, then tells each owner by one message of all of theirs. The
    /// cancels come first: a Slack that hangs keeps no run from them. On report the journal says
    /// once per job what it would have cancelled, and nobody is told. What fails for one stops
    /// none of the others.
    pub(super) fn act(
        &self,
        seen: &[Seen],
        slack: &mut Slack,
        kept: &mut Kept,
        now: f64,
        failures: &mut Vec<String>,
    ) -> Result<Vec<Gone>, Failure> {
        let mut cancels = kept.take("idle_cancels");
        let mut gone = self.unfinished(&mut cancels, now, failures);
        kept.put("idle_cancels", cancels);
        for one in seen.iter().filter(|seen| self.is_due(seen, now)) {
            let this = Gone::of(one, one.since);
            if self.config.idle_cancel != Mode::Enforce {
                would_cancel(&this, kept, now);
                continue;
            }
            edit(kept, "idle_cancels", |cancels| {
                cancels.insert(this.id.as_str(), this.begun(one, now));
            });
            kept.save()?;
            let same = |record: &Json| is_as_judged(one, record);
            let target = Target {
                id: &this.id,
                label: Some(&this.label),
                user: Some(&this.user),
                same: Some(&same),
                on: On::Running,
            };
            match ladder::cancel(self.slurm, target, RULE, failures) {
                Outcome::Cancelled => {
                    journal(&format!(
                        "cancelled {} of {} ({RULE}): {}",
                        this.label,
                        this.user,
                        this.idle(now)
                    ));
                    gone.push(this);
                }
                Outcome::Left => edit(kept, "idle_cancels", |cancels| {
                    cancels.remove(&this.id);
                }),
                Outcome::Unknown => {}
            }
        }
        edit(kept, "idle_cancels", |cancels| {
            for one in &gone {
                cancels.remove(&one.id);
            }
        });
        kept.save()?;
        if self.config.sends_notices() {
            let mut users = kept.take("users");
            for (user, jobs) in by_owner(&gone) {
                let told = self.tell(slack, &mut users, user, &jobs, now);
                went_on(told, failures, |why| {
                    format!("telling {user} of the cancel: {why}")
                })?;
            }
            kept.put("users", users);
        }
        Ok(gone)
    }

    fn tell(
        &self,
        slack: &mut Slack,
        users: &mut Map,
        user: &str,
        jobs: &[&Gone],
        now: f64,
    ) -> Result<(), Failure> {
        let text = self.idle_text(jobs, now)?;
        let events: Vec<(String, String)> = jobs
            .iter()
            .map(|job| (RULE.to_owned(), job.id.clone()))
            .collect();
        self.dm(
            slack,
            users,
            user,
            "idle-cancelled",
            &[(RULE, &text)],
            &events,
        )
    }

    /// The message after a cancel: how many jobs, each with what was measured of it, then the rule
    /// in figures.
    fn idle_text(&self, jobs: &[&Gone], now: f64) -> Result<String, Failure> {
        let korean = Language::Korean;
        let hours = general(self.config.idle_hours, 6);
        let mut lines = vec![format!("자동 취소된 잡: {}개", jobs.len())];
        for job in jobs {
            let ran = span(truncate(job.runtime), korean);
            let quiet = span(truncate((now - job.since).max(0.0)), korean);
            let (name, gpus) = (escape(&job.label), job.gpus.len());
            lines.push(format!("- `{name}`: GPU {gpus}장, {ran} 실행 후 취소"));
            let idle = job.idle_on.len();
            lines.push(format!("  - GPU 유휴: {gpus}장 중 {idle}장, {quiet}"));
            lines.push(format!("  - 대상: {}", places(&job.idle_on)));
            if let Some(highest) = job.highest {
                let highest = general(highest, 6);
                lines.push(format!("  - 최근 {hours}시간 최대 사용률: {highest}%"));
            }
        }
        let rule = idle::words(self.config.idle_hours, self.config.threshold, korean);
        let criteria = format!("- GPU 유휴: {rule}\n- 자동 취소: GPU 유휴 {hours}시간");
        let criteria = cards::sub("기준", &criteria).map_err(label)?;
        Ok(format!("{}\n\n{criteria}", lines.join("\n")))
    }
}

/// Says once, on report, what the rule would have cancelled.
fn would_cancel(job: &Gone, kept: &mut Kept, now: f64) {
    edit(kept, "idle", |clocks| {
        let Some(Json::Map(record)) = clocks.get_mut(&job.id) else {
            return;
        };
        if record.get("reported").is_some_and(Json::truthy) {
            return;
        }
        record.insert("reported", truncate(now).into());
        journal(&format!(
            "would have cancelled {} of {} ({RULE}, report): {}",
            job.label,
            job.user,
            job.idle(now)
        ));
    });
}

/// Changes a map of the state in place.
fn edit(kept: &mut Kept, key: &str, change: impl FnOnce(&mut Map)) {
    let mut map = kept.take(key);
    change(&mut map);
    kept.put(key, map);
}
