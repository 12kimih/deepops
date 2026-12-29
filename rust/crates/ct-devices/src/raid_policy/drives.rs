//! The virtual drives: what each has, what the policy wants, and the sets that make it so.

use std::collections::BTreeSet;
use std::fmt;

use ct_sys::exits::Failure;
use ct_text::text::partition;
use indexmap::IndexMap;

use super::config::{Config, Settings};
use crate::said::field;
use crate::storcli::{Cache, Properties, Storcli, at, drive_properties, spinning_groups};

/// A setting of a virtual drive's cache policy.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub(super) enum Setting {
    Write,
    Read,
    Io,
    DiskCache,
}

impl Setting {
    pub(super) const ALL: [Setting; 4] = [
        Setting::Write,
        Setting::Read,
        Setting::Io,
        Setting::DiskCache,
    ];

    pub(super) fn name(self) -> &'static str {
        match self {
            Setting::Write => "write",
            Setting::Read => "read",
            Setting::Io => "io",
            Setting::DiskCache => "disk_cache",
        }
    }

    /// The argument of storcli's set.
    fn option(self) -> &'static str {
        match self {
            Setting::Write => "wrcache",
            Setting::Read => "rdcache",
            Setting::Io => "iopolicy",
            Setting::DiskCache => "pdcache",
        }
    }

    /// Each value it takes, with storcli's word for it.
    pub(super) fn values(self) -> &'static [(&'static str, &'static str)] {
        match self {
            Setting::Write => &[("WB", "WB"), ("WT", "WT")],
            Setting::Read => &[("RA", "RA"), ("NoRA", "NoRA")],
            Setting::Io => &[("direct", "Direct"), ("cached", "Cached")],
            Setting::DiskCache => &[("on", "On"), ("off", "Off"), ("default", "Default")],
        }
    }
}

/// A virtual drive as the controller shows it; a setting it words in no known way is "".
#[derive(Debug, Clone)]
pub(super) struct Drive {
    pub(super) controller: String,
    number: String,
    device: String,
    /// Of hard disks.
    spinning: bool,
    write: &'static str,
    read: &'static str,
    io: &'static str,
    disk_cache: &'static str,
}

impl Drive {
    fn has(&self, setting: Setting) -> &'static str {
        match setting {
            Setting::Write => self.write,
            Setting::Read => self.read,
            Setting::Io => self.io,
            Setting::DiskCache => self.disk_cache,
        }
    }

    fn path(&self) -> String {
        at(&self.controller, &format!("/v{}", self.number))
    }
}

/// The letters of a text alone, lower case: storcli's words differ in spaces and dashes.
pub(super) fn letters(text: &str) -> String {
    let lower = text.to_lowercase();
    lower.chars().filter(char::is_ascii_lowercase).collect()
}

/// Every virtual drive of every controller.
pub(super) fn all(storcli: &Storcli) -> Result<Vec<Drive>, Failure> {
    let shown = storcli.ask(&["/call", "show", "all"])?;
    if shown.is_empty() {
        return Err(Failure::NoAnswer("storcli found no controller".to_owned()));
    }
    let mut found = Vec::new();
    for answer in shown {
        let id = answer.controller;
        let Some(data) = answer.data else {
            return Err(Failure::NoAnswer(format!(
                "storcli {} show all: {}",
                at(&id, ""),
                answer.error
            )));
        };
        let mut properties: IndexMap<String, Properties> = IndexMap::new();
        for part in storcli.ask(&[&at(&id, "/vall"), "show", "all"])? {
            if part.data.is_none() {
                return Err(Failure::NoAnswer(format!(
                    "storcli {} show all: {}",
                    at(&id, "/vall"),
                    part.error
                )));
            }
            properties.extend(drive_properties(part.data.as_ref()));
        }
        let spinning = spinning_groups(&data);
        for drive in data.get("VD LIST").items() {
            let place = field(drive, "DG/VD");
            let (group, number) = partition(&place, "/");
            let set = properties.get(number).cloned().unwrap_or_default();
            let cache = Cache::of(drive.get("Cache"));
            found.push(Drive {
                controller: id.clone(),
                number: number.to_owned(),
                spinning: spinning.contains(group),
                // Its properties word a drive that always writes back as an ordinary one.
                write: if cache.write == "AWB" {
                    "AWB"
                } else {
                    match letters(&set.write).as_str() {
                        "writeback" => "WB",
                        "writethrough" => "WT",
                        "alwayswriteback" => "AWB",
                        _ => "",
                    }
                },
                read: match cache.read {
                    "ahead" => "RA",
                    "none" => "NoRA",
                    _ => "",
                },
                io: cache.io,
                disk_cache: match letters(&set.disk_cache).as_str() {
                    "enabled" => "on",
                    "disabled" => "off",
                    "disksdefault" | "default" => "default",
                    _ => "",
                },
                device: set.device,
            });
        }
    }
    Ok(found)
}

/// A setting of a drive that is not what the policy says.
#[derive(Debug, Clone)]
pub(super) struct Off {
    drive: Drive,
    setting: Setting,
    wants: String,
}

impl fmt::Display for Off {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.drive.path())?;
        if !self.drive.device.is_empty() {
            write!(f, " ({})", self.drive.device)?;
        }
        let has = match self.drive.has(self.setting) {
            "" => "unknown",
            has => has,
        };
        write!(f, " {}: {has}, wanted {}", self.setting.name(), self.wants)
    }
}

impl Off {
    /// Sets it as it is wanted.
    pub(super) fn set(&self, storcli: &Storcli) -> Result<(), Failure> {
        let values = self.setting.values().iter();
        let word = values
            .filter(|(own, _)| *own == self.wants)
            .map(|&(_, word)| word)
            .next()
            .unwrap_or_default();
        let argument = format!("{}={word}", self.setting.option());
        let path = self.drive.path();
        for answer in storcli.ask(&[&path, "set", &argument])? {
            if answer.data.is_none() {
                return Err(Failure::CannotRun(format!(
                    "storcli {path} set {argument}: {}",
                    answer.error
                )));
            }
        }
        Ok(())
    }
}

/// Each setting of the drives that differs from the policy. An entry that names no drive is
/// refused, so a typo never passes as a policy held.
pub(super) fn wanted(config: &Config, drives: &[Drive]) -> Result<Vec<Off>, Failure> {
    let mut unmatched: BTreeSet<&str> = config.own.keys().map(String::as_str).collect();
    let mut found = Vec::new();
    for drive in drives {
        let names = [&drive.number, &drive.device].into_iter();
        let named: Vec<(&str, &Settings)> = names
            .filter(|name| !name.is_empty())
            .filter_map(|name| Some((name.as_str(), config.own.get(name)?)))
            .collect();
        if let [(first, _), (second, _), ..] = named.as_slice() {
            return Err(Failure::CannotRun(format!(
                "vds names {} twice ({first} and {second}): keep one",
                drive.path()
            )));
        }
        let mut settings = config.every.clone();
        if !drive.spinning {
            settings.shift_remove(&Setting::DiskCache);
        }
        for (name, own) in named {
            unmatched.remove(name);
            settings.extend(own.iter().map(|(setting, value)| (*setting, value.clone())));
        }
        for (setting, wants) in settings {
            if drive.has(setting) != wants {
                found.push(Off {
                    drive: drive.clone(),
                    setting,
                    wants,
                });
            }
        }
    }
    if !unmatched.is_empty() {
        let names: Vec<&str> = unmatched.into_iter().collect();
        return Err(Failure::CannotRun(format!(
            "vds names {}: no virtual drive has that number or device",
            names.join(", ")
        )));
    }
    Ok(found)
}
