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
mod config;
mod day;
mod disk;
mod hours;
mod idle;
mod io;
mod kept;
mod logins;
mod period;
mod site;
mod ssh;

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_notify::cards::{self, BadLabel};
use ct_notify::mail;
use ct_notify::notices::{CLEARED, Medium, Memory};
use ct_notify::slack::{
    Class, Counts, DailyLog, Dm, Error as SlackError, Keep, Message, Page, Post, Record, Setup,
    Slack,
};
use ct_prom::Prometheus;
use ct_prom::textfile::{Series, render};
use ct_site::Site;
use ct_site::rules::{Order, Rule, by_id};
use ct_slurm::Slurm;
use ct_slurm::gres::node_gpus;
use ct_slurm::read::{Kind, num};
use ct_slurm::states::NodeState;
use ct_sys::exits::{AT_RISK, Failure, OK};
use ct_sys::files::write_textfile;
use ct_sys::proc::{Call, outcome};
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
/// How far back an earlier pin of a family is looked for.
const PIN_LOOKBACK: f64 = 31.0 * 86400.0;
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
    /// The time a storage message is of.
    at: Option<f64>,
    force: bool,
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
    qos_order: Vec<String>,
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

/// Whether a person was told. One not linked to Slack was not, which is counted elsewhere.
fn told_one<T>(
    sent: Result<T, SlackError>,
    failures: &mut Vec<String>,
    words_for: impl FnOnce(&str) -> String,
) -> Result<bool, Failure> {
    match sent {
        Ok(_) => Ok(true),
        Err(SlackError::NotDelivered { .. }) => Ok(false),
        Err(why) => went_on(Err::<(), _>(why.into()), failures, words_for).map(|_| false),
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

    /// The Slack client of a run: its messages to people logged for the administrators, counted,
    /// and each action they are of kept for its person; a preview keeps nothing.
    fn client(&self) -> Slack {
        let config = self.config;
        let log = &config.log_channel;
        let places = [
            (self.channel(), "status"),
            (&*config.admin_channel, "admin"),
            (&**log, "admin"),
        ];
        let mut roles: IndexMap<&str, &str> = IndexMap::new();
        for (channel, role) in places
            .into_iter()
            .filter(|(channel, _)| !channel.is_empty())
        {
            roles.insert(channel, role);
        }
        let places = roles.into_iter();
        let places = places.map(|(channel, role)| (channel.to_owned(), role.to_owned()));
        let metrics = &config.dm_metrics;
        Slack::new(
            &config.token,
            Setup {
                tells: config.medium.tells(),
                dry_run: self.asked.dry_run,
                log: (!log.is_empty()).then(|| DailyLog::of_notices(log)),
                counts: (!metrics.is_empty()).then(|| Counts::new(metrics, PROGRAM)),
                ledger: config.ledger.clone().filter(|_| self.asked.to.is_none()),
                places: places.collect(),
                budget: Some(SLACK_BUDGET),
                admins: config.admin_mention.clone(),
                ..Setup::default()
            },
        )
    }

    /// Tells a person of what rules did, in one message; an error for one it did not reach.
    fn send(
        &self,
        slack: &mut Slack,
        users: &mut Map,
        login: &str,
        kind: &str,
        parts: &[(&str, &str)],
        events: &[(String, String)],
    ) -> Result<(), SlackError> {
        let config = self.config;
        let member = slack.member(login, &config.members, &config.email_domain, users)?;
        let rules: Vec<(&Rule, &str)> = parts
            .iter()
            .filter_map(|(rule, text)| Some((by_id(rule)?, *text)))
            .collect();
        let (text, blocks) = cards::notices(&rules);
        slack.dm(&Dm {
            member: &member,
            login,
            kind,
            text: &text,
            blocks: &blocks,
            events,
            ..Dm::default()
        })?;
        Ok(())
    }

    /// [`Reports::send`], where one that reached nobody is no failure.
    fn dm(
        &self,
        slack: &mut Slack,
        users: &mut Map,
        login: &str,
        kind: &str,
        parts: &[(&str, &str)],
        events: &[(String, String)],
    ) -> Result<(), Failure> {
        match self.send(slack, users, login, kind, parts, events) {
            Ok(()) | Err(SlackError::NotDelivered { .. }) => Ok(()),
            Err(why) => Err(why.into()),
        }
    }

    fn keep(
        &self,
        slack: &mut Slack,
        key: &str,
        card: &Page,
        thread: Option<&[Page]>,
        record: Option<Record>,
        about: Map,
    ) -> Result<Record, Failure> {
        self.keep_with(slack, key, card, thread, record, about, None)
    }

    #[expect(clippy::too_many_arguments, reason = "what a kept message is made of")]
    fn keep_with(
        &self,
        slack: &mut Slack,
        key: &str,
        card: &Page,
        thread: Option<&[Page]>,
        record: Option<Record>,
        about: Map,
        legacy: Option<&dyn Fn(&Message) -> bool>,
    ) -> Result<Record, Failure> {
        let kept = slack.keep(&Keep {
            channel: self.channel(),
            key,
            card,
            thread,
            record,
            legacy,
            pin: false,
            about,
        });
        Ok(kept?)
    }

    /// Where a preview goes: an operator's own messages, or a channel; None for no preview.
    fn preview_channel(&self, slack: &mut Slack) -> Result<Option<String>, Failure> {
        match &self.asked.to {
            Some(to) if is_member(to) => Ok(Some(slack.dm_channel(to)?)),
            to => Ok(to.clone()),
        }
    }

    /// Posts a text where a preview goes.
    fn preview_text(&self, slack: &mut Slack, text: &str) -> Result<(), Failure> {
        let channel = self.preview_channel(slack)?.unwrap_or_default();
        slack.post(&Post {
            channel: &channel,
            text,
            class: Some(Class::Report),
            ..Post::default()
        })?;
        Ok(())
    }

    /// Posts a card and its thread where a preview goes, else in the status channel.
    fn post_thread(
        &self,
        slack: &mut Slack,
        card: &Page,
        thread: &[Page],
    ) -> Result<String, Failure> {
        let channel = self.preview_channel(slack)?;
        let channel = channel.unwrap_or_else(|| self.channel().to_owned());
        let ts = slack.post(&Post {
            channel: &channel,
            text: &card.text,
            blocks: &card.blocks,
            class: Some(Class::Report),
            ..Post::default()
        })?;
        for page in thread {
            slack.post(&Post {
                channel: &channel,
                text: &page.text,
                blocks: &page.blocks,
                thread_ts: Some(&ts),
                ..Post::default()
            })?;
        }
        Ok(ts)
    }

    /// The jobs that hold an allocation, and by person those that wait.
    fn jobs(&self, now: f64) -> Result<(Vec<Job>, IndexMap<String, Waiting>), Failure> {
        Ok(jobs(self.slurm.load(Kind::JobsDetail)?.records(), now))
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
    /// ran is in the administrators' record alone.
    fn cancelled_elsewhere(&self, recorded: &mut Map) -> Vec<Named> {
        let mut cancelled = Map::new();
        for name in ["io.json", "alerts.json"] {
            for (job, item) in &Kept::beside(self, name).take("cancelled") {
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
                || user.is_empty()
                || recorded.contains_key(job)
            {
                continue;
            }
            recorded.insert(job, item.find("t").cloned().unwrap_or(0.into()));
            out.push(Named {
                user: user.to_owned(),
                label: item.get("label").as_str().unwrap_or(job).to_owned(),
                gpus: Vec::new(),
            });
        }
        out
    }

    /// The disks whose load was heavy in the last hour, as the I/O rule recorded them.
    fn hot(&self, since: f64) -> Vec<Hot> {
        let mut mounts: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for (_, item) in &Kept::beside(self, "io.json").take("recent") {
            let text = |key: &str| item.get(key).text().to_owned();
            let (mount, said) = (text("mount"), text("said"));
            let at = item.get("t").as_float().unwrap_or(0.0);
            if at >= since && !mount.is_empty() && !said.is_empty() {
                mounts.entry(mount).or_default().insert(said);
            }
        }
        let each = mounts.into_iter();
        each.map(|(mount, said)| (mount, said.into_iter().collect()))
            .collect()
    }

    /// The hourly run: the jobs that leave their GPUs idle are cancelled and their owners told, then
    /// the day's message is brought up to date.
    fn hourly(&self) -> Result<(), Failure> {
        let mut kept = Kept::hourly(self);
        let now = time::now();
        let mut slack = self.client();
        let (jobs, pending) = self.jobs(now)?;
        let (gpus, out) = self.nodes()?;
        let mut clocks = kept.take("idle");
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
        let hot = self.hot(now - 3600.0);
        if self.asked.is_preview() {
            return self.preview(&mut slack, &state, hours.as_deref(), &hot);
        }
        // From here the state is saved whatever fails, so that no clock begins again.
        let mut failures = Vec::new();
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
        let mut recorded = kept.take("io_recorded");
        gone.extend(self.cancelled_elsewhere(&mut recorded));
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
        if path.is_empty() || self.asked.is_preview() || self.asked.at.is_some() {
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

/// The runs beside the hourly one, by their options.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Which {
    Hourly,
    Weekly,
    Monthly,
    Disk,
    Io,
    Fs,
    Ssh,
    Bill,
    Alerts,
}

impl Which {
    const OTHERS: [(&'static str, Which); 8] = [
        ("weekly", Which::Weekly),
        ("monthly", Which::Monthly),
        ("disk", Which::Disk),
        ("io", Which::Io),
        ("fs", Which::Fs),
        ("ssh", Which::Ssh),
        ("bill", Which::Bill),
        ("alerts", Which::Alerts),
    ];

    fn name(self) -> &'static str {
        let found = Which::OTHERS.iter().find(|(_, which)| *which == self);
        found.map_or("hourly", |(name, _)| name)
    }
}

fn parser() -> Parser {
    let about = "Post a Slurm GPU usage report to Slack and tell the owners of jobs leaving their";
    let flag = |flag: &'static str, help: &'static str| Arg::flag(&[flag]).help(help);
    let args = vec![
        Arg::option(&["--config"]).default(CONFIG),
        flag("--dry-run", "print instead of posting"),
        Arg::option(&["--to"])
            .metavar("CHANNEL_OR_MEMBER")
            .help("post a preview there instead; notifies, cancels and records nothing"),
        flag("--weekly", "post the weekly per-person summary instead"),
        flag("--monthly", "post the last month's GPU usage instead"),
        flag("--disk", "post the daily disk usage report instead"),
        flag("--io", "tell who drives an NFS export's load instead"),
        flag(
            "--fs",
            "end what holds a shared filesystem instead (or say what it would)",
        ),
        flag("--ssh", "tell who opens too many new SSH sessions instead"),
        flag(
            "--bill",
            "mail the usage bill of the last period that ended instead",
        ),
        flag(
            "--alerts",
            "tell the people the firing alerts name as the ones to act instead",
        ),
        flag("--force", "with --bill: mail it even if that period was sent"),
        Arg::option(&["--at"]).metavar("'YYYY-MM-DD HH:MM'").help(
            "with --disk: that day's report as of that local time, from what Prometheus held then \
             (a report deleted, posted again as its day's own message); no DM, no pin, nothing recorded",
        ),
    ];
    let names = Which::OTHERS.map(|(name, _)| name);
    Parser::new(PROGRAM, about, args).exclusive(&names)
}

/// A local time of a command line as a Unix time.
fn local_time(text: &str) -> Option<f64> {
    let at = jiff::civil::DateTime::strptime("%Y-%m-%d %H:%M", text).ok()?;
    unix(at)
}

/// Whether another host posts the status messages now: the target of the services one host runs at
/// a time is not active here. A preview posts wherever it runs.
fn stands_by(config: &Config, asked: &Asked) -> Result<bool, Failure> {
    let target = &config.posts_with;
    if target.is_empty() || asked.is_preview() {
        return Ok(false);
    }
    let call = Call::new(["systemctl", "is-active", target], Duration::from_secs(10));
    let done = outcome(call);
    let said = ct_text::text::strip(&done.stdout);
    let states = [
        "active",
        "inactive",
        "failed",
        "activating",
        "deactivating",
        "unknown",
    ];
    if !states.contains(&said) {
        let why = [ct_text::text::strip(&done.stderr), said]
            .into_iter()
            .find(|why| !why.is_empty())
            .map_or_else(|| done.status.to_string(), str::to_owned);
        return Err(Failure::NoAnswer(format!(
            "systemctl is-active {target}: {why}"
        )));
    }
    Ok(said != "active")
}

/// Refuses what this cluster cannot do as asked.
fn check(
    parser: &Parser,
    config: &Config,
    asked: &Asked,
    which: Which,
    posts: bool,
) -> Result<(), Failure> {
    let (makes, to) = (config.makes_notices(), asked.to.is_some());
    if !makes && (which == Which::Ssh || (matches!(which, Which::Io | Which::Alerts) && to)) {
        return Err(parser.refuse(
            "this cluster tells no one (notify_medium none) and keeps no record of it (dm_log_channel): \
             --ssh, --alerts and a preview of --io only make a person's notice",
        ));
    }
    if which == Which::Monthly && !posts && !to {
        return Err(
            parser.refuse("this cluster has no status channel (channel): --monthly only reports")
        );
    }
    if !makes && !posts && (matches!(which, Which::Weekly | Which::Disk) || to) {
        return Err(parser.refuse(
            "this cluster makes no person's notice (notify_medium none, no dm_log_channel) and has no \
             status channel (channel): --weekly, --disk and --to only report",
        ));
    }
    Ok(())
}

fn run(arguments: &[String]) -> Result<(), Failure> {
    let parser = parser();
    let given = parser.parse(arguments)?;
    let asked = Asked {
        dry_run: given.on("dry_run"),
        to: given
            .text("to")
            .filter(|to| !to.is_empty())
            .map(str::to_owned),
        at: match given.text("at") {
            None => None,
            Some(text) => Some(local_time(text).ok_or_else(|| {
                let text = ct_text::text::repr(text);
                parser.refuse(&format!("argument --at: {text} is not 'YYYY-MM-DD HH:MM'"))
            })?),
        },
        force: given.on("force"),
    };
    let others = Which::OTHERS.iter();
    let which = others.clone().find(|(name, _)| given.on(name));
    let which = which.map_or(Which::Hourly, |(_, which)| *which);
    if asked.at.is_some() && which != Which::Disk {
        return Err(parser.refuse("--at goes with --disk"));
    }
    let config = Config::load(given.text("config").unwrap_or_default())?;
    if asked.force && which != Which::Bill {
        return Err(parser.refuse("--force goes with --bill"));
    }
    if which == Which::Bill && (asked.to.is_some() || asked.at.is_some()) {
        return Err(parser.refuse("--bill takes --dry-run and --force alone"));
    }
    if which == Which::Bill && config.bill.is_none() {
        return Err(parser.refuse(
            "this cluster mails no usage bill (bill in the config, slurm_usage_report_bill_recipients)",
        ));
    }
    if asked.to.as_deref().is_some_and(is_member) && config.medium == Medium::None {
        return Err(parser.refuse(
            "this cluster tells no one (notify_medium none): --to previews in a channel, not to a person",
        ));
    }
    let site = Site::load();
    let slurm = Slurm::from_env();
    let reports = Reports {
        stands_by: stands_by(&config, &asked)?,
        config: &config,
        asked: &asked,
        site: &site,
        slurm: &slurm,
        qos_order: Order::load().qos,
    };
    if reports.stands_by && matches!(which, Which::Weekly | Which::Monthly) {
        return reports.succeeded(which.name());
    }
    check(
        &parser,
        &config,
        &asked,
        which,
        !reports.channel().is_empty(),
    )?;
    // The window of each person's actions moves on every run, an action or none.
    if let Some(ledger) = config.ledger.as_ref().filter(|_| !asked.is_preview())
        && let Err(why) = ledger.publish(time::now())
    {
        let why = words::of(&why);
        output::say(&format!(
            "{PROGRAM}: the actions kept for each person: {why}"
        ));
    }
    match which {
        Which::Hourly => reports.hourly(),
        Which::Weekly => reports.weekly(),
        Which::Monthly => reports.monthly(),
        Which::Disk => reports.disk(),
        Which::Io => reports.io(),
        Which::Fs => reports.fs(),
        Which::Ssh => reports.ssh(),
        Which::Bill => reports.bill(),
        Which::Alerts => reports.alerts(),
    }?;
    reports.succeeded(which.name())
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || match run(&arguments) {
        Ok(()) => Ok(OK),
        Err(ended @ (Failure::Stopped { .. } | Failure::Closed | Failure::Exit(_))) => Err(ended),
        Err(failure) => {
            output::say(&format!("{PROGRAM}: {}", words::of(&failure)));
            Ok(AT_RISK)
        }
    })
}
