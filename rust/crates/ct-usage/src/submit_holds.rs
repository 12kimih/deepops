//! Who may not submit jobs for now, and why, for the submit filter:
//!
//! ```text
//! submit-holds CONFIG.json     write the holds and their metrics (as root, on a controller)
//! ```
//!
//! Held, their new jobs refused with the reason while running ones go on, are a person past the
//! end of their membership, from the day after it; and, where the site holds at a disk limit, one
//! at a hard limit the kernel enforces, until they free space there.
//!
//! The file is a line `generated TIME`, then `UID REASON` for each person held. The filter trusts
//! it for so long, so a writer that stopped holds nobody. A login without an account here is said
//! and counted. Whether its account is gone or the directory does not answer cannot be told, so
//! while there is one, the last file's holds of numbers without a name stand. A run that cannot
//! read Prometheus
//! still writes the ends, keeps the last file's disk holds while they are young, and leaves the
//! metrics as they were, by which the alert on old holds goes. A host whose disk figures stopped
//! holds nobody: who freed space there since could not be seen to have.

use std::collections::BTreeMap;
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_prom::Prometheus;
use ct_prom::api::Error as Unanswered;
use ct_prom::textfile::{Series, parse, render};
use ct_site::Site;
use ct_site::config::{self, Error, Keys, Kind};
use ct_sys::exits::{CANNOT_RUN, Failure, OK, UNKNOWN};
use ct_sys::{accounts, files, output, time};
use ct_term::measure::size;
use ct_text::Json;
use ct_text::number::{float, grouped, parse_float, parse_int, round, truncate};
use ct_text::text::{all_digits, lines, words};
use indexmap::IndexMap;

use crate::disk_report::{self, Report, What, over_warn};

const KEYS: Keys<'static> = Keys {
    needed: &[
        ("prometheus_url", Kind::Text),
        ("file", Kind::Text),
        ("disk", Kind::Flag),
        ("ends", Kind::Map),
        ("textfile", Kind::Text),
    ],
    // disk_from: each limit has a day of its own since, and nothing reads this one.
    optional: &[("max_age", Kind::Whole), ("disk_from", Kind::Number)],
    retired: &[],
};
/// How the reasons begin, which the user docs quote. By the first a run tells the holds it works
/// out again from those of the disk it keeps.
const ENDED: &str = "Your membership ended on";
const DISK_HELD: &str = "Your disk use on";
/// Disk figures older than this hold nobody, in seconds.
const FRESH: f64 = 3600.0;
/// How long kept disk holds stand where the config does not say, in seconds.
const MAX_AGE: i64 = 1800;
const TIMEOUT: Duration = Duration::from_secs(30);
const PEOPLE: &str = "submit_holds_people";
const UNNAMED: &str = "submit_holds_unnamed_people";
const SUCCESS: &str = "submit_holds_last_success_timestamp_seconds";
const AGE: &str = "submit_holds_max_age_seconds";

struct End {
    /// The last day of the membership.
    ends: String,
    login_expires: String,
}

struct Config {
    prometheus_url: String,
    file: String,
    textfile: String,
    /// Whether a disk limit holds.
    disk: bool,
    ends: Vec<(String, End)>,
    max_age: Option<i64>,
}

impl Config {
    fn load(path: &str) -> Result<Self, Error> {
        let given = config::require(path, KEYS)?;
        let text = |key: &str| given.get(key).map_or("", Json::text).to_owned();
        let ends = given.get("ends").and_then(Json::as_map);
        let end = |(login, entry): (&str, &Json)| {
            let day = |key: &str| entry.get(key).text().to_owned();
            let end = End {
                ends: day("ends"),
                login_expires: day("login_expires"),
            };
            (login.to_owned(), end)
        };
        Ok(Config {
            prometheus_url: text("prometheus_url"),
            file: text("file"),
            textfile: text("textfile"),
            disk: given.get("disk").is_some_and(Json::truthy),
            ends: ends.into_iter().flatten().map(end).collect(),
            max_age: given.get("max_age").and_then(Json::as_int),
        })
    }
}

/// Whether a membership that ends on a day is over: from the day after it.
pub fn has_ended(ends: &str, today: &str) -> bool {
    !ends.is_empty() && today > ends
}

/// The reason of everyone at a hard limit of a disk, the worst of their filesystems, on the hosts
/// whose figures are young. In English, as every message of the submit filter.
fn disk_holds(report: &Report) -> IndexMap<String, String> {
    let mut found = IndexMap::new();
    for row in over_warn(report) {
        let host = report.reported.get(&row.holder.place.host);
        let old = report.now - host.copied().unwrap_or(0.0) > FRESH;
        if old || !row.is_at_hard() || !row.entry.is_enforced() {
            continue;
        }
        let amounts = row.amounts();
        let past = amounts.past;
        let (figure, cure): (fn(f64) -> String, &str) = match past.what {
            What::Space => (size, "free space there"),
            What::Files => (
                |n| format!("{} files", grouped(round(n))),
                "have fewer files there (pack small ones into one)",
            ),
        };
        let reason = || {
            format!(
                "{DISK_HELD} {} is {}, at the hard limit {}: writes there fail now. New jobs are held \
                 until you {cure} (`{}` shows it); running jobs go on.",
                amounts.place,
                figure(past.used),
                figure(past.level),
                disk_report::usage_command()
            )
        };
        found.entry(row.holder.name.clone()).or_insert_with(reason);
    }
    found
}

