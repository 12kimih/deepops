//! The week's and the month's GPU usage, and the administrators' notice of the people who leave
//! GPUs idle week after week. No job is touched.

use std::collections::BTreeMap;
use std::time::Duration;

use ct_notify::cards::{self, Report};
use ct_notify::rich;
use ct_notify::slack::text::escape;
use ct_notify::slack::{Class, Page, Post, Slack, mentioning};
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{float, general, grouped, round, truncate};
use ct_usage::idle::Job;
use jiff::civil::Date;

use super::day::Fact;
use super::hours::{Hours, facts, in_jobs, outside_fact, per_person, text, total};
use super::kept::Kept;
use super::{MONTH_KEY, Reports, WEEK_KEY, label};
use crate::days;

const WEEK_DAYS: i64 = 7;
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

fn day_of(now: f64) -> Date {
    time::local(truncate(now)).date()
}

/// The Unix times from the midnight one day begins with to another's.
fn times(start: Date, end: Date) -> (f64, f64) {
    (float(time::midnight(start)), float(time::midnight(end)))
}

/// The day before the one of a time.
pub(super) fn last_day(now: f64) -> String {
    time::day(days::before(day_of(now)).into())
}

/// The Unix times of the calendar week before the one of a time: from a Monday's midnight to the
/// next's, whichever day of the week it is.
pub(super) fn last_week(now: f64) -> (f64, f64) {
    let day = day_of(now);
    let since = |days: i64| {
        let back = jiff::Span::new().days(days);
        day.checked_sub(back).unwrap_or(day)
    };
    let passed = i64::from(day.weekday().to_monday_zero_offset());
    times(since(passed + WEEK_DAYS), since(passed))
}

/// The Unix times of the calendar month before the one of a time.
pub(super) fn last_month(now: f64) -> (f64, f64) {
    let first = day_of(now).first_of_month();
    times(days::before(first).first_of_month(), first)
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

/// Adds the hours of the week that ended at a time to each person's; one with none gets a week of
/// nothing, so a streak needs weeks in a row. The same week again replaces what was kept of it.
fn remember(weeks: &mut Map, rows: &[Hours], end: f64) {
    let known = weeks.keys().map(|user| (user.to_owned(), (0.0, 0.0)));
    let mut people: BTreeMap<String, (f64, f64)> = known.collect();
    let own = per_person(rows).into_iter();
    people.extend(own.map(|(user, held, idle)| (user.to_owned(), (held, idle))));
    for (user, (held, idle)) in people {
        let mut past = weeks
            .get(&user)
            .map(|past| past.items().to_vec())
            .unwrap_or_default();
        past.retain(|week| week.get("end").as_float().is_some_and(|ended| ended < end));
        past.push(object([
            ("end", truncate(end).into()),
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
                let gpus = cards::counted(job.gpus.len(), "GPU", "GPUs");
                lines.push(format!("    - `{}` ({gpus})", escape(&job.label)));
            }
        }
        let steps = [
            "- Send them these numbers and ask what the jobs wait for.",
            "- See with `sq` and the dashboard whether the GPUs are held while the work runs on the CPU \
             or waits for input. Suggest a job of its own for each stage (`--dependency`), or fewer GPUs.",
            "- If it goes on, agree on a limit with them or cancel the jobs that leave GPUs idle.",
        ];
        let since = format!(
            "{running}, each with over {} idle GPU-hours and {} of the hours held",
            general(repeats.gpu_hours, 6),
            percent(repeats.share)
        );
        let names: Vec<&str> = people.iter().map(|(user, _)| *user).collect();
        let mut blocks = vec![cards::title(REPEATERS, "").map_err(label)?];
        blocks.extend(rich::blocks(&since));
        blocks.extend(cards::part("People", &[lines.join("\n")]).map_err(label)?);
        blocks.extend(cards::part("To do", &[steps.join("\n")]).map_err(label)?);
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
        card.blocks.extend(super::site::missing_part(missing));
        let thread = if self.config.sources.is_empty() {
            Vec::new()
        } else {
            self.site_thread(rows, None, missing)?
        };
        if self.asked.is_preview() {
            return self.post_thread(slack, &card, &thread).map(drop);
        }
        let about = super::site::lacks(missing);
        let kept = self.keep(slack, key, &card, Some(&thread), None, about)?;
        self.pin_reports(slack, &kept)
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

    /// The status message of the calendar week that ended at a time, kept by that day; its hours.
    pub(super) fn week_message(&self, slack: &mut Slack, end: f64) -> Result<Vec<Hours>, Failure> {
        let mut missing = Vec::new();
        let span = last_week(end);
        let rows = self.span_hours(span, &mut missing)?;
        let local = |at: f64| time::local(truncate(at));
        let period = time::days(local(span.0), local(span.1));
        let card = self.period_card(Report::Weekly, &rows, &period)?;
        let key = format!("{WEEK_KEY} {}", time::day(local(end)));
        self.post_period(slack, &key, card, &rows, &missing)?;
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

    /// The weekly summary. Each person's weeks are kept for [`Reports::repeated_idle`].
    pub(super) fn weekly(&self) -> Result<(), Failure> {
        let end = last_week(time::now()).1;
        let rows = self.week_message(&mut self.client(), end)?;
        let kept = Kept::beside(self, "weekly.json")?;
        let mut weeks = kept.map("weeks");
        remember(&mut weeks, &rows, end);
        if !self.asked.is_preview() {
            kept.save_as([("weeks", Json::Map(weeks))])?;
        }
        Ok(())
    }

    /// The administrators' notice of who idled heavily week after week, once the last week's hours
    /// are kept, and once a week: `told` holds the end of the week it was last told of.
    pub(super) fn repeated_idle(
        &self,
        slack: &mut Slack,
        told: &mut Map,
        now: f64,
    ) -> Result<(), Failure> {
        let end = last_week(now).1;
        let is_of_it = |of: Option<&Json>| of.and_then(Json::as_float) == Some(end);
        let weeks = Kept::beside(self, "weekly.json")?.map("weeks");
        let mut heavy = self.repeaters(&weeks);
        heavy.retain(|(_, weeks)| is_of_it(weeks.last().and_then(|week| week.find("end"))));
        let is_asked = !self.config.admin_channel.is_empty() || self.asked.to.is_some();
        if heavy.is_empty() || !is_asked || is_of_it(told.get("end")) {
            return Ok(());
        }
        let (jobs, _) = self.jobs(now)?;
        let notice = self.repeaters_notice(&heavy, &jobs)?;
        let who = &self.config.admin_mention;
        let (text, blocks) = mentioning(who, &notice.text, &notice.blocks);
        let names: Vec<&str> = heavy.iter().map(|(user, _)| *user).collect();
        let week = time::week(time::local(truncate(now)));
        let key = format!("repeaters {week} {}", names.join(","));
        let channel = self.preview_channel(slack)?;
        let channel = channel.unwrap_or_else(|| self.config.admin_channel.clone());
        slack.post(&Post {
            channel: &channel,
            text: &text,
            blocks: &blocks,
            class: Some(Class::Action(&key)),
            ..Post::default()
        })?;
        told.insert("end", truncate(end).into());
        Ok(())
    }

    /// The last calendar month's message. It keeps no state: a run again draws the same.
    pub(super) fn monthly(&self) -> Result<(), Failure> {
        let mut slack = self.client();
        self.month_message(&mut slack, last_month(time::now()))
    }
}
