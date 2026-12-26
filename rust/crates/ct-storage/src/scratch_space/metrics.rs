//! What a run found and did, as metrics.

use std::collections::BTreeMap;

use ct_prom::textfile::{Series, render};
use ct_text::number::{float_repr, round_to, truncate};
use ct_walk::{Candidate, Folders, SIZED_TOP, candidate_values, project_values};

use super::config::Config;
use super::plan::Plan;
use super::remove::Done;
use super::walk::Found;
use crate::names;

/// What there is to say of a run beside its plan.
pub(super) struct Run<'r> {
    pub(super) found: &'r Found,
    pub(super) done: &'r Done,
    pub(super) candidates: &'r [Candidate],
    pub(super) folders: &'r Folders,
    pub(super) clock_known: bool,
}

/// A person's units with a removal date.
#[derive(Debug, Default)]
struct Due {
    files: i64,
    bytes: i64,
    /// The earliest date.
    next: Option<f64>,
    deferred: i64,
    /// When the newest date was given.
    dated: f64,
}

struct Values(BTreeMap<Series, String>);

impl Values {
    fn put(&mut self, name: &str, value: i64) {
        self.write(name, value.to_string());
    }

    fn write(&mut self, name: &str, value: String) {
        self.0
            .insert(Series::new(&format!("scratch_space_{name}"), &[]), value);
    }

    fn of(&mut self, user: &str, name: &str, value: i64) {
        let series = Series::new(&format!("scratch_space_purge_{name}"), &[("user", user)]);
        self.0.insert(series, value.to_string());
    }
}

/// The textfile of a run.
pub(super) fn text(config: &Config, plan: &Plan, run: &Run<'_>, now: f64) -> String {
    let done = run.done;
    let sized = run.folders.sized(SIZED_TOP);
    let mut values = Values(candidate_values(&config.root, run.candidates, now, &sized));
    if run.clock_known && config.projects_kept {
        let uses = run.folders.under(&config.projects);
        values
            .0
            .extend(project_values(&config.root, &uses, config.stale_days));
    }
    let mut people: BTreeMap<&str, ((i64, i64), Option<Due>)> = BTreeMap::new();
    for entry in plan.values() {
        let (listed, due) = people.entry(&entry.user).or_default();
        listed.0 += entry.files;
        listed.1 += entry.bytes;
        let Some(date) = entry.due else {
            continue;
        };
        let due = due.get_or_insert_default();
        due.files += entry.files;
        due.bytes += entry.bytes;
        due.next = Some(due.next.map_or(date, |next| next.min(date)));
        if entry.deferred().is_some() {
            due.deferred += entry.files;
        }
        due.dated = due.dated.max(entry.dated.unwrap_or(0.0));
    }
    for (user, ((files, bytes), due)) in people {
        values.of(user, "listed_files", files);
        values.of(user, "listed_bytes", bytes);
        let Some(due) = due else {
            continue;
        };
        values.of(user, "due_files", due.files);
        values.of(user, "deferred_files", due.deferred);
        values.of(user, "due_bytes", due.bytes);
        let next = truncate(due.next.unwrap_or(0.0));
        values.of(user, "next_timestamp_seconds", next);
        values.of(user, "listed_timestamp_seconds", truncate(due.dated));
        let untold = done.untold.get(user).copied().unwrap_or(0);
        values.of(user, "untold_files", untold);
    }
    for (user, mine) in &done.people {
        values.of(user, "user_removed_files", mine.files);
        values.of(user, "user_removed_bytes", mine.bytes);
        values.of(user, "user_removed_timestamp_seconds", truncate(now));
    }
    let on = i64::from;
    let level = |level: Option<f64>| level.map_or_else(|| "0".to_owned(), float_repr);
    values.put("purge_notice_known", on(done.known));
    values.write(
        "purge_above_fill",
        level(config.fill.map(|fill| fill.above)),
    );
    values.write(
        "purge_down_to_fill",
        level(config.fill.map(|fill| fill.down_to)),
    );
    if let Some(fill) = done.fill {
        values.write("purge_fill_ratio", float_repr(round_to(fill, 4)));
    }
    values.put("purge_removed_files", done.removed.files);
    values.put("purge_removed_bytes", done.removed.bytes);
    values.put("purge_would_remove_files", done.would.files);
    values.put("purge_would_remove_bytes", done.would.bytes);
    values.put("purge_enforced", on(config.acts()));
    let clock = [("clock", config.clock_name())];
    values.0.insert(
        Series::new("scratch_space_purge_clock_known", &clock),
        on(run.clock_known).to_string(),
    );
    values.put("purge_scanned_files", run.found.scanned);
    values.put("purge_truncated", on(run.found.truncated));
    values.put("purge_stale_days", config.stale_days);
    values.put("purge_projects_kept", on(config.projects_kept));
    values.put("last_success_timestamp_seconds", truncate(now));
    names::metrics(&render(&values.0))
}
