//! What each job held, from Slurm's accounting, and whose it was.

use std::collections::{BTreeMap, BTreeSet};
use std::time::Duration;

use ct_slurm::{Error, Kind, Slurm};
use ct_sys::exits::Failure;
use ct_sys::{signals, time};
use ct_text::Json;
use ct_text::number::float;
use indexmap::IndexMap;
use jiff::civil::Date;

use super::config::Bill;
use super::period::Period;
use crate::accounting::Maintenance;
use crate::days;
use crate::energy_ledger::read::{Record, unreadable};
use crate::strict::Wrong;

/// The group of who has none.
pub(super) const UNASSIGNED: &str = "(미지정)";
/// How often, and how far apart, a read is tried again while slurmdbd does not answer.
const ATTEMPTS: usize = 10;
const WAIT: Duration = Duration::from_secs(30);

/// CPU-hours and GPU-hours, or what they came to.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Figures {
    pub cpu: f64,
    pub gpu: f64,
    /// Nothing was added up: the Python has a whole 0 then, which a cell shows as "0".
    pub(super) none: bool,
}

impl Figures {
    pub fn new(cpu: f64, gpu: f64) -> Self {
        Figures {
            cpu,
            gpu,
            none: false,
        }
    }

    pub fn sum<'a>(of: impl IntoIterator<Item = &'a Figures>) -> Self {
        let mut out = Figures {
            none: true,
            ..Figures::default()
        };
        for figures in of {
            out.add(*figures);
        }
        out
    }

    fn add(&mut self, other: Figures) {
        self.cpu += other.cpu;
        self.gpu += other.gpu;
        self.none = false;
    }

    /// Whether the bill counts them, held by this person: some hours, of somebody it does not
    /// leave out.
    fn is_billed_to(&self, user: &str, exclude: &BTreeSet<String>) -> bool {
        (self.cpu > 0.0 || self.gpu > 0.0) && !user.is_empty() && !exclude.contains(user)
    }
}

/// One run of a job, as it is billed.
#[derive(Debug, Clone)]
pub(super) struct Run {
    user: String,
    account: String,
    cpus: i64,
    gpus: i64,
    start: f64,
    end: f64,
    /// Its time but for what it was suspended.
    elapsed: i64,
    maintenance: bool,
}

/// A run is one by its cluster, its job and its start: each day it touched holds it again.
type Runs = IndexMap<(String, i64, i64), Run>;
/// The hours of each person under each account, or under each group they had.
#[derive(Debug, Clone, Default)]
pub struct Used {
    pub hours: IndexMap<(String, String), Figures>,
    /// Whether they stand under the groups of each day already ([`by_day`]).
    pub is_grouped: bool,
}
/// Everyone's group on each day of a period, as the energy ledger has them.
pub(super) type Labs = BTreeMap<Date, IndexMap<String, String>>;

/// A day's records; asked again for a while where Slurm does not answer.
fn read(slurm: &Slurm, options: &[String; 2]) -> Result<Vec<Json>, Failure> {
    let mut attempt = 1;
    loop {
        let read: Result<_, Error> = slurm.load_some(Kind::Usage, options);
        match read {
            Ok(reply) => return Ok(reply.into_records().collect()),
            Err(error) if attempt == ATTEMPTS => return Err(error.into()),
            Err(_) => signals::sleep(WAIT)?,
        }
        attempt += 1;
    }
}

/// A record as it is billed, with its start; None for one that never started.
fn billed(
    record: &Record<'_>,
    now: f64,
    maintenance: &Maintenance,
) -> Result<Option<(i64, Run)>, Wrong> {
    let Some((start, end)) = record.times()? else {
        return Ok(None);
    };
    let run = Run {
        user: record.text("user")?,
        account: record.text("account")?,
        cpus: record.allocated("cpu", "")?,
        gpus: record.allocated("gres", "gpu")?,
        start: float(start),
        end: end.map(float).filter(|end| *end <= now).unwrap_or(now),
        elapsed: record.elapsed()?,
        maintenance: maintenance.has(&record.reservation()?, &record.text("partition")?),
    };
    Ok(Some((start, run)))
}

/// Every run within a period, read a day at a time; one still going ends now.
pub(super) fn runs(
    slurm: &Slurm,
    period: Period,
    now: f64,
    maintenance: &Maintenance,
) -> Result<Runs, Failure> {
    let mut found = Runs::new();
    for day in days::span(period.first, period.last) {
        let options = [
            format!("--starttime={day}T00:00:00"),
            format!("--endtime={}T00:00:00", days::after(day)),
        ];
        for record in read(slurm, &options)? {
            let record = Record::new(&record).map_err(unreadable)?;
            let Some((start, run)) = billed(&record, now, maintenance).map_err(unreadable)? else {
                continue;
            };
            let cluster = record.text("cluster").map_err(unreadable)?;
            let key = (cluster, record.number().map_err(unreadable)?, start);
            found.insert(key, run);
        }
    }
    Ok(found)
}

