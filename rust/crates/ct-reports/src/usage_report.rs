//! The status reports of a Slurm GPU cluster in Slack, and the rules that act on a schedule: the
//! jobs that leave their GPUs idle, the people who hold a slow disk or filesystem, the jobs an
//! alert names. Each run is one of a timer's: hourly (the default), weekly, monthly, disk, io, fs,
//! ssh, alerts, bill.
//!
//! The status channel is a public record: it names people as text and mentions no one. A person is
//! told by a message of their own, and only of what was done; no message comes before a cancel,
//! and no cancel waits for one. Where the cluster tells nobody, the cancels come all the same and
//! the administrators' record has the notices.

mod alerts;
mod begun;
mod command;
mod config;
mod day;
mod disk;
mod hours;
mod idle;
mod io;
mod kept;
mod logins;
mod period;
mod posts;
mod site;
mod ssh;

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_notify::cards::BadLabel;
use ct_notify::mail;
use ct_notify::notices::{CLEARED, Memory};
use ct_notify::slack::{Error as SlackError, Record, Slack};
use ct_prom::Prometheus;
use ct_prom::textfile::{Series, render};
use ct_site::Site;
use ct_slurm::Slurm;
use ct_slurm::gres::node_gpus;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::{Kind, num};
use ct_slurm::states::NodeState;
use ct_sys::exits::{AT_RISK, Failure, OK};
use ct_sys::files::write_textfile;
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::{float, truncate};
use ct_usage::idle::{Found, Job, Waiting, jobs};
use indexmap::IndexMap;

use self::config::Config;
use self::day::{Hot, Named};
use self::hours::Hours;
use self::kept::Kept;
use crate::usage_bill::Asked as AskedBill;
use crate::{days, usage_bill, words};

const PROGRAM: &str = "slurm-usage-report";
/// Where the role writes the config.
const CONFIG: &str = "/etc/cluster-tools/slurm-usage-report.json";
/// The families of the messages kept, each key its family and a day.
const DAY_KEY: &str = "gpu-day";
const DISK_KEY: &str = "disk-day";
const WEEK_KEY: &str = "gpu-week";
const MONTH_KEY: &str = "gpu-month";
/// How far back the newest of each family is looked for: a monthly one stands for 31 days, and one
/// that was missed for as long again.
const PIN_LOOKBACK: f64 = 70.0 * 86400.0;
/// The most a run spends on Slack: half its unit's time, so one that hangs leaves the run time to
/// write its state.
const SLACK_BUDGET: Duration = Duration::from_secs(600);
/// How long Prometheus may take.
const ANSWER: Duration = Duration::from_secs(30);
/// How long a cancel of another rule, and a heavy disk, are remembered for the hour's record.
const RECENT: f64 = 2.0 * 3600.0;
/// A state is told again once it was gone for so long.
const STANDING: Memory = Memory {
    clear: Some(CLEARED),
    seen: true,
};
/// What a figure is that its source did not give.
const UNKNOWN: &str = "unknown";

/// What a run is asked.
#[derive(Debug, Clone, Default)]
struct Asked {
    dry_run: bool,
    /// A channel or a member a preview goes to.
    to: Option<String>,
    /// The day a storage message is of, not the last that ended.
    day: Option<String>,
    force: bool,
    /// The period of a bill a person saw arrive.
    settle: Option<String>,
}

impl Asked {
    /// Whether nothing is notified, cancelled or recorded.
    fn is_preview(&self) -> bool {
        self.dry_run || self.to.is_some()
    }
}

/// One run, with all it reads by.
struct Reports<'a> {
    config: &'a Config,
    asked: &'a Asked,
    site: &'a Site,
    slurm: &'a Slurm,
    /// The site's `QoS`, the first to be served first.
    /// The site's one order of each kind of thing its lists name.
    order: SiteOrder,
    /// Another host posts the site's messages now; this one still acts on its own jobs.
    stands_by: bool,
}

/// A job that holds an allocation, and what the idle GPU rule finds of it.
struct Seen {
    job: Job,
    found: Found,
    /// When its GPUs turned idle, for one that is.
    since: f64,
}

