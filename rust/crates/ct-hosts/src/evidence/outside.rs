//! People's processes and containers outside Slurm's jobs, and the rules that end them.
//!
//! On a host where people run only inside jobs every process of a person's in no job's cgroup is
//! forbidden, whatever started it (a crontab, a user manager, a container, a daemon a job left).
//! One is ended in the run that finds it once it has run [`OUTSIDE_AFTER`] seconds, so one on
//! its way into its job's cgroup is not one.

use std::collections::{BTreeMap, HashMap};
use std::path::Path;

use ct_site::config::Error;
use ct_site::enforcement::Mode;
use ct_site::people::{self, Services};
use ct_slurm::cgroup::{Place, classify};
use ct_sys::exits::Failure;
use ct_sys::{output, procfs};
use ct_text::Json;
use ct_text::json;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, strip};

use super::config::Config;
use super::{Moment, Report};
use crate::docker::{self, Docker};
use crate::forbidden::{self, Item, Judged, Labels, Refusal, Stat, Values, ended_series};
use crate::host::{self, filled, name_of};

pub(super) const RULE: &str = "process-outside-job";
/// How long a process or container has run outside a job before it is ended, in seconds.
pub(super) const OUTSIDE_AFTER: f64 = 60.0;

/// The rule of a host where people run only inside Slurm jobs.
#[derive(Debug, Clone)]
pub(super) struct JobsOnly {
    /// The first and the last number of the people.
    pub(super) span: (i64, i64),
    /// The logins it leaves out, the one rule with such a list.
    exempt: Vec<String>,
}

impl JobsOnly {
    /// None where the host has no such rule (no file). A file that is there and not that rule is
    /// an error: the run fails, so the check is never off unseen.
    pub(super) fn read(path: &str) -> Result<Option<Self>, Failure> {
        let Some(text) = procfs::read(Path::new(path)) else {
            return Ok(None);
        };
        let wrong = |what: String| {
            Failure::from(Error::Wrong {
                path: path.to_owned(),
                what: format!("not a jobs-only rule: {what}"),
            })
        };
        let rule = json::parse(&text).map_err(|error| wrong(error.to_string()))?;
        if rule.as_map().is_none() {
            let kind = match rule {
                Json::List(_) => "list",
                Json::Str(_) => "str",
                Json::Bool(_) => "bool",
                Json::Float(_) => "float",
                Json::Null => "NoneType",
                _ => "int",
            };
            return Err(wrong(format!("'{kind}' object has no attribute 'get'")));
        }
        match (rule.get("uid_min"), rule.get("uid_max"), rule.get("exempt")) {
            (Json::Int(first), Json::Int(last), Json::List(exempt)) => {
                // One passed over would be a person who is ended although exempt.
                let name = |own: &Json| match own {
                    Json::Str(name) => Ok(name.clone()),
                    other => Err(wrong(format!("exempt: {} is no name", other.repr()))),
                };
                Ok(Some(JobsOnly {
                    span: (*first, *last),
                    exempt: exempt.iter().map(name).collect::<Result<_, _>>()?,
                }))
            }
            _ => Err(wrong(
                "uid_min, uid_max (numbers) and exempt (a list) are needed".to_owned(),
            )),
        }
    }
}

/// A range of subordinate IDs: a rootless container's processes run as one of them.
#[derive(Debug, Clone)]
struct Range {
    first: i64,
    count: i64,
    /// The login or the uid it is of.
    of: String,
}

/// Whose a process is, by its uid.
#[derive(Debug, Clone)]
pub(super) struct People {
    people: people::People,
    ranges: Vec<Range>,
}

