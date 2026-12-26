//! dcgm-diag: NVIDIA's DCGM diagnostics on every GPU of a host, one run per GPU model.
//!
//! `dcgmi diag` runs on GPUs of one model only: on a host with two, a run over all of them stops
//! before any test. This groups the host engine's GPUs by model and runs each group after the
//! other. From level 3 on the power test's target is given, one watt under the lowest enforced
//! limit of the model's GPUs: for some models DCGM's own table holds the limit itself, which the
//! test then refuses as out of reach.

use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Done, outcome};
use ct_sys::{output, signals};
use ct_text::Json;
use ct_text::chars::decimal;
use ct_text::json::{self, Map, Style, object};
use ct_text::number::{ceil, parse_float, parse_int};
use ct_text::text::{lines, strip};
use indexmap::IndexMap;

use crate::said::died;

const NAME: &str = "dcgm-diag";
/// Bounds only so that no run hangs for ever: discovery answers in seconds, the longest run
/// level takes hours. Whoever calls this bounds the whole by its level.
const DISCOVERY: Duration = Duration::from_mins(2);
const DIAGNOSTIC: Duration = Duration::from_hours(12);

pub(crate) fn main(words: &[String]) -> ExitCode {
    let host = "the host engine (dcgmi --host); dcgmi's default when empty";
    let parser = Parser::new(
        NAME,
        "dcgmi diag, one run per GPU model.",
        vec![
            Arg::option(&["--host"]).default("").help(host),
            Arg::option(&["-r"])
                .named("level")
                .checked("int", |text| Level::of(text).is_some())
                .required()
                .help("the run level (dcgmi diag -r)"),
            Arg::flag(&["-j"])
                .named("as_json")
                .help("JSON output (dcgmi diag -j)"),
        ],
    );
    run_main(NAME, || {
        let given = parser.parse(words)?;
        let level = given.text("level").and_then(Level::of);
        let asked = Asked {
            host: given.text("host").unwrap_or_default().to_owned(),
            level: level.unwrap_or(Level(String::new())),
            as_json: given.on("as_json"),
        };
        let (status, text) = diagnose(&asked)?;
        output::write(&format!("{text}\n"))?;
        Ok(status)
    })
}

struct Asked {
    host: String,
    level: Level,
    as_json: bool,
}

/// A run level as it is passed on: a whole number of any length, in its plain form.
struct Level(String);

impl Level {
    /// The first level with the targeted power test.
    const POWER: i64 = 3;

    fn of(text: &str) -> Option<Self> {
        let text = strip(text);
        let (sign, digits) = match text.strip_prefix(['-', '+']) {
            Some(digits) => (if text.starts_with('-') { "-" } else { "" }, digits),
            None => ("", text),
        };
        // Single underscores may stand between digits.
        let whole = digits.split('_').all(|part| !part.is_empty());
        let digits: Option<String> = digits
            .chars()
            .filter(|&c| c != '_')
            .map(|c| char::from_digit(decimal(c)?, 10))
            .collect();
        let digits = digits.filter(|_| whole)?;
        Some(match digits.trim_start_matches('0') {
            "" => Level("0".to_owned()),
            digits => Level(format!("{sign}{digits}")),
        })
    }

    fn tests_power(&self) -> bool {
        // One of more digits than 64 bits hold is past every level.
        parse_int(&self.0).map_or(!self.0.starts_with('-'), |level| level >= Self::POWER)
    }
}

/// The GPUs of one model.
type Models = IndexMap<String, Vec<i64>>;

/// The GPUs `dcgmi discovery -l` lists, by model, in its order. The table of GPUs comes first;
/// the one of switches after it names no model.
fn models(discovery: &str) -> Models {
    let mut found = Models::new();
    for line in lines(discovery) {
        if line.contains("NvSwitch") || line.contains("Switch ID") {
            break;
        }
        if let Some((id, model)) = gpu_line(line) {
            found.entry(model.to_owned()).or_default().push(id);
        }
    }
    found
}

/// A GPU's first line in the table: "| 0      | Name: Tesla V100-... |".
fn gpu_line(line: &str) -> Option<(i64, &str)> {
    let (id, rest) = line.strip_prefix('|')?.split_once('|')?;
    let id = strip(id);
    let model = strip(rest).strip_prefix("Name:")?.strip_suffix('|')?;
    let id = parse_int(id).filter(|_| ct_text::text::all_digits(id))?;
    Some((id, strip(model)))
}

/// The lowest enforced power limit of each model's GPUs, in watts, of nvidia-smi's list of names
/// and limits; None for a model with a GPU that gives no limit.
fn power_limits(listing: &str) -> IndexMap<String, Option<f64>> {
    let mut found: IndexMap<String, Option<f64>> = IndexMap::new();
    for line in lines(listing) {
        let (name, watts) = line.rsplit_once(',').unwrap_or(("", line));
        let watts = parse_float(watts);
        found
            .entry(strip(name).to_owned())
            .and_modify(|lowest| {
                *lowest = lowest
                    .zip(watts)
                    .map(|(low, watts)| if watts < low { watts } else { low });
            })
            .or_insert(watts);
    }
    // A line without a name is no GPU's.
    found.shift_remove("");
    found
}