/// The reason of everyone past their membership's end on a day.
fn ends_holds(ends: &[(String, End)], today: &str) -> IndexMap<String, String> {
    let over = ends.iter().filter(|(_, end)| has_ended(&end.ends, today));
    let reason = |(login, end): &(String, End)| {
        let reason = format!(
            "{ENDED} {}. New jobs are refused; your login stops on {}: move your files away before then.",
            end.ends, end.login_expires
        );
        (login.clone(), reason)
    };
    over.map(reason).collect()
}

/// Reasons by the number of the account held.
type Held = BTreeMap<i64, String>;

/// Everyone held now, and the logins among them without an account here. An end goes before a
/// disk limit: it is the lasting one.
fn holds(report: Option<&Report>, config: &Config, now: f64) -> (Held, Vec<String>) {
    let mut reasons: BTreeMap<String, String> = BTreeMap::new();
    if let Some(report) = report {
        reasons.extend(disk_holds(report));
    }
    let today = time::day(time::local(truncate(now)));
    reasons.extend(ends_holds(&config.ends, &today));
    let (mut held, mut unknown) = (Held::new(), Vec::new());
    for (login, reason) in reasons {
        match accounts::by_name(&login) {
            Some(account) => {
                held.insert(account.uid.as_raw().into(), reason);
            }
            None => unknown.push(login),
        }
    }
    (held, unknown)
}

/// The holds of the last file; none where there is no file yet. One that cannot be read ends the
/// run, and the file stands.
fn last_holds(path: &Path) -> Result<Held, Failure> {
    let text = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Held::new()),
        Err(error) => return Err(Failure::file(path, error)),
    };
    let hold = |line: &&str| {
        let (uid, reason) = line.split_once(' ').unwrap_or((line, ""));
        Some((
            parse_int(uid).filter(|_| all_digits(uid))?,
            reason.to_owned(),
        ))
    };
    Ok(lines(&text).iter().skip(1).filter_map(hold).collect())
}

/// Which of the last holds stand in this run.
#[derive(Debug, Clone, Copy)]
struct Standing {
    /// The disk ones: what they are worked out from did not answer.
    disk: bool,
    /// Those of numbers without a name: some login held has no account here.
    unnamed: bool,
}

impl Standing {
    fn of(self, last: Held) -> Held {
        let has_name = |uid: i64| u32::try_from(uid).ok().and_then(accounts::by_uid).is_some();
        let stands = |(uid, reason): &(i64, String)| {
            (self.disk && !reason.starts_with(ENDED)) || (self.unnamed && !has_name(*uid))
        };
        last.into_iter().filter(stands).collect()
    }
}

/// When a run last read everything, by its own metrics; 0 when that is not known.
fn last_success(path: &Path) -> Result<f64, Failure> {
    let values = parse(&files::read_textfile(path, None)?);
    let last = values.get(&Series::new(SUCCESS, &[]));
    Ok(last.and_then(|last| parse_float(last)).unwrap_or(0.0))
}

/// The holds file. A reason is one line, whatever is in it.
fn text(held: &Held, now: f64) -> String {
    let line = |(uid, reason): (&i64, &String)| format!("{uid} {}", words(reason).join(" "));
    let mut all = vec![format!("generated {}", truncate(now))];
    all.extend(held.iter().map(line));
    all.join("\n") + "\n"
}

fn metrics(held: &Held, unknown: &[String], config: &Config, now: f64) -> String {
    let count = |n: usize| i64::try_from(n).unwrap_or(i64::MAX);
    let mut values = vec![
        (PEOPLE, count(held.len())),
        (UNNAMED, count(unknown.len())),
        (SUCCESS, truncate(now)),
    ];
    values.extend(config.max_age.map(|age| (AGE, age)));
    let values = values.into_iter();
    render(
        &values
            .map(|(name, value)| (Series::new(name, &[]), value.to_string()))
            .collect(),
    )
}

/// The disk figures of the day, None where the site holds nobody by them or nothing is counted.
fn report(config: &Config, now: f64) -> Result<Option<Report>, Unanswered> {
    if !config.disk {
        return Ok(None);
    }
    let prometheus = Prometheus::new(&config.prometheus_url, TIMEOUT, "");
    Report::collect(&prometheus, now, false, &Site::load())
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "every program's main is given its arguments"
)]
pub fn main(words: Vec<String>) -> ExitCode {
    let [path] = words.as_slice() else {
        output::say("usage: submit-holds CONFIG.json");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main("submit-holds", || {
        let config = Config::load(path)?;
        let now = time::now();
        let (file, textfile) = (Path::new(&config.file), Path::new(&config.textfile));
        let read = report(&config, now);
        ct_sys::signals::check()?;
        // The ends still go out where Prometheus did not answer, and the disk holds stay a while.
        let mut disk = false;
        if let Err(error) = &read {
            output::say(&format!("submit-holds: {error}"));
            disk = now - last_success(textfile)? <= float(config.max_age.unwrap_or(MAX_AGE));
        }
        let figures = read.as_ref().ok().and_then(Option::as_ref);
        let (found, unknown) = holds(figures, &config, now);
        let unnamed = !unknown.is_empty();
        let mut held = Standing { disk, unnamed }.of(last_holds(file)?);
        if unnamed {
            let alone = held.keys().filter(|uid| !found.contains_key(uid)).count();
            output::say(&format!(
                "submit-holds: no account here: {} (gone, or the directory does not answer); \
                 {alone} holds of the last run stand",
                unknown.join(", ")
            ));
        }
        held.extend(found);
        files::write_atomic(file, &text(&held, now), 0o644)?;
        if read.is_err() {
            return Ok(UNKNOWN);
        }
        files::write_atomic(textfile, &metrics(&held, &unknown, &config, now), 0o644)?;
        Ok(OK)
    })
}
