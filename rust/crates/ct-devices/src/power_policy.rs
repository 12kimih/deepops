//! power-policy: the host's power management held at full performance.
//!
//! A compute host wants every device at speed, all the time: the CPU governor and its hints,
//! the `PCIe` and SATA link power states, every GPU. Run at boot before slurmd and again on a
//! timer, `apply` puts back what anything else changed (a job, a package, a firmware event) and
//! says so. A refusal fails nothing: what the firmware owns is no deploy's to fix, and the
//! metrics carry it to the alert.

mod gpus;
mod links;

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::line;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK, reason};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::text::strip;
use ct_walk::matching;

use crate::sysfs::put;

const NAME: &str = "power-policy";
const USAGE: &str =
    "    power-policy apply CONFIG.json   set every setting found off; write the metrics
    power-policy check CONFIG.json   list the settings found off; set nothing";

/// Whether what is off is set, or only listed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Action {
    Apply,
    Check,
}

/// A setting's figures: what it covers, how much of it was off, and what would not be set.
#[derive(Debug, Clone, Default)]
struct Row {
    setting: String,
    files: i64,
    off: i64,
    refused: i64,
}

impl Row {
    fn new(setting: &str) -> Self {
        Row {
            setting: setting.to_owned(),
            ..Row::default()
        }
    }

    fn refuse(&mut self, why: &str) {
        output::say(&format!("{NAME}: {why}"));
        self.refused += 1;
    }
}

pub(crate) fn main(words: &[String]) -> ExitCode {
    let asked = match words {
        [action, config] => match action.as_str() {
            "apply" => Some((Action::Apply, config)),
            "check" => Some((Action::Check, config)),
            _ => None,
        },
        _ => None,
    };
    let Some((action, config)) = asked else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || run(action, &Config::load(config)?))
}

fn run(action: Action, config: &Config) -> Result<u8, Failure> {
    let gpus = match &config.gpu {
        Some(gpu) => gpus::rows(gpu, &config.sys_root, action)?,
        None => Vec::new(),
    };
    let mut rows = Vec::new();
    for setting in &config.settings {
        rows.push(setting.row(&config.sys_root, action)?);
    }
    rows.push(links::row(&config.sys_root, action)?);
    rows.extend(gpus);
    if action == Action::Check {
        return Ok(u8::from(rows.iter().any(|row| row.off + row.refused > 0)));
    }
    files::write_textfile(Path::new(&config.textfile), &text(&rows), None)?;
    Ok(OK)
}

struct Config {
    /// The sysfs root, /sys.
    sys_root: String,
    textfile: String,
    settings: Vec<Setting>,
    /// No GPU settings without it.
    gpu: Option<Gpu>,
}

struct Gpu {
    /// nvidia-smi, by its name or its path.
    nvidia_smi: String,
    /// The file that has the node's power cap.
    power_cap_file: String,
}

/// The files of sysfs a pattern names, and the value each must hold. A host without them (no
/// SATA host, another CPU frequency driver) has no such setting.
struct Setting {
    path: String,
    value: String,
    /// Only the files beside a `name` that holds one of these: an idle state's number is
    /// another state on another processor.
    named: Option<Vec<String>>,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[
                    ("sys_root", Kind::Text),
                    ("textfile", Kind::Text),
                    ("settings", Kind::List),
                ],
                optional: &[("gpu", Kind::Map)],
                retired: &[],
            },
        )?;
        let wrong = |what: &str| Failure::CannotRun(format!("{path}: {what}"));
        let exactly = |value: &Json, keys: [&str; 2]| {
            let map = value.as_map();
            map.is_some_and(|map| map.len() == 2 && keys.iter().all(|key| map.contains_key(key)))
        };
        let gpu = match config.get("gpu") {
            None => None,
            Some(gpu) => {
                let text = |key| gpu.get(key).as_str().map(str::to_owned);
                let both = text("nvidia_smi").zip(text("power_cap_file"));
                let (nvidia_smi, power_cap_file) = both
                    .filter(|_| exactly(gpu, ["nvidia_smi", "power_cap_file"]))
                    .ok_or_else(|| {
                        wrong("gpu needs exactly nvidia_smi and power_cap_file, strings")
                    })?;
                Some(Gpu {
                    nvidia_smi,
                    power_cap_file,
                })
            }
        };
        let mut settings = Vec::new();
        let listed = config.get("settings").map(Json::items).unwrap_or_default();
        for (number, setting) in listed.iter().enumerate() {
            let wrong = |what: &str| wrong(&format!("settings[{number}]: {what}"));
            let known = |key: &str| ["path", "value", "named"].contains(&key);
            if !setting.as_map().is_some_and(|map| {
                map.contains_key("path") && map.contains_key("value") && map.keys().all(known)
            }) {
                return Err(wrong("needs path and value, and may have named"));
            }
            let (path, value) = (setting.get("path").text(), setting.get("value").text());
            if path.is_empty() || value.is_empty() {
                return Err(wrong("path and value are non-empty strings"));
            }
            if path.starts_with('/') || path.split('/').any(|part| part == "..") {
                return Err(wrong("path is relative to sys_root, without .."));
            }
            let named = if setting
                .as_map()
                .is_some_and(|map| map.contains_key("named"))
            {
                let name = |name: &Json| {
                    name.as_str()
                        .filter(|name| !name.is_empty())
                        .map(str::to_owned)
                };
                let names: Option<Vec<String>> =
                    setting.get("named").items().iter().map(name).collect();
                let names = names.filter(|names| !names.is_empty());
                Some(names.ok_or_else(|| wrong("named is a list of names"))?)
            } else {
                None
            };
            settings.push(Setting {
                path: path.to_owned(),
                value: value.to_owned(),
                named,
            });
        }
        let text = |key| {
            config
                .get(key)
                .map(Json::text)
                .unwrap_or_default()
                .to_owned()
        };
        Ok(Config {
            sys_root: text("sys_root"),
            textfile: text("textfile"),
            settings,
            gpu,
        })
    }
}

