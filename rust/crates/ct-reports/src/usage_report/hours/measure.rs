//! The minutes each job held a GPU and left it idle, as Prometheus has them.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use ct_prom::Prometheus;
use ct_prom::api::{At, Error, value};
use ct_slurm::Slurm;
use ct_slurm::accounting::{self, JobKey, Run};
use ct_slurm::states::OUTSIDE_SLURM;
use ct_text::Json;
use ct_text::number::{float, general, round};
use indexmap::IndexMap;

use super::Hours;

/// What a GPU used outside Slurm was called before: still in the series of windows before.
const DAY: f64 = 86400.0;
const RETIRED_OUTSIDE: [&str; 2] = ["(no job)", "outside_slurm"];
/// The types and the `QoS` the cluster renamed, as its Prometheus publishes them.
const RENAMED: &str =
    "max by (gpu_type, qos, to) ({__name__=~\"deepops_gpu_type_renamed|deepops_qos_renamed\"})";
/// The `QoS` of the jobs whose allocation series carry none, written into Prometheus afterwards:
/// its value is when that run of the job started, so the latest is the one running. Read only
/// while the allocation is there, or the lookback after its last sample would count as held.
const QOS_HISTORY: &str = "slurm_job_qos_start_timestamp_seconds";
/// Which type a card is of: a series recorded without one has the one its card has now.
const CARD_TYPES: &str = "max by (host, device, gpu_type) (host_evidence_gpu_type{gpu_type!=\"\"})";

/// Whose GPU-hours are looked for, and where a `QoS` no series has is.
pub(super) struct Share<'a> {
    /// Label matchers for a team's jobs on another cluster, "" for this cluster's own.
    pub matching: &'a str,
    /// The accounting that knows the `QoS` of the jobs whose series lack it; None for another
    /// cluster's, which another database holds.
    pub accounting: Option<&'a Slurm>,
}

/// Each GPU a job holds with its use, labelled with the job's `QoS`, then each used outside Slurm
/// unless a share is asked for.
fn held_util(matching: &str) -> String {
    let braced = |inner: &str| {
        if inner.is_empty() {
            String::new()
        } else {
            format!("{{{inner}}}")
        }
    };
    let select = braced(matching);
    let with_qos = if matching.is_empty() {
        "qos!=\"\"".to_owned()
    } else {
        format!("{matching}, qos!=\"\"")
    };
    let qos = format!(
        "(max by (job_id, qos) (slurm_gpu_allocated{{{with_qos}}}) or on (job_id) \
         (max by (job_id, qos) (topk by (job_id) (1, {QOS_HISTORY}{select}) > bool 0) \
         and on (job_id) slurm_gpu_allocated{select}) \
         or on (job_id) max by (job_id, qos) (slurm_gpu_allocated{select}))"
    );
    let jobs = format!(
        "(job_device:dcgm_gpu_util_ratio:max{select} * on (job_id) group_left (qos) {qos})"
    );
    if matching.is_empty() {
        format!("({jobs} or user_device:outside_gpu_util_ratio:max)")
    } else {
        jobs
    }
}

/// The minutes held and left idle, in whole ones: a sum of integers is the same in whatever order
/// Prometheus answers, where one of hours would differ in its last bit.
#[derive(Debug, Clone, Copy, Default)]
struct Minutes {
    held: i64,
    idle: i64,
}

impl Minutes {
    fn add(&mut self, other: Minutes) {
        self.held += other.held;
        self.idle += other.idle;
    }
}

/// A person, a type and a `QoS`, and the job and its account.
type OfJob = (String, String, String, String, String);

/// What the series hold under a name since retired: each old name and today's.
struct Renamed {
    types: HashMap<String, String>,
    qos: HashMap<String, String>,
}

