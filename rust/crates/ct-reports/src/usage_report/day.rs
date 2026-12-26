//! The day's one message in the status channel: the state now while its day runs, edited every
//! hour, with each hour's record under it for good; the day's summary once it is over.

use std::collections::{BTreeMap, BTreeSet};

use ct_notify::cards::{self, Column, Report};
use ct_notify::rich;
use ct_notify::slack::text::escape;
use ct_notify::slack::text::{bar, pages};
use ct_notify::slack::{Page, Reply, Slack};
use ct_sys::exits::Failure;
use ct_sys::time::{self, OtherDay};
use ct_term::measure::span;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Map, object};
use ct_text::number::{float, truncate};
use ct_usage::idle::{Gpu, Waiting, words};
use indexmap::IndexMap;

use super::hours::{Hours, facts, outside_title};
use super::idle::{Gone, Owned, by_owner};
use super::kept::Kept;
use super::period::day_span;
use super::{
    DAY_KEY, OutNode, PIN_LOOKBACK, Reports, Seen, State, UNKNOWN, label, stored, went_on,
};

const ENGLISH: Language = Language::English;
/// How many of a card's facts its first line says.
const FIRST_FACTS: usize = 3;
/// How long a gauge is.
const BAR: usize = 10;
/// How much of a reason a table shows.
const REASON: usize = 32;

/// A label, its value and its state ([`cards::Fact`]).
pub(super) type Fact = (String, String, &'static str);

/// What a message says of the GPUs of a moment, a cluster's and a site's alike.
#[derive(Debug, Clone, Default)]
pub(super) struct Moment {
    pub allocated: i64,
    pub all: i64,
    /// The mean use in percent, None where nobody knows.
    pub used: Option<f64>,
    pub idle_jobs: usize,
    /// The jobs that wait, and their GPUs.
    pub pending: (i64, i64),
    pub down: i64,
    pub outside: i64,
}

fn title(key: &str) -> String {
    cards::titled(key, "")
}

fn count(n: i64, one: &str, many: &str) -> String {
    cards::counted(usize::try_from(n).unwrap_or(0), one, many)
}

/// A part of a whole: "3/8 (38%)".
fn share(part: &str, of: f64, all: i64) -> String {
    format!("{part}/{all} ({:.0}%)", 100.0 * of / float(all))
}

fn percent(use_: Option<f64>) -> String {
    use_.map_or_else(|| UNKNOWN.to_owned(), |use_| format!("{use_:.0}%"))
}

impl Moment {
    pub(super) fn facts(&self) -> Vec<Fact> {
        let allocated = if self.all == 0 {
            UNKNOWN.to_owned()
        } else {
            share(&self.allocated.to_string(), float(self.allocated), self.all)
        };
        let warn = |is: bool| if is { "warn" } else { "ok" };
        let (jobs, gpus) = self.pending;
        let mut facts: Vec<Fact> = vec![
            ("GPUs allocated".to_owned(), allocated, ""),
            ("Average GPU utilization".to_owned(), percent(self.used), ""),
            (
                title("idle_jobs"),
                self.idle_jobs.to_string(),
                warn(self.idle_jobs > 0),
            ),
            (
                title("pending_jobs"),
                format!("{jobs} ({})", count(gpus, "GPU", "GPUs")),
                "",
            ),
            (
                title("down_nodes"),
                self.down.to_string(),
                warn(self.down != 0),
            ),
        ];
        if self.outside != 0 {
            let outside = format!("{} GPUs", outside_title());
            facts.push((outside, self.outside.to_string(), ""));
        }
        facts
    }
}

/// What a GPU message says where only its first line shows.
pub(super) fn first_line(when: &str, facts: &[Fact]) -> String {
    let first = facts.iter().take(FIRST_FACTS);
    let first: Vec<String> = first
        .map(|(name, value, _)| format!("{name} {value}"))
        .collect();
    format!("{} {when}: {}", Report::Usage.title(), first.join(", "))
}

/// The mean use of the GPUs of jobs, each job's weighing by how many it holds.
fn mean_use<'s>(jobs: impl IntoIterator<Item = &'s Seen>) -> Option<f64> {
    let (mut total, mut gpus) = (0.0, 0_usize);
    for seen in jobs {
        if let Some(used) = seen.found.recent {
            for _ in &seen.job.gpus {
                total += used;
            }
            gpus += seen.job.gpus.len();
        }
    }
    (gpus > 0).then(|| total / float(i64::try_from(gpus).unwrap_or(i64::MAX)))
}