/// A path below the sysfs root.
fn below(root: &str, path: &str) -> String {
    let slash = if root.is_empty() || root.ends_with('/') {
        ""
    } else {
        "/"
    };
    format!("{root}{slash}{path}")
}

/// The paths of a pattern, in order.
fn paths(pattern: &str) -> Result<Vec<String>, Failure> {
    let text = |path: PathBuf| path.to_string_lossy().into_owned();
    Ok(matching(pattern)?.into_iter().map(text).collect())
}

/// The value a file holds: the option in brackets of one that lists every choice ("[default]
/// performance"), else its text.
fn held(path: &str) -> io::Result<String> {
    let bytes = fs::read(path)?;
    let text = String::from_utf8_lossy(&bytes);
    let text = strip(&text);
    let chosen = text.match_indices('[').find_map(|(at, _)| {
        let (choice, _) = text.get(at + 1..)?.split_once(']')?;
        (!choice.is_empty()).then_some(choice)
    });
    Ok(chosen.unwrap_or(text).to_owned())
}

impl Setting {
    /// Whether the setting covers this file of its pattern.
    fn covers(&self, path: &str) -> bool {
        self.named.as_ref().is_none_or(|names| {
            let name = Path::new(path).with_file_name("name");
            held(&name.to_string_lossy()).is_ok_and(|name| names.contains(&name))
        })
    }

    fn row(&self, sys_root: &str, action: Action) -> Result<Row, Failure> {
        let mut row = Row::new(&self.path);
        let want = &self.value;
        for path in paths(&below(sys_root, &self.path))? {
            if !self.covers(&path) {
                continue;
            }
            row.files += 1;
            let have = match held(&path) {
                Ok(have) => have,
                Err(error) => {
                    row.refuse(&format!("{path}: {}", reason(&error)));
                    continue;
                }
            };
            if have == *want {
                continue;
            }
            row.off += 1;
            if action == Action::Check {
                output::write(&format!("{path}: {have}, wants {want}\n"))?;
                continue;
            }
            let now = put(&path, want)
                .and_then(|()| held(&path))
                .unwrap_or_else(|error| format!("{have} ({})", reason(&error)));
            if now == *want {
                output::write(&format!("{path}: {have} -> {want}\n"))?;
            } else {
                row.refuse(&format!("{path}: the kernel keeps {now}, not {want}"));
            }
        }
        Ok(row)
    }
}

/// The metrics, one series per setting.
fn text(rows: &[Row]) -> String {
    const LAST: &str = "power_policy_last_success_timestamp_seconds";
    type Figure = fn(&Row) -> i64;
    let families: [(&str, &str, Figure); 3] = [
        (
            "power_policy_files",
            "Files (GPUs) the setting covers.",
            |row| row.files,
        ),
        (
            "power_policy_off",
            "Files (GPUs) found off the setting at the last run.",
            |row| row.off,
        ),
        (
            "power_policy_refused",
            "Files (GPUs) that could not be set to the setting.",
            |row| row.refused,
        ),
    ];
    let mut out = Vec::new();
    for (name, help, figure) in families {
        out.push(format!("# HELP {name} {help}"));
        out.push(format!("# TYPE {name} gauge"));
        for row in rows {
            let labels = [("setting", row.setting.as_str())];
            out.push(line(name, &labels, &figure(row).to_string()));
        }
    }
    out.push(format!(
        "# HELP {LAST} When an apply last ran through every setting."
    ));
    out.push(format!("# TYPE {LAST} gauge"));
    let now = time::seconds_now().to_string();
    out.push(line::<&str, &str>(LAST, &[], &now));
    out.join("\n") + "\n"
}
