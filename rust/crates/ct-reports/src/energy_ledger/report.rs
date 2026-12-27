//! Each lab's energy over a period: what its runs are charged, and its share of the common pool.

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};

use ct_slurm::order::SiteOrder;
use ct_slurm::states::PAST;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::float;
use indexmap::IndexMap;
use jiff::civil::Date;

use super::config::Split;
use super::kept::Day;
use crate::days::listed;
use crate::figures::percent_of;

/// The lab of who has none.
pub const UNASSIGNED: &str = "(unassigned)";

/// A lab's figures over the period, in kWh.
#[derive(Debug, Clone, Default)]
pub struct Lab {
    pub name: String,
    /// What its own runs are charged.
    pub direct: f64,
    /// Its share of the common pool.
    pub common: f64,
    pub measured: f64,
    pub rated: f64,
    pub days_active: i64,
    /// Its part of all that is charged.
    pub percent: f64,
}

impl Lab {
    pub fn total(&self) -> f64 {
        self.direct + self.common
    }
}

/// The energy no run is charged for.
#[derive(Debug, Clone, Default)]
pub struct Pool {
    pub total: f64,
    /// What there was no lab to share with.
    pub unshared: f64,
    /// The unheld part of the compute nodes, by partition.
    pub idle: IndexMap<String, f64>,
    pub shared_hosts: IndexMap<String, f64>,
    pub maintenance: f64,
}

/// Runs accounting holds as running that the controller does not know.
#[derive(Debug, Clone, Default)]
pub struct UnknownRuns {
    /// Each with its seconds within the period.
    runs: IndexMap<(String, i64), i64>,
    /// What they are charged.
    kwh: f64,
}

impl UnknownRuns {
    fn hours(&self) -> f64 {
        float(self.runs.values().sum()) / 3600.0
    }

    fn jobs(&self) -> BTreeSet<&str> {
        self.runs.keys().map(|(job, _)| job.as_str()).collect()
    }
}

/// The report of a period.
#[derive(Debug, Clone)]
pub struct Report {
    pub first: Date,
    pub last: Date,
    pub split: Split,
    bill_figure: String,
    /// The most charged first.
    pub labs: Vec<Lab>,
    /// The measured and the rated figures of all labs.
    sums: (f64, f64),
    measured_total: f64,
    pub pool: Pool,
    measured_pool: f64,
    /// What runs are charged by their ratings, and the days with minutes that were.
    pub by_rating: f64,
    pub rated_days: Vec<Date>,
    unknown: UnknownRuns,
    /// The days with minutes without wall power, and those of which only the measured figure
    /// lacks some.
    incomplete: BTreeMap<Date, Vec<String>>,
    measured_incomplete: BTreeMap<Date, Vec<String>>,
}

/// What a day lacks: the hosts' wall power, or what the measured figure alone needs.
fn gaps(days: &BTreeMap<Date, Day>, wall: bool) -> BTreeMap<Date, Vec<String>> {
    let of = |day: &Day| -> Vec<String> {
        let mine = day
            .lacks
            .iter()
            .filter(|line| line.contains(": wall ") == wall);
        mine.cloned().collect()
    };
    let found = days.iter().map(|(date, day)| (*date, of(day)));
    found.filter(|(_, lines)| !lines.is_empty()).collect()
}

fn add(to: &mut IndexMap<String, f64>, key: &str, value: f64) {
    *to.entry(key.to_owned()).or_default() += value;
}

/// The labs as they are first met.
#[derive(Default)]
struct Labs(IndexMap<String, Lab>);

impl Labs {
    fn of(&mut self, name: &str) -> &mut Lab {
        self.0.entry(name.to_owned()).or_insert_with(|| Lab {
            name: name.to_owned(),
            ..Lab::default()
        })
    }

