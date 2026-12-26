//! The two background checks' schedules and rates: read, compared and set.
//!
//! A start is the schedule's anchor: set when the mode or the period changes, never compared
//! after, since the controller moves its next start at each run.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::number::truncate;
use ct_text::text::repr;

use super::answered;
use super::config::Config;
use super::drives::letters;
use crate::raid_metrics::rows::{number, properties, rate};
use crate::said::{field, said};
use crate::storcli::{Storcli, at};

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Check {
    ConsistencyCheck,
    PatrolRead,
}

impl Check {
    pub(super) fn name(self) -> &'static str {
        match self {
            Check::PatrolRead => "patrol_read",
            Check::ConsistencyCheck => "consistency_check",
        }
    }

    /// storcli's word for it.
    pub(super) fn word(self) -> &'static str {
        match self {
            Check::PatrolRead => "patrolread",
            Check::ConsistencyCheck => "cc",
        }
    }

    pub(super) fn modes(self) -> &'static [&'static str] {
        match self {
            Check::PatrolRead => &["auto", "manual", "off"],
            // One drive at a time, all at once.
            Check::ConsistencyCheck => &["seq", "conc", "off"],
        }
    }

    fn mode_row(self) -> &'static str {
        match self {
            Check::PatrolRead => "PR Mode",
            Check::ConsistencyCheck => "CC Operation Mode",
        }
    }

    fn delay_row(self) -> &'static str {
        match self {
            Check::PatrolRead => "PR Execution Delay",
            Check::ConsistencyCheck => "CC Execution Delay",
        }
    }

    fn rate_word(self) -> &'static str {
        match self {
            Check::PatrolRead => "prrate",
            Check::ConsistencyCheck => "ccrate",
        }
    }
}

/// This tool's word for a mode of storcli's.
pub(super) fn mode_of(text: &str) -> Option<&'static str> {
    Some(match letters(text).as_str() {
        "auto" => "auto",
        "manual" => "manual",
        "disable" | "disabled" | "off" => "off",
        "concurrent" => "conc",
        "sequential" => "seq",
        _ => return None,
    })
}

/// A number the config gives, or the null it was given for one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Figure {
    Whole(i64),
    Null,
}

impl fmt::Display for Figure {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Figure::Whole(number) => write!(f, "{number}"),
            Figure::Null => f.write_str("None"),
        }
    }
}

/// What is declared of a check; what is not is left as the controller has it.
#[derive(Debug, Clone, Default)]
pub(super) struct Schedule {
    pub(super) mode: Option<&'static str>,
    pub(super) delay_hours: Option<Figure>,
    pub(super) start: Option<String>,
    pub(super) rate: Option<Figure>,
}

/// What a schedule sets and the controller shows.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Part {
    DelayHours,
    Mode,
    Rate,
}

impl Schedule {
    pub(super) fn is_on(&self) -> bool {
        self.mode.is_some_and(|mode| mode != "off")
    }

    /// Each part that is declared and compared, by name; of a check that is off its delay says
    /// nothing.
    fn wants(&self) -> Vec<(Part, String)> {
        let delay = self.delay_hours.filter(|_| self.mode != Some("off"));
        let parts = [
            (Part::DelayHours, delay.map(|hours| hours.to_string())),
            (Part::Mode, self.mode.map(str::to_owned)),
            (Part::Rate, self.rate.map(|rate| rate.to_string())),
        ];
        let declared = parts.into_iter();
        declared
            .filter_map(|(part, wants)| Some((part, wants?)))
            .collect()
    }

    /// storcli's arguments that set the parts that differ.
    pub(super) fn commands(
        &self,
        check: Check,
        parts: &BTreeSet<Part>,
    ) -> Result<Vec<Vec<String>>, Failure> {
        let words = |words: &[&str]| words.iter().map(|&word| word.to_owned()).collect();
        let mut found: Vec<Vec<String>> = Vec::new();
        if parts.contains(&Part::Mode) || parts.contains(&Part::DelayHours) {
            // BUG(port): a period declared without a mode is a failure with no words of its own.
            let mode = self
                .mode
                .ok_or_else(|| crate::said::died(super::NAME, "'mode'"))?;
            let delay = self.delay_hours.map(|hours| hours.to_string());
            let delay = format!("delay={}", delay.unwrap_or_default());
            let start = self.start.as_deref().unwrap_or_default();
            let (day, hour) = start.split_once(' ').unwrap_or_default();
            let start = format!("starttime={day}");
            match (check, mode) {
                (Check::PatrolRead, "off") => found.push(words(&["set", "patrolread=off"])),
                (Check::PatrolRead, mode) => {
                    let mode = format!("mode={mode}");
                    found.push(words(&["set", "patrolread=on", &mode]));
                    found.push(words(&["set", "patrolread", &delay]));
                    found.push(words(&["set", "patrolread", &start, hour]));
                }
                (Check::ConsistencyCheck, "off") => found.push(words(&["set", "cc=off"])),
                (Check::ConsistencyCheck, mode) => {
                    found.push(words(&["set", &format!("cc={mode}"), &delay, &start, hour]));
                }
            }
        }
        if let Some(rate) = self.rate.filter(|_| parts.contains(&Part::Rate)) {
            let rate = format!("{}={rate}", check.rate_word());
            found.push(words(&["set", &rate]));
        }
        Ok(found)
    }
}