impl People {
    /// The people from the first to the last number but the site's service accounts, and the
    /// owners of the subordinate ranges in a file (subuid(5): name, first ID, how many).
    pub(super) fn new((first, last): (i64, i64), services: &Services, subuid: &str) -> Self {
        let text = procfs::read(Path::new(subuid)).unwrap_or_default();
        let range = |line: &str| {
            let mut fields = line.split(':');
            let mut next = || fields.next().unwrap_or_default().to_owned();
            let (of, first, count) = (next(), next(), next());
            let whole = !of.is_empty() && all_digits(&first) && all_digits(&count);
            Some(Range {
                first: parse_int(&first).filter(|_| whole)?,
                count: parse_int(&count)?,
                of,
            })
        };
        People {
            people: people::People::between(first, last, services.clone()),
            ranges: filled(&text).into_iter().filter_map(range).collect(),
        }
    }

    /// The person a process running as a uid belongs to; None for a system account, a service's
    /// of deepops, nobody and the like outside every subordinate range.
    pub(super) fn person(&self, uid: i64) -> Option<String> {
        if self.people.spans(uid) {
            return self.people.is_person(uid).then(|| name_of(uid));
        }
        let within = |range: &&Range| uid >= range.first && uid - range.first < range.count;
        let owner = &self.ranges.iter().find(within)?.of;
        Some(match parse_int(owner).filter(|_| all_digits(owner)) {
            Some(uid) => name_of(uid),
            None => owner.clone(),
        })
    }

    pub(super) fn as_people(&self) -> &people::People {
        &self.people
    }
}

/// A process in no Slurm job.
#[derive(Debug, Clone)]
pub(super) struct Loose {
    pub(super) uid: i64,
    pub(super) command: String,
}

/// The process of a number that is in no Slurm job; None for a job's own, one whose cgroup
/// cannot be read, and one gone meanwhile.
pub(super) fn in_no_job(proc_root: &Path, pid: u32) -> Option<Loose> {
    let read = |file| host::of(proc_root, pid, file);
    let (cgroup, status) = (read("cgroup").unwrap_or_default(), read("status"));
    if matches!(classify(&cgroup), Place::Job(_) | Place::Unreadable) {
        return None;
    }
    Some(Loose {
        uid: procfs::uid(&status?)?,
        command: strip(&read("comm").unwrap_or_default()).to_owned(),
    })
}

/// A process a rule may end, and what is known of it.
pub(super) trait Row {
    fn pid(&self) -> u32;
    /// The process in words, for the record.
    fn what(&self) -> String;
}

/// Ends, on a mode, the processes of the rows that a rule forbids: those `barred` names a person
/// for (None: a job's, an exempt account's or gone) that have run long enough. (The rows ended,
/// each with its person; the rows left).
pub(super) fn end<R: Row>(
    (rule, mode): (&str, Mode),
    rows: Vec<R>,
    barred: impl Fn(u32) -> Option<String> + Sync,
    proc_root: &Path,
    uptime: f64,
) -> (Vec<(R, String)>, Vec<R>) {
    let mut items: Vec<Item<(u32, String, String)>> = Vec::new();
    for row in &rows {
        let pid = row.pid();
        let (stat, user) = (
            host::of(proc_root, pid, "stat").unwrap_or_default(),
            barred(pid),
        );
        let (Some(stat), Some(user)) = (Stat::new(&stat), user) else {
            continue;
        };
        if stat.running_for(uptime) < OUTSIDE_AFTER {
            continue;
        }
        let item = Item {
            user: user.clone(),
            listed: false,
            what: row.what(),
            thing: (pid, stat.start().to_owned(), user),
        };
        // A process on two cards is one process.
        match items.iter_mut().find(|known| known.thing.0 == pid) {
            Some(known) => *known = item,
            None => items.push(item),
        }
    }
    let end_one = |(pid, start, user): &(u32, String, String)| {
        let judge = || match barred(*pid) {
            Some(now) if now == *user => Ok(()),
            _ => Err(Refusal::Spared(format!(
                "process {pid} is a job's, an exempt or another account's now"
            ))),
        };
        forbidden::end(Judged { pid: *pid, start }, proc_root, judge)
    };
    let (ended, _) = forbidden::act(mode, rule, items, end_one, crate::told);
    let users: HashMap<u32, String> = ended
        .into_iter()
        .map(|item| (item.thing.0, item.user))
        .collect();
    let (mut gone, mut left) = (Vec::new(), Vec::new());
    for row in rows {
        match users.get(&row.pid()) {
            Some(user) => gone.push((row, user.clone())),
            None => left.push(row),
        }
    }
    (gone, left)
}

