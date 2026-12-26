//! The totals of every source, kept across runs of the program.
//!
//! What earlier runs counted is held by the series' labels; what the running one prints is held
//! by its keys, each mapped to a source the first time it is seen.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use ct_text::number::float;
use indexmap::IndexMap;

use super::host::{Cgroups, Host, Mounts};
use super::source::{Job, Look, Source, jobs_json, key};
use crate::accounts::Logins;
use crate::probe::map_row;

/// The program's operations by their numbers in its keys.
const OPERATIONS: [(i64, &str); 12] = [
    (1, "read"),
    (2, "write"),
    (3, "open"),
    (4, "close"),
    (5, "getattr"),
    (6, "readdir"),
    (7, "lookup"),
    (8, "create"),
    (9, "remove"),
    (10, "rename"),
    (11, "setattr"),
    (12, "fsync"),
];
const DIRECTIONS: [(i64, &str); 2] = [(1, "read"), (2, "written")];

/// The names of the operations, and of the directions, in the order the series are written.
pub(super) fn operations() -> impl Iterator<Item = &'static str> {
    OPERATIONS.iter().map(|&(_, name)| name)
}

pub(super) fn directions() -> impl Iterator<Item = &'static str> {
    DIRECTIONS.iter().map(|&(_, name)| name)
}

