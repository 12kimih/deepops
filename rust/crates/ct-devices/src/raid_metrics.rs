//! raid-metrics: a Broadcom `MegaRAID` controller's health, as `node_exporter` metrics.
//!
//! Linux sees a hardware RAID volume as one disk, so no metric of its disks tells a degraded
//! array, a failing drive or a cache that fell back to write-through. This asks the controller
//! itself. What storcli does not report is left out, never guessed; a part it answered without
//! what is read from it is said and exported as `raid_metrics_part_unread`.

mod checks;
mod drives;
pub(crate) mod rows;

use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, time};
use ct_text::json::{self, Map, Style};
use ct_text::{Json, number, text};

use crate::io_usage::make_parent;
use crate::said::field;
use crate::storcli::{Storcli, at, drive_properties};
use crate::values::Values;
use checks::{CHECKS, LastRuns};

const NAME: &str = "raid-metrics";

pub(crate) fn main(words: &[String]) -> ExitCode {
    let [path] = words else {
        return usage();
    };
    if path.starts_with('-') {
        return usage();
    }
    run_main(NAME, || run(path))
}

fn usage() -> ExitCode {
    output::say("usage: raid-metrics CONFIG.json");
    ExitCode::from(CANNOT_RUN)
}

/// What the site declares of the controller, for the alerts to compare with what is measured.
struct Config {
    storcli: Storcli,
    textfile: String,
    /// The file the last completed checks are kept in.
    state: Option<String>,
    /// Whether it has a `CacheVault` or BBU: one that will never get any is declared so.
    cache_protection: bool,
    /// Within how many days each check must complete, 0 for never asked.
    days: [(&'static str, f64); 2],
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[("storcli", Kind::Text), ("textfile", Kind::Text)],
                optional: &[
                    ("cache_protection", Kind::Flag),
                    ("patrol_read_days", Kind::Number),
                    ("consistency_check_days", Kind::Number),
                    ("state", Kind::Text),
                ],
                retired: &[],
            },
        )?;
        let text = |key| {
            config
                .get(key)
                .map(Json::text)
                .unwrap_or_default()
                .to_owned()
        };
        let days = |key| config.get(key).and_then(Json::as_float).unwrap_or(0.0);
        Ok(Config {
            storcli: Storcli(text("storcli")),
            textfile: text("textfile"),
            state: Some(text("state")).filter(|state| !state.is_empty()),
            cache_protection: config
                .get("cache_protection")
                .and_then(Json::as_bool)
                .unwrap_or(true),
            days: [
                ("patrol_read", days("patrol_read_days")),
                ("consistency_check", days("consistency_check_days")),
            ],
        })
    }
}

fn run(path: &str) -> Result<u8, Failure> {
    let config = Config::load(path)?;
    let mut last_runs = config
        .state
        .as_deref()
        .map(|state| load_state(Path::new(state)))
        .transpose()?
        .map(LastRuns);
    let values = collect(&config, last_runs.as_mut())?;
    if let (Some(state), Some(LastRuns(seen))) = (&config.state, last_runs) {
        let state = Path::new(state);
        make_parent(state)?;
        let style = Style {
            indent: Some(1),
            sort_keys: true,
            ..Style::default()
        };
        files::write_atomic(state, &(json::dumps(&Json::Map(seen), style) + "\n"), 0o644)?;
    }
    files::write_atomic(Path::new(&config.textfile), &values.text(), 0o644)?;
    Ok(OK)
}

/// The completions an earlier run saw; none where the file is not there or is damaged.
fn load_state(path: &Path) -> Result<Map, Failure> {
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Map::new()),
        Err(error) => return Err(Failure::file(path, error)),
    };
    let found = text::of_file(bytes)
        .ok()
        .and_then(|text| json::parse(&text).ok());
    Ok(match found {
        Some(Json::Map(map)) => map,
        _ => Map::new(),
    })
}

