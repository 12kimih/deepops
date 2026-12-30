//! The GPU-hours of a span of time: whose, on which type, in which `QoS`, and how many of them the
//! GPUs sat idle. Every GPU status message counts them by this one measure.

mod measure;

use std::collections::{BTreeSet, HashMap};
use std::time::Duration;

use ct_notify::cards::{self, Column, Fact};
use ct_prom::Prometheus;
use ct_prom::api::Error;
use ct_slurm::states::{OUTSIDE_SLURM, PAST};
use ct_text::Json;
use ct_text::number::{grouped, round, round_to};
use indexmap::IndexMap;

use self::measure::{Share, collect};
use super::{Reports, label};
use crate::site_usage::Source;
use ct_sys::exits::Failure;

/// How many people a row of the table by type and `QoS` names.
const KIND_PEOPLE: usize = 3;

/// The GPU-hours of one person on one type in one `QoS`.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Hours {
    pub user: String,
    pub gpu_type: String,
    pub qos: String,
    pub held: f64,
    pub idle: f64,
    /// The source they are of, in a site of several; "" for this cluster.
    pub source: String,
}

impl Hours {
    /// Whether they are enough to be shown.
    fn shows(&self) -> bool {
        is_shown(self.held)
    }
}

fn is_shown(hours: f64) -> bool {
    round_to(hours, 1) > 0.0
}

/// The rows of the GPUs that jobs held, without those used outside Slurm.
pub(super) fn in_jobs(rows: &[Hours]) -> impl Iterator<Item = &Hours> {
    rows.iter().filter(|row| row.qos != OUTSIDE_SLURM)
}

/// The hours held and idle of rows.
pub(super) fn total<'r>(rows: impl Iterator<Item = &'r Hours>) -> (f64, f64) {
    rows.fold((0.0, 0.0), |(held, idle), row| {
        (held + row.held, idle + row.idle)
    })
}

/// Rows summed by a part of them, the most held first and then by it.
fn summed<'r, K: Ord + std::hash::Hash + Clone>(
    rows: impl IntoIterator<Item = &'r Hours>,
    by: impl Fn(&'r Hours) -> K,
) -> Vec<(K, f64, f64)> {
    let mut sums: IndexMap<K, (f64, f64)> = IndexMap::new();
    for row in rows {
        let (held, idle) = sums.entry(by(row)).or_default();
        *held += row.held;
        *idle += row.idle;
    }
    let mut sums: Vec<(K, f64, f64)> = sums
        .into_iter()
        .map(|(key, (held, idle))| (key, held, idle))
        .collect();
    sums.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    sums
}

/// The hours of each person: held and idle, the most held first.
pub(super) fn per_person<'r>(
    rows: impl IntoIterator<Item = &'r Hours>,
) -> Vec<(&'r str, f64, f64)> {
    summed(rows, |row| row.user.as_str())
}

/// GPU-hours as every message shows them: "1,234h", one decimal under ten, "0h".
pub(super) fn text(hours: f64) -> String {
    if hours == 0.0 {
        "0h".to_owned()
    } else if hours >= 10.0 {
        format!("{}h", grouped(round(hours)))
    } else {
        format!("{hours:.1}h")
    }
}

/// The part of hours that was idle: "12%".
pub(super) fn idle_share(held: f64, idle: f64) -> String {
    if held == 0.0 {
        "0%".to_owned()
    } else {
        format!("{:.0}%", idle / held * 100.0)
    }
}

fn cell(hours: f64) -> String {
    if is_shown(hours) {
        text(hours)
    } else {
        "-".to_owned()
    }
}

/// A word with its first letter large.
fn capitalized(word: &str) -> String {
    let mut chars = word.chars();
    let first = chars.next().map(|c| c.to_uppercase().to_string());
    first.unwrap_or_default() + chars.as_str()
}

/// What the GPUs used outside Slurm are called at the head of a label.
pub(super) fn outside_title() -> String {
    capitalized(OUTSIDE_SLURM)
}

