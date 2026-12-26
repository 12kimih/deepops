//! The config `roles/container_storage_gc` writes.

use std::path::Path;

use ct_site::config::{Error, Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;

use super::store::Template;
use crate::container_conf::{enroot_value, podman_value};

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("textfile", Kind::Text),
        ("unused_days", Kind::Whole),
        ("max_used_percent", Kind::Whole),
        ("stores", Kind::List),
    ],
    optional: &[
        ("uid_min", Kind::Whole),
        // The copy that survives a reboot.
        ("textfile_kept", Kind::Text),
        ("mode", Kind::Text),
        // The numbers the roster records as left: one it does not have never counts as left.
        ("left_uids", Kind::List),
    ],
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
                let key = value.get("key").as_str().unwrap_or("ENROOT_CACHE_PATH");
                Tool::Enroot(key.to_owned())
            }
            kind => return Err(format!("stores: unknown store kind {kind}")),
        };
        let busy = value.get("busy").items().iter().filter_map(Json::as_str);
        let busy: Vec<String> = busy.map(str::to_owned).collect();
        if busy.is_empty() {
            // Without one no store would ever be spared.
            return Err("stores: each has busy, the programs that use it".to_owned());
        }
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
        let wrong = |what: &str| {
            Failure::from(Error::Wrong {
                path: path.to_owned(),
                what: what.to_owned(),
            })
        };
        let text = |key: &str| config.get(key).and_then(Json::as_str).map(str::to_owned);
        let whole = |key: &str| config.get(key).and_then(Json::as_int);
        let items = |key: &str| config.get(key).map(Json::items).unwrap_or_default();
        let uid = |value: &Json| match value {
            Json::Int(uid) => Some(*uid),
            _ => None,
        };
        let left: Option<Vec<i64>> = items("left_uids").iter().map(uid).collect();
        let left = left.ok_or_else(|| wrong("left_uids is a list of UIDs (numbers)"))?;
        let mode = match config.get("mode") {
            Some(mode) => Mode::read(mode, "mode", path, Allowed::On)?,
            None => Mode::Enforce,
        };
        let stores = items("stores").iter().map(Source::read);
        Ok(Config {
            textfile: text("textfile").unwrap_or_default(),
            textfile_kept: text("textfile_kept").filter(|path| !path.is_empty()),
            unused_days: whole("unused_days").unwrap_or(i64::MAX),
            max_used_percent: whole("max_used_percent").unwrap_or(100),
            uid_min: whole("uid_min").unwrap_or(1000),
            mode,
            left,
            stores: stores
                .collect::<Result<_, _>>()
                .map_err(|what| wrong(&what))?,
        })
    }
}
