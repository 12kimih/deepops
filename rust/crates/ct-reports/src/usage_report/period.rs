//! The week's and the month's GPU usage, and the administrators' notice of the people who leave
//! GPUs idle week after week. No job is touched.

use std::time::Duration;

use ct_notify::cards::{self, Report};
use ct_notify::rich;
use ct_notify::slack::text::escape;
use ct_notify::slack::{Class, Page, Post, Slack, mentioning};
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Map, object};
use ct_text::number::{float, general, grouped, round, truncate};
use ct_usage::idle::{Job, at_most};
use jiff::civil::Date;

use super::day::Fact;
use super::hours::{Hours, facts, in_jobs, outside_fact, per_person, text, total};
use super::kept::Kept;
use super::{MONTH_KEY, Reports, WEEK_KEY, label};
use crate::days;

const DAY: f64 = 86400.0;
const WEEK: f64 = 7.0 * DAY;
/// How many weeks of each person's hours are remembered.
const WEEKS_KEPT: usize = 8;
/// How long a week's or a month's query may take: Prometheus ends each at its own bound and says
/// so a little before this.
const PATIENCE: Duration = Duration::from_secs(70);
const REPEATERS: &str = "Repeated idle GPU use";

/// The Unix times of a day: its midnight to the next, or to now while it runs.
pub(super) fn day_span(date: &str, now: Option<f64>) -> (f64, f64) {
    let day = days::parse(date).unwrap_or_else(days::today);
    let end = float(time::midnight(days::after(day)));
    (
        float(time::midnight(day)),
        now.map_or(end, |now| end.min(now)),
    )
}

/// The Unix times of the calendar month before the one of a time.
pub(super) fn last_month(now: f64) -> (f64, f64) {
    let first = time::local(truncate(now)).date().first_of_month();
    let start: Date = days::before(first).first_of_month();
    (float(time::midnight(start)), float(time::midnight(first)))
}

/// `f"{value:,.0f}"`
fn whole(value: f64) -> String {
    grouped(round(value))
}

fn percent(part: f64) -> String {
    format!("{:.0}%", part * 100.0)
}

fn weeks_running(weeks: i64) -> String {
    let weeks = usize::try_from(weeks).unwrap_or(0);
    format!("{} running", cards::counted(weeks, "week", "weeks"))
}

/// Adds a week's hours to each person's; one with none gets a week of nothing, so a streak needs
/// weeks in a row. A run within six days of the last takes that week's place.
fn remember(weeks: &mut Map, rows: &[Hours], now: f64) {
    let people = per_person(rows);
    let known = weeks.keys().map(str::to_owned);
    let mut users: Vec<String> = known.collect();
    users.extend(people.iter().map(|(user, ..)| (*user).to_owned()));
    users.sort();
    users.dedup();
    for user in users {
        let own = people.iter().find(|(own, ..)| *own == user);
        let (held, idle) = own.map_or((0.0, 0.0), |(_, held, idle)| (*held, *idle));
        let mut past = weeks
            .get(&user)
            .map(|past| past.items().to_vec())
            .unwrap_or_default();
        let last = past.last().and_then(|week| week.get("end").as_float());
        let mut end = Json::from(truncate(now));
        if last.is_some_and(|last| now - last < 6.0 * DAY)
            && let Some(replaced) = past.pop()
        {
            // The week keeps the time it was first recorded.
            end = replaced.get("end").clone();
        }
        past.push(object([
            ("end", end),
            ("held", held.into()),
            ("idle", idle.into()),
        ]));
        let past = past.split_off(past.len().saturating_sub(WEEKS_KEPT));
        if past.iter().any(|week| week.get("held").truthy()) {
            weeks.insert(user, Json::List(past));
        } else {
            weeks.remove(&user);
        }
    }
}

