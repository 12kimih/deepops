//! Each job's energy, measured, beside the usage bill, and the figures a bill by energy takes
//! (`docs/slurm-cluster/energy-ledger.md`).
//!
//! A day is the local calendar day, cut into its minutes. The ledger is one JSON file a day, kept
//! whole; the labs active that day and each person's lab stay as its first computation had them,
//! since the roster has no start dates.

pub mod config;
mod day;
mod kept;
pub mod read;
pub mod report;

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::PathBuf;
use std::process::ExitCode;

use ct_cli::plain::{Arg, Given, Parser};
use ct_cli::run_main;
use ct_prom::textfile::{Series, render};
use ct_slurm::hosts::hostnames;
use ct_slurm::order::SiteOrder;
use ct_slurm::{Kind, Slurm};
use ct_sys::exits::{AT_RISK, Failure, OK};
use ct_sys::files::{write_atomic, write_textfile};
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::number::{float, float_repr, round_to, truncate};
use indexmap::IndexMap;
use jiff::civil::Date;

use crate::accounting::Maintenance;
use crate::strict::Wrong;
use crate::{days, words};
use config::Config;
use kept::Day;
use read::{Run, Span};
use report::{Report, report};

const PROGRAM: &str = "energy-ledger";
/// What a failed day or a period with days missing ends with: the program did what it could.
const FAILED: u8 = AT_RISK;
const KEPT: Style = Style {
    indent: Some(1),
    unicode: false,
    sort_keys: true,
};

fn day_span(day: Date) -> Span {
    Span {
        start: time::midnight(day),
        end: time::midnight(days::after(day)),
    }
}

/// The partitions' names of each node, joined in the site's order, without those of the
/// administrators.
fn partition_labels(partitions: &[Json], leave_out: &BTreeSet<String>) -> IndexMap<String, String> {
    let order = SiteOrder::load();
    let mut names: IndexMap<String, BTreeSet<&str>> = IndexMap::new();
    for partition in partitions {
        let name = partition.get("name").text();
        if leave_out.contains(name) {
            continue;
        }
        for node in hostnames(partition.dig(&["nodes", "configured"]).text()) {
            names.entry(node).or_default().insert(name);
        }
    }
    let joined = |names: BTreeSet<&str>| {
        let mut names: Vec<&str> = names.into_iter().collect();
        names.sort_by_cached_key(|name| order.pool(name));
        names.join("+")
    };
    names
        .into_iter()
        .map(|(node, names)| (node, joined(names)))
        .collect()
}

/// The runs accounting holds as running on the compute nodes whose jobs the controller does not
/// know, with their time within the day. slurmdbd may only be behind with their end, so nothing is
/// left out of the figures for them.
fn unknown_runs(
    runs: &[Run],
    known: &BTreeSet<i64>,
    day: Span,
    compute: &BTreeSet<String>,
) -> Json {
    let lost = |run: &&Run| {
        run.open
            && !known.contains(&run.number)
            && run.nodes.iter().any(|node| compute.contains(node))
    };
    let row = |run: &Run| {
        object([
            ("job_id", run.job_id.as_str().into()),
            ("start", run.time.start.into()),
            (
                "seconds",
                (run.time.end.min(day.end) - run.time.start.max(day.start)).into(),
            ),
        ])
    };
    Json::List(runs.iter().filter(lost).map(row).collect())
}

/// The minutes of wall power a day lacks on the nodes of an earlier computation of it, more than
/// that did: Prometheus has let go of them since.
fn lost_minutes(before: &Day, now: &Map) -> i64 {
    let now = now.get("nodes").unwrap_or(&Json::Null);
    let lacks = |node: &str| now.find(node)?.get("wall_missing_minutes").as_int();
    let nodes = before.nodes.iter();
    nodes
        .map(|(name, then)| lacks(name).unwrap_or(then.missing) - then.missing)
        .sum()
}

/// What a day computed is said to have.
fn state(day: &Map) -> String {
    let runs = day.get("jobs").map_or(0, |jobs| jobs.items().len());
    let lacks = day.get("incomplete").unwrap_or(&Json::Null).items();
    let lacks: Vec<&str> = lacks.iter().map(Json::text).collect();
    if lacks.is_empty() {
        format!("{runs} runs, complete")
    } else {
        format!("{runs} runs, incomplete: {}", lacks.join("; "))
    }
}

struct Ledger {
    config: Config,
    slurm: Slurm,
}

impl Ledger {
    fn path(&self, day: Date) -> PathBuf {
        self.config
            .directory
            .join("days")
            .join(format!("{day}.json"))
    }

