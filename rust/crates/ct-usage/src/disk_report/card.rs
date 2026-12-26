//! The daily disk usage report as the status channel has it: a card with a part for each
//! filesystem, and the thread with everyone on it. The channel is a public record: it names people
//! as text and mentions nobody.

use std::collections::BTreeSet;

use ct_notify::cards::{
    BadLabel, Column, Report as Message, grid, note, part, status, sub, titled, top,
};
use ct_notify::emoji::mark;
use ct_notify::slack::Page;
use ct_notify::slack::text::{BAR_WIDTH, bar, escape, pages};
use ct_site::facts::Site;
use ct_sys::time::{day, local, minute};
use ct_term::measure::size;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::number::truncate;

use super::{Disk, Entry, Kind, Place, Report, Row, change, level_text, over_warn};

/// When a host's figures are older than this the report says so.
const STALE: f64 = 3600.0;

/// The report as it is posted.
#[derive(Debug, Clone)]
pub struct Card {
    /// The notification's own text.
    pub text: String,
    pub blocks: Vec<Json>,
    pub thread: Vec<Page>,
}

/// The mark of a level reached: a hard limit acts, a warning level warns.
fn mark_of(kind: Kind) -> String {
    mark(match kind {
        Kind::Hard => "act",
        Kind::Warn => "warn",
    })
}

impl Disk {
    /// What is used of it and its size; None without figures.
    fn used(&self) -> Option<(f64, f64)> {
        let size = self.size.filter(|size| *size != 0.0)?;
        Some((size - self.free?, size))
    }

    /// Its gauge, what is free of it and the day's change.
    fn line(&self) -> String {
        let Some((used, whole)) = self.used() else {
            return format!("`{}` no figures", bar(None, BAR_WIDTH));
        };
        let free = self.free.unwrap_or(0.0);
        let gauge = bar(Some(100.0 * used / whole), BAR_WIDTH);
        let mut line = format!("`{gauge}` {} free of {}", size(free), size(whole));
        if let Some(before) = self.free_before {
            let change = change(used, Some(whole - before));
            line = format!("{line}, {change} in a day");
        }
        line
    }
}

/// Someone past a level, as text, the state's mark first.
fn past_line(row: &Row<'_>) -> String {
    let described = row.describe(Language::English);
    let (mark, name) = (mark_of(row.worst.kind), escape(&row.holder.name));
    format!("- {mark}{name}: {} ({})", described.amount, described.state)
}

/// A level, "-" for none.
fn level(level: f64) -> String {
    if level == 0.0 {
        "-".to_owned()
    } else {
        size(level)
    }
}

/// The people of a place, and everyone else there (root, the services, people who left).
type Users<'r> = (Vec<(&'r str, &'r Entry)>, Vec<(&'r str, &'r Entry)>);

/// What the cards are drawn of, and for whom.
struct Drawn<'r> {
    report: &'r Report,
    /// The roster's active logins; without one everybody is ranked.
    people: &'r BTreeSet<String>,
    site: &'r Site,
}

