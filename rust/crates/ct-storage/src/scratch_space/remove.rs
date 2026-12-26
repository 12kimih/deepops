//! The removal of the units whose date has come.

use std::collections::{BTreeMap, BTreeSet};
use std::time::Duration;

use ct_prom::api::{At, Prometheus, value};
use ct_slurm::states::JobState;
use ct_slurm::{Kind, Slurm};
use ct_sys::{signals, time};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};
use ct_text::number::{float, truncate};
use indexmap::IndexMap;
use nix::unistd::{Gid, Group};

use super::config::Config;
use super::lists::{escape, label};
use super::plan::{Entry as Planned, Mark, Plan, Space};
use super::tree::{Entry, Judge, Seen, remove_directory, remove_unit};
use super::walk::{parent_of, relative};
use super::{DAY, reason, say};
use crate::bot_serve::joined;
use crate::fault::Error;
use crate::names;

/// When each person's latest notice of their listed files first reached them, as its sender
/// exports it.
const TOLD: &str = "slurm_usage_report_purge_told_timestamp_seconds";
/// 1 for whom a notice has reached no one yet.
const MISSED: &str = "slurm_usage_report_purge_undelivered";
/// How long Prometheus may take.
const TIMEOUT: Duration = Duration::from_secs(30);

/// Files and bytes.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct Amount {
    pub(super) files: i64,
    pub(super) bytes: i64,
}

impl Amount {
    fn add(&mut self, entry: &Planned) {
        self.files += entry.files;
        self.bytes += entry.bytes;
    }
}

/// What a run did.
#[derive(Debug, Clone)]
pub(super) struct Done {
    pub(super) removed: Amount,
    /// What a run on report would have removed.
    pub(super) would: Amount,
    /// Each person's removals.
    pub(super) people: BTreeMap<String, Amount>,
    /// Each person's removals by the first name below their directory or folder.
    units: BTreeMap<String, IndexMap<String, Amount>>,
    /// Each person's files kept for want of a notice.
    pub(super) untold: BTreeMap<String, i64>,
    /// The notices' record was read.
    pub(super) known: bool,
    /// How full the file system was, where a level is set.
    pub(super) fill: Option<f64>,
}

impl Default for Done {
    fn default() -> Self {
        Done {
            removed: Amount::default(),
            would: Amount::default(),
            people: BTreeMap::new(),
            units: BTreeMap::new(),
            untold: BTreeMap::new(),
            known: true,
            fill: None,
        }
    }
}

impl Done {
    fn count(&mut self, config: &Config, path: &str, entry: &Planned) {
        self.removed.add(entry);
        self.people
            .entry(entry.user.clone())
            .or_default()
            .add(entry);
        let units = self.units.entry(entry.user.clone()).or_default();
        let unit = units.entry(top_unit(config, path, entry)).or_default();
        unit.add(entry);
    }

    /// The record of the run's removals: each person's units, the largest first.
    pub(super) fn record(&self, now: f64) -> String {
        let people = self.units.iter().map(|(login, units)| {
            let mut rows: Vec<(&String, &Amount)> = units.iter().collect();
            rows.sort_by(|a, b| b.1.bytes.cmp(&a.1.bytes).then_with(|| a.0.cmp(b.0)));
            let rows = rows.into_iter().map(|(unit, amount)| {
                Json::List(vec![
                    unit.as_str().into(),
                    amount.bytes.into(),
                    amount.files.into(),
                ])
            });
            (login.as_str(), Json::List(rows.collect()))
        });
        let record = object([
            ("at", truncate(now).into()),
            ("people", Json::Map(people.collect())),
        ]);
        dumps(&record, Style::default())
    }
}

/// The person's directory or the collaboration folder a path is under.
fn top_of(config: &Config, path: &str) -> String {
    let base = if path.starts_with(&format!("{}/", config.projects)) {
        &config.projects
    } else {
        &config.root
    };
    let first = relative(path, base).into_iter().next();
    joined(base, &first.unwrap_or_default())
}

/// The unit a message names for a removal: the first name below the person's directory or the
/// collaboration folder, a folder's ending in /, on one line.
fn top_unit(config: &Config, path: &str, entry: &Planned) -> String {
    let top = top_of(config, path);
    let parts = relative(path, &top);
    let first = parts.first().map_or("", String::as_str);
    let slash = if parts.len() > 1 || entry.directory {
        "/"
    } else {
        ""
    };
    names::shown(&format!("{}{slash}", escape(&joined(&top, first))))
}

/// Why an entry of a unit must stay: used since the cutoff, or not its person's.
struct OfPerson<'c> {
    config: &'c Config,
    cutoff: f64,
    user: &'c str,
    /// The unit is in a person's own directory, where a number the roster does not have is
    /// theirs too.
    in_own: bool,
}