fn owners<'j, J: Owned + 'j>(jobs: impl IntoIterator<Item = &'j J>) -> String {
    let owners: Vec<String> = by_owner(jobs).keys().map(|user| escape(user)).collect();
    owners.join(", ")
}

/// A clock within its own day.
fn moment(seconds: f64) -> String {
    let at = time::local(truncate(seconds));
    time::moment(at, at, OtherDay::Date)
}

impl State {
    fn idle(&self) -> impl Iterator<Item = &Seen> {
        self.jobs.iter().filter(|seen| seen.found.idle)
    }

    fn waiting(&self) -> (i64, i64) {
        let each = self.pending.values();
        each.fold((0, 0), |(jobs, gpus), waiting| {
            (jobs + waiting.jobs, gpus + waiting.gpus)
        })
    }

    fn moment(&self) -> Moment {
        Moment {
            allocated: self.allocated(),
            all: self.all(),
            used: mean_use(&self.jobs),
            idle_jobs: self.idle().count(),
            pending: self.waiting(),
            down: i64::try_from(self.out.len()).unwrap_or(i64::MAX),
            outside: 0,
        }
    }

    fn allocated(&self) -> i64 {
        let held: usize = self.jobs.iter().map(|seen| seen.job.gpus.len()).sum();
        i64::try_from(held).unwrap_or(i64::MAX)
    }

    /// Every GPU there is; never 0, for it divides.
    fn all(&self) -> i64 {
        self.gpus.max(1)
    }

    /// What the day's summary keeps of one run.
    fn sample(&self, gone: &[Named]) -> Json {
        let ids: BTreeSet<&str> = self.idle().map(|seen| seen.job.id.as_str()).collect();
        let ids = ids.into_iter().map(Json::from).collect();
        let pairs = gone.iter().map(|gone| {
            let pair = vec![gone.user.as_str().into(), gone.label.as_str().into()];
            Json::List(pair)
        });
        object([
            ("t", self.now.into()),
            ("alloc", self.allocated().into()),
            ("total", self.all().into()),
            ("util", mean_use(&self.jobs).map_or(Json::Null, Json::from)),
            ("pending", self.waiting().0.into()),
            ("idle_jobs", Json::List(ids)),
            ("cancelled", Json::List(pairs.collect())),
        ])
    }

    /// The hour's one line: the GPUs allocated and used, the jobs that wait, and by name the owners
    /// of jobs leaving their GPUs idle and of those cancelled, and the users of the disks that were
    /// busy.
    fn line(&self, gone: &[Named], hot: &[Hot]) -> String {
        let now = self.moment();
        let waiting = count(now.pending.0, "pending job", "pending jobs");
        let allocated = share(&now.allocated.to_string(), float(now.allocated), now.all);
        let mut parts = vec![
            format!("**{}**", moment(self.now)),
            format!("GPUs allocated {allocated}"),
            format!("Average GPU utilization {}", percent(now.used)),
            waiting,
        ];
        if now.idle_jobs > 0 {
            let idle = cards::counted(now.idle_jobs, "idle GPU job", "idle GPU jobs");
            parts.push(format!("{idle} ({})", owners(self.idle())));
        }
        if !gone.is_empty() {
            parts.push(format!("{} auto-cancelled ({})", gone.len(), owners(gone)));
        }
        for (mount, said) in hot {
            let said: Vec<String> = said.iter().map(|said| escape(said)).collect();
            parts.push(format!("`{}` {}", escape(mount), said.join(", ")));
        }
        parts.join(", ")
    }
}