    /// Shares the pool of each day, given with the labs active on it; what is left unshared.
    fn share(&mut self, split: Split, total: f64, days: &[(f64, &[String])]) -> f64 {
        match split {
            Split::Equal => {
                let mut unshared = 0.0;
                for (amount, active) in days {
                    if active.is_empty() {
                        unshared += amount;
                    }
                    let labs = float(i64::try_from(active.len()).unwrap_or(1));
                    for name in *active {
                        self.of(name).common += amount / labs;
                    }
                }
                unshared
            }
            Split::Users => {
                let ran = |lab: &&mut Lab| lab.direct > 0.0 && lab.name != UNASSIGNED;
                let count = self.0.values_mut().filter(ran).count();
                if count == 0 {
                    return total;
                }
                let labs = float(i64::try_from(count).unwrap_or(1));
                for lab in self.0.values_mut().filter(ran) {
                    lab.common = total / labs;
                }
                0.0
            }
            Split::Direct => {
                let mut direct = 0.0;
                for lab in self.0.values() {
                    direct += lab.direct;
                }
                if direct <= 0.0 {
                    return total;
                }
                for lab in self.0.values_mut() {
                    lab.common = total * lab.direct / direct;
                }
                0.0
            }
        }
    }
}

/// A node's partitions, joined, as a report of today says them: without those the site no longer
/// has, one word where it has none of them.
fn pools_now(label: &str, have: &[String]) -> String {
    let is_there = |name: &&str| have.is_empty() || have.iter().any(|own| own == name);
    let there: Vec<&str> = label.split('+').filter(is_there).collect();
    match there.join("+") {
        none if none.is_empty() => PAST.to_owned(),
        there => there,
    }
}

/// The report of the days given, in their order. The runs of the logins excluded, who operate the
/// cluster and pay for none, are the pool's, beside the maintenance.
pub fn report(
    days: &BTreeMap<Date, Day>,
    (split, bill_figure): (Split, &str),
    exclude: &BTreeSet<String>,
) -> Report {
    let (mut labs, mut pool, mut unknown) =
        (Labs::default(), Pool::default(), UnknownRuns::default());
    let (mut by_rating, mut measured_pool, mut measured_total) = (0.0, 0.0, 0.0);
    let mut pools: Vec<(f64, &[String])> = Vec::new();
    let order = SiteOrder::load();
    let mut rated_days: Vec<Date> = Vec::new();
    for (date, day) in days {
        let mut today = 0.0;
        for (name, node) in &day.nodes {
            let place = if node.partition.is_empty() {
                Cow::Borrowed(name)
            } else {
                Cow::Owned(pools_now(&node.partition, order.site_pools()))
            };
            add(&mut pool.idle, &place, node.idle_allocated);
            today += node.idle_allocated;
            measured_pool += node.idle_measured;
            measured_total += node.wall;
        }
        for (host, wall) in &day.shared {
            add(&mut pool.shared_hosts, host, *wall);
            today += wall;
            measured_pool += wall;
            measured_total += wall;
        }
        // Of a run named twice the later line counts, as for all of the same day.
        let theirs: IndexMap<_, _> = day
            .unknown
            .iter()
            .flatten()
            .map(|unknown| (&unknown.run, unknown.seconds))
            .collect();
        for (run, seconds) in &theirs {
            *unknown.runs.entry((*run).clone()).or_default() += seconds;
        }
        for job in &day.jobs {
            if theirs.contains_key(&job.run) {
                unknown.kwh += job.charged();
            }
            if job.maintenance || exclude.contains(&job.user) {
                pool.maintenance += job.allocated;
                today += job.allocated;
                measured_pool += job.measured;
                continue;
            }
            let name = if day.groups.is_empty() {
                job.account.as_str()
            } else {
                day.groups.get(&job.user).map_or("", String::as_str)
            };
            let lab = labs.of(if name.is_empty() { UNASSIGNED } else { name });
            lab.direct += job.charged();
            let rated = job.by_rating();
            if rated != 0.0 {
                by_rating += rated;
                if rated_days.last() != Some(date) {
                    rated_days.push(*date);
                }
            }
            lab.measured += job.measured;
            lab.rated += job.rated;
        }
        for name in &day.labs_active {
            labs.of(name).days_active += 1;
        }
        pools.push((today, &day.labs_active));
    }
    for (amount, _) in &pools {
        pool.total += amount;
    }
    pool.unshared = labs.share(split, pool.total, &pools);
    let mut labs: Vec<Lab> = labs.0.into_values().collect();
    let (mut grand, mut sums) = (0.0, (0.0, 0.0));
    for lab in &labs {
        grand += lab.total();
        sums.0 += lab.measured;
        sums.1 += lab.rated;
    }
    for lab in &mut labs {
        lab.percent = percent_of(lab.total(), grand);
    }
    labs.sort_by(|a, b| {
        b.total()
            .total_cmp(&a.total())
            .then_with(|| a.name.cmp(&b.name))
    });
    let edge = |day: Option<&Date>| day.copied().unwrap_or_default();
    Report {
        first: edge(days.keys().next()),
        last: edge(days.keys().next_back()),
        split,
        bill_figure: bill_figure.to_owned(),
        labs,
        sums,
        measured_total,
        pool,
        measured_pool,
        by_rating,
        rated_days,
        unknown,
        incomplete: gaps(days, true),
        measured_incomplete: gaps(days, false),
    }
}

