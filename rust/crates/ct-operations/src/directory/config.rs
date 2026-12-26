//! The settings of the directory's backup, as `roles/ldap_server` writes them.

use ct_site::config::{Keys, Kind, require};
use ct_text::Json;

use super::{dirsrv, openldap};
use crate::sets::Producer;
use crate::sets::destination::problems;
use crate::sets::run::{Plan, Refused};

const KEYS: [(&str, Kind); 8] = [
    ("weekly_day", Kind::Whole),
    ("textfile_dir", Kind::Text),
    ("textfile", Kind::Text),
    ("work_dir", Kind::Text),
    ("metrics_file", Kind::Text),
    ("step_timeout", Kind::Whole),
    ("destinations", Kind::List),
    ("suffix", Kind::Text),
];
const OPTIONAL: [(&str, Kind); 2] = [("server", Kind::Text), ("instance", Kind::Text)];

/// The directory server of the host.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Server {
    OpenLdap,
    /// 389 Directory Server, by the name of its instance.
    Dirsrv {
        instance: String,
    },
}

pub(super) struct Config {
    pub(super) plan: Plan,
    pub(super) server: Server,
    /// The name of the tree's top entry.
    pub(super) suffix: String,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Refused> {
        let config = Json::Map(require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                retired: &[],
            },
        )?);
        let needed = [
            "textfile_dir",
            "textfile",
            "work_dir",
            "metrics_file",
            "suffix",
        ];
        let mut found: Vec<String> = needed
            .into_iter()
            .filter(|key| config.get(key).text().is_empty())
            .map(|key| format!("{key} is not set"))
            .collect();
        let instance = config.get("instance").text();
        let plain = |c: char| c.is_ascii_alphanumeric() || matches!(c, '_' | '-');
        let server = match config.find("server").map(Json::text) {
            None | Some("openldap") => Server::OpenLdap,
            Some("389ds") => {
                if instance.is_empty() || !instance.chars().all(plain) {
                    found.push("instance must name the 389 Directory Server instance".to_owned());
                }
                Server::Dirsrv {
                    instance: instance.to_owned(),
                }
            }
            Some(_) => {
                found.push("server must be one of openldap, 389ds".to_owned());
                Server::OpenLdap
            }
        };
        let whole = |key: &str| config.get(key).as_int();
        if !whole("weekly_day").is_some_and(|day| (1..=7).contains(&day)) {
            found.push("weekly_day must be 1 (Monday) to 7 (Sunday)".to_owned());
        }
        if whole("step_timeout").is_none_or(|time| time <= 0) {
            found.push("step_timeout must be positive".to_owned());
        }
        found.extend(problems(config.get("destinations").items())?);
        if !found.is_empty() {
            return Err(Refused::Config(format!("{path}: {}", found.join("; "))));
        }
        let producer = Producer {
            folder: "ldap",
            prefix: "ldap_backup_",
            files: match server {
                Server::OpenLdap => openldap::DUMPS,
                Server::Dirsrv { .. } => dirsrv::DUMPS,
            },
        };
        Ok(Config {
            plan: Plan::of(producer, &config),
            server,
            suffix: config.get("suffix").text().to_owned(),
        })
    }
}
