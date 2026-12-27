//! The day's storage message, and the messages to people about their files: a hard limit reached,
//! files a scratch cleanup will remove, files it removed.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use ct_notify::notices::{Mark, Memory, When, attempt, due};
use ct_notify::slack::{Error as SlackError, Page, Slack};
use ct_storage::scratch_space::{Unit, removed_record, removed_units};
use ct_sys::exits::Failure;
use ct_sys::files::write_textfile;
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::{float, truncate};
use ct_usage::disk_report::{
    PURGE_FORGET, Purge, Removed, Report, Row, Told, over_warn, projects_owned, purge_told_at,
    purge_told_metrics,
};
use indexmap::IndexMap;

use super::kept::Kept;
use super::period::{day_span, last_day};
use super::{DISK_KEY, PROGRAM, Reports, STANDING, joined, journal, label, went_on};
use crate::words;

const RULE: &str = "scratch-purge";

/// The notices one run of the alerts has to tell besides theirs, with the record each is noted in.
pub(super) struct Due {
    pub kept: Kept,
    pub told: Map,
    /// By login: the rule, the notice's key and its text.
    pub people: IndexMap<String, Vec<(&'static str, String, String)>>,
}

impl Due {
    pub(super) fn save(&self) -> Result<(), Failure> {
        self.kept.save_as([("told", Json::Map(self.told.clone()))])
    }
}

/// Every key told that is a time.
fn told(record: &Map) -> Told {
    let each = record.iter().map(|(key, at)| (key.to_string(), at.clone()));
    each.collect()
}

impl Reports<'_> {
    /// The storage message of the last day that ended, or of the one asked for: what its end left,
    /// by what Prometheus held then, and what changed since its midnight. The card names everyone
    /// past a level and tells nobody. A run that comes late, or again, draws the same.
    pub(super) fn disk(&self) -> Result<(), Failure> {
        let day = self.asked.day.clone();
        let day = day.unwrap_or_else(|| last_day(time::now()));
        let (card, thread, about) = if self.config.sources.is_empty() {
            let (start, end) = day_span(&day, None);
            let report = Report::collect(&self.prometheus(), end, Some(start), self.site)?;
            let Some(report) = report else {
                output::write(&format!(
                    "{PROGRAM}: no disk usage is counted anywhere (roles/disk_quota); nothing to post\n"
                ))?;
                return Ok(());
            };
            let (people, stale_days) = (&self.config.people, self.config.stale_days);
            let card = report.card(&day, people, stale_days, self.site);
            let card = card.map_err(label)?;
            let page = Page {
                text: card.text,
                blocks: card.blocks,
            };
            (page, card.thread, Map::new())
        } else {
            self.site_disks(&day)?
        };
        let mut slack = self.client();
        if self.asked.is_preview() {
            return self.post_thread(&mut slack, &card, &thread).map(drop);
        }
        self.keep_disk(&mut slack, &day, &card, &thread, about)
    }

    /// Keeps a day's one storage message.
    pub(super) fn keep_disk(
        &self,
        slack: &mut Slack,
        day: &str,
        card: &Page,
        thread: &[Page],
        about: Map,
    ) -> Result<(), Failure> {
        let key = format!("{DISK_KEY} {day}");
        let record = self.keep(slack, &key, card, Some(thread), None, about)?;
        self.pin_reports(slack, &record)
    }

    /// What calls a person of what the reports' runs found, at an hour people are up: the files a
    /// scratch cleanup will remove, then the administrators' notice of repeated idle GPU use. One
    /// that fails stops no other.
    pub(super) fn morning(&self) -> Result<(), Failure> {
        let (mut slack, now) = (self.client(), time::now());
        let kept = Kept::beside(self, "disk.json")?;
        let mut users = kept.map("users");
        let (mut purge_told, mut missed) = (kept.map("purge_told"), kept.map("purge_missed"));
        let mut repeated = kept.map("repeated");
        let mut failures = Vec::new();
        let save = |users: &Map, purge_told: &Map, missed: &Map, repeated: &Map| {
            let map = |map: &Map| Json::Map(map.clone());
            kept.save_as([
                ("users", map(users)),
                ("purge_told", map(purge_told)),
                ("purge_missed", map(missed)),
                ("repeated", map(repeated)),
            ])
        };
        if self.config.makes_notices() {
            let marks = (&mut purge_told, &mut missed);
            let save = |users: &Map, told: &Map, missed: &Map| save(users, told, missed, &repeated);
            let done = self.purge_notices(&mut slack, &mut users, marks, now, &save);
            let failed = went_on(done, &mut failures, |why| {
                format!("the scratch cleanup's notices: {why}")
            })?;
            failures.extend(failed.unwrap_or_default());
        }
        let done = self.repeated_idle(&mut slack, &mut repeated, now);
        went_on(done, &mut failures, |why| {
            format!("the notice of repeated idle GPU use: {why}")
        })?;
        if !self.asked.is_preview() {
            save(&users, &purge_told, &missed, &repeated)?;
        }
        joined(&failures)
    }