/// The power test's target for a model, where its limit is known; else DCGM's default stands.
fn target(limit: Option<f64>) -> Result<Vec<String>, Failure> {
    let Some(limit) = limit else {
        return Ok(Vec::new());
    };
    if !limit.is_finite() {
        // BUG(port): a limit that is no number ends the run instead of leaving the default.
        let kind = if limit.is_nan() { "NaN" } else { "infinity" };
        let why = format!("cannot convert float {kind} to integer");
        return Err(died(NAME, &why));
    }
    let watts = ceil(limit) - 1;
    Ok(vec![
        "-p".to_owned(),
        format!("targeted_power.target_power={watts}"),
    ])
}

/// Runs a program to its end; its failures are statuses, but for a stop from outside.
fn run(argv: Vec<String>, timeout: Duration) -> Result<Done, Failure> {
    let done = outcome(Call::new(argv, timeout));
    signals::check()?;
    Ok(done)
}

/// The runs over every model: the first failed one's status, and what they printed.
fn diagnose(asked: &Asked) -> Result<(u8, String), Failure> {
    let dcgmi = |action: &str| -> Vec<String> {
        let host = if asked.host.is_empty() {
            Vec::new()
        } else {
            vec!["--host", &asked.host]
        };
        let words = ["dcgmi", action].into_iter().chain(host);
        words.map(str::to_owned).collect()
    };
    let mut argv = dcgmi("discovery");
    argv.push("-l".to_owned());
    let listed = run(argv, DISCOVERY)?;
    let models = models(&listed.stdout);
    if models.is_empty() {
        let said = listed.stdout + &listed.stderr;
        return Err(Failure::CannotRun(format!(
            "no GPU found by dcgmi discovery (exit {}): {}",
            listed.status,
            strip(&said)
        )));
    }
    let limits = if asked.level.tests_power() {
        let query = [
            "nvidia-smi",
            "--query-gpu=name,enforced.power.limit",
            "--format=csv,noheader,nounits",
        ];
        let done = run(query.map(str::to_owned).to_vec(), DISCOVERY)?;
        if done.status == 0 {
            power_limits(&done.stdout)
        } else {
            IndexMap::new()
        }
    } else {
        IndexMap::new()
    };
    let (mut status, mut texts, mut runs) = (0, Vec::new(), Vec::new());
    for (model, ids) in &models {
        let ids: Vec<String> = ids.iter().map(ToString::to_string).collect();
        let gpus = ids.join(",");
        let mut argv = dcgmi("diag");
        argv.extend(["-r", &asked.level.0, "-i", &gpus].map(str::to_owned));
        argv.extend(target(limits.get(model).copied().flatten())?);
        if asked.as_json {
            argv.push("-j".to_owned());
        }
        let done = run(argv, DIAGNOSTIC)?;
        if status == 0 {
            status = done.status;
        }
        if asked.as_json {
            runs.push(object([
                ("name", model.as_str().into()),
                ("gpus", gpus.into()),
                ("exit", i64::from(done.status).into()),
                ("result", result(&done)),
            ]));
        } else {
            texts.push(format!("== {model}: GPUs {gpus} (exit {})\n", done.status));
            for said in [&done.stdout, &done.stderr] {
                if !said.is_empty() {
                    texts.push(format!("{said}\n"));
                }
            }
        }
    }
    let text = if asked.as_json {
        let groups: Map = [("groups", Json::List(runs))].into_iter().collect();
        json::dumps(&Json::Map(groups), Style::default())
    } else {
        texts.concat()
    };
    // As a shell sees it: a signal's number is below 0.
    let status = u8::try_from(status.rem_euclid(256)).unwrap_or(u8::MAX);
    Ok((status, text))
}

/// A run's own JSON, or its text when it wrote none.
fn result(done: &Done) -> Json {
    let own = done
        .stdout
        .find('{')
        .and_then(|start| done.stdout.get(start..));
    own.and_then(|text| json::parse(text).ok())
        .unwrap_or_else(|| strip(&(done.stdout.clone() + &done.stderr)).into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_level_is_passed_on_in_its_plain_form() {
        let of = |text| Level::of(text).map(|level| level.0);
        assert_eq!(of(" 1_0 ").as_deref(), Some("10"));
        assert_eq!(of("-007").as_deref(), Some("-7"));
        assert_eq!((of("1__0"), of("3.0"), of("")), (None, None, None));
        assert!(Level("9".repeat(30)).tests_power());
    }

    #[test]
    fn a_model_with_a_gpu_without_a_limit_has_none() {
        let limits = power_limits("A, 700.5\nA, 650\nB, 300\nB, [N/A]\n");
        assert_eq!(limits.get("A"), Some(&Some(650.0)));
        assert_eq!(limits.get("B"), Some(&None));
    }
}