/// A part of a check's schedule a controller has otherwise.
#[derive(Debug, Clone)]
pub(super) struct Differs {
    controller: String,
    check: Check,
    part: Part,
    has: String,
    wants: String,
}

impl fmt::Display for Differs {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let part = match self.part {
            Part::DelayHours => "delay_hours",
            Part::Mode => "mode",
            Part::Rate => "rate",
        };
        let place = at(&self.controller, "");
        let (check, has, wants) = (self.check.name(), &self.has, &self.wants);
        write!(f, "{place} {check} {part}: {has}, wanted {wants}")
    }
}

/// What a controller has of a check.
struct State {
    mode: &'static str,
    delay_hours: i64,
    rate: i64,
}

fn state(storcli: &Storcli, controller: &str, check: Check) -> Result<State, Failure> {
    let word = check.word();
    let shown = properties(Some(&answered(storcli, controller, &["show", word])?));
    let (mode_row, delay_row) = (check.mode_row(), check.delay_row());
    let mode = mode_of(&field(&shown, mode_row));
    let delay = number(shown.get(delay_row));
    let place = at(controller, "");
    let Some((mode, delay)) = mode.zip(delay) else {
        return Err(Failure::CannotRun(format!(
            "storcli {place} show {word}: {} {}, {} {}: not read as expected; capture its J output and fix cluster_tools.raid_policy",
            repr(mode_row),
            shown.get(mode_row).repr(),
            repr(delay_row),
            shown.get(delay_row).repr()
        )));
    };
    let word = check.rate_word();
    let shown = properties(Some(&answered(storcli, controller, &["show", word])?));
    let rate = rate(&shown).ok_or_else(|| {
        Failure::CannotRun(format!(
            "storcli {place} show {word}: no rate row read; capture its J output"
        ))
    })?;
    Ok(State {
        mode,
        delay_hours: truncate(delay),
        rate: truncate(rate),
    })
}

/// Each declared part of the schedules that differs, by check and controller.
pub(super) fn differing(config: &Config, controllers: &[String]) -> Result<Vec<Differs>, Failure> {
    let mut found = Vec::new();
    for check in [Check::PatrolRead, Check::ConsistencyCheck] {
        let wants = config.schedule(check).wants();
        if wants.is_empty() {
            continue;
        }
        for controller in controllers {
            let state = state(&config.storcli, controller, check)?;
            for (part, wants) in &wants {
                let has = match part {
                    Part::DelayHours => state.delay_hours.to_string(),
                    Part::Mode => state.mode.to_owned(),
                    Part::Rate => state.rate.to_string(),
                };
                if has != *wants {
                    found.push(Differs {
                        controller: controller.clone(),
                        check,
                        part: *part,
                        has,
                        wants: wants.clone(),
                    });
                }
            }
        }
    }
    Ok(found)
}

/// The parts that differ of each check of each controller, in order.
pub(super) fn by_check(differ: &[Differs]) -> Vec<(String, Check, BTreeSet<Part>)> {
    let mut found: BTreeMap<(&str, Check), BTreeSet<Part>> = BTreeMap::new();
    for one in differ {
        found
            .entry((&one.controller, one.check))
            .or_default()
            .insert(one.part);
    }
    let each = found.into_iter();
    each.map(|((controller, check), parts)| (controller.to_owned(), check, parts))
        .collect()
}

/// A value of a row, as a message shows it.
pub(super) fn shown(rows: &Json, name: &str) -> String {
    rows.find(name)
        .map_or_else(|| "None".to_owned(), Json::repr)
}

/// The words of a row's value, lower case.
pub(super) fn lower(rows: &Json, name: &str) -> String {
    let value = rows.get(name);
    if value.truthy() {
        said(value).to_lowercase()
    } else {
        String::new()
    }
}
