//! One day's ledger: each node's wall energy, minute by minute, shared among its runs.
//!
//! Three figures of a run. Allocated: the node's energy by the run's share of the node's rated
//! power, which a bill uses. Measured: each GPU's own energy to the run that holds it, and the
//! rest of the node's by allocated CPUs. Rated: what the run held, at its ratings, nothing
//! measured. What no run held is the node's idle energy.

use std::collections::BTreeSet;

use ct_site::Site;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{float, round_to};
use indexmap::IndexMap;

use super::config::{Config, Rating};
use super::read::{MINUTE, Power, Run, Span, fill_gaps};

const VERSION: i64 = 1;
const J_PER_KWH: f64 = 3.6e6;
/// Which GPU a run holds is in Prometheus so many seconds after its start at the latest: written
/// once a minute, then scraped.
const HOLDER_KNOWN: i64 = 2 * MINUTE;

/// Joules as the kWh the ledger keeps.
fn kwh(joules: f64) -> f64 {
    round_to(joules / J_PER_KWH, 6)
}

/// What a run came to within the day, its energies in joules.
struct Account<'a> {
    run: &'a Run,
    maintenance: bool,
    seconds: i64,
    measured: f64,
    measured_gpu: f64,
    rated: f64,
    allocated: f64,
    /// The rated energy of the minutes its node's power is not known.
    unmeasured_rated: f64,
    measured_complete: bool,
    allocated_complete: bool,
}

/// What a compute node came to, its energies in joules.
#[derive(Default)]
struct Node {
    partition: String,
    wall: f64,
    gpu: f64,
    idle_measured: f64,
    idle_allocated: f64,
    rated_capacity: f64,
    unheld_gpu: f64,
    wall_missing: i64,
    gpu_missing: i64,
    /// Minutes in which a run holds GPUs that no GPU names as its own.
    unmapped: i64,
    /// Those of them in which every such run had just begun.
    unmapped_start: i64,
    gpus_reported: usize,
    gpus_rated: i64,
}

/// A run on a node, with its even part of the CPUs and GPUs.
#[derive(Clone, Copy)]
struct Here<'a> {
    run: &'a Run,
    /// Its place among the day's accounts.
    account: usize,
    cpus: f64,
    gpus: f64,
}

/// A run on a node within one minute.
struct Active {
    /// Its place among the day's accounts.
    account: usize,
    seconds: f64,
    cpus: f64,
    gpus: f64,
}

/// A GPU's energy within a minute, in joules, and the labels of the jobs that hold it.
struct Reading<'p> {
    joules: f64,
    holders: Option<&'p BTreeSet<String>>,
}

impl Active {
    /// What it holds of the node, in watts by the ratings.
    fn rated(&self, rating: Rating) -> f64 {
        self.gpus * rating.gpu_watts + self.cpus * rating.cpu_watts
    }
}

/// Scales shares that add up to more than a whole (an overbooked node) down to one; the shares'
/// sum before, and the scale.
fn scale_of(shares: &[f64]) -> (f64, f64) {
    let mut total = 0.0;
    for share in shares {
        total += share;
    }
    (total, if total > 1.0 { 1.0 / total } else { 1.0 })
}

/// The whole day being added up.
struct Ledger<'a> {
    day: Span,
    config: &'a Config,
    accounts: IndexMap<(String, i64), Account<'a>>,
    maintenance: &'a dyn Fn(&Run) -> bool,
}

impl<'a> Ledger<'a> {
    fn account(&mut self, run: &'a Run) -> usize {
        let entry = self.accounts.entry((run.job_id.clone(), run.time.start));
        let place = entry.index();
        entry.or_insert_with(|| Account {
            run,
            maintenance: (self.maintenance)(run),
            seconds: 0,
            measured: 0.0,
            measured_gpu: 0.0,
            rated: 0.0,
            allocated: 0.0,
            unmeasured_rated: 0.0,
            measured_complete: true,
            allocated_complete: true,
        });
        place
    }

