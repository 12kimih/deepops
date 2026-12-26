//! The status messages of a site whose clusters each keep their own Prometheus: one message of
//! all, each source's own page in its thread. A source that does not answer is named, and the
//! message is drawn again once it does.

use std::collections::BTreeMap;

use ct_notify::cards::{self, Report};
use ct_notify::rich;
use ct_notify::slack::{Page, Slack};
use ct_prom::api::At;
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{float, truncate};
use ct_usage::idle::idle_now;
use indexmap::IndexMap;

use super::day::{Day, Fact, Moment, first_line};
use super::hours::{Hours, facts, idle_share, in_jobs, outside_fact, outside_title, text, total};
use super::kept::Kept;
use super::period::{day_span, last_month};
use super::{
    ANSWER, DAY_KEY, DISK_KEY, MONTH_KEY, PIN_LOOKBACK, Reports, WEEK_KEY, days_before, label,
    stored, went_on,
};
use crate::site_usage::{self, Gpus, NO_ANSWER, answers, gpus_now, silent};

const DAY: f64 = 86400.0;
/// How long after it was posted a message that lacks a source is drawn again.
const COMPLETE_WITHIN: f64 = 8.0 * DAY;

type Figures = IndexMap<String, Gpus>;

/// The small print that names the sources that did not answer; none where all did.
pub(super) fn missing_note(missing: &[String]) -> Option<Json> {
    missing_words(missing).map(|words| cards::note(&words))
}

fn missing_words(missing: &[String]) -> Option<String> {
    let names: Vec<&str> = silent(missing).into_iter().collect();
    (!names.is_empty()).then(|| format!("No answer: {}.", names.join(", ")))
}

/// What a message's own mark says of the sources it lacks.
pub(super) fn lacks(missing: &[String]) -> Map {
    let names = silent(missing).into_iter().map(Json::from).collect();
    Map::from_iter([("lacks", Json::List(names))])
}

/// The site's own clusters as one, as a sample of the day keeps it, and the moment it shows.
fn sample(figures: &Figures, now: f64) -> (Json, Moment) {
    let own = || {
        figures
            .iter()
            .filter_map(|(name, gpus)| Some((name, gpus, gpus.configured?)))
    };
    let (mut used, mut gpus) = (0.0, 0);
    for (_, of, _) in own() {
        if let Some(mean) = of.used {
            used += mean * float(of.held + of.outside);
            gpus += of.held + of.outside;
        }
    }
    let sum = |of: fn(&Gpus) -> i64| -> i64 { own().map(|(_, gpus, _)| of(gpus)).sum() };
    let mut idle: Vec<String> = own()
        .flat_map(|(name, gpus, _)| {
            gpus.idle
                .iter()
                .map(move |id| format!("{name}:{}", id.text()))
        })
        .collect();
    idle.sort();
    let moment = Moment {
        allocated: sum(|gpus| gpus.held),
        all: own().map(|(.., all)| all).sum(),
        used: (gpus != 0).then(|| 100.0 * used / float(gpus)),
        idle_jobs: idle.len(),
        pending: (sum(|gpus| gpus.waiting.0), sum(|gpus| gpus.waiting.1)),
        // A silent server too.
        down: figures.values().map(|gpus| gpus.down).sum(),
        outside: sum(|gpus| gpus.outside),
    };
    let kept = object([
        ("t", now.into()),
        ("alloc", moment.allocated.into()),
        ("total", moment.all.into()),
        ("util", moment.used.map_or(Json::Null, Json::from)),
        ("pending", moment.pending.0.into()),
        ("pending_gpus", moment.pending.1.into()),
        ("down", moment.down.into()),
        ("outside", moment.outside.into()),
        ("cancelled", Json::Null),
        ("idle_jobs", idle.into()),
    ]);
    (kept, moment)
}