    /// Tells each person once per date of the files a scratch cleanup lists for removal, and again
    /// a week apart when their list grew: it removes a file only once a notice reached its owner.
    /// One nobody got is tried again each run; the failures. `save` writes the record as each is told, so that a
    /// run that ends in between tells nobody again.
    fn purge_notices(
        &self,
        slack: &mut Slack,
        users: &mut Map,
        (told_at, missed): (&mut Map, &mut Map),
        now: f64,
        save: &dyn Fn(&Map, &Map, &Map) -> Result<(), Failure>,
    ) -> Result<Vec<String>, Failure> {
        let mut failures = Vec::new();
        let listed = Purge::collect(&self.prometheus())?;
        // A cleanup on report removes nothing, so nobody is told of it.
        let entries: BTreeMap<String, (&(String, String), &Purge)> = listed
            .iter()
            .filter(|(_, purge)| purge.enforced)
            .map(|(person, purge)| (purge.key(person), (person, purge)))
            .collect();
        let current: Vec<&str> = entries.keys().map(String::as_str).collect();
        let memory = Memory {
            clear: Some(PURGE_FORGET),
            seen: false,
        };
        let new = due(&current, told_at, &now.into(), memory);
        let mut keys: BTreeSet<String> = new.into_iter().map(str::to_owned).collect();
        let last = purge_told_at(&told(told_at));
        let again = entries
            .iter()
            .filter(|(_, (person, purge))| purge.is_due_again(last.get(*person).copied(), now));
        let again: BTreeSet<&String> = again.map(|(key, _)| key).collect();
        missed.retain(|key, _| entries.contains_key(key));
        keys.extend(again.iter().map(|key| (*key).clone()));
        keys.extend(missed.keys().map(str::to_owned));
        if self.asked.is_preview() {
            return Ok(failures);
        }
        for key in keys {
            let Some((person, purge)) = entries.get(&key) else {
                continue;
            };
            // Until a notice of its own reached them, the one before stands for what it told of.
            let earlier = again.contains(&key).then(|| told_at.remove(&key)).flatten();
            let text = purge.message();
            let events = [(RULE.to_owned(), key.clone())];
            let mut send = || self.send(slack, users, &person.1, RULE, &[(RULE, &text)], &events);
            let mut marks = [Mark {
                key: &key,
                times: &mut *told_at,
                missed: &mut *missed,
            }];
            let send: Option<&mut dyn FnMut() -> Result<(), SlackError>> =
                if self.config.token.is_empty() {
                    None
                } else {
                    Some(&mut send)
                };
            let error = attempt(&mut marks, &truncate(now).into(), send, When::Delivered);
            let error = match error {
                Some(stop) if stop.is_stop() => return Err(stop.into()),
                error => error,
            };
            if let Some(earlier) = earlier.filter(|_| error.is_some()) {
                told_at.insert(key.as_str(), earlier);
            }
            save(users, told_at, missed)?;
            if let Some(error) = error
                && !matches!(error, SlackError::NotDelivered { .. })
            {
                failures.push(format!("scratch cleanup notice {key}: {error}"));
            }
        }
        let path = &self.config.purge_told_textfile;
        if !path.is_empty() {
            let missed: Vec<String> = missed.keys().map(str::to_owned).collect();
            let metrics = purge_told_metrics(&told(told_at), &missed);
            if let Err(why) = write_textfile(Path::new(path), &metrics, None) {
                let why = words::of(&why);
                failures.push(format!(
                    "writing the record of the scratch cleanup notices: {why}"
                ));
            }
        }
        Ok(failures)
    }

