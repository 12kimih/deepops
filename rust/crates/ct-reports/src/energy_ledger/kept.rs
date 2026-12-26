//! A day as the ledger keeps it, read back for a report.

use std::fs;
use std::path::Path;

use ct_text::Json;
use ct_text::json::{Map, parse};
use indexmap::IndexMap;

/// A run's row.
#[derive(Debug, Clone, Default)]
pub struct Job {
    /// Its label and its start: which run it is.
    pub run: (String, i64),
    pub user: String,
    pub account: String,
    pub maintenance: bool,
    pub allocated: f64,
    pub measured: f64,
    pub rated: f64,
    /// Whether its nodes were measured the whole time.
    pub complete: bool,
}

impl Job {
    /// What it is charged by its ratings: all of it where its nodes were not measured the whole
    /// time.
    pub fn by_rating(&self) -> f64 {
        if self.complete { 0.0 } else { self.rated }
    }

    /// Its own energy in the report: its allocated figure, or its rated one, which needs no
    /// measurement. Nothing instead would let whoever ran while the monitoring was away go free.
    pub fn charged(&self) -> f64 {
        if self.complete {
            self.allocated
        } else {
            self.rated
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct Node {
    pub partition: String,
    pub idle_allocated: f64,
    pub idle_measured: f64,
    pub wall: f64,
}

/// A run without an end in accounting whose job the controller did not know.
#[derive(Debug, Clone)]
pub struct Unknown {
    pub run: (String, i64),
    pub seconds: i64,
}

#[derive(Debug, Clone, Default)]
pub struct Day {
    pub end: i64,
    /// What it lacks, a line on each host: the wall power and what the measured figure alone
    /// needs.
    pub lacks: Vec<String>,
    pub nodes: IndexMap<String, Node>,
    /// The wall energy of each shared host.
    pub shared: IndexMap<String, f64>,
    pub jobs: Vec<Job>,
    /// Each person's lab that day; empty where the site groups by account.
    pub groups: IndexMap<String, String>,
    pub labs_active: Vec<String>,
    /// None in a day computed before they were looked for.
    pub unknown: Option<Vec<Unknown>>,
    /// When it was computed; 0 where it does not say.
    pub computed: f64,
}

fn run_of(row: &Json) -> (String, i64) {
    let start = row.get("start").as_int().unwrap_or(0);
    (row.get("job_id").text().to_owned(), start)
}

fn figure(row: &Json, key: &str) -> f64 {
    row.get(key).as_float().unwrap_or(0.0)
}

fn job(row: &Json) -> Job {
    let text = |key: &str| row.get(key).text().to_owned();
    Job {
        run: run_of(row),
        user: text("user"),
        account: text("account"),
        maintenance: row.get("maintenance").truthy(),
        allocated: figure(row, "allocated_kwh"),
        measured: figure(row, "measured_kwh"),
        rated: figure(row, "rated_kwh"),
        complete: row.find("allocated_complete").is_none_or(Json::truthy),
    }
}

fn entries(of: &Json) -> impl Iterator<Item = (String, &Json)> {
    let pairs = of.as_map().into_iter().flat_map(Map::iter);
    pairs.map(|(key, value)| (key.to_string(), value))
}

fn texts(list: &Json) -> impl Iterator<Item = String> + '_ {
    list.items().iter().map(|item| item.text().to_owned())
}

impl Day {
    pub fn of(kept: &Json) -> Self {
        let node = |row: &Json| Node {
            partition: row.get("partition").text().to_owned(),
            idle_allocated: figure(row, "idle_allocated_kwh"),
            idle_measured: figure(row, "idle_measured_kwh"),
            wall: figure(row, "wall_kwh"),
        };
        let unknown = |row: &Json| Unknown {
            run: run_of(row),
            seconds: row.get("seconds").as_int().unwrap_or(0),
        };
        Day {
            end: kept.get("end").as_int().unwrap_or(0),
            lacks: texts(kept.get("incomplete"))
                .chain(texts(kept.get("measured_incomplete")))
                .collect(),
            nodes: entries(kept.get("nodes"))
                .map(|(name, row)| (name, node(row)))
                .collect(),
            shared: entries(kept.get("shared"))
                .map(|(name, row)| (name, figure(row, "wall_kwh")))
                .collect(),
            jobs: kept.get("jobs").items().iter().map(job).collect(),
            groups: entries(kept.get("groups"))
                .map(|(login, lab)| (login, lab.text().to_owned()))
                .collect(),
            labs_active: texts(kept.get("labs_active")).collect(),
            unknown: kept
                .find("unknown_runs")
                .map(|rows| rows.items().iter().map(unknown).collect()),
            computed: figure(kept, "computed"),
        }
    }
}

/// The file of a day as it stands; None where there is none, or none that can be read.
pub(super) fn read(path: &Path) -> Option<Json> {
    let text = fs::read_to_string(path).ok()?;
    parse(&text).ok()
}
