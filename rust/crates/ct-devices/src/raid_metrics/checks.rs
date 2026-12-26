//! The series of the background work: patrol reads, consistency checks, their rates and each
//! virtual drive's progress.

use ct_sys::exits::Failure;
use ct_text::json::{Map, object};
use ct_text::text::{all_digits, strip};
use ct_text::{Json, number};

use super::rows::{operations as operation_rows, properties, rate};
use super::{rows, unread};
use crate::clock;
use crate::said::said;
use crate::storcli::{Storcli, at};
use crate::values::Values;

/// One of a controller's two background checks: storcli's word for it, its series' names and the
/// rows of its answer.
pub(super) struct Check {
    pub(super) word: &'static str,
    name: &'static str,
    counter: &'static str,
    mode: &'static str,
    completed: &'static str,
    next: &'static str,
    active: &'static str,
    delay: &'static str,
}

pub(super) const CHECKS: [Check; 2] = [
    Check {
        word: "patrolread",
        name: "patrol_read",
        counter: "patrol_reads_completed",
        mode: "PR Mode",
        completed: "PR iterations completed",
        next: "PR Next Start time",
        active: "PR Current State",
        delay: "PR Execution Delay",
    },
    Check {
        word: "cc",
        name: "consistency_check",
        counter: "consistency_checks_completed",
        mode: "CC Operation Mode",
        completed: "CC Number of iterations",
        next: "CC Next Starttime",
        active: "CC Current State",
        delay: "CC Execution Delay",
    },
];

/// When each check's count of completed runs last rose, as this collector saw it: the
/// controller keeps no date of its last run.
pub(super) struct LastRuns(pub(super) Map);

impl LastRuns {
    /// When the count last changed. The first sight of a check starts the watch now, with a
    /// count or without one (a check that never completes must still come overdue), and so
    /// does a count that fell: a controller replaced.
    fn at(&mut self, key: &str, completed: Option<i64>, now: i64) -> Json {
        let was = self.0.get(key);
        let changed = was.is_none_or(|was| {
            completed.is_some_and(|n| was.get("count").as_float() != Some(number::float(n)))
        });
        if changed {
            let seen = object([("count", completed.into()), ("at", now.into())]);
            self.0.insert(key, seen);
        }
        self.0
            .get(key)
            .map(|was| was.get("at").clone())
            .unwrap_or_default()
    }
}

impl Check {
    pub(super) fn series(
        &self,
        values: &mut Values,
        id: &str,
        data: Option<&Json>,
        last_runs: Option<&mut LastRuns>,
        now: i64,
    ) {
        let shown = properties(data);
        let own = [("controller", id)];
        let named = |what: &str| format!("raid_{}_{what}", self.name);
        let state = shown.get(self.active);
        if *state != Json::Null {
            let state = said(state);
            values.put(&named("active"), &own, state.starts_with("Active"));
            values.put(&named("paused"), &own, state.starts_with("Paused"));
            let drives = strip(&state)
                .strip_prefix("Active ")
                .filter(|count| all_digits(count) && self.name == "patrol_read");
            if let Some(count) = drives.and_then(number::parse_int) {
                values.put("raid_patrol_read_drives_done", &own, count);
            }
        }
        if let Some(hours) = rows::number(shown.get(self.delay)) {
            values.float(&named("delay_hours"), &own, hours);
        }
        let mode = shown.get(self.mode);
        if *mode != Json::Null {
            values.put(
                &named("mode_info"),
                &[("controller", id), ("mode", &said(mode))],
                true,
            );
        }
        if let Some(start) = when(&said(shown.get(self.next))) {
            values.put(&named("next_start_timestamp_seconds"), &own, start);
        }
        let completed = rows::number(shown.get(self.completed)).map(number::truncate);
        if let Some(count) = completed {
            values.put(&format!("raid_{}", self.counter), &own, count);
        }
        let answered = completed.is_some() || shown.find(self.active).is_some();
        if let Some(last_runs) = last_runs.filter(|_| answered) {
            let at = last_runs.at(&format!("{id}/{}", self.name), completed, now);
            values.said(&named("last_success_timestamp_seconds"), &own, said(&at));
        }
    }
}

/// The Unix time of a date as the controller prints it ("12/12/2026, 03:00:00"): its own clock,
/// taken as this host's local time.
fn when(text: &str) -> Option<i64> {
    clock::local(clock::parse(strip(text), "%m/%d/%Y, %H:%M:%S").ok()?)
}

/// The background tasks' rates, each one row of an answer of its own.
pub(super) fn rates(values: &mut Values, storcli: &Storcli, id: &str) -> Result<(), Failure> {
    for (word, name) in [
        ("prrate", "patrol_read"),
        ("ccrate", "consistency_check"),
        ("bgirate", "background_init"),
        ("rebuildrate", "rebuild"),
    ] {
        for part in storcli.optional(&[&at(id, ""), "show", word])? {
            if part.data.is_none() {
                continue;
            }
            match rate(&properties(part.data.as_ref())) {
                Some(percent) => values.float(
                    &format!("raid_{name}_rate_percent"),
                    &[("controller", id)],
                    percent,
                ),
                None => unread(values, id, &format!("show {word}")),
            }
        }
    }
    Ok(())
}

/// Each virtual drive's consistency check and background initialisation.
pub(super) fn operations(values: &mut Values, storcli: &Storcli, id: &str) -> Result<(), Failure> {
    for (word, operation) in [("cc", "consistency_check"), ("bgi", "background_init")] {
        for part in storcli.optional(&[&at(id, "/vall"), "show", word])? {
            if part.data.is_none() {
                continue;
            }
            let Some(rows) = operation_rows(part.data.as_ref()) else {
                unread(values, id, &format!("/vall show {word}"));
                continue;
            };
            for row in rows {
                let drive = said(row.get("VD"));
                let own = [("controller", id), ("vd", &drive), ("operation", operation)];
                let status = crate::said::field(row, "Status").to_lowercase();
                let active = status.starts_with("in progress");
                values.put("raid_vd_operation_active", &own, active);
                // "-" while none runs.
                if let Some(percent) = rows::number(row.get("Progress%")) {
                    values.float("raid_vd_operation_progress_ratio", &own, percent / 100.0);
                }
            }
        }
    }
    Ok(())
}