impl Renamed {
    fn of(prometheus: &Prometheus) -> Result<Self, Error> {
        let said = prometheus.query(RENAMED, At::Now)?;
        let of = |kind: &str| {
            let pairs = said.iter().filter_map(|sample| {
                let label = |name: &str| sample.dig(&["metric", name]).text().to_owned();
                let (old, new) = (label(kind), label("to"));
                (!old.is_empty() && !new.is_empty()).then_some((old, new))
            });
            pairs.collect::<HashMap<_, _>>()
        };
        let outside = RETIRED_OUTSIDE.map(|old| (old.to_owned(), OUTSIDE_SLURM.to_owned()));
        let mut qos = HashMap::from(outside);
        qos.extend(of("qos"));
        Ok(Self {
            types: of("gpu_type"),
            qos,
        })
    }
}

/// Today's name of what may stand under an old one.
fn today(names: &HashMap<String, String>, name: &str) -> String {
    names.get(name).map_or(name, String::as_str).to_owned()
}

/// From one Unix time to another in windows of a day, the last what is left: what one query of a
/// period's minutes covers. The join of each GPU with its job's `QoS` costs Prometheus more than in
/// proportion to the jobs of the window: a month in one query ran into its bound on a query. A
/// window begins after its first minute (Prometheus 3), so no minute counts twice.
fn day_windows(mut start: f64, end: f64) -> Vec<(f64, f64)> {
    let mut windows = Vec::new();
    while end - start > DAY {
        windows.push((start, start + DAY));
        start += DAY;
    }
    windows.push((start, end));
    windows
}

struct Asked<'a> {
    prometheus: &'a Prometheus,
    threshold: f64,
    renamed: Renamed,
    /// Each card's type now, once it was asked for.
    cards: Option<HashMap<(String, String), String>>,
}

impl Asked<'_> {
    /// The type of a card whose series has none.
    fn card_type(&mut self, labels: &Json) -> Result<String, Error> {
        if self.cards.is_none() {
            let found = self.prometheus.query(CARD_TYPES, At::Now)?;
            let each = found.iter().map(|sample| sample.get("metric"));
            let each = each.filter(|card| !card.get("gpu_type").text().is_empty());
            let of = |card: &Json| {
                let label = |name: &str| card.get(name).text().to_owned();
                ((label("host"), label("device")), label("gpu_type"))
            };
            self.cards = Some(each.map(of).collect());
        }
        let label = |name: &str| labels.get(name).text().to_owned();
        let card = (label("host"), label("device"));
        let found = self.cards.as_ref().and_then(|cards| cards.get(&card));
        Ok(found
            .map(|gpu_type| today(&self.renamed.types, gpu_type))
            .unwrap_or_default())
    }

    /// The minutes of what the matchers take, by job, from one Unix time to another, day by day.
    fn measure(
        &mut self,
        matching: &str,
        start: f64,
        end: f64,
    ) -> Result<IndexMap<OfJob, Minutes>, Error> {
        let held = held_util(matching);
        let threshold = general(self.threshold / 100.0, 6);
        let mut found: IndexMap<OfJob, Minutes> = IndexMap::new();
        let asked = day_windows(start, end)
            .into_iter()
            .flat_map(|(start, end)| {
                let minutes = round((end - start) / 60.0).max(1);
                [
                    (end, false, format!("{held}[{minutes}m:1m]")),
                    (end, true, format!("({held} <= {threshold})[{minutes}m:1m]")),
                ]
            });
        for (end, idle, expression) in asked {
            let expression = format!(
                "sum by (user, gpu_type, qos, job_id, account, host, device) \
                 (count_over_time({expression}))"
            );
            for sample in self.prometheus.query(&expression, At::Time(end))? {
                let labels = sample.get("metric");
                let label = |name: &str| labels.get(name).text().to_owned();
                let gpu_type = match labels.get("gpu_type").text() {
                    "" => self.card_type(labels)?,
                    gpu_type => today(&self.renamed.types, gpu_type),
                };
                let key = (
                    label("user"),
                    gpu_type,
                    today(&self.renamed.qos, labels.get("qos").text()),
                    label("job_id"),
                    label("account"),
                );
                let count = value(&sample).map_or(0, round);
                let minutes = found.entry(key).or_default();
                if idle {
                    minutes.idle += count;
                } else {
                    minutes.held += count;
                }
            }
        }
        Ok(found)
    }
}