/// The hours within a period of the runs of maintenance, or of the others.
pub(super) fn within(runs: &Runs, period: Period, maintenance: bool) -> Used {
    let from = float(time::midnight(period.first));
    let to = float(time::midnight(days::after(period.last)));
    let mut out = Used::default();
    for run in runs.values().filter(|run| run.maintenance == maintenance) {
        let wall = run.end - run.start;
        let inside = (run.end.min(to) - run.start.max(from)).max(0.0);
        if wall <= 0.0 || inside <= 0.0 {
            continue;
        }
        // sacct was read after `now`: a run still going has some seconds more there than it is given.
        let hours = float(run.elapsed).min(wall) * inside / wall / 3600.0;
        let key = (run.user.clone(), run.account.clone());
        let figures = Figures::new(hours * float(run.cpus), hours * float(run.gpus));
        out.hours.entry(key).or_default().add(figures);
    }
    out
}

/// The hours of the runs that are not maintenance, each day's under the person's group of that day.
pub(super) fn by_day(runs: &Runs, labs: &Labs) -> Used {
    let mut out = Used {
        is_grouped: true,
        ..Used::default()
    };
    for (&day, groups) in labs {
        let day = Period {
            first: day,
            last: day,
        };
        for ((user, _), figures) in within(runs, day, false).hours {
            let group = groups.get(&user).cloned().unwrap_or_default();
            out.hours.entry((user, group)).or_default().add(figures);
        }
    }
    out
}

/// A person who changed group within a period.
#[derive(Debug, Clone)]
pub struct Move {
    pub(super) user: String,
    pub(super) had: String,
    pub(super) now: String,
    /// The first day under the one after.
    pub(super) day: Date,
}

/// Whoever is billed for hours under more than one group, with each change: who changed without any
/// under the one before is told in no two ways.
pub(super) fn moves(labs: &Labs, used: &Used, exclude: &BTreeSet<String>) -> Vec<Move> {
    let mut under: BTreeMap<&str, BTreeSet<&str>> = BTreeMap::new();
    for ((user, group), figures) in &used.hours {
        if figures.is_billed_to(user, exclude) {
            under.entry(user).or_default().insert(group);
        }
    }
    under.retain(|_, groups| groups.len() > 1);
    let mut out = Vec::new();
    for user in under.into_keys() {
        let mut had: Option<&str> = None;
        for (&day, groups) in labs {
            let now = groups.get(user).map(String::as_str);
            let now = now.filter(|group| !group.is_empty()).unwrap_or(UNASSIGNED);
            if let Some(had) = had.filter(|had| *had != now) {
                out.push(Move {
                    user: user.to_owned(),
                    had: had.to_owned(),
                    now: now.to_owned(),
                    day,
                });
            }
            had = Some(now);
        }
    }
    out
}

/// A person with their group, the one most of their GPU, then CPU, hours went to.
#[derive(Debug, Clone)]
pub(super) struct Person {
    pub(super) group: String,
    pub(super) used: Figures,
}

/// Who used what: the people, and the groups.
#[derive(Debug, Clone, Default)]
pub struct Tally {
    pub(super) people: IndexMap<String, Person>,
    pub(super) groups: IndexMap<String, Figures>,
}

/// The hours by person and by group, without those the bill leaves out.
pub fn tally(used: &Used, bill: &Bill) -> Tally {
    let mut groups: IndexMap<String, Figures> = IndexMap::new();
    let mut split: IndexMap<&str, IndexMap<String, Figures>> = IndexMap::new();
    for ((user, account), figures) in &used.hours {
        if !figures.is_billed_to(user, &bill.exclude) {
            continue;
        }
        let group = if used.is_grouped || bill.groups.is_empty() {
            account.as_str()
        } else {
            bill.groups.get(user).map_or("", String::as_str)
        };
        let group = if group.is_empty() { UNASSIGNED } else { group };
        groups.entry(group.to_owned()).or_default().add(*figures);
        let theirs = split.entry(user).or_default();
        theirs.entry(group.to_owned()).or_default().add(*figures);
    }
    let person = |(user, by_group): (&str, IndexMap<String, Figures>)| {
        let more = |a: &Figures, b: &Figures| (a.gpu, a.cpu) > (b.gpu, b.cpu);
        let mut main: Option<(&String, &Figures)> = None;
        for (group, figures) in &by_group {
            // Of two alike the first by name.
            let better = main.is_none_or(|(name, best)| {
                more(figures, best) || (!more(best, figures) && group < name)
            });
            if better {
                main = Some((group, figures));
            }
        }
        let group = main.map(|(group, _)| group.clone()).unwrap_or_default();
        let used = Figures::sum(by_group.values());
        (user.to_owned(), Person { group, used })
    };
    Tally {
        people: split.into_iter().map(person).collect(),
        groups,
    }
}