impl Judge for OfPerson<'_> {
    fn stays(&self, entry: &Entry) -> Option<String> {
        let used = entry.used(self.config.clock);
        if used >= self.cutoff {
            let day = time::day(time::local(truncate(used.floor())));
            return Some(format!("used {day}"));
        }
        let uid = entry.owner();
        let people = || self.config.people.iter().filter(|(_, own)| **own == uid);
        if people().any(|(login, _)| login == self.user) {
            return None;
        }
        if self.config.is_service(uid) {
            return Some("root's or a system account's".to_owned());
        }
        if self.in_own && people().next().is_none() {
            return None;
        }
        Some("another person's".to_owned())
    }
}

/// When each person's latest notice first reached them, or None when the record cannot be read:
/// whatever kept it from being read, nothing is removed without it.
fn notices(config: &Config) -> Option<BTreeMap<String, f64>> {
    if config.prometheus_url.is_empty() {
        return None;
    }
    let api = Prometheus::new(&config.prometheus_url, TIMEOUT, "");
    let told = api.query(TOLD, At::Now).ok()?;
    api.query(MISSED, At::Now).ok()?;
    let mut latest: BTreeMap<String, f64> = BTreeMap::new();
    for sample in &told {
        let metric = sample.get("metric");
        let user = metric.get("user").text();
        let ours = config.notice_host.is_empty()
            || metric.get("scratch_host").as_str() == Some(&config.notice_host);
        if user.is_empty() || !ours {
            continue;
        }
        let at = value(sample)?;
        let own = latest.entry(user.to_owned()).or_insert(0.0);
        // A figure that is no number never takes the place of one.
        if at > *own {
            *own = at;
        }
    }
    Some(latest)
}

/// The logins with a job that holds its allocation, or None when Slurm cannot be read.
fn running() -> Option<BTreeSet<String>> {
    let reply = Slurm::from_env().load(Kind::Jobs).ok()?;
    let holding = reply
        .records()
        .iter()
        .filter(|job| JobState::of(job.get("job_state")).holds());
    Some(
        holding
            .map(|job| job.get("user_name").text().to_owned())
            .collect(),
    )
}

/// Who has running jobs that may read a unit.
struct Jobs<'c> {
    config: &'c Config,
    busy: BTreeSet<String>,
    /// The people of each collaboration folder's group, None where it cannot be read.
    members: BTreeMap<String, Option<BTreeSet<String>>>,
}

impl Jobs<'_> {
    /// Who keeps a unit busy: its owner, or in a collaboration folder any member, whose job may
    /// read a colleague's files; a folder whose members cannot be read counts as busy.
    fn keeper(&mut self, path: &str, user: &str) -> Option<String> {
        if self.busy.contains(user) {
            return Some(user.to_owned());
        }
        let parts = relative(path, &self.config.projects);
        let name = parts
            .first()
            .filter(|name| !matches!(name.as_str(), "" | "." | ".."))?;
        let folder = joined(&self.config.projects, name);
        let members = self
            .members
            .entry(folder)
            .or_insert_with_key(|folder| members_of(folder));
        let Some(members) = members else {
            return Some(format!("a member of {name} (its group cannot be read)"));
        };
        let holder = members.intersection(&self.busy).next()?;
        Some(format!("{holder} (a member of {name})"))
    }
}

fn members_of(folder: &str) -> Option<BTreeSet<String>> {
    let entry = Entry::at(folder).ok()?;
    let group = Group::from_gid(Gid::from_raw(entry.group())).ok()??;
    Some(group.mem.into_iter().collect())
}

/// Records in each dated unit the first notice shown at or after its date: its grace period runs
/// from that one. The record holds each person's latest notice only, and a person whose list
/// grows is told again, so a unit judged by the latest one would never go.
fn first_told(plan: &mut Plan, told: &BTreeMap<String, f64>) {
    for entry in plan.values_mut() {
        let Some(dated) = entry.dated else {
            // Its date was taken back: a new one gets a new notice.
            entry.forget(Mark::Told);
            continue;
        };
        if entry.mark(Mark::Told).is_some_and(|at| at >= dated) {
            continue;
        }
        if let Some(&at) = told.get(&entry.user).filter(|&&at| at >= dated) {
            entry.set(Mark::Told, at);
        }
    }
}