impl Reports<'_> {
    /// The people over both limits in each of the last weeks.
    fn repeaters<'w>(&self, weeks: &'w Map) -> Vec<(&'w str, &'w [Json])> {
        let repeats = &self.config.repeats;
        let running = usize::try_from(repeats.weeks).unwrap_or(0);
        if running == 0 {
            return Vec::new();
        }
        let heavy = |week: &Json| {
            let hours = |key: &str| week.get(key).as_float().unwrap_or(0.0);
            let (held, idle) = (hours("held"), hours("idle"));
            let share = if held == 0.0 { 0.0 } else { idle / held };
            idle >= repeats.gpu_hours && share >= repeats.share
        };
        let mut people: Vec<(&str, &[Json])> = weeks
            .iter()
            .filter_map(|(user, weeks)| {
                let weeks = weeks.items();
                let last = weeks.get(weeks.len().checked_sub(running)?..)?;
                last.iter().all(heavy).then_some((user, last))
            })
            .collect();
        people.sort_by_key(|(user, _)| *user);
        people
    }

    /// The administrators' notice: who, each week's hours and their jobs now, then what to do.
    fn repeaters_notice(&self, people: &[(&str, &[Json])], jobs: &[Job]) -> Result<Page, Failure> {
        let repeats = &self.config.repeats;
        let running = weeks_running(repeats.weeks);
        let mut lines = Vec::new();
        for (user, weeks) in people {
            lines.push(format!("- **{}**", escape(user)));
            for (n, week) in weeks.iter().enumerate() {
                let hours = |key: &str| whole(week.get(key).as_float().unwrap_or(0.0));
                let (idle, held) = (hours("idle"), hours("held"));
                lines.push(format!(
                    "  - week {}: {idle} idle of {held} GPU-hours",
                    n + 1
                ));
            }
            let own: Vec<&Job> = jobs.iter().filter(|job| job.user == *user).collect();
            if own.is_empty() {
                lines.push("  - running now: no jobs".to_owned());
                continue;
            }
            let count = cards::counted(own.len(), "job", "jobs");
            lines.push(format!("  - running now: {count}"));
            for job in own {
                let gpus = job.gpus.len();
                lines.push(format!("    - `{}` ({gpus} GPU)", escape(&job.label)));
            }
        }
        let steps = [
            "- Message them with these numbers and ask what the jobs wait on.",
            "- Check their jobs (`sq`, the Grafana job panels) for GPUs held while the work runs on CPU \
             or waits for input; suggest splitting CPU and GPU stages (--dependency) or fewer GPUs.",
            "- If it goes on, agree a limit with them (their QoS) or cancel the jobs that hold GPUs idle.",
        ];
        let note = format!(
            "Thresholds: {} idle GPU-hours and {} of the hours held, each week.",
            general(repeats.gpu_hours, 6),
            percent(repeats.share)
        );
        let names: Vec<&str> = people.iter().map(|(user, _)| *user).collect();
        let mut blocks = vec![cards::title(REPEATERS, "").map_err(label)?];
        blocks.extend(rich::blocks(&running));
        blocks.extend(cards::part("People", &[lines.join("\n")]).map_err(label)?);
        blocks.extend(cards::part("What to do", &[steps.join("\n")]).map_err(label)?);
        blocks.push(cards::note(&note));
        Ok(Page {
            text: format!("{REPEATERS}: {}, {running}", names.join(", ")),
            blocks,
        })
    }

    /// The status message of a period: its totals, then who held the hours and on what.
    pub(super) fn period_card(
        &self,
        report: Report,
        rows: &[Hours],
        period: &str,
    ) -> Result<Page, Failure> {
        let (held, idle) = total(in_jobs(rows));
        let share = percent(if held == 0.0 { 0.0 } else { idle / held });
        let outside = outside_fact(rows);
        let users = per_person(in_jobs(rows)).into_iter();
        let users = users
            .filter(|(_, held, _)| ct_text::number::round_to(*held, 1) > 0.0)
            .count();
        let idle = text(idle);
        let mut line = format!(
            "{} {period}: GPU hours {}, idle {idle} ({share})",
            report.title(),
            text(held)
        );
        let mut figures: Vec<Fact> = vec![
            ("GPU hours".to_owned(), text(held), ""),
            ("Idle GPU hours".to_owned(), format!("{idle} ({share})"), ""),
            ("GPU job users".to_owned(), users.to_string(), ""),
        ];
        if let Some((name, value)) = outside {
            line = format!("{line}, {name} {value}");
            figures.push((name, value, ""));
        }
        let mut blocks = vec![cards::status(report, period), facts(&figures)?];
        blocks.extend(self.usage_parts(rows)?);
        blocks.push(cards::note(&format!(
            "Idle: an allocated GPU at {} utilization, counted by the minute.",
            at_most(self.config.threshold, Language::English)
        )));
        Ok(Page { text: line, blocks })
    }

    /// Keeps a period's card in the status channel by its key, or posts it as a preview; in a site
    /// each source's page is in its thread, and one that did not answer is named.
    fn post_period(
        &self,
        slack: &mut Slack,
        key: &str,
        mut card: Page,
        rows: &[Hours],
        missing: &[String],
    ) -> Result<(), Failure> {
        card.blocks.extend(super::site::missing_note(missing));
        let thread = if self.config.sources.is_empty() {
            Vec::new()
        } else {
            self.site_thread(rows, None, missing)?
        };
        if self.asked.is_preview() {
            return self.post_thread(slack, &card, &thread).map(drop);
        }
        let about = super::site::lacks(missing);
        self.keep(slack, key, &card, Some(&thread), None, about)
            .map(drop)
    }

    fn span_hours(
        &self,
        span: (f64, f64),
        missing: &mut Vec<String>,
    ) -> Result<Vec<Hours>, Failure> {
        if self.config.sources.is_empty() {
            return Ok(self.hours(span, PATIENCE)?);
        }
        Ok(self.site_hours(span, missing, PATIENCE))
    }

    /// The status message of the week that ended at a time, one a day it was run; its hours.
    pub(super) fn week_message(&self, slack: &mut Slack, now: f64) -> Result<Vec<Hours>, Failure> {
        let mut missing = Vec::new();
        let rows = self.span_hours((now - WEEK, now), &mut missing)?;
        if !self.channel().is_empty() || self.asked.to.is_some() {
            let local = |at: f64| time::local(truncate(at));
            // From and to the run's own minute: a week of 7 x 24 hours, not 8 calendar days.
            let period = time::period(local(now - WEEK), local(now));
            let card = self.period_card(Report::Weekly, &rows, &period)?;
            let key = format!("{WEEK_KEY} {}", time::day(local(now)));
            self.post_period(slack, &key, card, &rows, &missing)?;
        }
        Ok(rows)
    }

    /// The status message of a calendar month.
    pub(super) fn month_message(&self, slack: &mut Slack, span: (f64, f64)) -> Result<(), Failure> {
        let mut missing = Vec::new();
        let rows = self.span_hours(span, &mut missing)?;
        let first = time::local(truncate(span.0));
        let card = self.period_card(Report::Monthly, &rows, &time::month(first))?;
        let key = format!("{MONTH_KEY} {}", time::day(first));
        self.post_period(slack, &key, card, &rows, &missing)
    }

    /// The weekly summary, and the notice of those who idled heavily week after week.
    pub(super) fn weekly(&self) -> Result<(), Failure> {
        let mut slack = self.client();
        let now = time::now();
        let rows = self.week_message(&mut slack, now)?;
        let mut kept = Kept::beside(self, "weekly.json");
        let mut weeks = kept.take("weeks");
        remember(&mut weeks, &rows, now);
        let heavy = self.repeaters(&weeks);
        let asked_to = self.asked.to.is_some();
        if !heavy.is_empty() && (!self.config.admin_channel.is_empty() || asked_to) {
            let (jobs, _) = self.jobs(now)?;
            let notice = self.repeaters_notice(&heavy, &jobs)?;
            let who = &self.config.admin_mention;
            let (text, blocks) = mentioning(who, &notice.text, &notice.blocks);
            let names: Vec<&str> = heavy.iter().map(|(user, _)| *user).collect();
            let week = time::week(time::local(truncate(now)));
            let key = format!("repeaters {week} {}", names.join(","));
            let channel = self.preview_channel(&mut slack)?;
            let channel = channel.unwrap_or_else(|| self.config.admin_channel.clone());
            slack.post(&Post {
                channel: &channel,
                text: &text,
                blocks: &blocks,
                class: Some(Class::Action(&key)),
                ..Post::default()
            })?;
        }
        if !self.asked.is_preview() {
            kept.save_as([("weeks", Json::Map(weeks))])?;
        }
        Ok(())
    }

    /// The last calendar month's message. It keeps no state: a run again draws the same.
    pub(super) fn monthly(&self) -> Result<(), Failure> {
        let mut slack = self.client();
        self.month_message(&mut slack, last_month(time::now()))
    }
}
