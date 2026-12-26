//! The GPU-hours of a span of time: whose, on which type, in which `QoS`, and how many of them the
//! GPUs sat idle. Every GPU status message counts them by this one measure.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::time::Duration;

use ct_notify::cards::{self, Column, Fact};
use ct_prom::Prometheus;
use ct_prom::api::{At, Error, value};
use ct_slurm::Slurm;
use ct_slurm::accounting::{self, JobKey, Run};
use ct_slurm::order::{gpu_place, qos_place};
use ct_slurm::states::OUTSIDE_SLURM;
use ct_text::Json;
use ct_text::number::{float, general, grouped, round, round_to};
use indexmap::IndexMap;

use super::{Reports, label};
use crate::site_usage::Source;
use ct_sys::exits::Failure;

/// What a GPU used outside Slurm was called before: still in the series of windows before.
const RETIRED_OUTSIDE: [&str; 2] = ["(no job)", "outside_slurm"];
/// The types the cluster renamed, as its Prometheus publishes them.
const TYPES_RENAMED: &str = "max by (gpu_type, to) (deepops_gpu_type_renamed)";
/// The `QoS` of the jobs whose allocation series carry none, written into Prometheus afterwards:
/// its value is when that run of the job started, so the latest is the one running. Read only
/// while the allocation is there, or the lookback after its last sample would count as held.
const QOS_HISTORY: &str = "slurm_job_qos_start_timestamp_seconds";
/// Which type a card is of: a series recorded without one has the one its card has now.
const CARD_TYPES: &str = "max by (host, device, gpu_type) (host_evidence_gpu_type{gpu_type!=\"\"})";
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

/// Whose GPU-hours are looked for, and where a `QoS` no series has is.
pub(super) struct Share<'a> {
    /// Label matchers for a team's jobs on another cluster, "" for this cluster's own.
    pub matching: &'a str,
    /// The accounting that knows the `QoS` of the jobs whose series lack it; None for another
    /// cluster's, which another database holds.
    pub accounting: Option<&'a Slurm>,
}

/// Each GPU a job holds with its use, labelled with the job's `QoS`, then each used outside Slurm
/// unless a share is asked for.
fn held_util(matching: &str) -> String {
    let braced = |inner: &str| {
        if inner.is_empty() {
            String::new()
        } else {
            format!("{{{inner}}}")
        }
    };
    let select = braced(matching);
    let with_qos = if matching.is_empty() {
        "qos!=\"\"".to_owned()
    } else {
        format!("{matching}, qos!=\"\"")
    };
    let qos = format!(
        "(max by (job_id, qos) (slurm_gpu_allocated{{{with_qos}}}) or on (job_id) \
         (max by (job_id, qos) (topk by (job_id) (1, {QOS_HISTORY}{select}) > bool 0) \
         and on (job_id) slurm_gpu_allocated{select}) \
         or on (job_id) max by (job_id, qos) (slurm_gpu_allocated{select}))"
    );
    let jobs = format!(
        "(job_device:dcgm_gpu_util_ratio:max{select} * on (job_id) group_left (qos) {qos})"
    );
    if matching.is_empty() {
        format!("({jobs} or user_device:outside_gpu_util_ratio:max)")
    } else {
        jobs
    }
}

/// The minutes held and left idle, in whole ones: a sum of integers is the same in whatever order
/// Prometheus answers, where one of hours would differ in its last bit.
#[derive(Debug, Clone, Copy, Default)]
struct Minutes {
    held: i64,
    idle: i64,
}

impl Minutes {
    fn add(&mut self, other: Minutes) {
        self.held += other.held;
        self.idle += other.idle;
    }
}

/// A person, a type and a `QoS`, and the job and its account.
type OfJob = (String, String, String, String, String);

struct Asked<'a> {
    prometheus: &'a Prometheus,
    threshold: f64,
    types: HashMap<String, String>,
    /// Each card's type now, once it was asked for.
    cards: Option<HashMap<(String, String), String>>,
}

