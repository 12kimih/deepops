//! Clocks and local dates, in the one form every message of the cluster shows.

use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ct_text::i18n::Language;
use jiff::Timestamp;
use jiff::civil::{Date, DateTime};
use jiff::tz::TimeZone;

use crate::tables::{WEEKDAYS, WEEKDAYS_EN};

/// The time now in seconds since 1970, with its fraction.
pub fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or(Duration::ZERO)
        .as_secs_f64()
}

/// The time now in whole seconds since 1970.
pub fn seconds_now() -> i64 {
    ct_text::number::truncate(now())
}

/// The moment a wait of so long ends. A limit may come from a config or a variable, and one past
/// what the clock can hold (292 billion years) ended the program: it is a year from now.
pub fn deadline(limit: Duration) -> Instant {
    const FAR: Duration = Duration::from_hours(365 * 24);
    let now = Instant::now();
    now.checked_add(limit).unwrap_or_else(|| now + FAR)
}

/// The local date and clock at a Unix time; the first of 1970 for one no calendar holds.
pub fn local(seconds: i64) -> DateTime {
    TimeZone::system().to_datetime(Timestamp::from_second(seconds).unwrap_or(Timestamp::UNIX_EPOCH))
}

/// The Unix time a local day starts at; 1970 for one no calendar holds.
pub fn midnight(day: Date) -> i64 {
    TimeZone::system()
        .to_timestamp(day.at(0, 0, 0, 0))
        .map_or(0, Timestamp::as_second)
}

/// "2026-12-07"
pub fn day(at: DateTime) -> String {
    format!("{:04}-{:02}-{:02}", at.year(), at.month(), at.day())
}

/// "14:00"
pub fn clock(at: DateTime) -> String {
    format!("{:02}:{:02}", at.hour(), at.minute())
}

/// "2026-12-07 14:00"
pub fn minute(at: DateTime) -> String {
    format!("{} {}", day(at), clock(at))
}

/// "2026-12-07 14:00:05": an entry of a log, told apart by it.
pub fn second(at: DateTime) -> String {
    format!("{}:{:02}", minute(at), at.second())
}

/// "2026-12-07T14:00:05", as sacct and sacctmgr take a time.
pub fn iso_second(at: DateTime) -> String {
    format!("{}T{}:{:02}", day(at), clock(at), at.second())
}

/// "2026-12-07T14:00:05+09:00": a moment of a record, its place on the globe with it.
pub fn zoned_second(seconds: i64) -> String {
    let at = Timestamp::from_second(seconds).unwrap_or(Timestamp::UNIX_EPOCH);
    let offset = TimeZone::system().to_offset(at).seconds();
    let (hours, minutes) = (offset.abs().div_euclid(3600), offset.abs().rem_euclid(3600));
    let sign = if offset < 0 { '-' } else { '+' };
    let minutes = minutes.div_euclid(60);
    format!(
        "{}{sign}{hours:02}:{minutes:02}",
        iso_second(local(seconds))
    )
}

/// "2026-11-30 14:00 ~ 2026-12-07 14:00"
pub fn period(start: DateTime, end: DateTime) -> String {
    format!("{} ~ {}", minute(start), minute(end))
}

/// "2026-11-30 ~ 2026-12-06": whole days, the end the midnight after the last.
pub fn days(start: DateTime, end: DateTime) -> String {
    let last = end.yesterday().unwrap_or(end);
    format!("{} ~ {}", day(start), day(last))
}

/// "2026-12-09(수) 02:00": a moment people plan by, the weekday beside the date.
pub fn weekday_minute(at: DateTime, language: Language) -> String {
    let names = match language {
        Language::Korean => WEEKDAYS,
        Language::English => WEEKDAYS_EN,
    };
    let number = usize::try_from(at.weekday().to_monday_zero_offset()).unwrap_or(0);
    format!(
        "{}({}) {}",
        day(at),
        names.get(number).unwrap_or(&""),
        clock(at)
    )
}

/// How [`moment`] writes another day.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OtherDay {
    Date,
    Weekday(Language),
}

/// "14:00" on the day of `now`, else the date with it: a clock alone is read as that day's.
pub fn moment(at: DateTime, now: DateTime, other: OtherDay) -> String {
    if at.date() == now.date() {
        return clock(at);
    }
    match other {
        OtherDay::Date => minute(at),
        OtherDay::Weekday(language) => weekday_minute(at, language),
    }
}

/// "2026-W49": an ISO week, for a key that holds one.
pub fn week(at: DateTime) -> String {
    let week = at.date().iso_week_date();
    format!("{}-W{:02}", week.year(), week.week())
}

/// "2026-11": a calendar month.
pub fn month(at: DateTime) -> String {
    format!("{:04}-{:02}", at.year(), at.month())
}