impl Drawn<'_> {
    fn users(&self, place: &Place) -> Users<'_> {
        let users = self.report.users_on(place).into_iter();
        users.partition(|(user, _)| self.people.is_empty() || self.people.contains(*user))
    }

    /// A place's largest users, "" for none.
    fn top(&self, place: &Place) -> Result<String, BadLabel> {
        let first = usize::try_from(top(self.site)).unwrap_or(usize::MAX);
        let (people, _) = self.users(place);
        let rows = people.iter().take(first);
        let rows: Vec<Vec<String>> = rows
            .map(|(user, entry)| vec![(*user).to_owned(), size(entry.used)])
            .collect();
        if rows.is_empty() {
            return Ok(String::new());
        }
        let columns = [Column::Of("user"), Column::Of("used")];
        sub(&titled("top", ""), &grid(&columns, &rows))
    }

    /// Each project past a level, the hard limit first.
    fn projects_past(&self) -> Vec<String> {
        let mut rows: Vec<_> = self
            .report
            .projects
            .iter()
            .filter_map(|(holder, entry)| Some((holder, entry, entry.past().first().copied()?)))
            .collect();
        rows.sort_by(|one, other| {
            let by_level = one.2.kind.cmp(&other.2.kind);
            by_level
                .then_with(|| other.1.used.total_cmp(&one.1.used))
                .then_with(|| one.0.order(self.site).cmp(&other.0.order(self.site)))
        });
        let line = |(holder, entry, past): &(&super::Holder, &Entry, super::Past)| {
            // A project's space alone has levels.
            let state = level_text(*past, entry.hard, entry.is_enforced(), Language::English);
            let (mark, place) = (mark_of(past.kind), holder.place.name(entry.shared));
            format!(
                "- {mark}{} ({place}): {}, {state}",
                holder.name,
                size(past.used)
            )
        };
        rows.iter().map(line).collect()
    }

    /// The hosts that have not reported lately.
    fn silent(&self) -> Option<String> {
        let mut hosts: Vec<(&String, f64)> = self
            .report
            .reported
            .iter()
            .map(|(host, at)| (host, *at))
            .filter(|(_, at)| self.report.now - at > STALE)
            .collect();
        hosts.sort_by_cached_key(|(host, _)| self.site.host_key(host));
        let hosts: Vec<String> = hosts
            .into_iter()
            .map(|(host, at)| format!("{host} (last {})", minute(local(truncate(at)))))
            .collect();
        (!hosts.is_empty()).then(|| format!("No recent report: {}", hosts.join(", ")))
    }

    fn card(&self, stamp: &str) -> Result<(String, Vec<Json>), BadLabel> {
        let report = self.report;
        let rows = over_warn(report);
        let full: Vec<String> = report
            .disks
            .iter()
            .filter_map(|(place, disk)| {
                let (used, whole) = disk.used()?;
                Some(format!(
                    "{} {:.0}%",
                    report.name(place),
                    100.0 * (used / whole)
                ))
            })
            .collect();
        let full = if full.is_empty() {
            "no figures".to_owned()
        } else {
            full.join(", ")
        };
        let mut text = format!("{} {stamp}: {full}", Message::Disk.title());
        if !rows.is_empty() {
            text = format!("{text}, {} over the warning level", rows.len());
        }
        let mut card = vec![status(Message::Disk, stamp)];
        for (place, disk) in &report.disks {
            let past = rows.iter().filter(|row| row.holder.place == *place);
            let past: Vec<String> = past.map(past_line).collect();
            let past = if past.is_empty() {
                String::new()
            } else {
                sub(&titled("past_users", ""), &past.join("\n"))?
            };
            let pieces = [disk.line(), self.top(place)?, past];
            card.extend(part(&report.name(place), &pieces)?);
        }
        let projects = self.projects_past();
        if !projects.is_empty() {
            card.extend(part(&titled("past_projects", ""), &[projects.join("\n")])?);
        }
        let announced = report.announced(self.site).into_iter();
        let mut notes: Vec<String> = announced
            .map(|(from, places)| format!("Limits start {from} ({})", places.join(", ")))
            .collect();
        notes.extend(self.silent());
        let (people, cleanup) = (titled("per_user", ""), titled("cleanup", "").to_lowercase());
        notes.push(format!("{people} and {cleanup} in the thread."));
        card.push(note(&notes.join("\n")));
        Ok((text, card))
    }

    /// Everyone on a place: the people with their day's growth and their levels, and the others.
    fn everyone(&self, place: &Place) -> Result<Vec<Json>, BadLabel> {
        let name = self.report.name(place);
        let (people, others) = self.users(place);
        let mut detail = Vec::new();
        if !people.is_empty() {
            let row = |(user, entry): &(&str, &Entry)| {
                vec![
                    (*user).to_owned(),
                    size(entry.used),
                    change(entry.used, entry.before),
                    level(entry.warn),
                    level(entry.hard),
                ]
            };
            let rows: Vec<Vec<String>> = people.iter().map(row).collect();
            let columns = ["user", "used", "day", "warn", "limit"].map(Column::Of);
            detail.extend(part(&titled("per_user", &name), &[grid(&columns, &rows)])?);
        }
        if !others.is_empty() {
            let row = |(user, entry): &(&str, &Entry)| {
                vec![
                    (*user).to_owned(),
                    size(entry.used),
                    change(entry.used, entry.before),
                ]
            };
            let rows: Vec<Vec<String>> = others.iter().map(row).collect();
            let total = others
                .iter()
                .fold(0.0, |total, (_, entry)| total + entry.used);
            let columns = ["account", "used", "day"].map(Column::Of);
            let label = titled("other_accounts", &name);
            detail.extend(part(&label, &[grid(&columns, &rows)])?);
            detail.push(note(&format!(
                "{}: root, services, ended accounts. Total {}",
                titled("other_accounts", ""),
                size(total)
            )));
        }
        Ok(detail)
    }

    fn projects(&self) -> Result<Vec<Json>, BadLabel> {
        let mut projects: Vec<_> = self.report.projects.iter().collect();
        if projects.is_empty() {
            return Ok(Vec::new());
        }
        projects.sort_by_cached_key(|(holder, _)| holder.order(self.site));
        let row = |(holder, entry): &(&super::Holder, &Entry)| {
            vec![
                holder.name.clone(),
                self.report.name(&holder.place),
                size(entry.used),
                change(entry.used, entry.before),
                level(entry.warn),
                level(entry.hard),
            ]
        };
        let rows: Vec<Vec<String>> = projects.iter().map(row).collect();
        let columns = ["project", "place", "used", "day", "warn", "limit"].map(Column::Of);
        let mut detail = part(&titled("per_project", ""), &[grid(&columns, &rows)])?;
        detail.push(note("Project: a directory whose people share one limit."));
        Ok(detail)
    }

    fn cleanup(&self, stale_days: i64) -> Result<Vec<Json>, BadLabel> {
        let mut places: Vec<_> = self.report.cleanup.iter().collect();
        places.sort_by_cached_key(|(place, _)| place.order(self.site));
        let mut detail = Vec::new();
        for (place, folders) in places {
            let row = |folder: &super::Folder| {
                vec![
                    folder.path.clone(),
                    folder.user.clone(),
                    size(folder.bytes),
                    format!("{}d", folder.unused_days),
                ]
            };
            let rows: Vec<Vec<String>> = folders.iter().map(row).collect();
            let columns = ["folder", "owner", "size", "unused"].map(Column::Of);
            let label = titled("cleanup", &self.report.name(place));
            detail.extend(part(&label, &[grid(&columns, &rows)])?);
            detail.push(note(&format!(
                "Folders unused for over {stale_days} days, the largest and longest unused first."
            )));
        }
        Ok(detail)
    }
}

impl Report {
    /// The card and its thread, `people` the roster's active logins (none: everybody is ranked).
    pub fn card(
        &self,
        people: &BTreeSet<String>,
        stale_days: i64,
        site: &Site,
    ) -> Result<Card, BadLabel> {
        let drawn = Drawn {
            report: self,
            people,
            site,
        };
        let (text, blocks) = drawn.card(&day(local(truncate(self.now))))?;
        let mut detail = Vec::new();
        for place in self.disks.keys() {
            detail.extend(drawn.everyone(place)?);
        }
        detail.extend(drawn.projects()?);
        detail.extend(drawn.cleanup(stale_days)?);
        let thread = pages(&format!("{} details", Message::Disk.title()), &detail);
        Ok(Card {
            text,
            blocks,
            thread,
        })
    }
}