impl Reports<'_> {
    fn site_figures(&self, missing: &mut Vec<String>) -> Figures {
        let rule = self.config.idle_rule();
        gpus_now(&self.config.sources, missing, &|prometheus| {
            let idle = idle_now(prometheus, rule, self.site)?;
            Ok(idle.into_iter().map(Json::from).collect())
        })
    }

    /// One source's page: its GPUs now, its hours held and idle, then who held them and on what.
    fn source_page(&self, name: &str, rows: &[Hours], now: Option<&Gpus>) -> Result<Page, Failure> {
        let (held, idle) = total(in_jobs(rows));
        let mut figures: Vec<Fact> = Vec::new();
        if let Some(now) = now {
            let value = match now.configured {
                Some(all) => format!("{}/{all}", now.held),
                None => now.held.to_string(),
            };
            figures.push(("GPUs allocated".to_owned(), value, ""));
            if now.outside != 0 {
                let outside = format!("{} GPUs", outside_title());
                figures.push((outside, now.outside.to_string(), ""));
            }
        }
        let share = idle_share(held, idle);
        figures.push(("GPU hours".to_owned(), text(held), ""));
        figures.push((
            "Idle GPU hours".to_owned(),
            format!("{} ({share})", text(idle)),
            "",
        ));
        figures.extend(outside_fact(rows).map(|(name, value)| (name, value, "")));
        let mut blocks = rich::blocks(&format!("**{name}**"));
        blocks.push(facts(&figures)?);
        blocks.extend(self.usage_parts(rows)?);
        Ok(Page {
            text: format!("{name}: {}", text(total(rows.iter()).0)),
            blocks,
        })
    }

    /// The pages of a site message's thread; one that did not answer says so, never zeros.
    pub(super) fn site_thread(
        &self,
        rows: &[Hours],
        figures: Option<&Figures>,
        missing: &[String],
    ) -> Result<Vec<Page>, Failure> {
        let quiet = silent(missing);
        let pages = self.config.sources.iter().map(|source| {
            let name = source.name.as_str();
            if quiet.contains(name) {
                let mut blocks = rich::blocks(&format!("**{name}**"));
                blocks.push(cards::note(NO_ANSWER));
                let text = format!("{name}: no answer");
                return Ok(Page { text, blocks });
            }
            let own: Vec<Hours> = rows
                .iter()
                .filter(|row| row.source == name)
                .cloned()
                .collect();
            self.source_page(name, &own, figures.and_then(|figures| figures.get(name)))
        });
        pages.collect()
    }

    /// The site's day message while its day runs.
    fn site_card(
        &self,
        rows: &[Hours],
        moment: &Moment,
        missing: &[String],
        now: f64,
    ) -> Result<Page, Failure> {
        let stamp = time::minute(time::local(truncate(now)));
        let figures = moment.facts();
        let mut blocks = vec![cards::status(Report::Usage, &stamp), facts(&figures)?];
        blocks.extend(self.usage_parts(rows)?);
        let mut note = "Updated hourly. Each server in the thread.".to_owned();
        if let Some(words) = missing_words(missing) {
            note = format!("{note} {words}");
        }
        blocks.push(cards::note(&note));
        Ok(Page {
            text: first_line(&stamp, &figures),
            blocks,
        })
    }

    /// The site's day message once its day is over; without a sample (another host kept the day)
    /// the day's hours alone.
    fn site_day_summary(
        &self,
        date: &str,
        rows: &[Hours],
        missing: &[String],
        samples: &[Json],
    ) -> Result<(Page, Vec<Page>), Failure> {
        let mut card = if samples.is_empty() {
            self.period_card(Report::Usage, rows, date)?
        } else {
            self.day_summary(date, samples, "", Some(rows))?
        };
        card.blocks.extend(missing_note(missing));
        Ok((card, self.site_thread(rows, None, missing)?))
    }

    /// The site's messages of a preview.
    pub(super) fn preview_site(&self, slack: &mut Slack, now: f64) -> Result<(), Failure> {
        let mut missing = Vec::new();
        let today = time::day(time::local(truncate(now)));
        let rows = self.site_hours(day_span(&today, Some(now)), &mut missing, ANSWER);
        let figures = self.site_figures(&mut missing);
        let (_, moment) = sample(&figures, now);
        let card = self.site_card(&rows, &moment, &missing, now)?;
        let thread = self.site_thread(&rows, Some(&figures), &missing)?;
        self.post_thread(slack, &card, &thread).map(drop)
    }

    /// The days whose message is to be made its summary: the one this host kept, and yesterday's
    /// where another host kept it and gave way meanwhile, found in the channel, never posted anew.
    fn unfinished_days(
        &self,
        slack: &mut Slack,
        day: &Day,
        now: f64,
    ) -> Result<Vec<(String, Json)>, Failure> {
        let mut out = Vec::new();
        if !day.date.is_empty() {
            out.push((day.date.clone(), day.kept.clone()));
        }
        let yesterday = days_before(now, 1);
        if !self.config.posts_with.is_empty() && day.date != yesterday {
            let channel = slack.channel_id(self.channel())?;
            let key = format!("{DAY_KEY} {yesterday}");
            if !slack
                .find(&channel, &key, None, Some(now - 3.0 * DAY))?
                .is_empty()
            {
                out.push((yesterday, Json::Null));
            }
        }
        Ok(out)
    }

    /// The site's one message of the day and its pages, drawn again every run; the first run of a
    /// day draws the last day's once more as its summary.
    pub(super) fn record_site_day(
        &self,
        slack: &mut Slack,
        kept: &mut Kept,
        now: f64,
    ) -> Result<(), Failure> {
        let today = time::day(time::local(truncate(now)));
        let mut day = Day::take(kept, "site_day");
        let done = self.site_day(slack, kept, &mut day, &today, now);
        day.put(kept, "site_day");
        done
    }

    fn site_day(
        &self,
        slack: &mut Slack,
        kept: &mut Kept,
        day: &mut Day,
        today: &str,
        now: f64,
    ) -> Result<(), Failure> {
        if day.date != today {
            for (past, record) in self.unfinished_days(slack, day, now)? {
                let mut missing = Vec::new();
                let rows = self.site_hours(day_span(&past, None), &mut missing, ANSWER);
                let samples: &[Json] = if past == day.date { &day.samples } else { &[] };
                let (card, thread) = self.site_day_summary(&past, &rows, &missing, samples)?;
                let key = format!("{DAY_KEY} {past}");
                self.keep(
                    slack,
                    &key,
                    &card,
                    Some(&thread),
                    stored(&record),
                    lacks(&missing),
                )?;
                if !missing.is_empty() {
                    let mut waiting = kept.take("site_past");
                    waiting.insert(past, Json::List(samples.to_vec()));
                    kept.put("site_past", waiting);
                }
            }
            *day = Day::default();
        }
        let mut missing = Vec::new();
        let rows = self.site_hours(day_span(today, Some(now)), &mut missing, ANSWER);
        let figures = self.site_figures(&mut missing);
        let (one, moment) = sample(&figures, now);
        let card = self.site_card(&rows, &moment, &missing, now)?;
        today.clone_into(&mut day.date);
        day.samples.push(one);
        let thread = self.site_thread(&rows, Some(&figures), &missing)?;
        let key = format!("{DAY_KEY} {today}");
        let record = self.keep(slack, &key, &card, Some(&thread), day.record(), Map::new())?;
        day.kept = record.to_json();
        slack.pin_only(&record.channel, &record.ts, DAY_KEY, now - PIN_LOOKBACK)?;
        Ok(())
    }

    /// Draws again, in place, each of the site's messages that lacks a source which answers now, so
    /// that one that was off when a message was posted is in it once it is back.
    pub(super) fn complete(
        &self,
        slack: &mut Slack,
        kept: &mut Kept,
        now: f64,
        failures: &mut Vec<String>,
    ) -> Result<(), Failure> {
        let channel = slack.channel_id(self.channel())?;
        let oldest = time::day(time::local(truncate(now - COMPLETE_WITHIN)));
        let mut past = kept.take("site_past");
        past.retain(|day, _| *day >= *oldest);
        kept.put("site_past", past.clone());
        let today = format!("{DAY_KEY} {}", time::day(time::local(truncate(now))));
        let mut back: BTreeMap<&str, bool> = BTreeMap::new();
        for message in slack.lacking(&channel, now - COMPLETE_WITHIN)? {
            for source in &self.config.sources {
                if message.lacks.contains(&source.name) && !back.contains_key(source.name.as_str())
                {
                    back.insert(&source.name, answers(source));
                }
            }
            let is_back = |name: &String| back.get(name.as_str()).is_some_and(|back| *back);
            if message.key == today || !message.lacks.iter().any(is_back) {
                continue;
            }
            let done = self.draw_again(slack, &message.key, message.posted, now, &past);
            went_on(done, failures, |why| {
                format!("drawing {} again: {why}", message.key)
            })?;
        }
        Ok(())
    }

    fn draw_again(
        &self,
        slack: &mut Slack,
        key: &str,
        posted: f64,
        now: f64,
        past: &Map,
    ) -> Result<(), Failure> {
        let (family, stamp) = key.split_once(' ').unwrap_or((key, ""));
        match family {
            DAY_KEY => {
                let mut missing = Vec::new();
                let rows = self.site_hours(day_span(stamp, None), &mut missing, ANSWER);
                let samples = past.get(stamp).map(Json::items).unwrap_or_default();
                let (card, thread) = self.site_day_summary(stamp, &rows, &missing, samples)?;
                self.keep(slack, key, &card, Some(&thread), None, lacks(&missing))
                    .map(drop)
            }
            // Today's as of now, an earlier day's as of when it was posted.
            DISK_KEY => {
                let is_today = stamp == time::day(time::local(truncate(now)));
                let at = if is_today { now } else { posted };
                let (card, thread, about) = self.site_disks(at)?;
                self.keep_disk(slack, at, &card, &thread, about)
            }
            WEEK_KEY => self.week_message(slack, posted).map(drop),
            MONTH_KEY => self.month_message(slack, last_month(posted)),
            _ => Ok(()),
        }
    }

    /// The site's storage message as of a time, and what its own mark says: the sources it lacks,
    /// and the time it is drawn again as of.
    pub(super) fn site_disks(&self, at: f64) -> Result<(Page, Vec<Page>, Map), Failure> {
        let (sources, mut missing) = (&self.config.sources, Vec::new());
        let when = At::Time(at);
        let disks =
            site_usage::collect_disks(sources, &self.config.disk_mounts, &mut missing, when);
        let people = &self.config.people;
        let held = site_usage::collect_people(sources, &disks, people, &mut missing, when);
        let card = site_usage::disk_message(at, self.site, sources, &disks, &held, &missing);
        let card = card.map_err(label)?;
        let mut about = lacks(&missing);
        about.insert("at", truncate(at).into());
        let thread = card.thread.into_iter();
        let thread = thread.map(|(text, blocks)| Page { text, blocks }).collect();
        let (text, blocks) = (card.text, card.blocks);
        Ok((Page { text, blocks }, thread, about))
    }
}
