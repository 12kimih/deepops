//! io-fairness: blk-iocost's cost model and latency targets for the disks under given mounts.
//!
//! iocost shares a disk by cgroup weight, charging each I/O what the model says the device pays
//! for it. The model is the device's own, measured: the kernel's for a rotational disk is a
//! generic single drive's, which caps a RAID at a fraction of what it does. Each mount is
//! resolved to the whole disk under it at every run, so a device numbered otherwise after a
//! reboot is found again.

use std::fs::{self, OpenOptions};
use std::io::{self, Write as _};
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::line as series;
use ct_site::config::{Keys, Kind, require};
use ct_sys::blockdev::{device_name, disk_of};
use ct_sys::exits::{CANNOT_RUN, Failure, OK, reason};
use ct_sys::{files, output};
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::float_repr;
use ct_text::text::{strip, words as split_words};

use crate::said::{of_file, unforeseen};

const NAME: &str = "io-fairness";
const USAGE: &str =
    "    io-fairness apply CONFIG.json    write each device's model, then its QoS (enable as set)
    io-fairness reset CONFIG.json    turn iocost off and give each device back the kernel's model
    io-fairness show CONFIG.json     what the kernel holds for each device";
const MODEL: [&str; 6] = [
    "rbps",
    "rseqiops",
    "rrandiops",
    "wbps",
    "wseqiops",
    "wrandiops",
];
const QOS: [&str; 6] = ["rpct", "rlat", "wpct", "wlat", "min", "max"];

type Action = fn(&Config) -> Result<u8, Failure>;

pub(crate) fn main(words: &[String]) -> ExitCode {
    let asked = match words {
        [action, config] => match action.as_str() {
            "apply" => Some((apply as Action, config)),
            "reset" => Some((reset as Action, config)),
            "show" => Some((show as Action, config)),
            _ => None,
        },
        _ => None,
    };
    let Some((action, config)) = asked else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        action(&Config::load(config)?).map_err(|failure| unforeseen(NAME, failure))
    })
}

struct Config {
    cgroup_root: String,
    /// The sysfs root, /sys.
    sys_root: String,
    textfile: String,
    devices: Vec<Device>,
}

struct Device {
    mount: String,
    enable: bool,
    /// The figures of the two lines, as they are written into them.
    model: String,
    qos: String,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[
                    ("cgroup_root", Kind::Text),
                    ("sys_root", Kind::Text),
                    ("textfile", Kind::Text),
                    ("devices", Kind::List),
                ],
                ..Keys::default()
            },
        )?;
        let listed = config.get("devices").map(Json::items).unwrap_or_default();
        let devices = listed.iter().enumerate().map(|(number, device)| {
            Device::of(device)
                .map_err(|what| Failure::CannotRun(format!("{path}: devices[{number}]: {what}")))
        });
        let devices = devices.collect::<Result<_, _>>()?;
        let text = |key| {
            config
                .get(key)
                .map(Json::text)
                .unwrap_or_default()
                .to_owned()
        };
        Ok(Config {
            cgroup_root: text("cgroup_root"),
            sys_root: text("sys_root"),
            textfile: text("textfile"),
            devices,
        })
    }
}

/// Whether an object has exactly these keys.
fn exactly<'j>(value: &'j Json, keys: &[&str]) -> Option<&'j Map> {
    value
        .as_map()
        .filter(|map| map.len() == keys.len() && keys.iter().all(|key| map.contains_key(key)))
}

impl Device {
    fn of(value: &Json) -> Result<Self, String> {
        if exactly(value, &["mount", "enable", "model", "qos"]).is_none() {
            return Err("needs exactly mount, enable, model and qos".to_owned());
        }
        let mount = value.get("mount").text();
        if !mount.starts_with('/') {
            return Err("mount is not an absolute path".to_owned());
        }
        let enable = value.get("enable").as_bool();
        let enable = enable.ok_or("enable is not true or false")?;
        let model = figures(value, "model", &MODEL)?;
        let qos = figures(value, "qos", &QOS)?;
        let share = |key| value.get("qos").get(key).as_float().unwrap_or(0.0);
        if share("rpct") > 100.0 || share("wpct") > 100.0 || share("min") > share("max") {
            return Err("qos needs rpct and wpct at most 100 and min at most max".to_owned());
        }
        Ok(Device {
            mount: mount.to_owned(),
            enable,
            model,
            qos,
        })
    }

    /// MAJ:MIN of the whole disk the mount is on, or why iocost cannot be set for it.
    fn disk(&self, config: &Config) -> Result<String, NoDisk> {
        let mount = Path::new(&self.mount);
        fs::metadata(mount).map_err(|error| NoDisk::Unread(of_file(mount, &error)))?;
        disk_of(mount, Path::new(&config.sys_root))
            .map_err(|error| NoDisk::Unusable(error.to_string()))
    }
}

/// Why a mount has no disk iocost works on.
enum NoDisk {
    /// It could not be looked at.
    Unread(String),
    /// iocost was never on there.
    Unusable(String),
}