/// The fact of the hours outside Slurm, None where there are none: its label and its value.
pub(super) fn outside_fact(rows: &[Hours]) -> Option<(String, String)> {
    let outside = rows.iter().filter(|row| row.qos == OUTSIDE_SLURM);
    let (held, idle) = total(outside);
    is_shown(held).then(|| {
        let value = format!(
            "{} outside Slurm ({} idle)",
            text(held),
            idle_share(held, idle)
        );
        (format!("{} GPU hours", outside_title()), value)
    })
}

impl Reports<'_> {
    /// Rows with only `QoS` the site has: the hours of a past job stay, under one word, when its
    /// `QoS` is gone, so no message shows a name nobody can use. A site that names none keeps them.
    fn of_site(&self, rows: &[Hours]) -> Vec<Hours> {
        let site = self.order.site_qos();
        let none = |name: &str| name.is_empty() || name == OUTSIDE_SLURM;
        let names_any = site.iter().any(|name| !none(name));
        let is_known = |name: &str| none(name) || site.iter().any(|known| known == name);
        let one = |row: &Hours| {
            if names_any && !is_known(&row.qos) {
                Hours {
                    qos: PAST.to_owned(),
                    ..row.clone()
                }
            } else {
                row.clone()
            }
        };
        rows.iter().map(one).collect()
    }

    /// The people who held the most, and on what: a row for each type a person held and a column
    /// for each `QoS` anyone listed held one under.
    fn people_part(&self, rows: &[Hours]) -> Result<Vec<Json>, Failure> {
        let title = cards::titled("top", "");
        let top = usize::try_from(cards::top(self.site)).unwrap_or(0);
        let people = per_person(rows).into_iter();
        let people: Vec<_> = people
            .filter(|(_, held, _)| is_shown(*held))
            .take(top)
            .collect();
        if people.is_empty() {
            return cards::part(&title, &["No GPU jobs"]).map_err(label);
        }
        let listed: BTreeSet<&str> = people.iter().map(|(user, ..)| *user).collect();
        let by_kind = |row: &'_ Hours| (row.user.clone(), row.gpu_type.clone(), row.qos.clone());
        let mine = rows.iter().filter(|row| listed.contains(row.user.as_str()));
        let mine: Vec<Hours> = summed(mine, by_kind)
            .into_iter()
            .map(|((user, gpu_type, qos), held, idle)| Hours {
                user,
                gpu_type,
                qos,
                held,
                idle,
                source: String::new(),
            })
            .filter(Hours::shows)
            .collect();
        let names: BTreeSet<&str> = mine.iter().map(|row| row.qos.as_str()).collect();
        let mut names: Vec<&str> = names.into_iter().collect();
        names.sort_by_key(|name| self.order.qos(name));
        // No QoS here: its one column would say the total again.
        if names == [""] {
            names.clear();
        }
        let types = summed(&mine, |row| (row.user.as_str(), row.gpu_type.as_str()));
        let mut body = Vec::new();
        for (person, held, _) in &people {
            let mut own: Vec<_> = types
                .iter()
                .filter(|((user, _), ..)| user == person)
                .collect();
            own.sort_by_key(|((_, gpu_type), ..)| self.order.gpu_type(gpu_type));
            let mut first = [(*person).to_owned(), cell(*held)];
            for ((_, gpu_type), held, idle) in own {
                let in_qos = names.iter().map(|qos| {
                    let at = mine.iter().find(|row| {
                        row.user == *person && row.gpu_type == *gpu_type && row.qos == *qos
                    });
                    cell(at.map_or(0.0, |row| row.held))
                });
                let gpu = if gpu_type.is_empty() { "-" } else { gpu_type };
                let row = std::mem::take(&mut first)
                    .into_iter()
                    .chain([gpu.to_owned()]);
                body.push(
                    row.chain(in_qos)
                        .chain([idle_share(*held, *idle)])
                        .collect(),
                );
            }
        }
        let qos = names
            .iter()
            .map(|name| Column::Named(if name.is_empty() { "-" } else { name }));
        let columns = ["user", "total", "gpu"].map(Column::Of).into_iter();
        let columns: Vec<Column<'_>> = columns.chain(qos).chain([Column::Of("idle")]).collect();
        cards::part(&title, &[cards::grid(&columns, &body)]).map_err(label)
    }

    /// The hours by type and `QoS`, each with its first people; nothing when nobody held a GPU.
    fn kinds_part(&self, rows: &[Hours]) -> Result<Vec<Json>, Failure> {
        let mut people: HashMap<(&str, &str), Vec<String>> = HashMap::new();
        let each = summed(rows, |row| {
            (row.user.as_str(), row.gpu_type.as_str(), row.qos.as_str())
        });
        for ((user, gpu_type, qos), held, _) in each {
            if is_shown(held) {
                let named = people.entry((gpu_type, qos)).or_default();
                named.push(format!("{} {}", cards::person(user), cell(held)));
            }
        }
        let mut kinds = summed(rows, |row| (row.gpu_type.as_str(), row.qos.as_str()));
        kinds.sort_by_key(|((gpu_type, qos), ..)| {
            (self.order.gpu_type(gpu_type), self.order.qos(qos))
        });
        let dash = |text: &str| if text.is_empty() { "-" } else { text }.to_owned();
        let mut body = Vec::new();
        let mut last = None;
        for ((gpu_type, qos), held, idle) in kinds {
            if !is_shown(held) {
                continue;
            }
            let first = last.replace(gpu_type) != Some(gpu_type);
            let named = people.get(&(gpu_type, qos)).map(Vec::as_slice);
            let named = named.unwrap_or_default().iter().take(KIND_PEOPLE);
            let named: Vec<&str> = named.map(String::as_str).collect();
            body.push(vec![
                if first { dash(gpu_type) } else { String::new() },
                dash(qos),
                cell(held),
                idle_share(held, idle),
                named.join(", "),
            ]);
        }
        if body.is_empty() {
            return Ok(Vec::new());
        }
        let mut columns = ["gpu", "qos", "hours", "idle", "top"]
            .map(Column::Of)
            .to_vec();
        let mut title = cards::titled("by_kind", "");
        // No QoS here.
        if body
            .iter()
            .all(|row| row.get(1).is_some_and(|qos| qos == "-"))
        {
            columns.remove(1);
            for row in &mut body {
                row.remove(1);
            }
            title = cards::titled("by_type", "");
        }
        cards::part(&title, &[cards::grid(&columns, &body)]).map_err(label)
    }

    /// What every GPU status message shows of the hours of its window, after its figures.
    pub(super) fn usage_parts(&self, rows: &[Hours]) -> Result<Vec<Json>, Failure> {
        let rows = self.of_site(rows);
        let mut blocks = self.people_part(&rows)?;
        blocks.extend(self.kinds_part(&rows)?);
        Ok(blocks)
    }

    /// The hours of this cluster.
    pub(super) fn hours(&self, span: (f64, f64), timeout: Duration) -> Result<Vec<Hours>, Error> {
        let prometheus = Prometheus::new(&self.config.prometheus, timeout, "");
        let own = Share {
            matching: "",
            accounting: Some(self.slurm),
        };
        collect(&prometheus, self.config.threshold, span, &own)
    }

    /// The hours of every source of the site, each row with its source and its `QoS` by this site's
    /// name; one that does not answer is named in `missing`.
    pub(super) fn site_hours(
        &self,
        span: (f64, f64),
        missing: &mut Vec<String>,
        timeout: Duration,
    ) -> Vec<Hours> {
        let mut rows = Vec::new();
        for Source {
            name,
            url,
            token,
            matching,
            qos,
        } in &self.config.sources
        {
            let share = Share {
                matching,
                accounting: matching.is_empty().then_some(self.slurm),
            };
            let prometheus = Prometheus::new(url, timeout, token);
            match collect(&prometheus, self.config.threshold, span, &share) {
                Ok(own) => rows.extend(own.into_iter().map(|row| Hours {
                    qos: qos.get(&row.qos).cloned().unwrap_or(row.qos),
                    source: name.clone(),
                    ..row
                })),
                Err(why) => missing.push(format!("{name}: {why}")),
            }
        }
        rows
    }
}

/// Facts of owned texts, as [`cards::facts`] takes them.
pub(super) fn facts(facts: &[(String, String, &str)]) -> Result<Json, Failure> {
    let facts: Vec<Fact<'_>> = facts
        .iter()
        .map(|(label, value, state)| Fact {
            label,
            value,
            state,
        })
        .collect();
    cards::facts(&facts).map_err(label)
}