/// A job a rule cancelled, as an hour's record names it.
#[derive(Debug, Clone)]
pub(super) struct Named {
    pub user: String,
    pub label: String,
    pub gpus: Vec<Gpu>,
}

impl Owned for Named {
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

impl From<Gone> for Named {
    fn from(gone: Gone) -> Self {
        Named {
            user: gone.user,
            label: gone.label,
            gpus: gone.gpus,
        }
    }
}

/// A disk whose load was heavy, and what was said of it.
pub(super) type Hot = (String, Vec<String>);

impl Reports<'_> {
    /// The day message while its day runs. One bullet a person, so it is always one message.
    pub(super) fn status_card(
        &self,
        state: &State,
        hours: Option<&[Hours]>,
    ) -> Result<Page, Failure> {
        let now = time::minute(time::local(truncate(state.now)));
        let moment = state.moment().facts();
        let mut blocks = vec![cards::status(Report::Usage, &now), facts(&moment)?];
        if let Some(hours) = hours {
            blocks.extend(self.usage_parts(hours)?);
        }
        let idle = by_owner(state.idle());
        if !idle.is_empty() {
            let lines = idle.iter().map(|(user, jobs)| {
                let gpus: usize = jobs.iter().map(|seen| seen.job.gpus.len()).sum();
                let (jobs, gpus) = (
                    cards::counted(jobs.len(), "job", "jobs"),
                    cards::counted(gpus, "GPU", "GPUs"),
                );
                format!("- {}: {jobs}, {gpus}", escape(user))
            });
            let lines = lines.collect::<Vec<_>>().join("\n");
            blocks.extend(cards::part(&title("idle_jobs"), &[lines]).map_err(label)?);
        }
        let more = "Updated hourly. Hourly records in the thread.".to_owned();
        blocks.push(cards::note(&(more + &self.dashboard())));
        Ok(Page {
            text: first_line(&now, &moment),
            blocks,
        })
    }

    /// The link to the dashboard after a note, where the site has one.
    fn dashboard(&self) -> String {
        match self.site.get("dashboard_url").text() {
            "" => String::new(),
            url => format!(" <{url}|Grafana>"),
        }
    }

    /// The hour's record in full: its line, the jobs that leave their GPUs idle, the nodes that are
    /// out, the jobs that wait and each person's GPUs, in as many replies as Slack needs.
    pub(super) fn hour_record(
        &self,
        state: &State,
        gone: &[Named],
        hot: &[Hot],
    ) -> Result<Vec<Page>, Failure> {
        let line = state.line(gone, hot);
        let mut blocks = vec![rich::section(&line, None)];
        blocks.extend(self.idle_part(state)?);
        blocks.extend(nodes_part(&state.out)?);
        blocks.extend(pending_part(&state.pending)?);
        blocks.extend(people_part(&state.jobs, state.all())?);
        Ok(pages(&rich::plain(&line), &blocks))
    }

    fn idle_part(&self, state: &State) -> Result<Vec<Json>, Failure> {
        let owners = by_owner(state.idle());
        if owners.is_empty() {
            return Ok(Vec::new());
        }
        let rule = words(self.config.idle_hours, self.config.threshold, ENGLISH);
        let mut lines = vec![format!("_Rule: {rule}_")];
        let gpus = |jobs: &[&Seen]| -> usize { jobs.iter().map(|seen| seen.job.gpus.len()).sum() };
        let mut owners: Vec<(&str, Vec<&Seen>)> = owners.into_iter().collect();
        owners.sort_by(|a, b| gpus(&b.1).cmp(&gpus(&a.1)).then_with(|| a.0.cmp(b.0)));
        for (user, jobs) in owners {
            let held = cards::counted(jobs.len(), "job", "jobs");
            lines.push(format!("- {}: {held}", escape(user)));
            for Seen { job, found, .. } in jobs {
                let hosts: BTreeSet<&str> = job.gpus.iter().map(|gpu| gpu.host.as_str()).collect();
                let mut hosts: Vec<&str> = hosts.into_iter().collect();
                hosts.sort_by_key(|host| self.site.host_key(host));
                let kind = if job.gpu_type.is_empty() {
                    String::new()
                } else {
                    format!("{}, ", job.gpu_type)
                };
                lines.push(format!(
                    "  - `{}`: {kind}{} of {} GPUs idle, {}, running for {}",
                    escape(&job.label),
                    found.idle_on.len(),
                    job.gpus.len(),
                    hosts.join(","),
                    span(truncate(job.runtime), ENGLISH)
                ));
            }
        }
        cards::part(&title("idle_jobs"), &[lines.join("\n")]).map_err(label)
    }