impl Asked<'_> {
    fn renamed(&self, gpu_type: &str) -> String {
        let now = self.types.get(gpu_type).map(String::as_str);
        now.unwrap_or(gpu_type).to_owned()
    }

    /// The type of a card whose series has none.
    fn card_type(&mut self, labels: &Json) -> Result<String, Error> {
        if self.cards.is_none() {
            let found = self.prometheus.query(CARD_TYPES, At::Now)?;
            let each = found.iter().map(|sample| sample.get("metric"));
            let each = each.filter(|card| !card.get("gpu_type").text().is_empty());
            let of = |card: &Json| {
                let label = |name: &str| card.get(name).text().to_owned();
                ((label("host"), label("device")), label("gpu_type"))
            };
            self.cards = Some(each.map(of).collect());
        }
        let label = |name: &str| labels.get(name).text().to_owned();
        let card = (label("host"), label("device"));
        let found = self.cards.as_ref().and_then(|cards| cards.get(&card));
        Ok(found
            .map(|gpu_type| self.renamed(gpu_type))
            .unwrap_or_default())
    }

    /// The minutes of what the matchers take, by job, from one Unix time to another.
    fn measure(
        &mut self,
        matching: &str,
        start: f64,
        end: f64,
    ) -> Result<IndexMap<OfJob, Minutes>, Error> {
        let minutes = round((end - start) / 60.0).max(1);
        let held = held_util(matching);
        let threshold = general(self.threshold / 100.0, 6);
        let mut found: IndexMap<OfJob, Minutes> = IndexMap::new();
        for (idle, expression) in [
            (false, format!("{held}[{minutes}m:1m]")),
            (true, format!("({held} <= {threshold})[{minutes}m:1m]")),
        ] {
            let expression = format!(
                "sum by (user, gpu_type, qos, job_id, account, host, device) \
                 (count_over_time({expression}))"
            );
            for sample in self.prometheus.query(&expression, At::Time(end))? {
                let labels = sample.get("metric");
                let label = |name: &str| labels.get(name).text().to_owned();
                let qos = Some(label("qos")).filter(|qos| !RETIRED_OUTSIDE.contains(&qos.as_str()));
                let gpu_type = match labels.get("gpu_type").text() {
                    "" => self.card_type(labels)?,
                    gpu_type => self.renamed(gpu_type),
                };
                let key = (
                    label("user"),
                    gpu_type,
                    qos.unwrap_or_else(|| OUTSIDE_SLURM.to_owned()),
                    label("job_id"),
                    label("account"),
                );
                let count = value(&sample).map_or(0, round);
                let minutes = found.entry(key).or_default();
                if idle {
                    minutes.idle += count;
                } else {
                    minutes.held += count;
                }
            }
        }
        Ok(found)
    }
}

/// The GPU-hours from one Unix time to another, the most held first: each minute a job held a GPU,
/// and each such minute its use was at or under the threshold (in percent). A job whose runs had
/// different `QoS` is measured run by run.
pub(super) fn collect(
    prometheus: &Prometheus,
    threshold: f64,
    (start, end): (f64, f64),
    share: &Share<'_>,
) -> Result<Vec<Hours>, Error> {
    let renamed = prometheus.query(TYPES_RENAMED, At::Now)?;
    let renamed = renamed.iter().filter_map(|sample| {
        let label = |name: &str| sample.dig(&["metric", name]).text().to_owned();
        let (old, new) = (label("gpu_type"), label("to"));
        (!old.is_empty() && !new.is_empty()).then_some((old, new))
    });
    let mut asked = Asked {
        prometheus,
        threshold,
        types: renamed.collect(),
        cards: None,
    };
    let mut jobs = asked.measure(share.matching, start, end)?;
    let unknown: BTreeSet<JobKey> = jobs
        .keys()
        .filter(|(_, _, qos, job, _)| qos.is_empty() && !job.is_empty())
        .map(|(user, _, _, job, account)| (job.clone(), user.clone(), account.clone()))
        .collect();
    let runs = match share.accounting {
        Some(slurm) if !unknown.is_empty() => {
            let (from, to) = (
                ct_text::number::truncate(start),
                ct_text::number::truncate(end),
            );
            accounting::runs(slurm, &unknown, from, to)
        }
        _ => BTreeMap::new(),
    };
    let mut found: HashMap<JobKey, String> = HashMap::new();
    for (key, runs) in &runs {
        let each: BTreeSet<&str> = runs.iter().map(|run| run.qos.as_str()).collect();
        if let (1, Some(qos)) = (each.len(), each.first()) {
            found.insert(key.clone(), (*qos).to_owned());
        }
    }
    for (key, runs) in &runs {
        if !found.contains_key(key) {
            by_run(&mut asked, &mut jobs, key, runs, (start, end))?;
        }
    }
    let mut rows: IndexMap<(String, String, String), Minutes> = IndexMap::new();
    for ((user, gpu_type, qos, job, account), minutes) in jobs {
        let qos = if qos.is_empty() {
            let own = found.get(&(job, user.clone(), account));
            own.cloned().unwrap_or_default()
        } else {
            qos
        };
        rows.entry((user, gpu_type, qos)).or_default().add(minutes);
    }
    let mut rows: Vec<Hours> = rows
        .into_iter()
        .filter(|((user, ..), _)| !user.is_empty())
        .map(|((user, gpu_type, qos), minutes)| Hours {
            user,
            gpu_type,
            qos,
            held: float(minutes.held) / 60.0,
            idle: float(minutes.idle) / 60.0,
            source: String::new(),
        })
        .collect();
    rows.sort_by(|a, b| {
        let most = b.held.total_cmp(&a.held);
        most.then_with(|| (&a.user, &a.gpu_type, &a.qos).cmp(&(&b.user, &b.gpu_type, &b.qos)))
    });
    Ok(rows)
}

