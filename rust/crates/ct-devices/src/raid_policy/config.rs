//! The declared policy, each setting checked before anything is asked or set.

use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use indexmap::IndexMap;

use super::drives::Setting;
use super::schedule::{Check, Figure, Schedule};
use crate::storcli::Storcli;

/// The settings declared for a drive, in the order they stand in the config.
pub(super) type Settings = IndexMap<Setting, String>;

pub(super) struct Config {
    pub(super) storcli: Storcli,
    /// The policy of every virtual drive.
    pub(super) every: Settings,
    /// What goes before it for one, by its number or its device.
    pub(super) own: IndexMap<String, Settings>,
    pub(super) patrol_read: Schedule,
    pub(super) consistency_check: Schedule,
    pub(super) one_at_a_time: bool,
}

/// The highest rate a check may be declared unless the config says another: a high one takes
/// the drives' time from what the host reads and writes.
const RATE_MAX: i64 = 30;
/// How many hours apart the two checks start at least, unless the config says.
const GAP_HOURS: i64 = 72;

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[("storcli", Kind::Text), ("vd", Kind::Map)],
                optional: &[
                    ("vds", Kind::Map),
                    ("patrol_read", Kind::Map),
                    ("consistency_check", Kind::Map),
                    ("rate_max", Kind::Whole),
                    ("gap_hours", Kind::Whole),
                    ("one_at_a_time", Kind::Flag),
                ],
                retired: &[],
            },
        )?;
        let config = Json::Map(config);
        let checked = Checked { path };
        let every = checked.settings("vd", config.get("vd"))?;
        let own = config.get("vds").as_map().into_iter().flatten();
        let own = own
            .map(|(name, settings)| {
                let settings = checked.settings(&format!("vds[{name}]"), settings)?;
                Ok((name.to_owned(), settings))
            })
            .collect::<Result<_, Failure>>()?;
        let rate_max = config.get("rate_max").as_int().unwrap_or(RATE_MAX);
        let gap = config.get("gap_hours").as_int().unwrap_or(GAP_HOURS);
        let schedule = |check: Check| {
            let declared = config.get(check.name()).as_map().cloned();
            checked.schedule(check, &declared.unwrap_or_default(), rate_max)
        };
        let patrol_read = schedule(Check::PatrolRead)?;
        let consistency_check = schedule(Check::ConsistencyCheck)?;
        checked.apart(&patrol_read, &consistency_check, gap)?;
        Ok(Config {
            storcli: Storcli(config.get("storcli").text().to_owned()),
            every,
            own,
            patrol_read,
            consistency_check,
            one_at_a_time: config.get("one_at_a_time").truthy(),
        })
    }

    pub(super) fn schedule(&self, check: Check) -> &Schedule {
        match check {
            Check::PatrolRead => &self.patrol_read,
            Check::ConsistencyCheck => &self.consistency_check,
        }
    }
}

/// The checks of a config, whose refusals name its file.
struct Checked<'a> {
    path: &'a str,
}