    /// The day message once its day is over: the most and the mean of its hours, the jobs that left
    /// their GPUs idle and those cancelled, then the day's GPU-hours. A site's samples know no
    /// cancels.
    pub(super) fn day_summary(
        &self,
        date: &str,
        samples: &[Json],
        dashboard: &str,
        hours: Option<&[Hours]>,
    ) -> Result<Page, Failure> {
        let Some(last) = samples.len().checked_sub(1) else {
            return Ok(Page {
                text: format!("{} {date}: no records", Report::Usage.title()),
                blocks: vec![
                    cards::status(Report::Usage, date),
                    cards::note("No records."),
                ],
            });
        };
        let whole = |key: &str| -> Vec<i64> {
            let each = samples.iter().map(|one| one.get(key).as_int());
            each.map(|figure| figure.unwrap_or(0)).collect()
        };
        let most = |key: &str| whole(key).into_iter().max().unwrap_or(0);
        let runs = float(i64::try_from(last + 1).unwrap_or(i64::MAX));
        let (all, peak) = (most("total"), most("alloc"));
        let mean = float(whole("alloc").iter().sum()) / runs;
        let used = samples.iter().filter_map(|one| one.get("util").as_float());
        let used: Vec<f64> = used.collect();
        let used = (!used.is_empty()).then(|| {
            let total = used.iter().fold(0.0, |total, one| total + one);
            total / float(i64::try_from(used.len()).unwrap_or(i64::MAX))
        });
        let idle = samples.iter().flat_map(|one| one.get("idle_jobs").items());
        let idle: BTreeSet<&str> = idle.map(Json::text).collect();
        let told = samples
            .iter()
            .all(|one| *one.get("cancelled") != Json::Null);
        let gone = samples.iter().flat_map(|one| one.get("cancelled").items());
        let gone: Vec<&Json> = gone.filter(|_| told).collect();
        let mut moment: Vec<Fact> = vec![
            (
                "Peak GPUs allocated".to_owned(),
                share(&peak.to_string(), float(peak), all),
                "",
            ),
            (
                "Average GPUs allocated".to_owned(),
                share(&format!("{mean:.0}"), mean, all),
                "",
            ),
            ("Average GPU utilization".to_owned(), percent(used), ""),
            (title("peak_pending_jobs"), most("pending").to_string(), ""),
            (
                title("idle_jobs"),
                idle.len().to_string(),
                if idle.is_empty() { "ok" } else { "warn" },
            ),
        ];
        if told {
            let state = if gone.is_empty() { "ok" } else { "act" };
            moment.push((title("cancelled"), gone.len().to_string(), state));
        }
        let mut blocks = vec![cards::status(Report::Usage, date), facts(&moment)?];
        if let Some(hours) = hours {
            blocks.extend(self.usage_parts(hours)?);
        }
        if !gone.is_empty() {
            let lines = gone.iter().map(|pair| {
                let of = |at: usize| escape(pair.items().get(at).map_or("", Json::text));
                format!("- {}: `{}`", of(0), of(1))
            });
            let lines = lines.collect::<Vec<_>>().join("\n");
            blocks.extend(cards::part(&title("cancelled"), &[lines]).map_err(label)?);
        }
        let records = cards::counted(last + 1, "hourly record", "hourly records");
        blocks.push(cards::note(&format!("From {records}.{dashboard}")));
        Ok(Page {
            text: first_line(date, &moment),
            blocks,
        })
    }

