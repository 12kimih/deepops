//! alert-acknowledged: alerts acknowledged in the site's config, as Alertmanager's silences.
//!
//! A known issue that waits for a fix still fires every day. It is acknowledged in the config, with
//! the labels it applies to, the day it lasts to and why; never by a silence made by hand, which
//! outlives its reason and which nobody reviews. `apply` makes Alertmanager hold exactly those.
//! Silences made by anyone else are never touched: `metrics` counts them. Once its day has passed
//! an entry does nothing, and is counted so that the config is cleaned up.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::process::ExitCode;

use ct_prom::textfile::{self, Series};
use ct_site::config::{self, Error as ConfigError, Keys, Kind};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, time};
use ct_text::json::{Map, object};
use ct_text::text::strip;
use ct_text::{Json, number};
use jiff::Span;
use jiff::civil::Date;

use crate::alertmanager::{Alertmanager, Place, rfc3339, unix};

const USAGE: &str = "usage: alert-acknowledged CONFIG.json apply [--check] | CONFIG.json metrics";
/// Who made a silence that is ours to end.
const CREATOR: &str = "deepops";

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("alertmanager_url", Kind::Text),
        ("acknowledged", Kind::List),
        ("max_days", Kind::Whole),
        ("textfile", Kind::Text),
    ],
    optional: &[("auth_file", Kind::Text), ("ca_file", Kind::Text)],
    retired: &[],
};

struct Config {
    place: Place,
    entries: Vec<Entry>,
    textfile: String,
}

/// One acknowledged alert.
struct Entry {
    alert: String,
    /// The labels it applies to beside the alert's name.
    labels: BTreeMap<String, String>,
    /// The day it lasts to, as the config has it.
    until: String,
    /// The Unix time that day ends, local time.
    ends: i64,
    reason: String,
}

fn joined<'a>(labels: impl Iterator<Item = (&'a String, &'a String)>) -> String {
    let labels = labels.map(|(name, value)| format!("{name}={value}"));
    labels.collect::<Vec<_>>().join(", ")
}

impl Entry {
    /// An entry of the config, or what is wrong with it.
    fn read(entry: &Json, last: Option<Date>, max_days: i64) -> Result<Self, String> {
        const KNOWN: [&str; 4] = ["alert", "matchers", "until", "reason"];
        let Json::Map(map) = entry else {
            return Err("not a mapping".to_owned());
        };
        let unknown: BTreeSet<&str> = map.keys().filter(|key| !KNOWN.contains(key)).collect();
        if !unknown.is_empty() {
            let unknown: Vec<&str> = unknown.into_iter().collect();
            return Err(format!("{}: not a key of an entry", unknown.join(", ")));
        }
        let text = |key: &str| {
            let text = entry.get(key).as_str();
            text.filter(|text| !strip(text).is_empty())
                .map(str::to_owned)
        };
        let alert = text("alert").ok_or("alert (the alert's name) is missing")?;
        let labels = labels(entry.get("matchers"))
            .ok_or("matchers is a mapping of label to text (alertname is alert)")?;
        let reason = text("reason").ok_or("reason (why it waits) is missing")?;
        let given = entry.get("until");
        let until = given.as_str().map_or_else(|| given.repr(), str::to_owned);
        let day = day(strip(&until))
            .ok_or_else(|| format!("until {} is not a day (YYYY-MM-DD)", given.repr()))?;
        if last.is_some_and(|last| day > last) {
            return Err(format!(
                "until {day} is more than {max_days} days ahead: acknowledge for as long as the \
                 reason lasts, and again if it lasts longer"
            ));
        }
        Ok(Entry {
            alert,
            labels,
            until,
            ends: time::midnight(day.tomorrow().unwrap_or(day)),
            reason,
        })
    }

    /// All the labels it applies to.
    fn identity(&self) -> BTreeMap<&str, &str> {
        let labels = self
            .labels
            .iter()
            .map(|(name, value)| (name.as_str(), value.as_str()));
        labels.chain([("alertname", self.alert.as_str())]).collect()
    }

    fn label(&self) -> String {
        if self.labels.is_empty() {
            self.alert.clone()
        } else {
            format!("{} ({})", self.alert, joined(self.labels.iter()))
        }
    }

    fn is_past(&self, now: f64) -> bool {
        number::float(self.ends) <= now
    }

    /// The silence it asks for.
    fn wanted(&self) -> Map {
        let matchers = self.identity().into_iter().map(|(name, value)| {
            object([
                ("name", name.into()),
                ("value", value.into()),
                ("isRegex", false.into()),
                ("isEqual", true.into()),
            ])
        });
        let comment = format!(
            "{} (alertmanager_acknowledged, until {})",
            strip(&self.reason),
            self.until
        );
        Map::from_iter([
            ("matchers", Json::List(matchers.collect())),
            ("endsAt", rfc3339(self.ends).into()),
            ("createdBy", CREATOR.into()),
            ("comment", comment.into()),
        ])
    }