/// The figures of a part as the kernel takes them: "rbps=1 rseqiops=2".
fn figures(device: &Json, part: &str, keys: &[&str]) -> Result<String, String> {
    let values = exactly(device.get(part), keys)
        .ok_or_else(|| format!("{part} needs exactly {}", keys.join(", ")))?;
    let mut wrong = Vec::new();
    let mut found = Vec::new();
    for &key in keys {
        let figure = match values.get(key) {
            Some(Json::Int(number)) if *number > 0 => number.to_string(),
            Some(Json::Big(digits)) if !digits.starts_with('-') => digits.clone(),
            Some(Json::Float(number)) if number.is_finite() && *number > 0.0 => {
                format!("{number:.2}")
            }
            Some(Json::Float(number)) if number.is_nan() || *number > 0.0 => float_repr(*number),
            _ => {
                wrong.push(key);
                continue;
            }
        };
        found.push(format!("{key}={figure}"));
    }
    if wrong.is_empty() {
        Ok(found.join(" "))
    } else {
        Err(format!(
            "{part} {}: not a positive number",
            wrong.join(", ")
        ))
    }
}

/// The kernel's file of a part, `io.cost.qos` or `io.cost.model`.
fn cost_file(config: &Config, part: &str) -> String {
    format!(
        "{}/io.cost.{part}",
        config.cgroup_root.trim_end_matches('/')
    )
}

/// The kernel's line for a device, or "".
fn held(config: &Config, part: &str, device: &str) -> io::Result<String> {
    let bytes = fs::read(cost_file(config, part))?;
    let text = String::from_utf8_lossy(&bytes);
    let own = |line: &&str| split_words(line).first() == Some(&device);
    let line = text.split('\n').find(own).unwrap_or_default();
    Ok(strip(line).to_owned())
}

fn put(config: &Config, part: &str, line: &str) -> io::Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .open(cost_file(config, part))?;
    file.write_all(format!("{line}\n").as_bytes())
}

/// Turns iocost on or off for a device, by its own model and targets.
fn set(config: &Config, device: &str, declared: &Device) -> io::Result<()> {
    // The model first: enabling with the old one would charge by it meanwhile.
    let model = format!("{device} ctrl=user model=linear {}", declared.model);
    put(config, "model", &model)?;
    let enable = u8::from(declared.enable);
    let qos = format!("{device} enable={enable} ctrl=user {}", declared.qos);
    put(config, "qos", &qos)
}

/// Turns iocost off, and gives both back to the kernel's own parameters: targets left in place
/// would be used by whoever enables it later by hand.
fn give_back(config: &Config, device: &str) -> io::Result<()> {
    put(config, "qos", &format!("{device} enable=0 ctrl=auto"))?;
    put(config, "model", &format!("{device} ctrl=auto"))
}

fn apply(config: &Config) -> Result<u8, Failure> {
    write(config, false)
}

fn reset(config: &Config) -> Result<u8, Failure> {
    write(config, true)
}

/// Writes every device; 1 if any could not be set or reads back otherwise. A reset passes over a
/// mount iocost cannot be set for: there is nothing of iocost's on it.
fn write(config: &Config, reset: bool) -> Result<u8, Failure> {
    const ENABLED: &str = "io_fairness_enabled";
    let mut status = OK;
    let mut text = format!(
        "# HELP {ENABLED} Whether iocost shares the disk under the mount by cgroup weight.\n# TYPE {ENABLED} gauge\n"
    );
    for declared in &config.devices {
        let mount = &declared.mount;
        let device = match declared.disk(config) {
            Ok(device) => device,
            Err(NoDisk::Unusable(why)) if reset => {
                output::say(&format!("{NAME}: {why}; nothing to reset"));
                continue;
            }
            Err(NoDisk::Unusable(why) | NoDisk::Unread(why)) => {
                output::say(&format!("{NAME}: {why}"));
                status = 1;
                continue;
            }
        };
        let enable = declared.enable && !reset;
        let written = if reset {
            give_back(config, &device)
        } else {
            set(config, &device, declared)
        };
        let now = match written.and_then(|()| held(config, "qos", &device)) {
            Ok(now) => now,
            Err(error) => {
                let why = reason(&error);
                output::say(&format!("{NAME}: {mount} ({device}): {why}"));
                status = 1;
                continue;
            }
        };
        let wanted = format!("enable={}", u8::from(enable));
        if !split_words(&now).contains(&wanted.as_str()) {
            output::say(&format!(
                "{NAME}: {mount} ({device}): the kernel holds '{now}'"
            ));
            status = 1;
        }
        let name = device_name(Path::new(&config.sys_root), &device);
        let labels = [("mount", mount.as_str()), ("device", &name)];
        text += &series(ENABLED, &labels, if enable { "1" } else { "0" });
        text.push('\n');
        let on = if enable { "on" } else { "off" };
        output::write(&format!("{mount} ({device}): iocost {on}\n"))?;
    }
    files::write_textfile(Path::new(&config.textfile), &text, None)?;
    Ok(status)
}

/// Says what the kernel holds for each device.
fn show(config: &Config) -> Result<u8, Failure> {
    let failed = |why: &str| {
        output::say(&format!("{NAME}: {why}"));
        Ok(1)
    };
    for declared in &config.devices {
        let device = match declared.disk(config) {
            Ok(device) => device,
            Err(NoDisk::Unusable(why) | NoDisk::Unread(why)) => return failed(&why),
        };
        output::write(&format!("{} ({device})\n", declared.mount))?;
        for part in ["model", "qos"] {
            let line = match held(config, part, &device) {
                Ok(line) if line.is_empty() => "(none)".to_owned(),
                Ok(line) => line,
                Err(error) => {
                    let path = cost_file(config, part);
                    return failed(&of_file(Path::new(&path), &error));
                }
            };
            output::write(&format!("  {part}: {line}\n"))?;
        }
    }
    Ok(OK)
}