/// A node that runs no job.
struct OutNode {
    name: String,
    state: &'static str,
    since: Option<i64>,
    by: String,
    reason: String,
}

/// The cluster as an hourly run finds it.
struct State {
    now: f64,
    jobs: Vec<Seen>,
    pending: IndexMap<String, Waiting>,
    /// Every GPU of the nodes.
    gpus: i64,
    out: Vec<OutNode>,
}

/// A line in the run's journal: what a rule did, for the administrators, whoever was told.
fn journal(line: &str) {
    output::say(&format!("usage-report: {line}"));
}

#[expect(clippy::needless_pass_by_value, reason = "map_err gives it so")]
fn label(error: BadLabel) -> Failure {
    Failure::CannotRun(error.to_string())
}

/// A clock of its own day.
fn moment(seconds: f64) -> String {
    time::clock(time::local(truncate(seconds)))
}

/// A local time as a Unix time; None for one no calendar holds.
fn unix(at: jiff::civil::DateTime) -> Option<f64> {
    let at = jiff::tz::TimeZone::system().to_timestamp(at).ok()?;
    Some(float(at.as_second()))
}

/// The day so many before the one of a time.
fn days_before(now: f64, count: usize) -> String {
    let today = time::local(truncate(now)).date();
    let day = (0..count).fold(today, |day, _| days::before(day));
    time::day(day.into())
}

/// What [`Slack::keep`] knew of a message, None for nothing yet.
fn stored(kept: &Json) -> Option<Record> {
    kept.truthy().then(|| Record::read(kept))
}

fn is_stop(failure: &Failure) -> bool {
    matches!(failure, Failure::Stopped { .. } | Failure::Closed)
}

/// What came of a step that stops no other: None and its words among the failures where it failed.
/// Only a stop asked for ends the run.
fn went_on<T>(
    done: Result<T, Failure>,
    failures: &mut Vec<String>,
    words_for: impl FnOnce(&str) -> String,
) -> Result<Option<T>, Failure> {
    match done {
        Ok(done) => Ok(Some(done)),
        Err(stop) if is_stop(&stop) => Err(stop),
        Err(why) => {
            failures.push(words_for(&words::of(&why)));
            Ok(None)
        }
    }
}

/// What Slack gave for a person, None for one it cannot reach: that is no failure, and counted
/// elsewhere.
fn reached<T>(given: Result<T, SlackError>) -> Result<Option<T>, Failure> {
    match given {
        Ok(given) => Ok(Some(given)),
        Err(SlackError::NotDelivered { .. }) => Ok(None),
        Err(why) => Err(why.into()),
    }
}

/// The end of a run in which some steps failed.
fn joined(failures: &[String]) -> Result<(), Failure> {
    if failures.is_empty() {
        return Ok(());
    }
    Err(Failure::NoAnswer(failures.join("; ")))
}

/// Whether a target is a Slack member's ID.
fn is_member(to: &str) -> bool {
    let rest = to.strip_prefix(['U', 'W']).unwrap_or_default();
    let is_id = |c: char| c.is_ascii_uppercase() || c.is_ascii_digit();
    !rest.is_empty() && rest.chars().all(is_id)
}

