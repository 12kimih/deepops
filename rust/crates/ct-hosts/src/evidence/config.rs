//! The config `roles/host_evidence` writes.

use ct_site::config::{Error, Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;

use crate::boots;
use crate::docker::Docker;
use crate::settings::Settings;
use crate::{leftovers, load};

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("proc_root", Kind::Text),
        ("cgroup_root", Kind::Text),
        ("textfile", Kind::Text),
        ("nvidia_smi", Kind::Text),
        ("systemctl", Kind::Text),
    ],
    optional: &[
        ("jobs_only", Kind::Text),
        ("subuid", Kind::Text),
        ("journalctl", Kind::Text),
        ("journal", Kind::Text),
        ("machine_id", Kind::Text),
        ("ipmitool", Kind::Text),
        ("ipmi_device", Kind::Text),
        ("run", Kind::Text),
        ("nft", Kind::Text),
        ("resolv_conf", Kind::Text),
        ("gpu_outside_mode", Kind::Text),
        ("outside_mode", Kind::Text),
        ("people_uids", Kind::List),
        ("docker", Kind::Map),
        ("site_info", Kind::Text),
        ("login_leftovers", Kind::Map),
        ("login_load", Kind::Map),
        ("io_logins", Kind::Map),
        ("gres", Kind::Map),
    ],
    retired: &[],
};

/// The gres.conf Slurm reads here: its directory and the node's name.
#[derive(Debug, Clone)]
pub(super) struct Gres {
    pub(super) directory: String,
    pub(super) node: String,
}

#[derive(Debug, Clone)]
pub(super) struct Config {
    pub(super) proc_root: String,
    pub(super) cgroup_root: String,
    pub(super) textfile: String,
    pub(super) nvidia_smi: String,
    pub(super) systemctl: String,
    pub(super) jobs_only: String,
    pub(super) subuid: String,
    pub(super) journalctl: String,
    /// Where the journal is kept, and whose it is there.
    pub(super) journal: String,
    pub(super) machine_id: String,
    pub(super) ipmitool: String,
    pub(super) ipmi_device: String,
    /// Where the units of nftables tables leave their notes.
    pub(super) run: String,
    pub(super) nft: String,
    pub(super) resolv_conf: String,
    /// Off where a GPU in no job is how the host is used.
    pub(super) gpu_outside: Mode,
    pub(super) outside: Mode,
    /// The first and the last number of the people.
    pub(super) people: Option<(i64, i64)>,
    pub(super) docker: Option<Docker>,
    /// Another file of site facts than the host's.
    pub(super) site_info: Option<String>,
    pub(super) login_leftovers: Option<leftovers::Config>,
    pub(super) login_load: Option<load::Config>,
    pub(super) gres: Option<Gres>,
}