    /// A day as it is kept, None where there is none.
    fn read(&self, day: Date) -> Result<Option<Day>, Failure> {
        let path = self.path(day);
        let kept = kept::read(&path)?.map(|kept| Day::of(&kept, &path));
        Ok(kept.transpose()?)
    }

    /// Whether a day is still to compute: it has no ledger, or one that cannot be read, which
    /// [`Ledger::make_day`] says and leaves as it is.
    fn lacks(&self, day: Date) -> bool {
        !matches!(kept::read(&self.path(day)), Ok(Some(_)))
    }

    /// The labs with an active member on a day; a member's end is their last.
    fn labs_active(&self, day: Date) -> BTreeSet<&str> {
        let day = day.to_string();
        let members = self.config.members.values();
        members
            .filter(|member| {
                !member.group.is_empty() && (member.ends.is_empty() || member.ends >= day)
            })
            .map(|member| member.group.as_str())
            .collect()
    }

    /// Computes a day and keeps it.
    fn make_day(&self, day: Date) -> Result<Map, Failure> {
        let (span, now) = (day_span(day), time::seconds_now());
        if span.end > now {
            return Err(Failure::CannotRun(format!("{day} has not ended")));
        }
        let path = self.path(day);
        let before = match kept::read(&path)?.filter(Json::truthy) {
            // Computing over it would lose the labs it kept: they are not known again.
            Some(kept) => Some(Day::of(&kept, &path).map_err(|why| {
                Failure::CannotRun(format!("{why}; move it away to compute the day anew"))
            })?),
            None => None,
        };
        let config = &self.config;
        let runs = read::runs(&self.slurm, span)?;
        // After accounting: a run that ended in between is still in the controller's list.
        let known = read::known_jobs(&self.slurm)?;
        let at = |seconds| time::iso_second(time::local(seconds));
        let maintenance = Maintenance::of_period(
            &self.slurm,
            (&at(span.start), &at(span.end)),
            &config.admin_groups,
            &config.maintenance_reservations,
        )?;
        let power = read::power(&config.prometheus, span, config.max_gap)?;
        let partitions = self.slurm.load_some::<&str>(Kind::Partitions, &[])?;
        let labels = partition_labels(partitions.records(), &maintenance.partitions);
        let theirs = |run: &Run| maintenance.has(&run.reservation, &run.partition);
        let mut ledger = day::compute(span, &runs, &power, config, &labels, &theirs);
        if let Some(before) = &before {
            let lost = lost_minutes(before, &ledger);
            if lost > 0 {
                return Err(Failure::NoAnswer(format!(
                    "Prometheus holds {lost} minutes of wall power less than when it was computed; \
                     the ledger keeps what it has"
                )));
            }
        }
        let before = before.unwrap_or_default();
        let active = if before.labs_active.is_empty() {
            Json::List(self.labs_active(day).into_iter().map(Json::from).collect())
        } else {
            before.labs_active.into()
        };
        let members = config.members.iter();
        let mut groups: Map = members
            .map(|(login, member)| (login.as_str(), member.group.as_str().into()))
            .collect();
        for (login, lab) in before.groups {
            groups.insert(login, lab.into());
        }
        ledger.insert("day", day.to_string().into());
        ledger.insert("labs_active", active);
        ledger.insert("groups", Json::Map(groups));
        ledger.insert(
            "unknown_runs",
            unknown_runs(&runs, &known, span, &config.compute_nodes),
        );
        ledger.insert("computed", now.into());
        if let Some(directory) = path.parent() {
            fs::create_dir_all(directory).map_err(|error| Failure::file(directory, error))?;
        }
        let whole = Json::Map(ledger);
        write_atomic(&path, &(dumps(&whole, KEPT) + "\n"), 0o644)?;
        match whole {
            Json::Map(ledger) => Ok(ledger),
            _ => Ok(Map::new()),
        }
    }

    /// Puts each person of the roster under their lab of now on a kept day, and the labs active by
    /// it; nothing is computed again. Who left the roster since keeps the lab they had. How many
    /// people changed.
    fn relabel(&self, day: Date) -> Result<usize, Failure> {
        let path = self.path(day);
        let Some(Json::Map(mut kept)) = kept::read(&path)? else {
            return Err(Failure::NoAnswer("the ledger does not have it".to_owned()));
        };
        let had = kept.get("groups").and_then(Json::as_map).cloned();
        let had = had.unwrap_or_default();
        let mut now = had.clone();
        for (login, member) in &self.config.members {
            now.insert(login.as_str(), member.group.as_str().into());
        }
        let moved = now
            .iter()
            .filter(|(login, lab)| had.get(login) != Some(*lab));
        let moved = moved.count();
        let active = self.labs_active(day).into_iter().map(Json::from).collect();
        kept.insert("groups", Json::Map(now));
        kept.insert("labs_active", Json::List(active));
        write_atomic(&path, &(dumps(&Json::Map(kept), KEPT) + "\n"), 0o644)?;
        Ok(moved)
    }