/// The GPU-hours from one Unix time to another, the most held first: each minute a job held a GPU,
/// and each such minute its use was at or under the threshold (in percent). A job whose runs had
/// different `QoS` is measured run by run.
pub(super) fn collect(
    prometheus: &Prometheus,
    threshold: f64,
    (start, end): (f64, f64),
    share: &Share<'_>,
) -> Result<Vec<Hours>, Error> {
    let mut asked = Asked {
        prometheus,
        threshold,
        renamed: Renamed::of(prometheus)?,
        cards: None,
    };
    let mut jobs = asked.measure(share.matching, start, end)?;
    let unknown: BTreeSet<JobKey> = jobs
        .keys()
        .filter(|(_, _, qos, job, _)| qos.is_empty() && !job.is_empty())
        .map(|(user, _, _, job, account)| (job.clone(), user.clone(), account.clone()))
        .collect();
    let mut runs = match share.accounting {
        Some(slurm) if !unknown.is_empty() => {
            let (from, to) = (
                ct_text::number::truncate(start),
                ct_text::number::truncate(end),
            );
            accounting::runs(slurm, &unknown, from, to)
        }
        _ => BTreeMap::new(),
    };
    for run in runs.values_mut().flatten() {
        run.qos = today(&asked.renamed.qos, &run.qos);
    }
    let mut found: HashMap<JobKey, String> = HashMap::new();
    for (key, runs) in &runs {
        let each: BTreeSet<&str> = runs.iter().map(|run| run.qos.as_str()).collect();
        if let (1, Some(qos)) = (each.len(), each.first()) {
            found.insert(key.clone(), (*qos).to_owned());
        }
    }
    for (key, runs) in &runs {
        if !found.contains_key(key) {
            by_run(&mut asked, &mut jobs, key, runs, (start, end))?;
        }
    }
    let mut rows: IndexMap<(String, String, String), Minutes> = IndexMap::new();
    for ((user, gpu_type, qos, job, account), minutes) in jobs {
        let qos = if qos.is_empty() {
            let own = found.get(&(job, user.clone(), account));
            own.cloned().unwrap_or_default()
        } else {
            qos
        };
        rows.entry((user, gpu_type, qos)).or_default().add(minutes);
    }
    let mut rows: Vec<Hours> = rows
        .into_iter()
        .filter(|((user, ..), _)| !user.is_empty())
        .map(|((user, gpu_type, qos), minutes)| Hours {
            user,
            gpu_type,
            qos,
            held: float(minutes.held) / 60.0,
            idle: float(minutes.idle) / 60.0,
            source: String::new(),
        })
        .collect();
    rows.sort_by(|a, b| {
        let most = b.held.total_cmp(&a.held);
        most.then_with(|| (&a.user, &a.gpu_type, &a.qos).cmp(&(&b.user, &b.gpu_type, &b.qos)))
    });
    Ok(rows)
}

/// Measures again, run by run, what a job recorded without a `QoS`: its runs had several.
fn by_run(
    asked: &mut Asked<'_>,
    jobs: &mut IndexMap<OfJob, Minutes>,
    (job, user, account): &JobKey,
    runs: &[Run],
    (start, end): (f64, f64),
) -> Result<(), Error> {
    jobs.retain(|(u, _, qos, j, a), _| !(qos.is_empty() && j == job && u == user && a == account));
    let select = format!("job_id=\"{job}\",user=\"{user}\",account=\"{account}\"");
    for run in runs {
        let from = float(run.start).max(start);
        let to = if run.end == 0 {
            end
        } else {
            float(run.end).min(end)
        };
        if to <= from {
            continue;
        }
        // Only its minutes without a QoS: the others stand under their own.
        for ((user, gpu_type, labelled, ..), minutes) in asked.measure(&select, from, to)? {
            if labelled.is_empty() {
                let key = (
                    user,
                    gpu_type,
                    run.qos.clone(),
                    job.clone(),
                    account.clone(),
                );
                jobs.entry(key).or_default().add(minutes);
            }
        }
    }
    Ok(())
}