    /// Its labels in the metrics.
    fn series(&self, name: &str, more: &[(&str, &str)]) -> Series {
        let matchers = joined(self.labels.iter());
        let mut labels = vec![
            ("alertname", self.alert.as_str()),
            ("matchers", matchers.as_str()),
            ("until", self.until.as_str()),
        ];
        labels.extend(more);
        Series::new(name, &labels)
    }
}

/// The labels of an entry, None where they are no mapping of label to text, or name the alert.
fn labels(matchers: &Json) -> Option<BTreeMap<String, String>> {
    if !matchers.truthy() {
        return Some(BTreeMap::new());
    }
    let labels = matchers.as_map()?.iter().map(|(name, value)| {
        let value = value.as_str().filter(|_| name != "alertname")?;
        Some((name.to_owned(), value.to_owned()))
    });
    labels.collect()
}

/// A day written YYYY-MM-DD, and in no other way.
fn day(text: &str) -> Option<Date> {
    let shaped = text.len() == 10
        && text.bytes().enumerate().all(|(i, b)| match i {
            4 | 7 => b == b'-',
            _ => b.is_ascii_digit(),
        });
    text.parse().ok().filter(|_| shaped)
}

impl Config {
    fn load(path: &str) -> Result<Self, ConfigError> {
        let config = Json::Map(config::require(path, KEYS)?);
        let wrong = |what: String| ConfigError::Wrong {
            path: path.to_owned(),
            what,
        };
        let max_days = config.get("max_days").as_int().unwrap_or(i64::MAX);
        let today = time::local(time::seconds_now()).date();
        // A time past every calendar's is no limit.
        let ahead = Span::new().try_days(max_days).ok();
        let last = ahead.and_then(|ahead| today.checked_add(ahead).ok());
        let mut entries: Vec<Entry> = Vec::new();
        for (i, entry) in config.get("acknowledged").items().iter().enumerate() {
            let entry = Entry::read(entry, last, max_days)
                .map_err(|what| wrong(format!("acknowledged[{i}]: {what}")))?;
            if entries.iter().any(|own| own.identity() == entry.identity()) {
                let alert = &entry.alert;
                return Err(wrong(format!(
                    "acknowledged[{i}]: {alert} with these labels is listed twice"
                )));
            }
            entries.push(entry);
        }
        Ok(Config {
            place: Place::of(&config),
            entries,
            textfile: config.get("textfile").text().to_owned(),
        })
    }

    fn in_effect(&self, now: f64) -> impl Iterator<Item = &Entry> {
        self.entries.iter().filter(move |entry| !entry.is_past(now))
    }

    fn past(&self, now: f64) -> impl Iterator<Item = &Entry> {
        self.entries.iter().filter(move |entry| entry.is_past(now))
    }
}

/// What decides whether a silence is the one wanted: its labels, its end, its comment.
#[derive(PartialEq)]
struct Shape {
    matchers: Vec<Matcher>,
    ends: Option<i64>,
    comment: String,
}

#[derive(PartialEq, Eq, PartialOrd, Ord)]
struct Matcher {
    name: String,
    value: String,
    is_regex: bool,
    /// None for one that says neither.
    is_equal: Option<bool>,
}

impl Shape {
    fn of(silence: &Map) -> Self {
        let field = |key: &str| silence.get(key).map(Json::text).unwrap_or_default();
        let matchers = silence.get("matchers").map(Json::items).unwrap_or_default();
        let mut matchers: Vec<Matcher> = matchers
            .iter()
            .map(|matcher| Matcher {
                name: matcher.get("name").text().to_owned(),
                value: matcher.get("value").text().to_owned(),
                is_regex: matcher.get("isRegex").truthy(),
                // Releases before the field have only matchers that must be equal.
                is_equal: matcher.find("isEqual").map_or(Some(true), Json::as_bool),
            })
            .collect();
        matchers.sort();
        Shape {
            matchers,
            ends: unix(field("endsAt")),
            comment: field("comment").to_owned(),
        }
    }
}

/// The silences that hold now, or will.
fn holding(silences: &[Json]) -> impl Iterator<Item = &Json> {
    silences.iter().filter(|silence| {
        let state = silence.dig(&["status", "state"]).text();
        matches!(state, "active" | "pending")
    })
}

fn is_ours(silence: &Json) -> bool {
    silence.get("createdBy").as_str() == Some(CREATOR)
}

/// `str` of a value of Alertmanager's, "" for one that is absent.
fn said(silence: &Json, key: &str) -> String {
    match silence.find(key) {
        Some(Json::Str(text)) => text.clone(),
        Some(other) => other.repr(),
        None => String::new(),
    }
}

/// A silence's matchers as `name=value` each.
fn matchers(silence: &Json) -> Vec<String> {
    let one = |matcher: &Json| {
        let part = |key: &str| match matcher.get(key) {
            Json::Str(text) => text.clone(),
            other => other.repr(),
        };
        format!("{}={}", part("name"), part("value"))
    };
    silence.get("matchers").items().iter().map(one).collect()
}

enum Step {
    Expire(String),
    Create(Map),
}