/// The series of every controller storcli answers for.
fn collect(config: &Config, mut last_runs: Option<&mut LastRuns>) -> Result<Values, Failure> {
    let mut values = Values::default();
    let now = time::seconds_now();
    let storcli = &config.storcli;
    let shown = storcli.ask(&["/call", "show", "all"])?;
    if shown.is_empty() {
        return Err(Failure::NoAnswer("storcli found no controller".to_owned()));
    }
    for answer in &shown {
        let id = answer.controller.as_str();
        let Some(data) = &answer.data else {
            return Err(Failure::NoAnswer(format!(
                "storcli {} show all: {}",
                at(id, ""),
                answer.error
            )));
        };
        controller(&mut values, id, data);
        let mut configured = indexmap::IndexMap::new();
        for part in storcli.optional(&[&at(id, "/vall"), "show", "all"])? {
            configured.extend(drive_properties(part.data.as_ref()));
        }
        drives::virtual_drives(&mut values, id, data, &configured);
        let mut details = drives::Details::default();
        for below in ["/eall/sall", "/sall"] {
            for part in storcli.optional(&[&at(id, below), "show", "all"])? {
                details.add(part.data.as_ref());
            }
        }
        // With no error count of any drive the alert on them is blind.
        if data.get("PD LIST").truthy() && details.is_empty() {
            unread(&mut values, id, "/eall/sall show all");
        }
        drives::physical_drives(&mut values, id, data, &details);
        cache_protection(&mut values, storcli, id)?;
        values.put(
            "raid_cache_protection_declared",
            &[("controller", id)],
            config.cache_protection,
        );
        for check in &CHECKS {
            for part in storcli.optional(&[&at(id, ""), "show", check.word])? {
                check.series(
                    &mut values,
                    id,
                    part.data.as_ref(),
                    last_runs.as_deref_mut(),
                    now,
                );
            }
        }
        checks::rates(&mut values, storcli, id)?;
        checks::operations(&mut values, storcli, id)?;
    }
    for (name, days) in config.days {
        if days != 0.0 {
            let seconds = number::truncate(days * 86400.0);
            values.put(&format!("raid_{name}_max_age_seconds"), &[], seconds);
        }
    }
    values.put("raid_metrics_last_success_timestamp_seconds", &[], now);
    Ok(values)
}

/// The controller-wide series.
fn controller(values: &mut Values, id: &str, data: &Json) {
    let own = [("controller", id)];
    let model = field(data.get("Basics"), "Model");
    let firmware = field(data.get("Version"), "Firmware Version");
    values.put(
        "raid_controller_info",
        &[
            ("controller", id),
            ("model", &model),
            ("firmware", &firmware),
        ],
        true,
    );
    let state = data.get("Status").get("Controller Status");
    if *state != Json::Null {
        let optimal = state.as_str() == Some("Optimal");
        values.put("raid_controller_optimal", &own, optimal);
    }
    let hardware = data.get("HwCfg");
    // An older storcli misspells it.
    let temperature = ["Celsius", "Celcius"]
        .into_iter()
        .find_map(|word| hardware.find(&format!("ROC temperature(Degree {word})")));
    if let Some(celsius) = temperature.and_then(rows::number) {
        values.float("raid_controller_temperature_celsius", &own, celsius);
    }
    if let Some(mebibytes) = rows::number(hardware.get("Current Size of FW Cache (MB)")) {
        let bytes = number::truncate(mebibytes * 1_048_576.0);
        values.put("raid_controller_cache_bytes", &own, bytes);
    }
}

/// Whether a `CacheVault` or a BBU is there: one storcli was silent about is not known, never
/// absent.
fn cache_protection(values: &mut Values, storcli: &Storcli, id: &str) -> Result<(), Failure> {
    let mut present = Vec::new();
    for (what, word) in [("cachevault", "/cv"), ("bbu", "/bbu")] {
        let answers = match storcli.ask(&[&at(id, word), "show", "all"]) {
            Ok(answers) => answers,
            Err(Failure::NoAnswer(why)) => {
                output::say(&format!("{NAME}: {why}: raid_{what}_present left out"));
                continue;
            }
            Err(other) => return Err(other),
        };
        let found = answers.iter().any(|answer| answer.data.is_some());
        values.put(
            &format!("raid_{what}_present"),
            &[("controller", id)],
            found,
        );
        present.push(found);
    }
    let any = present.contains(&true);
    if any || present.len() == 2 {
        values.put("raid_cache_protected", &[("controller", id)], any);
    }
    Ok(())
}

/// A part was answered and held nothing that is read.
fn unread(values: &mut Values, id: &str, part: &str) {
    output::say(&format!(
        "{NAME}: storcli {} {part} answered without what is read from it: capture its J output and fix the parser (cluster_tools.raid_metrics)",
        at(id, "")
    ));
    values.put(
        "raid_metrics_part_unread",
        &[("controller", id), ("part", part)],
        true,
    );
}
