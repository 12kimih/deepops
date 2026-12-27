//! The config `roles/container_storage_gc` writes.

use std::path::Path;

use ct_site::config::{Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;

use super::store::Template;
use crate::container_conf::{enroot_value, podman_value};
use crate::settings::{Settings, wrong};

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("textfile", Kind::Text),
        // The copy that survives a reboot.
        ("textfile_kept", Kind::Text),
        ("unused_days", Kind::Whole),
        ("max_used_percent", Kind::Whole),
        ("stores", Kind::List),
        ("mode", Kind::Text),
        // The numbers the roster records as left: one it does not have never counts as left.
        ("left_uids", Kind::List),
    ],
    optional: &[("uid_min", Kind::Whole)],
    retired: &["active_uids", "docker"],
};

/// The tool whose own settings say where its stores are.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Tool {
    Podman,
    /// By the setting of this name.
    Enroot(String),
}

/// One tool's stores.
#[derive(Debug, Clone)]
pub(super) struct Source {
    pub(super) name: String,
    tool: Tool,
    /// The tool's configuration.
    pub(super) config: String,
    /// The programs that use a store, by the start of their names.
    pub(super) busy: Vec<String>,
}

impl Source {
    fn read(value: &Json) -> Result<Self, String> {
        let text = |key: &str| {
            let text = value.get(key).as_str().map(str::to_owned);
            text.ok_or_else(|| format!("stores: each has a {key}, a text"))
        };
        let tool = match text("kind")?.as_str() {
            "podman" => Tool::Podman,
            "enroot" => {
                let default = Json::from("ENROOT_CACHE_PATH");
                let key = value.find("key").unwrap_or(&default).as_str();
                let key = key.ok_or("stores: an enroot's key is a text")?;
                Tool::Enroot(key.to_owned())
            }
            kind => return Err(format!("stores: unknown store kind {kind}")),
        };
        let busy = value.get("busy").items().iter();
        let busy: Option<Vec<String>> = busy
            .map(|program| program.as_str().map(str::to_owned))
            .collect();
        // Without one no store would ever be spared.
        let busy = busy.filter(|busy| !busy.is_empty());
        let busy = busy.ok_or("stores: each has busy, the programs that use it")?;
        Ok(Source {
            name: text("name")?,
            tool,
            config: text("config")?,
            busy,
        })
    }

    /// Where the tool keeps each user's store, by its own settings; None where that is no path
    /// of a user's.
    pub(super) fn template(&self) -> Option<Template> {
        let config = Path::new(&self.config);
        let value = match &self.tool {
            Tool::Podman => podman_value(config),
            Tool::Enroot(key) => enroot_value(config, key),
        };
        Template::read(&value?)
    }
}

#[derive(Debug, Clone)]
pub(super) struct Config {
    pub(super) textfile: String,
    pub(super) textfile_kept: Option<String>,
    pub(super) unused_days: i64,
    pub(super) max_used_percent: i64,
    pub(super) uid_min: i64,
    pub(super) mode: Mode,
    pub(super) left: Vec<i64>,
    pub(super) stores: Vec<Source>,
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = require(path, KEYS)?;
        let settings = Settings::new(path, &config);
        let wrong = |what: &str| wrong(path, what.to_owned());
        let (text, whole) = (|key| settings.text(key), |key| settings.whole(key));
        let uid = |value: &Json| match value {
            Json::Int(uid) => Some(*uid),
            _ => None,
        };
        let left: Option<Vec<i64>> = settings.items("left_uids")?.iter().map(uid).collect();
        let left = left.ok_or_else(|| wrong("left_uids is a list of UIDs (numbers)"))?;
        let mode = config.get("mode").unwrap_or(&Json::Null);
        let mode = Mode::read(mode, "mode", path, Allowed::On)?;
        let stores = settings.items("stores")?.iter().map(Source::read);
        Ok(Config {
            textfile: text("textfile")?.unwrap_or_default(),
            textfile_kept: text("textfile_kept")?.filter(|path| !path.is_empty()),
            unused_days: whole("unused_days")?.unwrap_or(i64::MAX),
            max_used_percent: whole("max_used_percent")?.unwrap_or(100),
            uid_min: whole("uid_min")?.unwrap_or(1000),
            mode,
            left,
            stores: stores
                .collect::<Result<_, _>>()
                .map_err(|what| wrong(&what))?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn a_list_of_other_things_is_refused() {
        let config = |change: &str| {
            let store = r#"{"name": "a", "kind": "enroot", "config": "/x", "busy": ["enroot"]"#;
            let text = format!(
                r#"{{"textfile": "", "textfile_kept": "", "mode": "report", "unused_days": 1,
                    "max_used_percent": 1, "left_uids": [], "stores": [{store}{change}"#
            );
            refused(&text, Config::load)
        };
        for (change, said) in [
            (
                r#", "busy": ["enroot", 5]}]}"#,
                "stores: each has busy, the programs that use it",
            ),
            (
                r#", "busy": "enroot"}]}"#,
                "stores: each has busy, the programs that use it",
            ),
            (r#", "key": 5}]}"#, "stores: an enroot's key is a text"),
            (
                r#"}], "left_uids": ["2001"]}"#,
                "left_uids is a list of UIDs (numbers)",
            ),
            (
                r#"}], "uid_min": 99999999999999999999}"#,
                "uid_min: 99999999999999999999 is not a whole number of 64 bits",
            ),
        ] {
            assert_eq!(config(change), format!("CONFIG: {said}"));
        }
    }
}