    /// Each of the days in turn, a line on each; whether all were made. One that cannot be keeps
    /// none of the others back. `labs_of_now`: [`Ledger::relabel`] alone.
    fn make_days(&self, days: &[Date], labs_of_now: bool) -> Result<bool, Failure> {
        let mut all = true;
        for day in days {
            let made = if labs_of_now {
                self.relabel(*day)
                    .map(|moved| format!("{moved} people under another lab than before"))
            } else {
                self.make_day(*day).map(|made| state(&made))
            };
            match made {
                Ok(said) => output::write(&format!("{day}: {said}\n"))?,
                Err(stopped @ (Failure::Stopped { .. } | Failure::Closed)) => return Err(stopped),
                Err(failure) => {
                    all = false;
                    let not = if labs_of_now {
                        "relabelled"
                    } else {
                        "computed"
                    };
                    let why = words::of(&failure);
                    output::say(&format!("{PROGRAM}: {day} is not {not}: {why}"));
                }
            }
        }
        Ok(all)
    }

    /// The report of a period; the days the ledger lacks where it lacks some.
    fn report(&self, first: Date, last: Date) -> Result<Report, Unusable> {
        period(&self.config, first, last).map(|days| self.report_of(&days))
    }

    fn report_of(&self, days: &BTreeMap<Date, Day>) -> Report {
        let how = (self.config.pool_split, self.config.bill_figure.as_str());
        report(days, how, &BTreeSet::new())
    }

    /// The month so far as metrics, and when the newest day was computed: a publish by a deploy
    /// does not make it fresh.
    fn publish(&self, today: Date) -> Result<(), Failure> {
        let mut values = BTreeMap::new();
        let mut set = |name: &str, labels: &[(&str, &str)], value: String| {
            values.insert(Series::new(name, labels), value);
        };
        let month = days::span(today.first_of_month(), days::before(today));
        let mut kept = BTreeMap::new();
        for date in month {
            if let Some(day) = self.read(date)? {
                kept.insert(date, day);
            }
        }
        let newest = match self.kept_days()?.pop() {
            Some(day) => self.read(day)?,
            None => None,
        };
        if let Some(day) = newest {
            if day.computed != 0.0 {
                let computed = truncate(day.computed).to_string();
                set(
                    "energy_ledger_last_success_timestamp_seconds",
                    &[],
                    computed,
                );
            }
            if let Some(unknown) = &day.unknown {
                let held: i64 = unknown.iter().map(|run| day.end - run.run.1).sum();
                set("energy_ledger_unknown_runs", &[], unknown.len().to_string());
                let hours = float_repr(round_to(float(held) / 3600.0, 1));
                set("energy_ledger_unknown_run_hours", &[], hours);
            }
        }
        if !kept.is_empty() {
            let report = self.report_of(&kept);
            let incomplete = report.incomplete_days().to_string();
            set("energy_ledger_month_incomplete_days", &[], incomplete);
            for lab in &report.labs {
                for (figure, kwh) in [
                    ("allocated", lab.direct),
                    ("common", lab.common),
                    ("total", lab.total()),
                    ("measured", lab.measured),
                    ("rated", lab.rated),
                ] {
                    let labels = [("lab", lab.name.as_str()), ("figure", figure)];
                    set(
                        "energy_ledger_month_kwh",
                        &labels,
                        float_repr(round_to(kwh, 3)),
                    );
                }
            }
        }
        write_textfile(
            &self.config.textfile,
            &render(&values),
            Some(&self.config.metrics_file),
        )
    }

    /// The days there is a file of, by its name, the oldest first.
    fn kept_days(&self) -> Result<Vec<Date>, Failure> {
        let names = ct_walk::names_in(&self.config.directory.join("days"))?;
        let day = |name: &PathBuf| days::parse(name.to_str()?.strip_suffix(".json")?);
        let mut kept: Vec<Date> = names.iter().filter_map(day).collect();
        kept.sort_unstable();
        Ok(kept)
    }