/// Measures again, run by run, what a job recorded without a `QoS`: its runs had several.
fn by_run(
    asked: &mut Asked<'_>,
    jobs: &mut IndexMap<OfJob, Minutes>,
    (job, user, account): &JobKey,
    runs: &[Run],
    (start, end): (f64, f64),
) -> Result<(), Error> {
    jobs.retain(|(u, _, qos, j, a), _| !(qos.is_empty() && j == job && u == user && a == account));
    let select = format!("job_id=\"{job}\",user=\"{user}\",account=\"{account}\"");
    for run in runs {
        let from = float(run.start).max(start);
        let to = if run.end == 0 {
            end
        } else {
            float(run.end).min(end)
        };
        if to <= from {
            continue;
        }
        // Only its minutes without a QoS: the others stand under their own.
        for ((user, gpu_type, labelled, ..), minutes) in asked.measure(&select, from, to)? {
            if labelled.is_empty() {
                let key = (
                    user,
                    gpu_type,
                    run.qos.clone(),
                    job.clone(),
                    account.clone(),
                );
                jobs.entry(key).or_default().add(minutes);
            }
        }
    }
    Ok(())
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
        let value = format!("{} ({} idle)", text(held), idle_share(held, idle));
        (format!("{} GPU hours", outside_title()), value)
    })
}

impl Reports<'_> {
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
        names.sort_by_key(|name| qos_place(name, &self.qos_order));
        let types = summed(&mine, |row| (row.user.as_str(), row.gpu_type.as_str()));
        let mut body = Vec::new();
        for (person, held, _) in &people {
            let mut own: Vec<_> = types
                .iter()
                .filter(|((user, _), ..)| user == person)
                .collect();
            own.sort_by_key(|((_, gpu_type), ..)| gpu_place(gpu_type));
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
                named.push(format!("{user} {}", cell(held)));
            }
        }
        let mut kinds = summed(rows, |row| (row.gpu_type.as_str(), row.qos.as_str()));
        kinds.sort_by_key(|((gpu_type, qos), ..)| {
            (gpu_place(gpu_type), qos_place(qos, &self.qos_order))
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
        let columns = ["gpu", "qos", "hours", "idle", "top"].map(Column::Of);
        let title = cards::titled("by_kind", "");
        cards::part(&title, &[cards::grid(&columns, &body)]).map_err(label)
    }

    /// What every GPU status message shows of the hours of its window, after its figures.
    pub(super) fn usage_parts(&self, rows: &[Hours]) -> Result<Vec<Json>, Failure> {
        let mut blocks = self.people_part(rows)?;
        blocks.extend(self.kinds_part(rows)?);
        if outside_fact(rows).is_some() {
            let what = outside_title();
            blocks.push(cards::note(&format!("{what}: GPUs used outside Slurm.")));
        }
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
