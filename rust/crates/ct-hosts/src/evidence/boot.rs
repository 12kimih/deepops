//! How the host came to this boot: by a shutdown or without one, and what the BMC saw.

use std::collections::BTreeSet;
use std::path::Path;
use std::sync::LazyLock;

use ct_prom::textfile;
use ct_sys::{output, procfs, time};
use ct_text::text::{strip, words};
use jiff::civil::{Date, Time};
use jiff::tz::TimeZone;
use regex::Regex;

use super::Report;
use super::answers::Answers;
use super::config::Config;
use crate::ask::is_there;
use crate::boots::Journal;
use crate::host::filled;
use crate::{fixed, os_words};

/// The first day after a boot, in which how it came is told.
const DAY: f64 = 86400.0;
/// When after an unclean boot the BMC's log is read, in seconds: the BMC and its driver are up.
const LOG_AFTER: f64 = 180.0;
const LOG_UNTIL: f64 = 3600.0;
/// How many of the log's last entries.
const ENTRIES: &str = "16";
const EVENT: &str = "host_evidence_sel_event_info";
static SUPPLY: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"Power Supply (.+?), Presence detected\b.*, Asserted\n?$"));

/// Whether the host went down without a shutdown before its last boot, and how many files of its
/// journal were left out; None where that cannot tell, which is said, or has no earlier boot.
fn is_unclean(journal: Journal<'_>) -> Option<(bool, usize)> {
    let told = journal.read().inspect_err(|failure| {
        output::say(&format!("host-evidence: {}", os_words(failure)));
    });
    let told = told.ok()?;
    let (_, before) = told.boots.split_last()?;
    let clean = before.last()?.clean?;
    Some((!clean, told.left_out.len()))
}

/// A field of a date or a clock: one or two digits, at most `most`.
fn field(text: &str, most: i64) -> Option<i64> {
    let digits = (1..=2).contains(&text.len()) && text.bytes().all(|b| b.is_ascii_digit());
    let value = text.parse().ok().filter(|_| digits)?;
    (value <= most).then_some(value)
}

fn three(text: &str, separator: char) -> Option<[&str; 3]> {
    let mut parts = text.split(separator);
    let found = [parts.next()?, parts.next()?, parts.next()?];
    parts.next().is_none().then_some(found)
}

/// The BMC's "12/07/26", "16:45:29 KST" as seconds on its own clock; None for "Pre-Init", before
/// the BMC knew the time.
fn log_time(day: &str, clock: &str) -> Option<i64> {
    let [month, day, year] = three(day, '/')?;
    let [hour, minute, second] = three(words(clock).first()?, ':')?;
    let year = field(year, 99).filter(|_| year.len() == 2)?;
    let year = if year < 69 { 2000 + year } else { 1900 + year };
    let date = Date::new(
        i16::try_from(year).ok()?,
        i8::try_from(field(month, 12)?).ok()?,
        i8::try_from(field(day, 31)?).ok()?,
    );
    let midnight = date.ok()?.to_datetime(Time::midnight());
    let midnight = TimeZone::UTC.to_timestamp(midnight).ok()?.as_second();
    let clock = field(hour, 23)? * 3600 + field(minute, 59)? * 60 + field(second, 61)?;
    Some(midnight + clock)
}

fn clock_words(seconds: i64) -> String {
    let at = jiff::Timestamp::from_second(seconds).unwrap_or_default();
    time::second(TimeZone::UTC.to_datetime(at))
}

/// The last entries of the BMC's event log, newest last, those a day or more older than the
/// newest left out: "2026-12-07 16:45:29 KST Power Supply PS1 Status, Presence detected (),
/// Asserted". An entry the BMC wrote before it knew the time keeps its words.
fn events(log: &str) -> Vec<String> {
    let mut found: Vec<(Option<i64>, String)> = Vec::new();
    for line in filled(log) {
        let cells: Vec<&str> = line.split('|').skip(1).map(strip).collect();
        let [day, clock, rest @ ..] = cells.as_slice() else {
            continue;
        };
        if rest.is_empty() {
            continue;
        }
        let at = log_time(day, clock).filter(|at| *at != 0);
        // The BMC's own wall clock, its zone as it says it.
        let mut said: Vec<String> = match at {
            Some(at) => vec![clock_words(at)],
            None => vec![(*day).to_owned(), (*clock).to_owned()],
        };
        if at.is_some() {
            said.extend(words(clock).into_iter().skip(1).map(str::to_owned));
        }
        let what: Vec<&str> = rest
            .iter()
            .copied()
            .filter(|cell| !cell.is_empty())
            .collect();
        found.push((at, format!("{} {}", said.join(" "), what.join(", "))));
    }
    let newest = found.iter().filter_map(|(at, _)| *at).max();
    let old =
        |at: Option<i64>| matches!((newest, at), (Some(newest), Some(at)) if newest - at >= 86400);
    let recent = found.into_iter().filter(|(at, _)| !old(*at));
    recent.map(|(_, event)| event).collect()
}

/// How the host came to this boot, in the first day after it; in the first hour after an unclean
/// one, what the BMC's log says, read once: the BMC is slow, and nothing changes.
pub(super) fn report(config: &Config, answers: &mut Answers, uptime: f64, report: &mut Report) {
    let journal = Journal {
        command: &config.journalctl,
        kept: &config.journal,
        machine: &config.machine_id,
    };
    let judged = journal.is_on_disk();
    report.put("host_evidence_boots_judged", &[], u8::from(judged));
    if !judged || uptime >= DAY {
        return;
    }
    let Some((unclean, left_out)) = is_unclean(journal) else {
        return;
    };
    report.put("host_evidence_boot_unclean", &[], u8::from(unclean));
    report.put("host_evidence_journal_files_left_out", &[], left_out);
    let in_time = (LOG_AFTER..LOG_UNTIL).contains(&uptime);
    if !unclean || !in_time || !Path::new(&config.ipmi_device).exists() {
        return;
    }
    let last = textfile::parse(&procfs::read(Path::new(&config.textfile)).unwrap_or_default());
    let mut known: Vec<(String, String)> = last
        .into_keys()
        .filter(|series| series.name == EVENT)
        .map(|series| {
            let of = |name: &str| {
                let own = series.labels.iter().find(|(key, _)| key == name);
                own.map(|(_, value)| value.clone()).unwrap_or_default()
            };
            (of("place"), of("event"))
        })
        .collect();
    if known.is_empty() && is_there(&config.ipmitool) {
        let argv = [&config.ipmitool, "sel", "elist", "last", ENTRIES];
        let log = answers.ask(&argv, "ipmitool sel").unwrap_or_default();
        let events = events(&log).into_iter().enumerate();
        known = events
            .map(|(n, event)| (format!("{:02}", n + 1), event))
            .collect();
    }
    if known.is_empty() {
        return;
    }
    let mut supplies = BTreeSet::new();
    for (place, event) in &known {
        report.info(EVENT, &[("place", place), ("event", event)]);
        let supply = SUPPLY.captures(event).and_then(|found| found.get(1));
        supplies.extend(supply.map(|supply| supply.as_str().to_owned()));
    }
    // All of them means the BMC itself started again, so the mains was gone.
    report.put("host_evidence_sel_supplies_detected", &[], supplies.len());
}