    /// The hard limits reached that are due a message: when one starts, and again only after it
    /// cleared. None where no disk usage is counted.
    pub(super) fn disk_due(&self, now: f64) -> Result<Option<Due>, Failure> {
        let Some(report) = Report::collect(&self.prometheus(), now, None, self.site)? else {
            return Ok(None);
        };
        let kept = Kept::beside(self, "disk-notices.json")?;
        let mut told = if kept.state.contains_key("told") {
            kept.map("told")
        } else {
            // The daily run's record of before, so that nobody is told again for the move.
            Kept::beside(self, "disk.json")?.map("told")
        };
        let rows = over_warn(&report).into_iter().filter(Row::is_told);
        let owned = projects_owned(&report, None)
            .into_iter()
            .filter(Row::is_told);
        let mut texts: Vec<(String, String, String)> = rows
            .map(|row| {
                (
                    row.holder.name.clone(),
                    row.key(),
                    row.message(self.config.holds),
                )
            })
            .collect();
        texts.extend(owned.map(|row| {
            let owner = row.owner.unwrap_or_default().to_owned();
            (owner, row.key(), row.project_message(&report))
        }));
        let keys: Vec<&str> = texts.iter().map(|(_, key, _)| key.as_str()).collect();
        let new = due(&keys, &mut told, &now.into(), STANDING);
        let new: BTreeSet<String> = new.into_iter().map(str::to_owned).collect();
        let mut people: IndexMap<String, Vec<(&'static str, String, String)>> = IndexMap::new();
        for (user, key, text) in texts {
            if new.contains(&key) {
                people.entry(user).or_default().push(("disk", key, text));
            }
        }
        Ok(Some(Due { kept, told, people }))
    }

    /// The removals of a scratch cleanup that are due a message: each run that removed someone's
    /// files, once, with the units it removed where the host's own record of that run is read.
    pub(super) fn purged_due(&self, now: f64) -> Result<Due, Failure> {
        let done = Removed::collect(&self.prometheus())?;
        let kept = Kept::beside(self, "purged.json")?;
        let mut told = kept.map("told");
        let entries: BTreeMap<String, (&(String, String), &Removed)> = done
            .iter()
            .map(|(person, removed)| (removed.key(person), (person, removed)))
            .collect();
        let current: Vec<&str> = entries.keys().map(String::as_str).collect();
        let memory = Memory {
            clear: Some(PURGE_FORGET),
            seen: false,
        };
        let new = due(&current, &mut told, &now.into(), memory);
        let mut records: BTreeMap<&str, Option<Json>> = BTreeMap::new();
        let mut people: IndexMap<String, Vec<(&'static str, String, String)>> = IndexMap::new();
        for key in new {
            let Some(((host, user), removed)) = entries.get(key) else {
                continue;
            };
            let record = records.entry(host).or_insert_with(|| self.record_on(host));
            let units = record
                .as_ref()
                .map(|record| units_of(record, host, user, removed.at));
            let units: Vec<Unit> = units.flatten().unwrap_or_default();
            let named = units
                .iter()
                .map(|unit| (unit.part.as_str(), float(unit.bytes)));
            let text = removed.message(named);
            let own = people.entry(user.clone()).or_default();
            own.push((RULE, key.to_owned(), text));
        }
        Ok(Due { kept, told, people })
    }

    /// The record of the last cleanup on a host, None where none is configured or it cannot be read.
    fn record_on(&self, host: &str) -> Option<Json> {
        if !self.config.scratch_removed.truthy() {
            return None;
        }
        match removed_record(&self.config.scratch_removed, host) {
            Ok(record) => Some(record),
            Err(why) => {
                journal(&format!(
                    "the scratch cleanup's record on {host} could not be read ({why}): its DMs name no unit"
                ));
                None
            }
        }
    }
}

fn units_of(record: &Json, host: &str, user: &str, at: f64) -> Option<Vec<Unit>> {
    let units = removed_units(record, user, at);
    if units.is_none() {
        let holds = record
            .find("at")
            .map_or_else(|| "None".to_owned(), Json::repr);
        journal(&format!(
            "the scratch cleanup's record on {host} is not of its run at {} (it holds {holds}): \
             the DM to {user} names no unit",
            truncate(at)
        ));
    }
    units
}
