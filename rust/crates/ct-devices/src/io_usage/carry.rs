//! Counters that never go back.
//!
//! A process gone since the last run whose parent is still one of the job's was reaped into it:
//! the parent's counts hold its own now. One whose parent is not took its counts away, so they
//! are kept as lost. A child reaped between the read of its parent and its own is in neither
//! for that run, and a parent that ignores SIGCHLD never gets its children's: the figure then
//! stays where it was until the sum passes it, since Prometheus reads a drop as a restart from
//! 0 and counts the job's whole total again.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;

use ct_text::Json;
use ct_text::json::{self, Map, object};
use ct_text::text::of_file;
use indexmap::IndexMap;

use super::processes::{FIGURES, Figures, Group, Process, pid_of};

/// The names of the figures in the state file, in their order.
const NAMES: [&str; FIGURES] = [
    "read",
    "written",
    "read_calls",
    "written_calls",
    "storage_read",
    "storage_written",
];
/// Where a process' list in the state file holds its parent, and each figure around it.
const PARENT: usize = 2;
const PLACES: [usize; FIGURES] = [0, 1, 3, 4, 5, 6];

/// What is known of a job or a login from the last run.
#[derive(Debug, Clone, Default)]
struct Past {
    processes: Vec<Process>,
    lost: Figures,
    /// What was reported last.
    said: Figures,
    job_id: Option<String>,
}

/// The state from one run to the next, by the job's cgroup or the login's slice.
#[derive(Debug, Default)]
pub(super) struct Kept(IndexMap<String, Past>);

/// A job or a login as it is reported.
#[derive(Debug, Clone)]
pub(super) struct Counted {
    pub(super) figures: Figures,
    pub(super) uid: i64,
    pub(super) is_login: bool,
    pub(super) path: Option<String>,
    /// "" while Slurm has not said it.
    pub(super) job_id: String,
}

fn count(value: Option<&Json>) -> i64 {
    value.and_then(Json::as_int).unwrap_or(0)
}

impl Past {
    /// What a file has of one job; a figure an older file lacks counts from 0.
    fn of(record: &Json) -> Self {
        let processes = record.get("procs").as_map().into_iter().flatten();
        let lost = record.get("lost").items();
        Past {
            processes: processes
                .map(|(key, list)| Process {
                    key: key.to_owned(),
                    parent: list
                        .items()
                        .get(PARENT)
                        .map(Json::text)
                        .unwrap_or_default()
                        .to_owned(),
                    figures: PLACES.map(|place| count(list.items().get(place))),
                })
                .collect(),
            lost: std::array::from_fn(|place| count(lost.get(place))),
            said: NAMES.map(|name| count(record.get("said").find(name))),
            job_id: record.get("job_id").as_str().map(str::to_owned),
        }
    }

    fn json(&self) -> Json {
        let processes = self.processes.iter().map(|process| {
            let [read, written, rest @ ..] = process.figures;
            let mut list = vec![read.into(), written.into(), process.parent.as_str().into()];
            list.extend(rest.map(Json::from));
            (process.key.as_str(), Json::List(list))
        });
        let said = NAMES.into_iter().zip(self.said.map(Json::from));
        let mut record: Map = [
            ("procs", Json::Map(processes.collect())),
            ("lost", self.lost.to_vec().into()),
            ("said", Json::Map(said.collect())),
        ]
        .into_iter()
        .collect();
        if let Some(job_id) = &self.job_id {
            record.insert("job_id", job_id.as_str().into());
        }
        Json::Map(record)
    }
}

impl Kept {
    /// What the last run left; nothing where the file is not there or is damaged.
    pub(super) fn load(path: &Path) -> Self {
        let text = fs::read(path).ok().and_then(|bytes| of_file(bytes).ok());
        let state = text
            .and_then(|text| json::parse(&text).ok())
            .unwrap_or(object([]));
        let records = state.as_map().into_iter().flatten();
        let each = records.map(|(name, record)| (name.to_owned(), Past::of(record)));
        Kept(each.collect())
    }

