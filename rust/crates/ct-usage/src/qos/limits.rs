//! Every limit a person's running jobs are held to, with what those jobs hold of it now.

use std::collections::BTreeMap;

use ct_queue::quota::{ANY, Teams, type_label};
use ct_site::Site;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::Once;
use ct_slurm::sizes::memory_mib;
use ct_slurm::states::JobState;
use ct_slurm::tres::Tres as Held;
use ct_slurm::{Error, Kind, Reply};
use ct_text::Json;
use ct_text::json::{Map, object};
use indexmap::IndexMap;

use super::model::{Asks, Model, Replies, Tres};

/// What a limit counts, as a message says it; a GPU type and any other TRES go by their own
/// names.
pub const JOBS: &str = "실행 잡";
const GPU_JOBS: &str = "실행 GPU 잡";
pub const MEMORY: &str = "메모리";
const GPUS: &str = "GPU";
pub(super) const LICENSE: &str = "license/";

/// One limit on what a person's jobs hold at once.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Limit {
    /// The `QoS`, the partitions or the account that sets it.
    pub place: String,
    pub what: String,
    /// Memory in MiB, anything else counted.
    pub used: i64,
    /// For a quota all jobs of a `QoS` or of a team on it share, what they hold; None for a
    /// person's own.
    pub everyone: Option<i64>,
    pub limit: i64,
    /// The team whose quota it is, "" for any other limit.
    pub team: String,
}

fn what(tres: &str) -> String {
    match tres {
        "cpu" => "CPU".to_owned(),
        "mem" => MEMORY.to_owned(),
        "node" => "노드".to_owned(),
        "gres/gpu" => GPUS.to_owned(),
        _ => tres
            .strip_prefix("gres/gpu:")
            .map_or_else(|| tres.to_owned(), type_label),
    }
}

/// The name of a GPU column of a quota.
fn column(kind: &str) -> String {
    if kind == ANY {
        GPUS.to_owned()
    } else {
        type_label(kind)
    }
}

/// The limits by kind (cpu, GPUs, memory), GPU types in the one order every table has.
pub(super) fn in_order<'t>(tres: &'t Tres, order: &SiteOrder) -> Vec<(&'t str, &'t Json)> {
    let mut items: Vec<(&str, &Json)> = tres.iter().map(|(key, n)| (key.as_str(), n)).collect();
    items.sort_by_cached_key(|&(key, _)| {
        let (kind, name) = key.split_once(':').unwrap_or((key, ""));
        let named = key.contains(':').then(|| order.gpu_type(name));
        (kind.to_owned(), named, key.to_owned())
    });
    items
}

/// What a job holds of a TRES, in the unit a limit counts it in.
pub(super) fn held(job: &Json, tres: &str) -> i64 {
    let own = Held::parse(job.get("tres_alloc_str").text());
    if tres == "mem" {
        memory_mib(own.get(tres))
    } else {
        own.count(tres)
    }
}

/// The licenses the submit policy puts one of on each GPU job of a `QoS` (the rules' `qos_licenses`),
/// a limit on which counts the jobs of all its `QoS` together, those of NAMES.
pub(super) fn counted_together(rules: &Map, names: &[&str]) -> IndexMap<String, Vec<String>> {
    let mut found: IndexMap<String, Vec<String>> = IndexMap::new();
    let listed = rules.get("qos_licenses").and_then(Json::as_map);
    for (qos, license) in listed.into_iter().flatten() {
        let together = found
            .entry(format!("{LICENSE}{}", license.text()))
            .or_default();
        if names.contains(&qos) {
            together.push(qos.to_owned());
        }
    }
    found
}

/// One limit on how many jobs of several `QoS` a person may run at once.
#[derive(Debug, Clone)]
pub(super) struct Counted {
    pub(super) key: String,
    pub(super) qos: Vec<String>,
    pub(super) limit: i64,
}

impl Counted {
    /// The least of LIMITS, each place's per person, on every license that counts jobs TOGETHER.
    pub(super) fn least(
        together: &IndexMap<String, Vec<String>>,
        limits: impl Iterator<Item = Tres>,
        order: &SiteOrder,
    ) -> Vec<Self> {
        let mut least: BTreeMap<&str, i64> = BTreeMap::new();
        for own in limits {
            for key in together.keys() {
                if let Some(limit) = own.get(key).and_then(Json::as_int) {
                    let known = least.entry(key).or_insert(limit);
                    *known = limit.min(*known);
                }
            }
        }
        let counts = |(key, limit): (&str, i64)| {
            let mut qos = together.get(key)?.clone();
            qos.sort_by_cached_key(|name| order.qos(name));
            (!qos.is_empty()).then(|| Counted {
                key: key.to_owned(),
                qos,
                limit,
            })
        };
        least.into_iter().filter_map(counts).collect()
    }

    pub(super) fn to_json(&self) -> Json {
        object([
            ("key", self.key.as_str().into()),
            ("qos", self.qos.clone().into()),
            ("limit", self.limit.into()),
        ])
    }
}

