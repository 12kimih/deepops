//! The settings of the rolling updates, as `roles/rolling_updates` writes them.

use std::path::PathBuf;

use ct_site::config::{Error, Keys, Kind, require};
use ct_text::Json;

const KEYS: [(&str, Kind); 4] = [
    ("nodes", Kind::List),
    ("reason", Kind::Text),
    ("state", Kind::Text),
    ("textfile", Kind::Text),
];
const OPTIONAL: [(&str, Kind); 6] = [
    ("textfile_kept", Kind::Text),
    ("prometheus_url", Kind::Text),
    ("reboot_program", Kind::Text),
    ("resume_timeout", Kind::Whole),
    ("diag_config", Kind::Text),
    ("requeue_qos", Kind::List),
];

pub(super) struct Config {
    /// The nodes a round updates, in its order.
    pub(super) nodes: Vec<String>,
    /// What each reboot's reason begins with.
    pub(super) reason: String,
    pub(super) state: PathBuf,
    pub(super) textfile: PathBuf,
    /// The metrics' copy on disk.
    pub(super) kept: Option<PathBuf>,
    /// Where the nodes' update facts are read, "" for nowhere.
    pub(super) prometheus: String,
    /// The program slurmctld must reboot a node with, "" in a config that arms nothing.
    pub(super) reboot_program: String,
    /// Seconds an upgrade and a reboot may take together.
    pub(super) resume_timeout: i64,
    /// The GPU diagnoses' own config, "" for none.
    pub(super) diagnoses: String,
    /// The QoS whose jobs a round does not wait for.
    pub(super) requeue: Vec<String>,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                retired: &["scontrol"],
            },
        )?);
        let nodes = config.get("nodes").items();
        if nodes.iter().any(|node| node.text().is_empty()) {
            return Err(Error::Wrong {
                path: path.to_owned(),
                what: "nodes is a list of node names".to_owned(),
            });
        }
        let requeue = config.get("requeue_qos").items().iter();
        let text = |key: &str| config.get(key).text().to_owned();
        let seconds = config.find("resume_timeout");
        Ok(Config {
            nodes: nodes.iter().map(|node| node.text().to_owned()).collect(),
            reason: text("reason"),
            state: PathBuf::from(text("state")),
            textfile: PathBuf::from(text("textfile")),
            kept: Some(text("textfile_kept"))
                .filter(|kept| !kept.is_empty())
                .map(PathBuf::from),
            prometheus: text("prometheus_url"),
            reboot_program: text("reboot_program"),
            resume_timeout: seconds.map_or(0, |seconds| seconds.as_int().unwrap_or(i64::MAX)),
            diagnoses: text("diag_config"),
            requeue: requeue.map(|qos| qos.text().to_owned()).collect(),
        })
    }
}