    fn each(&mut self, active: &[Active], mut change: impl FnMut(&mut Account<'a>, &Active)) {
        for one in active {
            if let Some((_, account)) = self.accounts.get_index_mut(one.account) {
                change(account, one);
            }
        }
    }

    /// The runs on a node by the minutes of the day they have a part of, in the order given: so
    /// that a minute costs what runs in it, not every run of the day.
    fn by_minute(&mut self, name: &str, runs: &'a [Run]) -> Vec<Vec<Here<'a>>> {
        let mut out = vec![Vec::new(); self.day.minutes()];
        for run in runs {
            let within = Span {
                start: run.time.start.max(self.day.start),
                end: run.time.end.min(self.day.end),
            };
            if within.start >= within.end || !run.nodes.iter().any(|on| on == name) {
                continue;
            }
            let nodes = float(i64::try_from(run.nodes.len().max(1)).unwrap_or(1));
            let here = Here {
                run,
                account: self.account(run),
                cpus: float(run.cpus) / nodes,
                gpus: float(run.gpus) / nodes,
            };
            let minute = |at: i64| usize::try_from((at - self.day.start).div_euclid(MINUTE));
            let (Ok(first), Ok(last)) = (minute(within.start), minute(within.end - 1)) else {
                continue;
            };
            for minute in out.iter_mut().take(last + 1).skip(first) {
                minute.push(here);
            }
        }
        out
    }

    /// What the runs of a minute hold in it.
    fn active(&mut self, here: &[Here<'a>], minute: Span) -> Vec<Active> {
        let active = here.iter().map(|here| {
            let seconds = here.run.time.overlap(minute);
            if let Some((_, account)) = self.accounts.get_index_mut(here.account) {
                account.seconds += seconds;
            }
            Active {
                account: here.account,
                seconds: float(seconds),
                cpus: here.cpus,
                gpus: here.gpus,
            }
        });
        active.collect()
    }

    fn node(&mut self, name: &str, partition: &str, runs: &'a [Run], power: &Power) -> Node {
        let minutes = self.day.minutes();
        let rating = self.config.ratings.get(name).copied().unwrap_or_default();
        let capacity =
            float(rating.gpus) * rating.gpu_watts + float(rating.cpus) * rating.cpu_watts;
        let mut watts = power
            .wall
            .get(name)
            .cloned()
            .unwrap_or_else(|| vec![None; minutes]);
        let wall_missing = fill_gaps(&mut watts, self.config.max_gap);
        let held = power.held.get(name);
        let mut gpus = Vec::new();
        for (gpu, row) in power.gpu.get(name).into_iter().flatten() {
            let mut row = row.clone();
            fill_gaps(&mut row, self.config.max_gap);
            gpus.push((gpu, row, held.and_then(|held| held.get(gpu))));
        }
        gpus.sort_by_key(|(gpu, ..)| *gpu);
        let mut node = Node {
            partition: partition.to_owned(),
            rated_capacity: capacity * float(self.day.end - self.day.start),
            wall_missing,
            gpus_reported: gpus.len(),
            gpus_rated: rating.gpus,
            ..Node::default()
        };
        let whole = usize::try_from(rating.gpus).is_ok_and(|rated| gpus.len() >= rated);
        let here = self.by_minute(name, runs);
        for (i, (watts, here)) in watts.iter().zip(&here).enumerate() {
            let start = self.day.start + i64::try_from(i).unwrap_or(0) * MINUTE;
            let minute = Span {
                start,
                end: start + MINUTE,
            };
            let active = self.active(here, minute);
            self.each(&active, |account, one| {
                account.rated += one.rated(rating) * one.seconds;
            });
            let Some(watts) = watts else {
                self.each(&active, |account, one| {
                    account.allocated_complete = false;
                    account.measured_complete = false;
                    account.unmeasured_rated += one.rated(rating) * one.seconds;
                });
                continue;
            };
            let energy = watts * float(MINUTE);
            node.wall += energy;
            node.idle_allocated += self.allocate(&active, energy, rating, capacity);
            let readings: Option<Vec<Reading<'_>>> = gpus
                .iter()
                .map(|(_, row, holders)| {
                    Some(Reading {
                        joules: row.get(i).copied().flatten()?,
                        holders: holders.and_then(|minutes| minutes.get(i)),
                    })
                })
                .collect();
            let Some(readings) = readings.filter(|_| whole) else {
                node.gpu_missing += 1;
                self.each(&active, |account, _| account.measured_complete = false);
                continue;
            };
            self.measure(&mut node, &active, energy, &readings, rating.cpus, start);
        }
        node.idle_measured += node.unheld_gpu;
        node
    }

    /// Shares a minute's energy of a node by what each run holds of its rated power; what is left.
    fn allocate(&mut self, active: &[Active], energy: f64, rating: Rating, capacity: f64) -> f64 {
        let share = |one: &Active| {
            if capacity == 0.0 {
                0.0
            } else {
                one.rated(rating) * one.seconds / float(MINUTE) / capacity
            }
        };
        let shares: Vec<f64> = active.iter().map(share).collect();
        let (total, scale) = scale_of(&shares);
        let mut shares = shares.into_iter();
        self.each(active, |account, _| {
            account.allocated += energy * shares.next().unwrap_or(0.0) * scale;
        });
        energy * (1.0 - total * scale)
    }

    /// Gives each GPU's energy of a minute to the runs that hold it, and the rest of the node's to
    /// its runs by their CPUs.
    fn measure(
        &mut self,
        node: &mut Node,
        active: &[Active],
        energy: f64,
        readings: &[Reading<'_>],
        cpus: i64,
        start: i64,
    ) {
        let mut gpu_energy = 0.0;
        let mut mapped: BTreeSet<usize> = BTreeSet::new();
        for Reading { joules, holders } in readings {
            gpu_energy += joules;
            let holds = |one: &&Active| {
                let account = self.accounts.get_index(one.account);
                account
                    .is_some_and(|((label, _), _)| holders.is_some_and(|held| held.contains(label)))
            };
            let theirs: Vec<&Active> = active.iter().filter(holds).collect();
            if theirs.is_empty() {
                node.unheld_gpu += joules;
                continue;
            }
            let mut span = 0.0;
            for one in &theirs {
                span += one.seconds;
            }
            for one in theirs {
                mapped.insert(one.account);
                if let Some((_, account)) = self.accounts.get_index_mut(one.account) {
                    account.measured += joules * one.seconds / span;
                    account.measured_gpu += joules * one.seconds / span;
                }
            }
        }
        node.gpu += gpu_energy;
        self.unmapped(node, active, &mapped, start);
        let rest = (energy - gpu_energy).max(0.0);
        let share = |one: &Active| {
            if cpus == 0 {
                0.0
            } else {
                one.cpus * one.seconds / float(MINUTE) / float(cpus)
            }
        };
        let shares: Vec<f64> = active.iter().map(share).collect();
        let (total, scale) = scale_of(&shares);
        let mut shares = shares.into_iter();
        self.each(active, |account, _| {
            account.measured += rest * shares.next().unwrap_or(0.0) * scale;
        });
        node.idle_measured += rest * (1.0 - total * scale);
    }

    /// Marks the runs that hold GPUs which no GPU names as its own: their GPUs' energy went to the
    /// pool, and their measured figure is short.
    fn unmapped(
        &mut self,
        node: &mut Node,
        active: &[Active],
        mapped: &BTreeSet<usize>,
        start: i64,
    ) {
        let label = |place: usize| {
            let account = self.accounts.get_index(place);
            account.map(|((label, _), _)| label)
        };
        // By its label: another run of the same job that is mapped answers for it.
        let is_mapped = |one: &Active| {
            mapped.contains(&one.account)
                || mapped
                    .iter()
                    .any(|place| label(*place) == label(one.account))
        };
        let holding = active.iter().filter(|one| one.gpus > 0.0);
        let unmapped: Vec<usize> = holding
            .filter(|one| !is_mapped(one))
            .map(|one| one.account)
            .collect();
        let (any, mut just_begun) = (!unmapped.is_empty(), true);
        for place in unmapped {
            if let Some((_, account)) = self.accounts.get_index_mut(place) {
                account.measured_complete = false;
                just_begun &= start - account.run.time.start < HOLDER_KNOWN;
            }
        }
        node.unmapped += i64::from(any);
        node.unmapped_start += i64::from(any && just_begun);
    }
}

fn texts<S: Into<String>>(list: impl IntoIterator<Item = S>) -> Json {
    Json::List(
        list.into_iter()
            .map(|text| Json::Str(text.into()))
            .collect(),
    )
}

fn count(number: usize) -> Json {
    i64::try_from(number).unwrap_or(i64::MAX).into()
}

fn job_row(account: &Account<'_>) -> Json {
    let run = account.run;
    object([
        ("job_id", run.job_id.as_str().into()),
        ("start", run.time.start.into()),
        ("end", run.time.end.into()),
        ("user", run.user.as_str().into()),
        ("account", run.account.as_str().into()),
        ("partition", run.partition.as_str().into()),
        ("reservation", run.reservation.as_str().into()),
        ("maintenance", account.maintenance.into()),
        ("nodes", texts(&run.nodes)),
        ("cpus", run.cpus.into()),
        ("gpus", run.gpus.into()),
        ("seconds", account.seconds.into()),
        ("measured_complete", account.measured_complete.into()),
        ("allocated_complete", account.allocated_complete.into()),
        ("measured_kwh", kwh(account.measured).into()),
        ("measured_gpu_kwh", kwh(account.measured_gpu).into()),
        ("rated_kwh", kwh(account.rated).into()),
        ("allocated_kwh", kwh(account.allocated).into()),
        ("unmeasured_rated_kwh", kwh(account.unmeasured_rated).into()),
    ])
}

fn node_row(node: &Node) -> Json {
    object([
        ("partition", node.partition.as_str().into()),
        ("wall_missing_minutes", node.wall_missing.into()),
        ("gpu_missing_minutes", node.gpu_missing.into()),
        ("unmapped_minutes", node.unmapped.into()),
        ("unmapped_start_minutes", node.unmapped_start.into()),
        ("gpus_reported", count(node.gpus_reported)),
        ("gpus_rated", node.gpus_rated.into()),
        ("wall_kwh", kwh(node.wall).into()),
        ("gpu_kwh", kwh(node.gpu).into()),
        ("idle_measured_kwh", kwh(node.idle_measured).into()),
        ("idle_allocated_kwh", kwh(node.idle_allocated).into()),
        ("rated_capacity_kwh", kwh(node.rated_capacity).into()),
        ("unheld_gpu_kwh", kwh(node.unheld_gpu).into()),
    ])
}

/// The ledger of a day from everything read of it: the partition of each node by its name, and
/// whether a run was the administrators' maintenance.
pub(super) fn compute(
    day: Span,
    runs: &[Run],
    power: &Power,
    config: &Config,
    partitions: &IndexMap<String, String>,
    maintenance: &dyn Fn(&Run) -> bool,
) -> Map {
    let mut ledger = Ledger {
        day,
        config,
        accounts: IndexMap::new(),
        maintenance,
    };
    let (mut incomplete, mut measured) = (Vec::new(), Vec::new());
    let site = Site::load();
    let mut hosts: Vec<&String> = power.wall.keys().collect();
    hosts.sort_by_cached_key(|host| site.host_key(host));
    let mut shared = Map::new();
    for host in hosts {
        if config.compute_nodes.contains(host) {
            continue;
        }
        let mut row = power.wall.get(host).cloned().unwrap_or_default();
        let missing = fill_gaps(&mut row, config.max_gap);
        let mut wall = 0.0;
        for watts in row.into_iter().flatten() {
            wall += watts * float(MINUTE);
        }
        if missing > 0 {
            incomplete.push(format!("{host}: wall {missing} min"));
        }
        let said = object([
            ("missing_minutes", missing.into()),
            ("wall_kwh", kwh(wall).into()),
        ]);
        shared.insert(host.as_str(), said);
    }
    let mut nodes = Map::new();
    let mut names: Vec<&String> = config.compute_nodes.iter().collect();
    names.sort_by_cached_key(|name| site.host_key(name));
    for name in names {
        let partition = partitions.get(name).map_or("", String::as_str);
        let node = ledger.node(name, partition, runs, power);
        if node.wall_missing > 0 {
            incomplete.push(format!("{name}: wall {} min", node.wall_missing));
        }
        if node.gpu_missing > 0 {
            measured.push(format!("{name}: gpus {} min", node.gpu_missing));
        }
        if node.unmapped > 0 {
            measured.push(format!(
                "{name}: gpu holders {} min ({} at a run's start)",
                node.unmapped, node.unmapped_start
            ));
        }
        nodes.insert(name.as_str(), node_row(&node));
    }
    // Each line begins with its host.
    let place = |line: &String| site.host_key(line.split(':').next().unwrap_or_default());
    incomplete.sort_by_cached_key(place);
    measured.sort_by_cached_key(place);
    let mut accounts: Vec<_> = ledger.accounts.values().collect();
    accounts.sort_by_key(|account| (account.run.time.start, &account.run.job_id));
    let jobs = accounts.into_iter().map(job_row).collect();
    [
        ("version", VERSION.into()),
        ("start", day.start.into()),
        ("end", day.end.into()),
        ("complete", incomplete.is_empty().into()),
        ("incomplete", texts(incomplete)),
        ("measured_incomplete", texts(measured)),
        ("nodes", Json::Map(nodes)),
        ("shared", Json::Map(shared)),
        ("jobs", Json::List(jobs)),
    ]
    .into_iter()
    .collect()
}