fn figures(of: &IndexMap<String, f64>) -> Json {
    let pairs = of
        .iter()
        .map(|(key, value)| (key.as_str(), (*value).into()));
    Json::Map(pairs.collect::<Map>())
}

fn by_day(of: &BTreeMap<Date, Vec<String>>) -> Json {
    let lines =
        |lines: &Vec<String>| Json::List(lines.iter().map(|line| line.as_str().into()).collect());
    let days = of.iter().map(|(day, why)| (day.to_string(), lines(why)));
    let mut out = Map::new();
    for (day, why) in days {
        out.insert(day, why);
    }
    Json::Map(out)
}

impl Report {
    /// How many days lack wall power.
    pub fn incomplete_days(&self) -> usize {
        self.incomplete.len()
    }

    pub fn to_json(&self) -> Json {
        let (measured, rated) = self.sums;
        let row = |lab: &Lab| {
            object([
                ("lab", lab.name.as_str().into()),
                ("direct_kwh", lab.direct.into()),
                ("common_kwh", lab.common.into()),
                ("total_kwh", lab.total().into()),
                ("percent", lab.percent.into()),
                ("days_active", lab.days_active.into()),
                ("measured_kwh", lab.measured.into()),
                (
                    "measured_percent",
                    percent_of(lab.measured, measured).into(),
                ),
                ("rated_kwh", lab.rated.into()),
                ("rated_percent", percent_of(lab.rated, rated).into()),
            ])
        };
        let count = i64::try_from(self.unknown.runs.len()).unwrap_or(i64::MAX);
        let ids = self.unknown.jobs().into_iter().map(Json::from).collect();
        object([
            ("from", self.first.to_string().into()),
            ("to", self.last.to_string().into()),
            ("pool_split", self.split.name().into()),
            ("bill_figure", self.bill_figure.as_str().into()),
            ("labs", Json::List(self.labs.iter().map(row).collect())),
            ("measured_total_kwh", self.measured_total.into()),
            (
                "pool",
                object([
                    ("total_kwh", self.pool.total.into()),
                    ("unshared_kwh", self.pool.unshared.into()),
                    ("idle_by_partition_kwh", figures(&self.pool.idle)),
                    ("shared_hosts_kwh", figures(&self.pool.shared_hosts)),
                    ("maintenance_kwh", self.pool.maintenance.into()),
                ]),
            ),
            ("measured_pool_kwh", self.measured_pool.into()),
            ("charged_by_rating_kwh", self.by_rating.into()),
            (
                "charged_by_rating_days",
                Json::List(
                    self.rated_days
                        .iter()
                        .map(|day| day.to_string().into())
                        .collect(),
                ),
            ),
            (
                "unknown_runs",
                object([
                    ("count", count.into()),
                    ("hours", self.unknown.hours().into()),
                    ("kwh", self.unknown.kwh.into()),
                    ("job_ids", Json::List(ids)),
                ]),
            ),
            ("incomplete_days", by_day(&self.incomplete)),
            (
                "measured_incomplete_days",
                by_day(&self.measured_incomplete),
            ),
        ])
    }
}