/// The limits as they are found: of each place, against the jobs that count toward it.
struct Found {
    limits: Vec<Limit>,
    /// The `QoS` whose jobs the submit filter puts each license on: a count of those jobs.
    licensed: IndexMap<String, Vec<String>>,
    order: SiteOrder,
    cpu_key: Option<String>,
}

impl Found {
    fn add(&mut self, place: &str, what: &str, used: i64, limit: i64) {
        self.limits.push(Limit {
            place: place.to_owned(),
            what: what.to_owned(),
            used,
            everyone: None,
            limit,
            team: String::new(),
        });
    }

    fn tres(&mut self, place: &str, limits: &Tres, jobs: &[&Json]) {
        for (key, limit) in in_order(limits, &self.order) {
            let Some(limit) = limit.as_int() else {
                continue;
            };
            let used = jobs.iter().map(|job| held(job, key)).sum();
            if self.cpu_key.as_deref() == Some(key) {
                self.add(place, &what("cpu"), used, limit);
            } else if !key.starts_with(LICENSE) {
                self.add(place, &what(key), used, limit);
            } else if let Some(group) = self.licensed.get(key).filter(|group| !group.is_empty()) {
                self.add(&format!("QoS {}", group.join(", ")), GPU_JOBS, used, limit);
            }
        }
    }
}

/// Every limit the person's running jobs are held to: their team's quota of GPUs, each `QoS`'s
/// per person and its shared GPU quota, those of the partitions' own `QoS`, and each account's cap on running jobs.
pub fn person_limits(
    who: &str,
    jobs: &Reply,
    slurm: &Once<'_>,
    rules: &Map,
    site: &Site,
) -> Result<Vec<Limit>, Error> {
    let (qos, associations) = (slurm.load(Kind::Qos)?, slurm.load(Kind::Associations)?);
    let partitions = slurm.load(Kind::Partitions)?;
    let replies = Replies {
        qos: &qos,
        associations: &associations,
        jobs: Some(jobs),
        partitions: Some(&partitions),
        nodes: None,
    };
    let asks = Asks {
        who,
        mine_only: true,
        show_all: false,
        rules,
        site,
    };
    let model = Model::build(&replies, &asks);
    let teams = Teams::of(Some(&associations), Some(&qos), None, &model.order);
    Ok(limits(&model, &teams, who, jobs, rules))
}

fn limits(model: &Model, teams: &Teams, who: &str, jobs: &Reply, rules: &Map) -> Vec<Limit> {
    let holds = |job: &&Json| {
        job.get("user_name").text() == who && JobState::of(job.get("job_state")).holds()
    };
    let mine: Vec<&Json> = jobs.records().iter().filter(holds).collect();
    let names: Vec<&str> = model.rows.iter().map(|row| row.name.as_str()).collect();
    let mut found = Found {
        limits: Vec::new(),
        licensed: counted_together(rules, &names),
        order: model.order.clone(),
        cpu_key: model.cpu_key.clone(),
    };
    let count = |n: usize| i64::try_from(n).unwrap_or(i64::MAX);
    let part = teams.held(mine.iter().copied());
    for row in &model.teams.rows {
        for (kind, quota) in &row.quotas {
            // None of a type at all is no limit to be near.
            let Some(limit) = quota.limit.filter(|&limit| limit != 0) else {
                continue;
            };
            let key = ((row.team.clone(), row.qos.clone()), kind.clone());
            found.limits.push(Limit {
                place: format!("Team {} {}", row.team, row.qos),
                what: column(kind),
                used: part.get(&key).copied().unwrap_or(0),
                everyone: quota.used,
                limit,
                team: row.team.clone(),
            });
        }
    }
    for row in &model.rows {
        let place = format!("QoS {}", row.name);
        let jobs = mine.iter().copied();
        let jobs: Vec<&Json> = jobs
            .filter(|job| job.get("qos").text() == row.name)
            .collect();
        found.tres(&place, &row.per_user, &jobs);
        if let Some(limit) = row.running_jobs {
            found.add(&place, JOBS, count(jobs.len()), limit);
        }
        for (kind, quota) in &row.gpu {
            let Some(limit) = quota.limit.filter(|&limit| limit != 0) else {
                continue;
            };
            let key = if kind == ANY {
                "gres/gpu".to_owned()
            } else {
                format!("gres/gpu:{kind}")
            };
            found.limits.push(Limit {
                place: place.clone(),
                what: column(kind),
                used: jobs.iter().map(|job| held(job, &key)).sum(),
                everyone: quota.used,
                limit,
                team: String::new(),
            });
        }
    }
    for own in model.partition_qos.values() {
        let within = |job: &&Json| {
            own.partitions
                .iter()
                .any(|name| name == job.get("partition").text())
        };
        let jobs: Vec<&Json> = mine.iter().copied().filter(within).collect();
        found.tres(&own.partitions.join(", "), &own.per_user, &jobs);
    }
    for account in &model.accounts {
        if let Some(limit) = account.running_limit {
            found.add(&account.name, JOBS, account.running.unwrap_or(0), limit);
        }
    }
    found.limits
}