    /// Keeps a report beside the days, as JSON and as text.
    fn keep(&self, report: &Report) -> Result<(), Failure> {
        let directory = self.config.directory.join("reports");
        fs::create_dir_all(&directory).map_err(|error| Failure::file(&directory, error))?;
        let base = format!("{}_{}", report.first, report.last);
        let whole = dumps(&report.to_json(), KEPT) + "\n";
        write_atomic(&directory.join(format!("{base}.json")), &whole, 0o644)?;
        write_atomic(
            &directory.join(format!("{base}.txt")),
            &report.text(),
            0o644,
        )
    }
}

/// Why there is no report of a period.
#[derive(Debug, thiserror::Error)]
pub enum Unusable {
    /// The ledger does not have these days.
    #[error("the ledger has no {}: run energy-ledger day --date for each", listed(.0))]
    Missing(Vec<Date>),
    /// What it has of one is no day's ledger.
    #[error("{0}")]
    Damaged(#[from] Wrong),
    /// It has one that cannot be read or is no JSON object.
    #[error(transparent)]
    Unread(#[from] Failure),
}

fn listed(days: &[Date]) -> String {
    days.iter()
        .map(Date::to_string)
        .collect::<Vec<_>>()
        .join(", ")
}

/// The kept days of a period, all of them.
pub fn period(config: &Config, first: Date, last: Date) -> Result<BTreeMap<Date, Day>, Unusable> {
    let (mut found, mut missing) = (BTreeMap::new(), Vec::new());
    for day in days::span(first, last) {
        let path = config.directory.join("days").join(format!("{day}.json"));
        match kept::read(&path)? {
            Some(kept) => drop(found.insert(day, Day::of(&kept, &path)?)),
            None => missing.push(day),
        }
    }
    if missing.is_empty() {
        Ok(found)
    } else {
        Err(Unusable::Missing(missing))
    }
}

/// What was asked for.
fn asked(words: &[String]) -> (Parser, Result<Given, Failure>) {
    let date = |flag, name: &str| {
        let is_day = |text: &str| days::parse(text).is_some();
        Arg::option(&[flag])
            .checked("fromisoformat", is_day)
            .named(name)
    };
    let config = || Arg::word("config");
    let day = vec![
        config(),
        date("--date", "date"),
        date("--from", "first").help("with --to: those days"),
        date("--to", "last"),
        Arg::flag(&["--labs-of-now"])
            .help("compute nothing: put each person of those days under their lab of now"),
    ];
    let is_month = |text: &str| days::parse(&format!("{text}-01")).is_some();
    let month = Arg::option(&["--month"]).checked("_month", is_month);
    let report = vec![
        config(),
        month.help("YYYY-MM (default: the last month that ended)"),
        date("--from", "first"),
        date("--to", "last"),
        Arg::flag(&["--json"]),
        Arg::flag(&["--write"]).help("keep it in dir/reports"),
    ];
    let sub = |name: &'static str, help, args| {
        (
            name,
            help,
            Parser::new(&format!("{PROGRAM} {name}"), "", args),
        )
    };
    let about = "energy_ledger: each job's energy, measured, beside the usage bill.";
    let parser = Parser::new(PROGRAM, about, Vec::new()).subcommands(
        "command",
        vec![
            sub("day", "compute a day's ledger", day),
            sub("report", "each lab's energy over a period", report),
            sub("publish", "the month so far as metrics", vec![config()]),
        ],
    );
    let given = parser.parse(words).and_then(|given| {
        let has = |name| given.text(name).is_some();
        let days = given.text("command") == Some("day");
        if days && (has("first") != has("last") || (has("date") && has("first"))) {
            return Err(parser.refuse("--from and --to go together, without --date"));
        }
        if days && given.on("labs_of_now") && !has("date") && !has("first") {
            let why = "--labs-of-now needs the days: --date, or --from and --to";
            return Err(parser.refuse(why));
        }
        Ok(given)
    });
    (parser, given)
}

fn day_command(ledger: &Ledger, parser: &Parser, given: &Given) -> Result<u8, Failure> {
    let (today, yesterday) = (days::today(), days::before(days::today()));
    let date = |name| given.text(name).and_then(days::parse);
    let by_hand = date("first")
        .or(date("date"))
        .zip(date("last").or(date("date")));
    let todo: Vec<Date> = if let Some((first, last)) = by_hand {
        if first > last {
            return Err(parser.refuse(&format!("--from {first} is after --to {last}")));
        }
        days::span(first, last).collect()
    } else {
        let back = jiff::Span::new().try_days(ledger.config.catch_up_days);
        let first = back.ok().and_then(|back| yesterday.checked_sub(back).ok());
        days::span(first.unwrap_or(yesterday), yesterday)
            .filter(|day| *day == yesterday || ledger.lacks(*day))
            .collect()
    };
    let mut all = ledger.make_days(&todo, given.on("labs_of_now"))?;
    ledger.publish(today)?;
    if today.day() == 1 && by_hand.is_none() {
        let first = yesterday.first_of_month();
        match ledger.report(first, yesterday) {
            Ok(report) => ledger.keep(&report)?,
            Err(Unusable::Damaged(why)) => return Err(why.into()),
            Err(Unusable::Unread(why)) => return Err(why),
            Err(why @ Unusable::Missing(_)) => {
                let month = first.strftime("%Y-%m");
                output::say(&format!("{PROGRAM}: no report of {month}: {why}"));
                // Tried this once alone: a failed run says it. The month the ledger began in has none.
                let began = ledger.kept_days()?.first().copied().unwrap_or(today);
                all &= began > first;
            }
        }
    }
    Ok(if all { OK } else { FAILED })
}

fn report_command(ledger: &Ledger, parser: &Parser, given: &Given) -> Result<u8, Failure> {
    let month = given
        .text("month")
        .and_then(|month| days::parse(&format!("{month}-01")));
    let date = |name| given.text(name).and_then(days::parse);
    let last_month = || days::before(days::today().first_of_month()).first_of_month();
    let first = month.or(date("first")).unwrap_or_else(last_month);
    let last = date("last").unwrap_or_else(|| first.last_of_month());
    if first > last {
        let why = format!("the report would begin on {first} and end on {last}");
        return Err(parser.refuse(&why));
    }
    let report = match ledger.report(first, last) {
        Ok(report) => report,
        Err(Unusable::Damaged(why)) => return Err(why.into()),
        Err(Unusable::Unread(why)) => return Err(why),
        Err(why @ Unusable::Missing(_)) => {
            output::say(&format!("{PROGRAM}: {why}"));
            return Ok(FAILED);
        }
    };
    if given.on("write") {
        ledger.keep(&report)?;
    }
    if given.on("json") {
        output::write(&(dumps(&report.to_json(), KEPT) + "\n"))?;
    } else {
        output::write(&report.text())?;
    }
    Ok(OK)
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || {
        let (parser, given) = asked(&arguments);
        let given = given?;
        let ledger = Ledger {
            config: Config::load(given.text("config").unwrap_or_default())?,
            slurm: Slurm::from_env(),
        };
        match given.text("command") {
            Some("day") => day_command(&ledger, &parser, &given),
            Some("report") => report_command(&ledger, &parser, &given),
            _ => ledger.publish(days::today()).map(|()| OK),
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    fn ledger(directory: &Path) -> Ledger {
        fs::create_dir_all(directory.join("days")).unwrap();
        let place = directory.display();
        let config = format!(
            r#"{{"prometheus": "http://127.0.0.1:9", "dir": "{place}", "compute_nodes": [], "ratings": {{}},
                "members": {{}}, "pool_split": "users", "bill_figure": "allocated", "max_gap_minutes": 5,
                "catch_up_days": 0, "maintenance": {{"admin_groups": [], "reservations": []}},
                "textfile_dir": "{place}", "textfile": "m.prom", "metrics_file": "{place}/kept.prom"}}"#
        );
        let path = directory.join("config.json");
        write_atomic(&path, &config, 0o644).unwrap();
        Ledger {
            config: Config::load(&path.to_string_lossy()).unwrap(),
            slurm: Slurm::from_env(),
        }
    }

    #[test]
    fn a_damaged_day_is_neither_reported_nor_computed_over() {
        let directory = std::env::temp_dir().join(format!("ct-reports-{}", std::process::id()));
        let ledger = ledger(&directory);
        let day = days::before(days::today());
        let damaged =
            kept::tests::WHOLE.replace(r#""allocated_kwh": 5.5"#, r#""allocated_kwh": "5.5""#);
        write_atomic(&ledger.path(day), &damaged, 0o644).unwrap();
        let place = ledger.path(day).display().to_string();
        let why =
            format!("{place}: jobs[0] (run 7_1): allocated_kwh is a text, not a number 0 or more");
        let report = ledger.report(day, day).map(drop).unwrap_err();
        assert!(matches!(report, Unusable::Damaged(_)));
        assert_eq!(report.to_string(), why);
        let anew = format!("{why}; move it away to compute the day anew");
        assert_eq!(ledger.make_day(day).unwrap_err().to_string(), anew);
        assert_eq!(fs::read_to_string(ledger.path(day)).unwrap(), damaged);
        let published = ledger.publish(days::after(day)).unwrap_err();
        assert_eq!((published.to_string(), published.status().0), (why, 2));
        assert!(!directory.join("m.prom").exists());
        fs::remove_dir_all(&directory).unwrap();
    }
}
