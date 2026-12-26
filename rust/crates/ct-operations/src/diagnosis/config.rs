//! The settings of the diagnoses, as `roles/gpu_diag_idle` writes them.

use std::path::PathBuf;
use std::time::Duration;

use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::number::{ceil, float, parse_int, truncate};

/// A day in seconds.
pub(super) const DAY: f64 = 86400.0;
/// Minutes a reservation that has begun may stand without a job of its own before Slurm ends it:
/// three looks, should this program be gone.
pub(super) const PURGE_MINUTES: i64 = 15;

const KEYS: [(&str, Kind); 10] = [
    ("level", Kind::Whole),
    ("timeouts", Kind::Map),
    ("period_days", Kind::Number),
    ("drain_on_failure", Kind::Flag),
    ("reservation_prefix", Kind::Text),
    ("textfile_dir", Kind::Text),
    ("textfile", Kind::Text),
    ("metrics_file", Kind::Text),
    ("state_file", Kind::Text),
    ("raw_dir", Kind::Text),
];
const OPTIONAL: [(&str, Kind); 4] = [
    ("hostengine", Kind::Text),
    ("program", Kind::Text),
    ("reserved_nodes", Kind::Whole),
    ("overdue_days", Kind::Number),
];

pub(super) struct Config {
    /// dcgmi diag's level of tests.
    pub(super) level: i64,
    /// Seconds one run may take.
    pub(super) timeout: i64,
    pub(super) period_days: f64,
    /// Days after which a node without a diagnosis is overdue; the alert compares.
    pub(super) overdue_days: f64,
    /// How many busy nodes are reserved at once; 0 takes idle ones alone.
    pub(super) reserved_nodes: i64,
    pub(super) drain_on_failure: bool,
    prefix: String,
    /// The host engine dcgmi asks, "" for its default.
    pub(super) hostengine: String,
    /// dcgmi itself, or dcgm-diag: one run per GPU model, which a node of two models needs.
    pub(super) program: String,
    pub(super) textfile: PathBuf,
    /// The metrics' copy on disk.
    pub(super) kept: PathBuf,
    pub(super) state_file: PathBuf,
    /// The last output of each node, as dcgmi wrote it.
    pub(super) raw: PathBuf,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                retired: &["budget_seconds"],
            },
        )?);
        let wrong = |what: String| Err(Failure::CannotRun(what));
        let text = |key: &str| config.get(key).text().to_owned();
        let level = config.get("level").as_int().unwrap_or(i64::MAX);
        let Some(timeout) = config.get("timeouts").find(&level.to_string()) else {
            return wrong(format!("level {level} has no timeout in timeouts"));
        };
        if level < 1 {
            return wrong("level must be 1 or more (dcgmi diag -r)".to_owned());
        }
        let period_days = config.get("period_days").as_float().unwrap_or(f64::MAX);
        // A config written before these keys reserves no node, as then.
        let overdue_days = config
            .find("overdue_days")
            .map_or(4.0 * period_days, |days| {
                days.as_float().unwrap_or(f64::MAX)
            });
        if !(0.0 < period_days && period_days < overdue_days) {
            return wrong("0 < period_days < overdue_days must hold".to_owned());
        }
        let reserved_nodes = config
            .find("reserved_nodes")
            .map_or(0, |count| count.as_int().unwrap_or(i64::MAX));
        if reserved_nodes < 0 {
            return wrong("reserved_nodes must be 0 or more".to_owned());
        }
        let Some(timeout) = whole(timeout) else {
            return wrong(format!("the timeout of level {level} is no number"));
        };
        Ok(Config {
            level,
            timeout,
            period_days,
            overdue_days,
            reserved_nodes,
            drain_on_failure: config.get("drain_on_failure").truthy(),
            prefix: text("reservation_prefix"),
            hostengine: text("hostengine"),
            program: config
                .find("program")
                .map_or("dcgmi", Json::text)
                .to_owned(),
            textfile: PathBuf::from(text("textfile_dir")).join(text("textfile")),
            kept: PathBuf::from(text("metrics_file")),
            state_file: PathBuf::from(text("state_file")),
            raw: PathBuf::from(text("raw_dir")),
        })
    }

    /// The reservation that holds a node between its jobs.
    pub(super) fn reservation_of(&self, node: &str) -> String {
        format!("{}-{node}", self.prefix)
    }

    /// Minutes a node is held from the start of its reservation: until a look finds it empty,
    /// then two runs and a margin.
    pub(super) fn hold_minutes(&self) -> i64 {
        PURGE_MINUTES.saturating_add(ceil(
            float(self.timeout.saturating_mul(2).saturating_add(300)) / 60.0,
        ))
    }

    /// The minutes Slurm gives one run.
    pub(super) fn run_minutes(&self) -> i64 {
        ceil(float(self.timeout) / 60.0)
    }

    /// How long one run is waited for.
    pub(super) fn patience(&self) -> Duration {
        Duration::from_secs(u64::try_from(self.timeout.saturating_add(120)).unwrap_or(0))
    }
}

/// `int(value)`.
fn whole(value: &Json) -> Option<i64> {
    match value {
        Json::Int(n) => Some(*n),
        Json::Float(f) if f.is_finite() => Some(truncate(*f)),
        Json::Str(text) => parse_int(text),
        _ => None,
    }
}