impl Reports<'_> {
    fn prometheus(&self) -> Prometheus {
        Prometheus::new(&self.config.prometheus, ANSWER, "")
    }

    /// The status channel this run posts in, "" for none.
    fn channel(&self) -> &str {
        if self.stands_by {
            ""
        } else {
            &self.config.channel
        }
    }

    /// The jobs that hold an allocation, and by person those that wait.
    fn jobs(&self, now: f64) -> Result<(Vec<Job>, IndexMap<String, Waiting>), Failure> {
        Ok(jobs(
            self.slurm.load(Kind::JobsDetail)?.records(),
            now,
            &self.order,
        ))
    }

    /// Every GPU of the nodes, and the nodes that run no job.
    fn nodes(&self) -> Result<(i64, Vec<OutNode>), Failure> {
        let nodes = self.slurm.load(Kind::Nodes)?;
        let (mut gpus, mut out) = (0, Vec::new());
        for node in nodes.records() {
            let text = |key: &str| node.get(key).text().to_owned();
            gpus += node_gpus(node.get("gres").text()).values().sum::<i64>();
            if let Some(state) = NodeState::of(node.get("state")).unavailable() {
                out.push(OutNode {
                    name: text("name"),
                    state,
                    since: num(node.get("reason_changed_at")).filter(|at| *at != 0),
                    by: text("reason_set_by_user"),
                    reason: text("reason"),
                });
            }
        }
        out.sort_by_key(|node| self.site.host_key(&node.name));
        Ok((gpus, out))
    }

    /// The hours of a span, None where Prometheus does not answer: the message leaves them out.
    fn hours_or_none(
        &self,
        span: (f64, f64),
        date: &str,
        failures: Option<&mut Vec<String>>,
    ) -> Result<Option<Vec<Hours>>, Failure> {
        let found = self.hours(span, ANSWER).map_err(Failure::from);
        let mut unsaid = Vec::new();
        went_on(found, failures.unwrap_or(&mut unsaid), |why| {
            format!("the GPU-hours of {date}: {why}")
        })
    }

    /// The jobs the other runs' rules cancelled that no hour's record has named yet. One that never
    /// ran is in the administrators' record alone, and logins are said by the processes that went.
    fn cancelled_elsewhere(&self, recorded: &mut Map) -> Result<Vec<Named>, Failure> {
        let mut cancelled = Map::new();
        for name in ["io.json", "alerts.json"] {
            for (job, item) in &Kept::beside(self, name)?.map("cancelled") {
                cancelled.insert(job, item.clone());
            }
        }
        recorded.retain(|job, _| cancelled.contains_key(job));
        let mut jobs: Vec<(&str, &Json)> = cancelled.iter().collect();
        jobs.sort_by_key(|(job, _)| *job);
        let mut out = Vec::new();
        for (job, item) in jobs {
            let user = item.get("user").text();
            if item.get("rule").text() == "unrunnable-job"
                || item.get("login").truthy()
                || user.is_empty()
                || recorded.contains_key(job)
            {
                continue;
            }
            recorded.insert(job, item.find("t").cloned().unwrap_or(0.into()));
            out.push(Named {
                user: user.to_owned(),
                label: item.get("label").as_str().unwrap_or(job).to_owned(),
            });
        }
        Ok(out)
    }

    /// The disks whose load was heavy in the last hour, as the I/O rule recorded them.
    fn hot(&self, since: f64) -> Result<Vec<Hot>, Failure> {
        let mut mounts: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for (_, item) in &Kept::beside(self, "io.json")?.map("recent") {
            let text = |key: &str| item.get(key).text().to_owned();
            let (mount, said) = (text("mount"), text("said"));
            let at = item.get("t").as_float().unwrap_or(0.0);
            if at >= since && !mount.is_empty() && !said.is_empty() {
                mounts.entry(mount).or_default().insert(said);
            }
        }
        let each = mounts.into_iter();
        let each = each.map(|(mount, said)| (mount, said.into_iter().collect()));
        Ok(each.collect())
    }

    /// The hourly run: the jobs that leave their GPUs idle are cancelled and their owners told, then
    /// the day's message is brought up to date.
    fn hourly(&self) -> Result<(), Failure> {
        let mut kept = Kept::hourly(self)?;
        let now = time::now();
        let mut slack = self.client();
        let (jobs, pending) = self.jobs(now)?;
        let (gpus, out) = self.nodes()?;
        let mut clocks = kept.map("idle");
        let seen = self.judged(jobs, &mut clocks, now)?;
        kept.put("idle", clocks);
        let state = State {
            now,
            jobs: seen,
            pending,
            gpus,
            out,
        };
        let is_site = !self.config.sources.is_empty();
        let today = time::day(time::local(truncate(now)));
        let posts = !self.channel().is_empty();
        let hours = if (posts || self.asked.to.is_some()) && !is_site {
            self.hours_or_none(period::day_span(&today, Some(now)), &today, None)?
        } else {
            None
        };
        let mut failures = Vec::new();
        // The states of other runs: one refused or unread fails this run at its end, and holds no
        // cancel back.
        let hot = went_on(self.hot(now - 3600.0), &mut failures, |why| {
            format!("the hour's heavy disks: {why}")
        })?;
        let hot = hot.unwrap_or_default();
        if self.asked.is_preview() {
            self.preview(&mut slack, &state, hours.as_deref(), &hot)?;
            return joined(&failures);
        }
        // From here the state is saved whatever fails, so that no clock begins again.
        let done = self.acted(
            &mut slack,
            &mut kept,
            &state,
            hours.as_deref(),
            &hot,
            &mut failures,
        );
        kept.save()?;
        done?;
        joined(&failures)?;
        if let Some(counts) = slack.counts() {
            counts.ran(Some(truncate(now)));
        }
        Ok(())
    }

    fn acted(
        &self,
        slack: &mut Slack,
        kept: &mut Kept,
        state: &State,
        hours: Option<&[Hours]>,
        hot: &[Hot],
        failures: &mut Vec<String>,
    ) -> Result<(), Failure> {
        let gone = self.act(&state.jobs, slack, kept, state.now, failures)?;
        let mut gone: Vec<Named> = gone.into_iter().map(Named::from).collect();
        let mut recorded = kept.map("io_recorded");
        let elsewhere = went_on(self.cancelled_elsewhere(&mut recorded), failures, |why| {
            format!("what the other rules cancelled: {why}")
        })?;
        gone.extend(elsewhere.unwrap_or_default());
        kept.put("io_recorded", recorded);
        if self.channel().is_empty() {
            return Ok(());
        }
        if self.config.sources.is_empty() {
            return self.record_day(slack, kept, state, &gone, hot, hours, failures);
        }
        let mut done = self.record_site_day(slack, kept, state.now);
        if done.is_ok() {
            done = self.complete(slack, kept, state.now, failures);
        }
        went_on(done, failures, |why| {
            format!("the site's day message: {why}")
        })
        .map(drop)
    }

    /// What the run would post, or without a status channel what it would do.
    fn preview(
        &self,
        slack: &mut Slack,
        state: &State,
        hours: Option<&[Hours]>,
        hot: &[Hot],
    ) -> Result<(), Failure> {
        if self.asked.to.is_none() && self.channel().is_empty() {
            for seen in state
                .jobs
                .iter()
                .filter(|seen| self.is_due(seen, state.now))
            {
                let (label, user) = (&seen.job.label, &seen.job.user);
                output::write(&format!("would cancel {label} of {user} (gpu-idle)\n"))?;
            }
            return Ok(());
        }
        if !self.config.sources.is_empty() {
            return self.preview_site(slack, state.now);
        }
        let card = self.status_card(state, hours)?;
        let record = self.hour_record(state, &[], hot)?;
        self.post_thread(slack, &card, &record).map(drop)
    }

    /// The usage bill of the last period that ended, mailed once.
    fn bill(&self) -> Result<(), Failure> {
        let Some(bill) = &self.config.bill else {
            return Ok(());
        };
        if let Some(period) = &self.asked.settle {
            return usage_bill::settle(bill, period);
        }
        let host = nix::unistd::gethostname().unwrap_or_default();
        let asked = AskedBill {
            dry_run: self.asked.dry_run,
            force: self.asked.force,
        };
        usage_bill::run(bill, asked, &host.to_string_lossy(), &mut mail::send)
    }

    /// Says that a run came through, in a textfile of its own: a timer whose runs fail and pass too
    /// quickly for its unit's failed state shows by its last success.
    fn succeeded(&self, run: &str) -> Result<(), Failure> {
        let path = &self.config.success_textfile;
        if path.is_empty() || self.asked.is_preview() || self.asked.day.is_some() {
            return Ok(());
        }
        let name = "slurm_usage_report_last_success_timestamp_seconds";
        let series = Series::new(name, &[("run", run)]);
        let values = [(series, time::seconds_now().to_string())]
            .into_iter()
            .collect();
        write_textfile(
            Path::new(&path.replace("{run}", run)),
            &render(&values),
            None,
        )
    }
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || match command::run(&arguments) {
        Ok(()) => Ok(OK),
        Err(ended @ (Failure::Stopped { .. } | Failure::Closed | Failure::Exit(_))) => Err(ended),
        Err(failure) => {
            output::say(&format!("{PROGRAM}: {}", words::of(&failure)));
            Ok(AT_RISK)
        }
    })
}