/// The steps that make Alertmanager hold exactly the acknowledged silences, each with what is said
/// of it; none when it does.
fn plan(config: &Config, silences: &[Json], now: f64) -> Vec<(String, Step)> {
    let ours: Vec<&Json> = holding(silences)
        .filter(|silence| is_ours(silence))
        .collect();
    let mut kept: BTreeSet<&str> = BTreeSet::new();
    let mut made = Vec::new();
    for entry in config.in_effect(now) {
        let wanted = entry.wanted();
        let shape = Shape::of(&wanted);
        let standing = ours.iter().find(|silence| {
            let own = silence.as_map().map(Shape::of);
            !kept.contains(silence.get("id").text()) && own.as_ref() == Some(&shape)
        });
        if let Some(standing) = standing {
            kept.insert(standing.get("id").text());
        } else {
            let said = format!(
                "acknowledge {} until {}: {}",
                entry.label(),
                entry.until,
                entry.reason
            );
            made.push((said, Step::Create(wanted)));
        }
    }
    let ended = ours.iter().rev().map(|silence| silence.get("id").text());
    let ended = ended.zip(ours.iter().rev());
    let mut steps: Vec<(String, Step)> = ended
        .filter(|(id, _)| !kept.contains(id))
        .map(|(id, silence)| {
            let names = matchers(silence).join(", ");
            let said =
                format!("expire the acknowledgement {names} ({id}): no longer listed as it is");
            (said, Step::Expire(id.to_owned()))
        })
        .collect();
    steps.extend(made);
    steps
}

fn metrics(config: &Config, silences: &[Json], now: f64) -> String {
    let plain = |name: &str| Series::new(name, &[]);
    let one = || "1".to_owned();
    let mut values = BTreeMap::new();
    for entry in config.in_effect(now) {
        let reason = [("reason", strip(&entry.reason))];
        values.insert(
            entry.series("deepops_alert_acknowledged_info", &reason),
            one(),
        );
    }
    for entry in config.past(now) {
        values.insert(
            entry.series("deepops_alert_acknowledged_past_info", &[]),
            one(),
        );
    }
    let by_hand: Vec<&Json> = holding(silences)
        .filter(|silence| !is_ours(silence))
        .collect();
    for silence in &by_hand {
        let mut matchers = matchers(silence);
        matchers.sort();
        let comment = said(silence, "comment");
        let labels = [
            ("id", said(silence, "id")),
            ("matchers", matchers.join(", ")),
            ("created_by", said(silence, "createdBy")),
            ("until", said(silence, "endsAt")),
            ("comment", strip(&comment).to_owned()),
        ];
        let labels = labels
            .each_ref()
            .map(|(name, value)| (*name, value.as_str()));
        values.insert(
            Series::new("deepops_alert_silence_by_hand_info", &labels),
            one(),
        );
    }
    let counts = [
        (
            "deepops_alert_acknowledged_past",
            config.past(now).count().to_string(),
        ),
        ("deepops_alert_silences_by_hand", by_hand.len().to_string()),
        (
            "deepops_alert_acknowledged_last_success_timestamp_seconds",
            number::truncate(now).to_string(),
        ),
    ];
    values.extend(counts.map(|(name, count)| (plain(name), count)));
    textfile::render(&values)
}

/// What the command is asked to do.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Action {
    Apply,
    /// The steps only shown.
    Check,
    Metrics,
}

fn run(words: &[String]) -> Result<u8, Failure> {
    let words: Vec<&str> = words.iter().map(String::as_str).collect();
    let (path, action) = match words.as_slice() {
        [path, "apply"] => (*path, Action::Apply),
        [path, "apply", "--check"] => (*path, Action::Check),
        [path, "metrics"] => (*path, Action::Metrics),
        _ => {
            output::say(USAGE);
            return Err(Failure::Exit(CANNOT_RUN));
        }
    };
    let config = Config::load(path)?;
    let alertmanager = Alertmanager::at(&config.place)?;
    let now = time::now();
    let silences = alertmanager.silences()?;
    if action == Action::Metrics {
        let text = metrics(&config, &silences, now);
        files::write_atomic(Path::new(&config.textfile), &text, 0o644)?;
        return Ok(OK);
    }
    for (said, step) in plan(&config, &silences, now) {
        output::write(&(said + "\n"))?;
        match step {
            _ if action == Action::Check => {}
            Step::Expire(id) => alertmanager.expire(&id)?,
            Step::Create(silence) => alertmanager.create(&silence)?,
        }
    }
    for entry in config.past(now) {
        output::say(&format!(
            "alert-acknowledged: {}: its day {} is over; take it out of alertmanager_acknowledged",
            entry.label(),
            entry.until
        ));
    }
    Ok(OK)
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "as every program's main takes them"
)]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    ct_cli::run_main("alert-acknowledged", || run(&words))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_day_is_written_in_one_way() {
        assert_eq!(day("2026-12-31"), Some(jiff::civil::date(2026, 12, 31)));
        for text in [
            "20261231",
            "2026-W53-4",
            "2026-1-2",
            "2027-02-29",
            "+026-12-31",
            "",
        ] {
            assert_eq!(day(text), None, "{text}");
        }
        assert!(day("2026-12-31").is_some_and(|day| day.tomorrow().is_ok()));
    }
}