/// Removes each unit whose date has come, then the directories that emptied. With a fill level
/// the units unused longest go first, each counted off the fill by its size, until there is room
/// enough. With `check`, or on report, what would go is said and nothing is removed.
pub(super) fn remove(
    config: &Config,
    plan: &mut Plan,
    now: f64,
    check: bool,
    space: Option<Space>,
) -> Result<Done, Error> {
    let mut done = Done {
        fill: space.map(|space| space.used / space.total),
        ..Done::default()
    };
    let acts = config.acts();
    let grace = float(config.grace_days) * DAY;
    let mut ready: Vec<(String, f64)> = plan
        .iter()
        .filter(|(_, entry)| entry.due.is_some_and(|due| due <= now))
        .map(|(path, entry)| (path.clone(), entry.used))
        .collect();
    ready.sort_by(|a, b| a.0.cmp(&b.0));
    if space.is_some() {
        ready.sort_by(|a, b| a.1.total_cmp(&b.1));
    }
    let needs_notice = config.notice_required && acts;
    let told = if needs_notice {
        notices(config)
    } else {
        Some(BTreeMap::new())
    };
    let Some(told) = told else {
        signals::check()?;
        if !ready.is_empty() {
            say(
                "the record of the notices could not be read: nothing is removed this run (a file goes only after a notice)",
            )?;
        }
        done.known = false;
        return Ok(done);
    };
    let busy = if ready.is_empty() {
        Some(BTreeSet::new())
    } else {
        running()
    };
    let Some(busy) = busy else {
        signals::check()?;
        say(
            "Slurm could not be read: nothing is removed this run (a running job's files must not go)",
        )?;
        return Ok(done);
    };
    let mut jobs = Jobs {
        config,
        busy,
        members: BTreeMap::new(),
    };
    first_told(plan, &told);
    let mut used = space.map(|space| space.used);
    let enough = config
        .fill
        .zip(space)
        .map(|(fill, space)| fill.down_to * space.total);
    let mut gone: BTreeSet<String> = BTreeSet::new();
    for (path, _) in ready {
        signals::check()?;
        // One kept from a walk cut short has no identity: it goes only once a walk has seen it
        // again.
        let Some((entry, identity)) = plan
            .get_mut(&path)
            .and_then(|entry| entry.identity.map(|identity| (entry, identity)))
        else {
            continue;
        };
        let in_time = |at: f64| entry.dated.is_none_or(|dated| at >= dated) && at + grace <= now;
        if needs_notice && !entry.mark(Mark::Told).is_some_and(in_time) {
            *done.untold.entry(entry.user.clone()).or_default() += entry.files;
            continue;
        }
        if used
            .zip(enough)
            .is_some_and(|(used, enough)| used <= enough)
        {
            // Room enough: the next run takes the other dates back, or goes on with them.
            break;
        }
        if entry.deferred().is_none()
            && let Some(who) = jobs.keeper(&path, &entry.user)
        {
            entry.due = Some(now + float(config.stale_days) * DAY);
            entry.set(Mark::Deferred, now);
            say(&format!(
                "defer {}: {who} has running jobs; it goes on its new date",
                label(&path, entry)
            ))?;
            continue;
        }
        if !acts {
            say(&format!(
                "would remove {} (on {}: nothing is removed)",
                label(&path, entry),
                config.mode
            ))?;
            done.would.add(entry);
            used = used.map(|used| used - float(entry.bytes));
            continue;
        }
        say(&format!("remove {}", label(&path, entry)))?;
        if !check {
            let judge = OfPerson {
                config,
                cutoff: now - float(config.stale_days) * DAY,
                user: &entry.user,
                in_own: parent_of(&top_of(config, &path)) == config.root,
            };
            let unit = Seen {
                path: &path,
                identity,
                directory: entry.directory,
            };
            match remove_unit(&config.root, unit, &judge, config.mode) {
                Ok(None) => {}
                Ok(Some(why)) => {
                    // BUG(port): a name in the reason is not escaped, so a newline in it breaks
                    // the line.
                    say(&format!("keep {}: {why}", escape(&path)))?;
                    continue;
                }
                Err(error @ Error::System { .. }) => {
                    let why = reason(&error);
                    say(&format!("could not remove {}: {why}", escape(&path)))?;
                    continue;
                }
                Err(error) => return Err(error),
            }
        }
        done.count(config, &path, entry);
        used = used.map(|used| used - float(entry.bytes));
        gone.insert(path);
    }
    if !gone.is_empty() {
        plan.retain(|path, _| !gone.contains(path));
    }
    if !check && acts {
        remove_emptied(config, &gone)?;
    }
    for (login, files) in &done.untold {
        say(&format!(
            "keep {files} files of {login} whose date has come: no notice of it reached them {} days ago or more",
            config.grace_days
        ))?;
    }
    Ok(done)
}

/// Up from each directory something was removed of to the person's own or the folder itself:
/// only an empty one goes, so a directory something else is in stays.
fn remove_emptied(config: &Config, gone: &BTreeSet<String>) -> Result<(), Error> {
    let own: BTreeSet<String> = config
        .people
        .keys()
        .map(|login| joined(&config.root, login))
        .chain([config.root.clone(), config.projects.clone()])
        .collect();
    let parents: BTreeSet<&str> = gone.iter().map(|path| parent_of(path)).collect();
    let mut parents: Vec<&str> = parents.into_iter().collect();
    parents.sort_by_key(|path| std::cmp::Reverse(names::length(path)));
    let below = format!("{}/", config.root);
    for parent in parents {
        let mut path = parent;
        while !own.contains(path)
            && parent_of(path) != config.projects
            && path.starts_with(&below)
            && remove_directory(&config.root, path).is_ok()
        {
            say(&format!("remove the emptied directory {}", escape(path)))?;
            path = parent_of(path);
        }
    }
    Ok(())
}
