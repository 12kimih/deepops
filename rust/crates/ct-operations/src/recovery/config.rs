//! The settings of the recovery, as `roles/node_recovery` writes them.

use std::collections::BTreeMap;
use std::path::PathBuf;

use ct_site::config::{Error, Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;

const KEYS: [(&str, Kind); 12] = [
    ("mode", Kind::Text),
    ("after_seconds", Kind::Number),
    ("cooldown_seconds", Kind::Number),
    ("max_cycles", Kind::Whole),
    ("window_seconds", Kind::Number),
    ("max_nodes", Kind::Whole),
    ("ssh_port", Kind::Whole),
    ("cipher_suite", Kind::Whole),
    ("slurm_user", Kind::Text),
    ("targets", Kind::Map),
    ("textfile", Kind::Text),
    ("state_file", Kind::Text),
];

const OPTIONAL: [(&str, Kind); 1] = [("exporter_port", Kind::Whole)];

/// The BMC of a node, and its login.
pub(super) struct Bmc {
    pub(super) address: String,
    pub(super) user: String,
    /// For ipmitool's environment alone, never its command line.
    pub(super) password: String,
}

pub(super) struct Config {
    pub(super) mode: Mode,
    /// Seconds a node does not respond before it is looked at.
    pub(super) after: f64,
    /// Seconds a node is left to boot after a cycle, or after its power returned.
    pub(super) cooldown: f64,
    /// So many cycles within the window, and the node is left for a person.
    pub(super) max_cycles: i64,
    pub(super) window: f64,
    /// More nodes due at once than this, and none is cycled.
    pub(super) max_nodes: i64,
    pub(super) ssh_port: u16,
    /// `node_exporter`'s on the nodes; without it that way is not asked.
    pub(super) exporter_port: Option<u16>,
    pub(super) cipher_suite: i64,
    /// `SlurmUser`, whose reasons are Slurm's own.
    pub(super) slurm_user: String,
    pub(super) targets: BTreeMap<String, Bmc>,
    pub(super) textfile: PathBuf,
    pub(super) state_file: PathBuf,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                ..Keys::default()
            },
        )?);
        let wrong = |what: &str| {
            Failure::from(Error::Wrong {
                path: path.to_owned(),
                what: what.to_owned(),
            })
        };
        let seconds = |key: &str| config.get(key).as_float().unwrap_or(f64::MAX);
        // A number past 64 bits is as good as none here: no figure of a cluster is.
        let whole = |key: &str| {
            config
                .get(key)
                .as_int()
                .ok_or_else(|| wrong(&format!("{key} is too large")))
        };
        let mode = Mode::read(config.get("mode"), "mode", path, Allowed::On)?;
        let (after, cooldown) = (seconds("after_seconds"), seconds("cooldown_seconds"));
        let window = seconds("window_seconds");
        if after.min(cooldown).min(window) <= 0.0 {
            return Err(wrong(
                "after_seconds, cooldown_seconds and window_seconds must be above 0",
            ));
        }
        let (max_cycles, max_nodes) = (whole("max_cycles")?, whole("max_nodes")?);
        if max_cycles < 1 || max_nodes < 1 {
            return Err(wrong("max_cycles and max_nodes must be 1 or more"));
        }
        // The C library cuts a longer one to a port nobody meant.
        let port = |key: &str| {
            let port = config.get(key).as_int();
            port.and_then(|port| u16::try_from(port).ok())
                .filter(|&port| port > 0)
                .ok_or_else(|| wrong(&format!("{key} must be 1 to 65535")))
        };
        let ssh_port = port("ssh_port")?;
        let exporter_port = config
            .find("exporter_port")
            .map(|_| port("exporter_port"))
            .transpose()?;
        let mut targets = BTreeMap::new();
        for (node, target) in config.get("targets").as_map().into_iter().flatten() {
            let bmc = bmc(target).ok_or_else(|| {
                wrong(&format!("targets: {node} needs address, user and password"))
            })?;
            targets.insert(node.to_owned(), bmc);
        }
        let file = |key: &str| PathBuf::from(config.get(key).text());
        Ok(Config {
            mode,
            after,
            cooldown,
            max_cycles,
            window,
            max_nodes,
            ssh_port,
            exporter_port,
            cipher_suite: whole("cipher_suite")?,
            slurm_user: config.get("slurm_user").text().to_owned(),
            targets,
            textfile: file("textfile"),
            state_file: file("state_file"),
        })
    }
}

fn bmc(target: &Json) -> Option<Bmc> {
    let text = |key: &str| Some(target.get(key).text().to_owned()).filter(|text| !text.is_empty());
    Some(Bmc {
        address: text("address")?,
        user: text("user")?,
        password: text("password")?,
    })
}