fn named(names: &[(i64, &'static str)], number: i64) -> Option<&'static str> {
    let found = names.iter().find(|&&(own, _)| own == number);
    found.map(|&(_, name)| name)
}

/// A cgroup's id, a filesystem's device and an operation or a direction.
type Key = [i64; 3];

/// One print of the program, its maps by their keys.
#[derive(Debug, Clone, Default)]
pub(super) struct Counts {
    operations: IndexMap<Key, i64>,
    bytes: IndexMap<Key, i64>,
    /// Nanoseconds, by device and operation.
    time: IndexMap<[i64; 2], i64>,
}

impl Counts {
    pub(super) fn of(print: &[String]) -> Self {
        let mut counts = Counts::default();
        for row in print.iter().filter_map(|line| map_row(line)) {
            match (row.map, row.key.as_slice()) {
                ("ops", &[cgroup, device, what]) => {
                    counts.operations.insert([cgroup, device, what], row.value);
                }
                ("bytes", &[cgroup, device, what]) => {
                    counts.bytes.insert([cgroup, device, what], row.value);
                }
                ("ns", &[device, what]) => {
                    counts.time.insert([device, what], row.value);
                }
                _ => {}
            }
        }
        counts
    }

    /// The keys in the fullest map.
    pub(super) fn fullest(&self) -> usize {
        let sizes = [self.operations.len(), self.bytes.len(), self.time.len()];
        sizes.into_iter().max().unwrap_or(0)
    }

    fn keys(&self) -> impl Iterator<Item = &Key> {
        self.operations.keys().chain(self.bytes.keys())
    }
}

/// The totals of a source on a filesystem.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Row {
    pub(super) operations: IndexMap<String, i64>,
    pub(super) bytes: IndexMap<String, i64>,
    /// When its cgroup was last there, 0 where it never was.
    seen: Json,
}

impl Default for Row {
    fn default() -> Self {
        Row {
            operations: IndexMap::new(),
            bytes: IndexMap::new(),
            seen: Json::Int(0),
        }
    }
}

impl Row {
    fn of(record: &Json) -> Self {
        let counts = |key| {
            let counts = record.get(key).as_map().into_iter().flatten();
            let each = counts.map(|(name, count)| (name.to_owned(), count.as_int().unwrap_or(0)));
            each.collect()
        };
        Row {
            operations: counts("ops"),
            bytes: counts("bytes"),
            seen: record.find("seen").cloned().unwrap_or(Json::Int(0)),
        }
    }

    /// Its figures as an object's entries.
    pub(super) fn entries(&self) -> [(&'static str, Json); 3] {
        let counts = |counts: &IndexMap<String, i64>| {
            let each = counts
                .iter()
                .map(|(name, &count)| (name.as_str(), count.into()));
            Json::Map(each.collect::<Map>())
        };
        [
            ("ops", counts(&self.operations)),
            ("bytes", counts(&self.bytes)),
            ("seen", self.seen.clone()),
        ]
    }

    fn see(&mut self, at: Option<f64>) {
        if let Some(at) = at.filter(|&at| at > self.seen.as_float().unwrap_or(0.0)) {
            self.seen = at.into();
        }
    }
}

/// A mount point, its filesystem's type and an operation.
pub(super) type Waited = (String, String, String);

/// Whose a key of the running program is, and when its cgroup was last there.
#[derive(Debug, Clone)]
struct Seen {
    source: Source,
    at: Option<f64>,
}

#[derive(Default)]
pub(super) struct Tally {
    /// What earlier runs counted, by the JSON list of the labels.
    done: IndexMap<String, Row>,
    /// The seconds operations took on this host in them, everyone's together.
    waited: IndexMap<Waited, f64>,
    /// What is known of each job, by its cgroup's name.
    jobs: IndexMap<String, Job>,
    pub(super) restarts: i64,
    keys: IndexMap<i64, Seen>,
    current: Counts,
    /// The cgroups whose counts are shown no more.
    dropped: HashSet<i64>,
    mounts: Mounts,
    logins: Logins,
}

impl Tally {
    /// The totals of a state file.
    pub(super) fn of(state: &Json) -> Self {
        let entries = |key| state.get(key).as_map().into_iter().flatten();
        let done = entries("done").filter(|(_, record)| record.as_map().is_some());
        let waited = entries("node").filter_map(|(key, seconds)| {
            let key = json::parse(key).ok()?;
            let part = |at: usize| Some(key.items().get(at)?.text().to_owned());
            Some(((part(0)?, part(1)?, part(2)?), seconds.as_float()?))
        });
        let jobs = entries("jobs").map(|(name, record)| (name.to_owned(), Job::of(record)));
        Tally {
            done: done
                .map(|(key, record)| (key.to_owned(), Row::of(record)))
                .collect(),
            waited: waited.collect(),
            jobs: jobs.collect(),
            restarts: state.get("restarts").as_int().unwrap_or(0),
            ..Tally::default()
        }
    }

    /// What the next run begins with: everything counted, the running program's too.
    pub(super) fn json(&self, totals: &IndexMap<String, Row>) -> Json {
        let done = totals
            .iter()
            .map(|(key, row)| (key.as_str(), object(row.entries())));
        let waited = self.waited_so_far();
        let waited = waited.iter().map(|((mount, fstype, operation), &seconds)| {
            let key = vec![mount.as_str(), fstype, operation];
            (dumps(&key.into(), Style::default()), Json::from(seconds))
        });
        object([
            ("done", Json::Map(done.collect::<Map>())),
            ("node", Json::Map(waited.collect::<Map>())),
            ("jobs", jobs_json(&self.jobs)),
            ("restarts", self.restarts.into()),
        ])
    }

    pub(super) fn fullest(&self) -> usize {
        self.current.fullest()
    }

    /// Takes one print of the running program.
    pub(super) fn update(
        &mut self,
        counts: Counts,
        cgroups: &Cgroups,
        mounts: Mounts,
        host: &Host,
        now: f64,
    ) -> Result<(), Failure> {
        self.current = counts;
        self.mounts = mounts;
        self.logins.look_again();
        let look = Look::new(host, cgroups);
        for &[cgroup, ..] in self.current.keys() {
            if !self.keys.contains_key(&cgroup) {
                let source = look.source(cgroup, &mut self.jobs, &mut self.logins)?;
                self.keys.insert(cgroup, Seen { source, at: None });
            }
        }
        self.ask_again(&look)?;
        for (cgroup, seen) in &mut self.keys {
            if cgroups.contains_key(cgroup) {
                seen.at = Some(now);
            }
        }
        Ok(())
    }

    /// Asks after the jobs still there whose id Slurm did not give yet, or whose account is not
    /// known.
    fn ask_again(&mut self, look: &Look<'_>) -> Result<(), Failure> {
        let known = |name: &String| self.jobs.get(name);
        let pending: BTreeSet<(i64, String)> = self
            .keys
            .iter()
            .filter(|(cgroup, _)| look.cgroups.contains_key(*cgroup))
            .filter_map(|(&cgroup, seen)| match &seen.source {
                Source::Job(name) => Some((cgroup, name.clone())),
                _ => None,
            })
            .filter(|(_, name)| {
                known(name).is_none_or(|job| job.id.is_empty() || job.account.is_empty())
            })
            .collect();
        let mut wanted = BTreeSet::new();
        for (cgroup, name) in &pending {
            if self.jobs.get(name).is_none_or(|job| job.id.is_empty()) {
                look.source(*cgroup, &mut self.jobs, &mut self.logins)?;
            }
        }
        for (_, name) in &pending {
            let id = self.jobs.get(name).map(|job| job.id.clone());
            wanted.extend(id.filter(|id| !id.is_empty()));
        }
        let billed = look.host.billed(&wanted)?;
        for (_, name) in &pending {
            if let Some(job) = self.jobs.get_mut(name)
                && let Some(billed) = billed.get(&job.id)
            {
                job.account.clone_from(&billed.account);
                job.partition.clone_from(&billed.partition);
            }
        }
        Ok(())
    }

    /// The key of the totals a count belongs to, and when its cgroup was last there.
    fn owner(&self, cgroup: i64, device: i64) -> (String, Option<f64>) {
        let nowhere = Source::Other(String::new());
        let seen = self.keys.get(&cgroup);
        let (source, at) = seen.map_or((&nowhere, None), |seen| (&seen.source, seen.at));
        (key(source, &self.jobs, self.mounts.of(device)), at)
    }

    /// The totals of every source on every filesystem, earlier runs' and the running one's.
    pub(super) fn totals(&self) -> IndexMap<String, Row> {
        type Counted = fn(&mut Row) -> &mut IndexMap<String, i64>;
        let maps: [(_, &[(i64, &str)], Counted); 2] = [
            (&self.current.operations, &OPERATIONS, |row| {
                &mut row.operations
            }),
            (&self.current.bytes, &DIRECTIONS, |row| &mut row.bytes),
        ];
        let mut totals = self.done.clone();
        // Where the row of a cgroup and a device stands: its key is made once, not for each of
        // the dozen operations counted there.
        let mut places: HashMap<(i64, i64), usize> = HashMap::new();
        for (counts, names, counted) in maps {
            for (&[cgroup, device, what], &value) in counts {
                let Some(name) = named(names, what) else {
                    continue;
                };
                if self.dropped.contains(&cgroup) {
                    continue;
                }
                let place = *places.entry((cgroup, device)).or_insert_with(|| {
                    let (key, at) = self.owner(cgroup, device);
                    let entry = totals.entry(key);
                    let place = entry.index();
                    entry.or_default().see(at);
                    place
                });
                if let Some((_, row)) = totals.get_index_mut(place) {
                    let count = counted(row).entry(name.to_owned()).or_insert(0);
                    *count = count.saturating_add(value);
                }
            }
        }
        totals
    }

    /// The seconds the operations took, earlier runs' and the running one's together, the
    /// earlier ones' first.
    fn waited_so_far(&self) -> IndexMap<Waited, f64> {
        let mut found = self.waited.clone();
        for (&[device, what], &nanoseconds) in &self.current.time {
            if let Some(name) = named(&OPERATIONS, what) {
                let mount = self.mounts.of(device);
                let key = (mount.point, mount.fstype, name.to_owned());
                *found.entry(key).or_insert(0.0) += float(nanoseconds) / 1e9;
            }
        }
        found
    }

    /// The same, in order.
    pub(super) fn waited(&self) -> BTreeMap<Waited, f64> {
        self.waited_so_far().into_iter().collect()
    }

    /// Lets the sources go whose cgroups went so long ago: their keys' counts are shown no
    /// more, and what is known of their jobs is forgotten. The totals of those that stay.
    pub(super) fn expire(&mut self, now: f64, grace: i64) -> IndexMap<String, Row> {
        let went = |row: &Row| {
            let seen = row.seen.as_float().unwrap_or(0.0);
            seen != 0.0 && now - seen > float(grace)
        };
        let totals = self.totals();
        let gone: HashSet<&String> = totals
            .iter()
            .filter(|(_, row)| went(row))
            .map(|(key, _)| key)
            .collect();
        if gone.is_empty() {
            return totals;
        }
        let of_gone = |&&[cgroup, device, _]: &&Key| gone.contains(&self.owner(cgroup, device).0);
        let dropped: Vec<i64> = self
            .current
            .keys()
            .filter(of_gone)
            .map(|&[cgroup, ..]| cgroup)
            .collect();
        self.dropped.extend(dropped);
        self.done.retain(|key, _| !gone.contains(key));
        let alive: HashSet<&String> = self
            .keys
            .iter()
            .filter(|(cgroup, _)| !self.dropped.contains(*cgroup))
            .filter_map(|(_, seen)| match &seen.source {
                Source::Job(name) => Some(name),
                _ => None,
            })
            .collect();
        self.jobs.retain(|name, _| alive.contains(name));
        self.totals()
    }

    /// The program stopped: what it counted joins what earlier runs did, and the next starts
    /// from 0.
    pub(super) fn end_run(&mut self) {
        self.done = self.totals();
        self.waited = self.waited_so_far();
        self.keys.clear();
        self.current = Counts::default();
        self.dropped.clear();
        self.restarts += 1;
    }
}