    pub(super) fn json(&self) -> Json {
        let records = self.0.iter();
        Json::Map(
            records
                .map(|(name, past)| (name.as_str(), past.json()))
                .collect(),
        )
    }
}

/// The id Slurm gives most of a job's processes, the first of as many.
fn job_id(processes: &[Process], pids: &HashMap<String, String>) -> Option<String> {
    let mut counts: IndexMap<&str, usize> = IndexMap::new();
    for id in processes
        .iter()
        .filter_map(|process| pids.get(pid_of(&process.key)))
    {
        *counts.entry(id).or_default() += 1;
    }
    let most = *counts.values().max()?;
    let first = counts.into_iter().find(|&(_, count)| count == most);
    first.map(|(id, _)| id.to_owned())
}

fn added(one: Figures, other: Figures) -> Figures {
    let mut sum = one;
    for (sum, more) in sum.iter_mut().zip(other) {
        *sum = sum.saturating_add(more);
    }
    sum
}

/// What each live job and login is reported as, and the state for the next run. Jobs that have
/// gone leave it.
pub(super) fn carry(
    live: IndexMap<String, Group>,
    kept: &Kept,
    pids: Option<&HashMap<String, String>>,
) -> (IndexMap<String, Counted>, Kept) {
    let mut counted = IndexMap::new();
    let mut next: IndexMap<String, Past> = IndexMap::new();
    for (name, group) in live {
        let past = kept.0.get(&name).cloned().unwrap_or_default();
        let keys: HashSet<&str> = group.processes.iter().map(|p| p.key.as_str()).collect();
        let numbers: HashSet<&str> = keys.iter().map(|key| pid_of(key)).collect();
        let took = past.processes.iter().filter(|process| {
            !keys.contains(process.key.as_str()) && !numbers.contains(process.parent.as_str())
        });
        let lost = took.fold(past.lost, |lost, process| added(lost, process.figures));
        let sum = group.processes.iter().map(|process| process.figures);
        let sum = sum.fold(lost, added);
        let mut figures = past.said;
        for (said, now) in figures.iter_mut().zip(sum) {
            *said = now.max(*said);
        }
        let id = (!group.is_login).then(|| {
            let told = pids.and_then(|pids| job_id(&group.processes, pids));
            told.or(past.job_id).unwrap_or_default()
        });
        let seen = Counted {
            figures,
            uid: group.uid,
            is_login: group.is_login,
            path: group.path,
            job_id: id.clone().unwrap_or_default(),
        };
        counted.insert(name.clone(), seen);
        let past = Past {
            processes: group.processes,
            lost,
            said: figures,
            job_id: id,
        };
        next.insert(name, past);
    }
    // In the order they were first kept.
    let place = |name: &String| kept.0.get_index_of(name).unwrap_or(usize::MAX);
    next.sort_by_cached_key(|name, _| place(name));
    (counted, Kept(next))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn process(key: &str, parent: &str, read: i64) -> Process {
        Process {
            key: key.to_owned(),
            parent: parent.to_owned(),
            figures: [read, 0, 0, 0, 0, 0],
        }
    }

    fn round(processes: Vec<Process>, kept: &Kept) -> (i64, Kept) {
        let group = Group {
            processes,
            ..Group::default()
        };
        let live = IndexMap::from([("job_7".to_owned(), group)]);
        let (counted, kept) = carry(live, kept, None);
        (counted["job_7"].figures[0], kept)
    }

    #[test]
    fn a_counter_never_goes_back() {
        let both = vec![process("10:1", "1", 100), process("11:1", "10", 50)];
        let (first, kept) = round(both, &Kept::default());
        // The child is reaped, its counts not yet in the parent's; then they are.
        let (second, kept) = round(vec![process("10:1", "1", 100)], &kept);
        let (third, kept) = round(vec![process("10:1", "1", 170)], &kept);
        // The parent goes, taking its counts, and its number comes back.
        let (fourth, _) = round(vec![process("10:2", "1", 5)], &kept);
        assert_eq!([first, second, third, fourth], [150, 150, 170, 175]);
    }
}