/// Two numbers, or None where there are not two: the rules that go by them refuse that.
fn people(settings: &Settings<'_>) -> Result<Option<(i64, i64)>, Failure> {
    if settings.items("people_uids")?.len() == 2 {
        settings.people("people_uids").map(Some)
    } else {
        Ok(None)
    }
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = require(path, KEYS)?;
        let wrong = |what: &str| -> Failure {
            let error = Error::Wrong {
                path: path.to_owned(),
                what: what.to_owned(),
            };
            error.into()
        };
        let text = |key: &str| config.get(key).and_then(Json::as_str).map(str::to_owned);
        let needed = |key| text(key).unwrap_or_default();
        let or = |key, default: &str| text(key).unwrap_or_else(|| default.to_owned());
        let people = people(&Settings::new(path, &config))?;
        let gpu_outside = match config.get("gpu_outside_mode") {
            None => Mode::Report,
            Some(value) => {
                let mode = Mode::read(value, "gpu_outside_mode", path, Allowed::Any)?;
                if people.is_none() {
                    return Err(wrong("gpu_outside_mode needs people_uids: [first, last]"));
                }
                mode
            }
        };
        let outside = match config.get("outside_mode") {
            None => Mode::Report,
            Some(value) => Mode::read(value, "outside_mode", path, Allowed::Any)?,
        };
        let docker = match config.get("docker").and_then(Json::as_map) {
            None => None,
            Some(section) => {
                let texts =
                    ["socket", "label", "mode"].map(|key| section.get(key).and_then(Json::as_str));
                let [Some(socket), Some(label), Some(mode)] = texts else {
                    return Err(wrong("docker is {socket, label, mode}, each a string"));
                };
                if section.len() != texts.len() {
                    return Err(wrong("docker is {socket, label, mode}, each a string"));
                }
                let mode = Mode::read(&mode.into(), "docker.mode", path, Allowed::Any)?;
                if people.is_none() {
                    return Err(wrong("docker needs people_uids: [first, last]"));
                }
                Some(Docker {
                    socket: socket.to_owned(),
                    label: label.to_owned(),
                    mode,
                })
            }
        };
        // A section is empty where the host is no login node.
        let section = |key: &str| {
            let section = config.get(key).and_then(Json::as_map);
            section.filter(|section| !section.is_empty())
        };
        let login_leftovers =
            section("login_leftovers").map(|own| leftovers::Config::read(own, path));
        let login_leftovers = login_leftovers.transpose()?;
        let login_load = section("login_load").map(|own| load::Config::read(own, path));
        let login_load = login_load.transpose()?;
        if let Some(own) = section("io_logins") {
            io_logins(own, path)?;
        }
        let gres = match section("gres") {
            None => None,
            Some(gres) => {
                let of = |key: &str| gres.get(key).and_then(Json::as_str).map(str::to_owned);
                let (Some(directory), Some(node)) = (of("conf_dir"), of("node")) else {
                    return Err(wrong("gres is {conf_dir, node}, each a string"));
                };
                Some(Gres { directory, node })
            }
        };
        Ok(Config {
            proc_root: needed("proc_root"),
            cgroup_root: needed("cgroup_root"),
            textfile: needed("textfile"),
            nvidia_smi: needed("nvidia_smi"),
            systemctl: needed("systemctl"),
            jobs_only: or("jobs_only", "/etc/deepops/jobs-only.json"),
            subuid: or("subuid", "/etc/subuid"),
            journalctl: or("journalctl", "journalctl"),
            journal: or("journal", boots::JOURNAL),
            machine_id: or("machine_id", boots::MACHINE_ID),
            ipmitool: or("ipmitool", "ipmitool"),
            ipmi_device: or("ipmi_device", "/dev/ipmi0"),
            run: or("run", "/run"),
            nft: or("nft", "nft"),
            resolv_conf: or("resolv_conf", "/etc/resolv.conf"),
            gpu_outside,
            outside,
            people,
            docker,
            site_info: text("site_info").filter(|path| !path.is_empty()),
            login_leftovers,
            login_load,
            gres,
        })
    }
}

/// The part of the command that ends what the I/O rule takes of the logins here
/// (`cluster_tools.io_logins`, which no program of these is): checked with the rest of the file.
fn io_logins(own: &Map, path: &str) -> Result<(), Failure> {
    let wrong = |what: &str| -> Failure {
        let error = Error::Wrong {
            path: path.to_owned(),
            what: what.to_owned(),
        };
        error.into()
    };
    let text = |key: &str| own.get(key).and_then(Json::as_str);
    let mounts = own
        .get("mounts")
        .filter(|mounts| matches!(mounts, Json::List(_)));
    let (Some(mounts), Some(_), Some(_), 3) = (mounts, text("mode"), text("fs_usage"), own.len())
    else {
        return Err(wrong("io_logins holds mounts, mode, fs_usage"));
    };
    let is_mount = |mount: &Json| mount.as_str().is_some_and(|mount| mount.starts_with('/'));
    if !mounts.items().iter().all(is_mount) {
        return Err(wrong("io_logins.mounts must be a list of mount points"));
    }
    let mode = own.get("mode").unwrap_or(&Json::Null);
    Mode::read(mode, "io_logins.mode", path, Allowed::On).map(drop)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn a_rule_of_the_wrong_shape_is_refused() {
        let config = |rest: &str| {
            let paths = KEYS
                .needed
                .iter()
                .map(|(key, _)| format!(r#""{key}": "/x""#));
            let paths: Vec<String> = paths.collect();
            refused(&format!("{{{}, {rest}}}", paths.join(", ")), Config::load)
        };
        let load = r#""modes": {"polling": "enforce", "tree-size": "enforce"}, "state": "/x""#;
        for (rest, said) in [
            (
                r#""people_uids": ["x", 5]"#.to_owned(),
                "people_uids is [first, last]",
            ),
            (
                r#""outside_mode": "enforced""#.to_owned(),
                "outside_mode is one of enforce, report, off, not 'enforced'",
            ),
            (
                r#""gpu_outside_mode": "enforce", "people_uids": [5]"#.to_owned(),
                "gpu_outside_mode needs people_uids: [first, last]",
            ),
            (
                format!(
                    r#""login_load": {{{load}, "people_uids": [1, 2], "filesystems": ["nfs4", 5]}}"#
                ),
                "login_load.filesystems: 5 is not a text",
            ),
            (
                r#""gres": {"conf_dir": "/x"}"#.to_owned(),
                "gres is {conf_dir, node}, each a string",
            ),
        ] {
            assert_eq!(config(&rest), format!("CONFIG: {said}"));
        }
    }
}