impl Checked<'_> {
    fn wrong(&self, what: &str) -> Failure {
        Failure::CannotRun(format!("{}: {what}", self.path))
    }

    fn settings(&self, place: &str, declared: &Json) -> Result<Settings, Failure> {
        let Some(declared) = declared.as_map() else {
            return Err(self.wrong(&format!("{place} is a map of settings")));
        };
        let mut found = Settings::new();
        for (name, value) in declared {
            let Some(setting) = Setting::ALL.into_iter().find(|s| s.name() == name) else {
                return Err(self.wrong(&format!(
                    "{place}.{name} is no setting (one of {})",
                    Setting::ALL.map(Setting::name).join(", ")
                )));
            };
            if setting == Setting::Write && value.as_str() == Some("AWB") {
                return Err(self.wrong(&format!(
                    "{place}.write AWB (always write-back) keeps writing back with no CacheVault or BBU: a power cut loses what the cache held and can corrupt the filesystem. WB writes back whenever the cache is protected"
                )));
            }
            let allowed = setting.values();
            let known = |value: &&str| allowed.iter().any(|(own, _)| own == value);
            let Some(value) = value.as_str().filter(known) else {
                let allowed: Vec<&str> = allowed.iter().map(|&(own, _)| own).collect();
                return Err(self.wrong(&format!(
                    "{place}.{name} is {}, not one of {}",
                    value.repr(),
                    allowed.join(", ")
                )));
            };
            found.insert(setting, value.to_owned());
        }
        Ok(found)
    }

    fn schedule(&self, check: Check, declared: &Map, rate_max: i64) -> Result<Schedule, Failure> {
        let name = check.name();
        let mut unknown: Vec<&str> = declared
            .keys()
            .filter(|key| !["mode", "delay_hours", "start", "rate"].contains(key))
            .collect();
        unknown.sort_unstable();
        if let Some(key) = unknown.first() {
            return Err(self.wrong(&format!(
                "{name}.{key} is no setting (mode, delay_hours, start, rate)"
            )));
        }
        let mut schedule = Schedule::default();
        if let Some(mode) = declared.get("mode") {
            let known = check
                .modes()
                .iter()
                .find(|own| Some(**own) == mode.as_str());
            schedule.mode = Some(known.copied().ok_or_else(|| {
                self.wrong(&format!(
                    "{name}.mode is one of {}, not {}",
                    check.modes().join(", "),
                    mode.repr()
                ))
            })?);
        }
        let whole = |key: &str, fits: &dyn Fn(i64) -> bool| match declared.get(key) {
            None => Some(None),
            // BUG(port): a null passes here, and is set as "None" on the controller.
            Some(Json::Null) => Some(Some(Figure::Null)),
            Some(value) => value
                .as_int()
                .filter(|&n| fits(n))
                .map(|n| Some(Figure::Whole(n))),
        };
        schedule.delay_hours = whole("delay_hours", &|hours| hours >= 1).ok_or_else(|| {
            self.wrong(&format!(
                "{name}.delay_hours is a whole number of hours, 1 or more"
            ))
        })?;
        if let Some(start) = declared.get("start") {
            let text = start.as_str().filter(|text| Start::of(text).is_some());
            schedule.start = Some(
                text.ok_or_else(|| {
                    self.wrong(&format!(
                        "{name}.start is \"YYYY/MM/DD HH\", not {}",
                        start.repr()
                    ))
                })?
                .to_owned(),
            );
        }
        schedule.rate = whole("rate", &|rate| (1..=rate_max).contains(&rate)).ok_or_else(|| {
            self.wrong(&format!(
                "{name}.rate is a percent from 1 to rate_max ({rate_max})"
            ))
        })?;
        if schedule.is_on() && (schedule.delay_hours.is_none() || schedule.start.is_none()) {
            return Err(self.wrong(&format!("{name} on needs its delay_hours and start")));
        }
        Ok(schedule)
    }

    /// With both on they share one period and start so many hours apart, both ways round, so a
    /// scheduled run of one never starts beside the other's.
    fn apart(&self, patrol: &Schedule, check: &Schedule, gap: i64) -> Result<(), Failure> {
        if !(patrol.is_on() && check.is_on()) {
            return Ok(());
        }
        if patrol.delay_hours != check.delay_hours {
            return Err(self.wrong(
                "patrol_read and consistency_check on together share one delay_hours, so their starts stay apart",
            ));
        }
        let Some(Figure::Whole(period)) = patrol.delay_hours else {
            return Ok(());
        };
        let hours = |schedule: &Schedule| {
            let start = schedule.start.as_deref().and_then(Start::of);
            start.map_or(Ok(0), Start::hours)
        };
        // BUG(port): a start of a month 13 is a failure with no words of its own.
        let unforeseen = |why: String| crate::said::died(super::NAME, &why);
        let apart = (hours(check).map_err(unforeseen)? - hours(patrol).map_err(unforeseen)?)
            .rem_euclid(period);
        if !(gap..=period - gap).contains(&apart) {
            return Err(self.wrong(&format!(
                "the consistency check starts {apart} hours after the patrol read in a {period}-hour period: keep them gap_hours ({gap}) apart both ways round"
            )));
        }
        Ok(())
    }
}

/// A start as it is written, "2026/12/28 03", by the controller's own clock.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Start {
    year: i64,
    month: i64,
    day: i64,
    hour: i64,
}

impl Start {
    fn of(text: &str) -> Option<Self> {
        let mut rest = text;
        let mut figure = |digits: usize, before: &str| {
            let after = rest.strip_prefix(before)?;
            let end = after
                .char_indices()
                .nth(digits)
                .map_or(after.len(), |(at, _)| at);
            let (number, tail) = after.split_at(end);
            rest = tail;
            ct_text::number::parse_int(number)
                .filter(|_| number.chars().count() == digits && ct_text::text::all_digits(number))
        };
        let start = Start {
            year: figure(4, "")?,
            month: figure(2, "/")?,
            day: figure(2, "/")?,
            hour: figure(2, " ")?,
        };
        rest.is_empty().then_some(start)
    }

    /// Hours since 1970 by the calendar alone. A day past its month's end counts on.
    fn hours(self) -> Result<i64, String> {
        if self.year == 0 {
            return Err("year 0 is out of range".to_owned());
        }
        let first = i16::try_from(self.year)
            .ok()
            .zip(i8::try_from(self.month).ok())
            .and_then(|(year, month)| jiff::civil::Date::new(year, month, 1).ok())
            .ok_or("month must be in 1..12")?;
        let days = first.duration_since(jiff::civil::Date::constant(1970, 1, 1));
        Ok(days.as_hours() + (self.day - 1) * 24 + self.hour)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_start_counts_its_hours_by_the_calendar() {
        let hours = |text| Start::of(text).map(Start::hours);
        assert_eq!(hours("1970/01/02 03"), Some(Ok(27)));
        assert_eq!(hours("1970/01/32 00"), hours("1970/02/01 00"));
        assert_eq!(hours("2026/12/28"), None);
        assert_eq!(hours("2026/12/28 03:00"), None);
        assert!(hours("2026/13/01 00").is_some_and(|hours| hours.is_err()));
    }
}