/// A person's process in no job.
#[derive(Debug, Clone)]
struct Outside {
    pid: u32,
    user: String,
    command: String,
}

impl Row for Outside {
    fn pid(&self) -> u32 {
        self.pid
    }

    fn what(&self) -> String {
        format!("{} (pid {}) in no job", self.command, self.pid)
    }
}

/// People's processes in no job on a jobs-only host, ended on the config's mode; the ones left
/// are counted by command. The labels of those ended.
pub(super) fn enforce(
    config: &Config,
    rule: &JobsOnly,
    people: &People,
    moment: Moment,
    report: &mut Report,
) -> Vec<Labels> {
    let proc_root = Path::new(&config.proc_root);
    let barred_person = |uid| {
        people
            .person(uid)
            .filter(|user| !rule.exempt.contains(user))
    };
    let look = |pid| {
        let read = |file| host::of(proc_root, pid, file).unwrap_or_default();
        let user = barred_person(procfs::uid(&read("status"))?)?;
        // A job's, or gone meanwhile.
        if matches!(classify(&read("cgroup")), Place::Job(_) | Place::Unreadable) {
            return None;
        }
        Some(Outside {
            pid,
            user,
            command: strip(&read("comm")).to_owned(),
        })
    };
    let found: Vec<Outside> = host::pids(proc_root).into_iter().filter_map(look).collect();
    let barred = |pid| barred_person(in_no_job(proc_root, pid)?.uid);
    let (gone, left) = end(
        (RULE, config.outside),
        found,
        barred,
        proc_root,
        moment.uptime,
    );
    let mut counts: BTreeMap<(&str, &str), u64> = BTreeMap::new();
    for row in &left {
        *counts.entry((&row.user, &row.command)).or_default() += 1;
    }
    for ((user, command), count) in counts {
        let labels = [("user", user), ("process", command)];
        report.put("host_evidence_outside_job_processes", &labels, count);
    }
    gone.into_iter()
        .map(|(row, user)| vec![("user", user), ("process", row.command)])
        .collect()
}

/// The containers outside Slurm, a person's that runs past [`OUTSIDE_AFTER`] removed on the
/// config's mode; nothing without a dockerd, or with one that does not answer (which is said).
pub(super) fn containers(
    docker: &Docker,
    people: &People,
    kept: &Values,
    now: f64,
    report: &mut Report,
) {
    let found = match docker::listed(&docker.socket) {
        Ok(Some(found)) => found,
        Ok(None) => return,
        Err(error) => {
            output::say(&format!("docker: {error}"));
            return;
        }
    };
    let homes = docker::homes(&found, people.as_people());
    let made_before = now - OUTSIDE_AFTER;
    let rule = (docker::RULE, docker.mode);
    let (found, removed) = docker::remove_outside(docker, rule, found, made_before, &homes);
    for (one, count) in docker::counted(&found, &docker.label, made_before, &homes) {
        let name = if one.past {
            "host_evidence_docker_unmanaged_stale"
        } else {
            "host_evidence_docker_unmanaged"
        };
        report.put(name, &[("state", one.state), ("user", &one.user)], count);
    }
    report
        .0
        .extend(ended_series(docker::RULE, &removed, kept, now));
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn an_exempt_that_is_no_name_is_refused() {
        let text = r#"{"uid_min": 1000, "uid_max": 60000, "exempt": ["admin1", 2004]}"#;
        assert_eq!(
            refused(text, JobsOnly::read),
            "CONFIG: not a jobs-only rule: exempt: 2004 is no name"
        );
    }
}