impl Report {
    /// The report as plain text.
    pub fn text(&self) -> String {
        let mut out = vec![
            format!(
                "Energy use {} ~ {}: {:.1} kWh measured",
                self.first, self.last, self.measured_total
            ),
            format!(
                "Common pool {:.1} kWh, split {}{}",
                self.pool.total,
                self.split.name(),
                match self.split {
                    Split::Equal => " among the labs with an active member, by days active",
                    Split::Users => " equally among the labs that ran a job",
                    Split::Direct => " by direct energy",
                }
            ),
            String::new(),
            format!(
                "{:24} {:>11} {:>11} {:>10} {:>6} {:>13} {:>6} {:>10} {:>6}",
                "lab",
                "direct kWh",
                "common kWh",
                "total kWh",
                "%",
                "measured kWh",
                "%",
                "rated kWh",
                "%"
            ),
        ];
        for lab in &self.labs {
            let name: String = lab.name.chars().take(24).collect();
            out.push(format!(
                "{name:24} {:11.1} {:11.1} {:10.1} {:6.2} {:13.1} {:6.2} {:10.1} {:6.2}",
                lab.direct,
                lab.common,
                lab.total(),
                lab.percent,
                lab.measured,
                percent_of(lab.measured, self.sums.0),
                lab.rated,
                percent_of(lab.rated, self.sums.1),
            ));
        }
        self.pool_text(&mut out);
        self.notes(&mut out);
        out.join("\n") + "\n"
    }

    fn pool_text(&self, out: &mut Vec<String>) {
        let order = SiteOrder::load();
        // A node's label may name several partitions: it stands at its first.
        let mut idle: Vec<_> = self.pool.idle.iter().collect();
        idle.sort_by_cached_key(|(partitions, _)| order.first_pool(partitions.split('+')));
        let mut shared: Vec<_> = self.pool.shared_hosts.iter().collect();
        shared.sort_by_cached_key(|(host, _)| order.host(host));
        out.extend([String::new(), "Common pool:".to_owned()]);
        for (partition, kwh) in idle {
            out.push(format!("  idle {partition}: {kwh:.1} kWh"));
        }
        for (host, kwh) in shared {
            out.push(format!("  shared host {host}: {kwh:.1} kWh"));
        }
        out.push(format!("  maintenance: {:.1} kWh", self.pool.maintenance));
        if self.pool.unshared != 0.0 {
            let unshared = self.pool.unshared;
            out.push(format!(
                "  not shared (no lab to share it): {unshared:.1} kWh"
            ));
        }
    }

    fn notes(&self, out: &mut Vec<String>) {
        if self.by_rating != 0.0 {
            out.push(String::new());
            out.push(format!(
                "Charged by the ratings, for the minutes nodes were not measured: {:.1} kWh ({})",
                self.by_rating,
                listed(&self.rated_days)
            ));
        }
        if !self.unknown.runs.is_empty() {
            let ids: Vec<&str> = self.unknown.jobs().into_iter().collect();
            out.push(String::new());
            out.push(format!(
                "Runs accounting holds as running that the controller does not know: {}, {:.1} h, \
                 {:.1} kWh charged ({})",
                self.unknown.runs.len(),
                self.unknown.hours(),
                self.unknown.kwh,
                ids.join(", ")
            ));
        }
        if !self.bill_figure.is_empty() {
            out.push(String::new());
            let figure = &self.bill_figure;
            out.push(format!("The bill would use the {figure} figure."));
        }
        for (title, days) in [
            (
                "Incomplete days (minutes not measured, not guessed):",
                &self.incomplete,
            ),
            (
                "Minutes the measured figure alone lacks (a GPU's metrics, or the run holding it):",
                &self.measured_incomplete,
            ),
        ] {
            if !days.is_empty() {
                out.extend([String::new(), title.to_owned()]);
                let lines = days
                    .iter()
                    .map(|(day, why)| format!("  {day}: {}", why.join("; ")));
                out.extend(lines);
            }
        }
    }
}
