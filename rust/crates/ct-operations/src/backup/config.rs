//! The settings of the controller's backup, as `roles/slurm_backup` writes them.

use std::path::PathBuf;

use ct_site::config::{Keys, Kind, require};
use ct_text::Json;

use super::PRODUCER;
use crate::sets::destination::{problems, tidy};
use crate::sets::run::{Plan, Refused};

const KEYS: [(&str, Kind); 10] = [
    ("database", Kind::Text),
    ("state_dir", Kind::Text),
    ("munge_key", Kind::Text),
    ("weekly_day", Kind::Whole),
    ("textfile_dir", Kind::Text),
    ("textfile", Kind::Text),
    ("work_dir", Kind::Text),
    ("metrics_file", Kind::Text),
    ("step_timeout", Kind::Whole),
    ("destinations", Kind::List),
];
const OPTIONAL: [(&str, Kind); 2] = [("restore_database", Kind::Text), ("dirs", Kind::List)];
/// The scratch database of the restore test where the config names none.
const SCRATCH: &str = "slurm_backup_restore_test";

pub(super) struct Config {
    pub(super) plan: Plan,
    /// The accounting database, "" on a controller that does not hold it.
    pub(super) database: String,
    pub(super) state_dir: PathBuf,
    pub(super) munge_key: Option<PathBuf>,
    /// The directories of other records, each archived by its own name.
    pub(super) dirs: Vec<PathBuf>,
    pub(super) restore_database: String,
}

impl Config {
    /// A config the commands can run: every problem is named.
    pub(super) fn load(path: &str) -> Result<Self, Refused> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                retired: &[],
            },
        )?);
        let mut found = unset(&config);
        let whole = |key: &str| config.get(key).as_int();
        if !whole("weekly_day").is_some_and(|day| (1..=7).contains(&day)) {
            found.push("weekly_day must be 1 (Monday) to 7 (Sunday)".to_owned());
        }
        if whole("step_timeout").is_none_or(|time| time <= 0) {
            found.push("step_timeout must be positive".to_owned());
        }
        let dirs = config.get("dirs").items();
        if !dirs.iter().all(|dir| dir.text().starts_with('/')) {
            found.push("dirs must be absolute paths".to_owned());
        } else if !named_apart(dirs) {
            found.push("dirs must end in names of their own (each is archived by it)".to_owned());
        }
        found.extend(problems(config.get("destinations").items())?);
        if !found.is_empty() {
            return Err(Refused::Config(format!("{path}: {}", found.join("; "))));
        }
        let text = |key: &str| config.get(key).text();
        Ok(Config {
            plan: Plan::of(PRODUCER, &config),
            database: text("database").to_owned(),
            state_dir: tidy(text("state_dir")),
            munge_key: Some(text("munge_key"))
                .filter(|key| !key.is_empty())
                .map(tidy),
            dirs: dirs.iter().map(|dir| tidy(dir.text())).collect(),
            restore_database: config
                .find("restore_database")
                .map_or(SCRATCH, Json::text)
                .to_owned(),
        })
    }
}

fn unset(config: &Json) -> Vec<String> {
    let needed = [
        "state_dir",
        "metrics_file",
        "textfile_dir",
        "textfile",
        "work_dir",
    ];
    needed
        .into_iter()
        .filter(|key| config.get(key).text().is_empty())
        .map(|key| format!("{key} is not set"))
        .collect()
}

/// Whether the last part of each path is no other's.
fn named_apart(dirs: &[Json]) -> bool {
    let mut names: Vec<String> = dirs
        .iter()
        .map(|dir| {
            let dir = tidy(dir.text());
            let last = dir.components().next_back();
            last.map(|part| part.as_os_str().to_string_lossy().into_owned())
                .unwrap_or_default()
        })
        .collect();
    names.sort_unstable();
    names.dedup();
    names.len() == dirs.len()
}