    /// Brings the day's one message up to date and adds this run's record under it, once: Slack
    /// holds the records, so a lost state loses none. The first run of a day makes the last day's
    /// message its summary, its thread untouched.
    pub(super) fn record_day(
        &self,
        slack: &mut Slack,
        kept: &mut Kept,
        state: &State,
        gone: &[Named],
        hot: &[Hot],
        hours: Option<&[Hours]>,
        failures: &mut Vec<String>,
    ) -> Result<(), Failure> {
        let today = time::day(time::local(truncate(state.now)));
        let mut day = Day::take(kept, "day");
        if !day.date.is_empty() && day.date != today {
            let date = day.date.clone();
            let found = self.hours_or_none(day_span(&date, None), &date, Some(failures))?;
            let summary =
                self.day_summary(&date, &day.samples, &self.dashboard(), found.as_deref())?;
            let key = format!("{DAY_KEY} {date}");
            let done = self.keep(slack, &key, &summary, None, day.record(), Map::new());
            went_on(done.map(drop), failures, |why| {
                format!("the summary of {date}: {why}")
            })?;
            day = Day::default();
        }
        if day.date.is_empty() {
            day.date.clone_from(&today);
        }
        day.samples.push(state.sample(gone));
        let key = format!("{DAY_KEY} {today}");
        let card = self.status_card(state, hours)?;
        let done = self.keep(slack, &key, &card, None, day.record(), Map::new());
        if let Ok(record) = &done {
            day.kept = record.to_json();
        }
        day.put(kept, "day");
        let record = done?;
        let since = state.now - PIN_LOOKBACK;
        let pinned = slack.pin_only(&record.channel, &record.ts, DAY_KEY, since);
        went_on(pinned.map_err(Failure::from), failures, |why| {
            format!("pinning the day message: {why}")
        })?;
        let replies = self.hour_record(state, gone, hot)?;
        let replies: Vec<Reply> = replies
            .into_iter()
            .map(|page| Reply {
                text: page.text,
                blocks: page.blocks,
                ..Reply::default()
            })
            .collect();
        let key = format!("{key} {}", moment(state.now));
        slack.append(&record.channel, &record.ts, &replies, &key)?;
        Ok(())
    }
}

/// A day message as the state has it.
#[derive(Debug, Clone, Default)]
pub(super) struct Day {
    pub date: String,
    pub samples: Vec<Json>,
    /// What [`Slack::keep`] knows of it, null for nothing yet.
    pub kept: Json,
}

impl Day {
    pub(super) fn take(kept: &mut Kept, key: &str) -> Self {
        let day = Json::Map(kept.take(key));
        Day {
            date: day.get("date").text().to_owned(),
            samples: day.get("samples").items().to_vec(),
            kept: day.get("kept").clone(),
        }
    }

    pub(super) fn put(self, kept: &mut Kept, key: &str) {
        if self.date.is_empty() {
            return kept.put(key, Map::new());
        }
        kept.put(
            key,
            Map::from_iter([
                ("date", self.date.into()),
                ("samples", Json::List(self.samples)),
                ("kept", self.kept),
            ]),
        );
    }

    pub(super) fn record(&self) -> Option<ct_notify::slack::Record> {
        stored(&self.kept)
    }
}

/// The nodes that run no job, with why.
fn nodes_part(out: &[OutNode]) -> Result<Vec<Json>, Failure> {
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
fn pending_part(pending: &IndexMap<String, Waiting>) -> Result<Vec<Json>, Failure> {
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
fn people_part(jobs: &[Seen], all: i64) -> Result<Vec<Json>, Failure> {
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
