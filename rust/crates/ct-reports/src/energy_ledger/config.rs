//! The ledger's settings (`roles/energy_ledger`).

use std::collections::BTreeSet;
use std::path::PathBuf;

use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use indexmap::IndexMap;

use crate::strict::Entry;

const KEYS: Keys<'static> = Keys {
    needed: &[
        ("prometheus", Kind::Text),
        ("dir", Kind::Text),
        ("compute_nodes", Kind::List),
        ("ratings", Kind::Map),
        ("members", Kind::Map),
        ("pool_split", Kind::Text),
        ("bill_figure", Kind::Text),
        ("max_gap_minutes", Kind::Whole),
        ("catch_up_days", Kind::Whole),
        ("maintenance", Kind::Map),
        ("textfile_dir", Kind::Text),
        ("textfile", Kind::Text),
        ("metrics_file", Kind::Text),
    ],
    optional: &[],
    retired: &[],
};
const FIGURES: [&str; 3] = ["measured", "rated", "allocated"];

/// How the energy no run is charged for is shared.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Split {
    /// Day by day among the labs with an active member.
    Equal,
    /// Evenly among the labs that ran a job in the period.
    Users,
    /// By each lab's own energy.
    Direct,
}

impl Split {
    const ALL: [Split; 3] = [Split::Equal, Split::Users, Split::Direct];

    pub fn name(self) -> &'static str {
        match self {
            Split::Equal => "equal",
            Split::Users => "users",
            Split::Direct => "direct",
        }
    }
}

/// What a node's hardware is rated at.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Rating {
    /// Of each GPU.
    pub gpu_watts: f64,
    /// Of each logical CPU.
    pub cpu_watts: f64,
    pub gpus: i64,
    pub cpus: i64,
}

/// A person of the roster.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Member {
    pub group: String,
    /// Their last day, or "".
    pub ends: String,
}

#[derive(Debug, Clone)]
pub struct Config {
    pub prometheus: String,
    pub directory: PathBuf,
    pub compute_nodes: BTreeSet<String>,
    pub ratings: IndexMap<String, Rating>,
    pub members: IndexMap<String, Member>,
    pub pool_split: Split,
    pub bill_figure: String,
    /// The longest gap, in minutes, that is filled from its neighbours.
    pub max_gap: usize,
    pub catch_up_days: i64,
    pub admin_groups: BTreeSet<String>,
    pub maintenance_reservations: Vec<String>,
    pub textfile: PathBuf,
    /// The copy of the metrics that outlives a boot.
    pub metrics_file: PathBuf,
}

fn rating(given: &Json) -> Option<Rating> {
    let number = |key: &str| {
        let value = given.get(key);
        let counts = matches!(value, Json::Int(_) | Json::Float(_));
        value
            .as_float()
            .filter(|value| counts && *value >= 0.0 && value.is_finite())
    };
    let whole = |key: &str| number(key).map(ct_text::number::truncate);
    Some(Rating {
        gpu_watts: number("gpu_watts")?,
        cpu_watts: number("cpu_watts")?,
        gpus: whole("gpus")?,
        cpus: whole("cpus")?,
    })
}

fn member(given: &Json) -> Option<Member> {
    let ends = match given.find("ends") {
        None => "",
        Some(ends) => ends.as_str()?,
    };
    Some(Member {
        group: given.get("group").as_str()?.to_owned(),
        ends: ends.to_owned(),
    })
}

impl Config {
    pub fn load(path: &str) -> Result<Self, Failure> {
        let given = Json::Map(require(path, KEYS)?);
        let wrong = |what: String| Failure::CannotRun(format!("{path}: {what}"));
        let text = |key: &str| given.get(key).text().to_owned();
        let number = |key: &str| given.get(key).as_int().unwrap_or(0);
        let split = given.get("pool_split").text();
        let Some(pool_split) = Split::ALL.into_iter().find(|known| known.name() == split) else {
            let known = Split::ALL.map(Split::name).join(", ");
            return Err(wrong(format!("pool_split is one of {known}")));
        };
        let bill_figure = text("bill_figure");
        if !bill_figure.is_empty() && !FIGURES.contains(&bill_figure.as_str()) {
            let known = FIGURES.join(", ");
            return Err(wrong(format!("bill_figure is empty or one of {known}")));
        }
        if number("max_gap_minutes") < 0 || number("catch_up_days") < 0 {
            return Err(wrong(
                "max_gap_minutes and catch_up_days are 0 or more".to_owned(),
            ));
        }
        let entries = |key: &str| given.get(key).as_map().into_iter().flat_map(Map::iter);
        let mut ratings = IndexMap::new();
        for (node, given) in entries("ratings") {
            let rated = rating(given).ok_or_else(|| {
                wrong(format!(
                    "ratings.{node} needs gpu_watts, cpu_watts, gpus and cpus, numbers 0 or more"
                ))
            })?;
            ratings.insert(node.to_string(), rated);
        }
        let mut members = IndexMap::new();
        for (login, given) in entries("members") {
            let person = member(given).ok_or_else(|| {
                wrong(format!(
                    "members.{login} needs group and ends (a day or empty)"
                ))
            })?;
            members.insert(login.to_string(), person);
        }
        let maintenance = given.get("maintenance");
        let [groups, reservations] =
            ["admin_groups", "reservations"].map(|key| maintenance.get(key));
        if !matches!((groups, reservations), (Json::List(_), Json::List(_))) {
            return Err(wrong(
                "maintenance needs admin_groups and reservations, lists".to_owned(),
            ));
        }
        let row = Entry::new(&given, path)?;
        let compute_nodes = row.texts("compute_nodes")?;
        let row = row.row("maintenance")?;
        let groups = row.texts("admin_groups")?;
        let reservations = row.texts("reservations")?;
        Ok(Config {
            prometheus: text("prometheus"),
            directory: text("dir").into(),
            compute_nodes: compute_nodes.into_iter().collect(),
            ratings,
            members,
            pool_split,
            bill_figure,
            max_gap: usize::try_from(number("max_gap_minutes")).unwrap_or(0),
            catch_up_days: number("catch_up_days"),
            admin_groups: groups.into_iter().collect(),
            maintenance_reservations: reservations,
            textfile: PathBuf::from(text("textfile_dir")).join(text("textfile")),
            metrics_file: text("metrics_file").into(),
        })
    }
}
