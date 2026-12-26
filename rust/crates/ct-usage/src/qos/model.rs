//! What each `QoS` is to a person: the one model of the table and of --json.

use std::collections::{BTreeMap, BTreeSet};

use ct_queue::quota::{GpusUsed, Quota, gpu_limits, gpu_used};
use ct_site::facts::place;
use ct_site::rules::Order;
use ct_slurm::Reply;
use ct_slurm::order::gpu_place;
use ct_slurm::read::num;
use ct_slurm::tres::listed;
use ct_text::Json;
use ct_text::json::{Map, object};
use indexmap::{IndexMap, IndexSet};

/// What Slurm says; None for a read that was not made or gave nothing.
pub(super) struct Replies<'a> {
    pub(super) qos: &'a Reply,
    pub(super) associations: &'a Reply,
    /// None: how much of a quota is in use is unknown.
    pub(super) jobs: Option<&'a Reply>,
    pub(super) partitions: Option<&'a Reply>,
    pub(super) nodes: Option<&'a Reply>,
}

/// Whose `QoS`, and which of them.
pub(super) struct Asks<'a> {
    pub(super) who: &'a str,
    /// Only those the person may submit against.
    pub(super) mine_only: bool,
    /// Those nobody holds too.
    pub(super) show_all: bool,
    pub(super) order: &'a Order,
}

/// Limits by TRES, as Slurm lists them.
pub(super) type Tres = IndexMap<String, Json>;

/// A person's caps on jobs in one account their jobs are charged to.
pub(super) struct Account {
    pub(super) name: String,
    /// `MaxJobs`.
    pub(super) running_limit: Option<i64>,
    /// `MaxSubmitJobs`.
    pub(super) submit_limit: Option<i64>,
    /// None where the jobs were not read.
    pub(super) running: Option<i64>,
}

/// One `QoS` as the table shows it.
pub(super) struct Row {
    pub(super) name: String,
    /// "" for none, or one that says no more than the name.
    description: String,
    /// Those that take it; None where the partitions were not read.
    pub(super) partitions: Option<Vec<String>>,
    /// The most threads a core has where it runs: what a count of CPUs is in cores there.
    pub(super) threads: i64,
    over_partition_time: bool,
    pub(super) priority: i64,
    pub(super) preempts: Vec<String>,
    pub(super) preempted_by: Vec<String>,
    pub(super) mine: bool,
    /// Every GPU column some `QoS` limits, this one or not.
    pub(super) gpu: Vec<(String, Quota)>,
    max_wall_seconds: Option<i64>,
    /// The longest --time a job on it may ask.
    pub(super) max_time_seconds: Option<i64>,
    pub(super) exempt_seconds: Option<i64>,
    pub(super) grace_seconds: Option<i64>,
    pub(super) per_user: Tres,
    pub(super) running_jobs: Option<i64>,
    pub(super) submitted_jobs: Option<i64>,
}

/// A partition's own `QoS`: every job there is held to it, and none is submitted against it.
pub(super) struct Own {
    pub(super) partitions: Vec<String>,
    pub(super) per_user: Tres,
}

pub(super) struct Model {
    pub(super) user: String,
    pub(super) accounts: Vec<Account>,
    default_qos: IndexMap<String, String>,
    pub(super) gpu_types: Vec<String>,
    usage: bool,
    pub(super) hidden: i64,
    pub(super) rows: Vec<Row>,
    /// Whether some partition takes only some `QoS`.
    pub(super) partitions_shown: bool,
    pub(super) partition_qos: IndexMap<String, Own>,
    /// Why the use is unknown where it was asked for.
    pub(super) usage_error: Option<String>,
}

/// The partitions as far as they tell `QoS` apart; a hidden one counts only when all are shown.
#[derive(Default)]
struct Partitions {
    /// The partitions that take a `QoS`; one that takes every one stands under "*".
    allowed: IndexMap<String, Vec<String>>,
    /// Those a `QoS` is the own one of.
    assigned: IndexMap<String, Vec<String>>,
    /// The `MaxTime` of each in minutes, in Slurm's order.
    longest: IndexMap<String, Option<i64>>,
}

const EVERY: &str = "*";

fn text(value: &Json) -> String {
    value.text().to_owned()
}

fn names(value: &Json) -> impl Iterator<Item = &str> {
    value.items().iter().map(Json::text)
}

impl Partitions {
    fn of(reply: Option<&Reply>, show_all: bool) -> Self {
        let mut found = Partitions::default();
        for partition in reply.map(Reply::records).unwrap_or_default() {
            if names(partition.get("flags")).any(|flag| flag == "HIDDEN") && !show_all {
                continue;
            }
            let name = text(partition.get("name"));
            let taken = partition.dig(&["qos", "allowed"]).text().split(',');
            let mut taken: Vec<&str> = taken.filter(|qos| !qos.is_empty()).collect();
            if taken.is_empty() {
                taken.push(EVERY);
            }
            for qos in taken {
                found
                    .allowed
                    .entry(qos.to_owned())
                    .or_default()
                    .push(name.clone());
            }
            let own = partition.dig(&["qos", "assigned"]).text();
            if !own.is_empty() {
                found
                    .assigned
                    .entry(own.to_owned())
                    .or_default()
                    .push(name.clone());
            }
            let longest = num(partition.dig(&["maximums", "time"]));
            found.longest.insert(name, longest);
        }
        found
    }

    /// Those that take a `QoS`, in Slurm's order.
    fn taking(&self, qos: &str) -> Vec<String> {
        let listed = |key: &str| self.allowed.get(key).into_iter().flatten();
        let taking: BTreeSet<&String> = listed(qos).chain(listed(EVERY)).collect();
        let all = self.longest.keys();
        all.filter(|name| taking.contains(name)).cloned().collect()
    }

    /// Whether some partition takes only some `QoS`.
    fn restrict(&self) -> bool {
        !self.allowed.contains_key(EVERY) || self.allowed.len() > 1
    }

    /// The longest --time of a job whose `QoS` allows so many minutes: its partitions' own where
    /// that is shorter.
    fn time(&self, partitions: &[String], wall: Option<i64>) -> Option<i64> {
        let limits = || partitions.iter().filter_map(|name| self.longest.get(name));
        if limits().any(Option::is_none) {
            return wall;
        }
        let Some(longest) = limits().flatten().copied().filter(|&time| time != 0).max() else {
            return wall;
        };
        Some(match wall {
            Some(wall) if wall != 0 => wall.min(longest),
            _ => longest,
        })
    }
}

/// The most threads a core has on the nodes of each partition.
fn threads(nodes: Option<&Reply>) -> BTreeMap<&str, i64> {
    let mut found = BTreeMap::new();
    for node in nodes.map(Reply::records).unwrap_or_default() {
        let own = num(node.get("threads")).unwrap_or(0).max(1);
        for partition in names(node.get("partitions")) {
            let most = found.entry(partition).or_insert(1);
            *most = own.max(*most);
        }
    }
    found
}

/// The caps on a person's jobs in each account they submit as that has one: their own
/// association's, else the nearest account's above it, as Slurm applies them.
fn accounts(replies: &Replies, who: &str, order: &Order) -> Vec<Account> {
    let records = replies.associations.records();
    let of_accounts = records.iter().filter(|record| !record.get("user").truthy());
    let of_accounts: BTreeMap<&str, &Json> = of_accounts
        .map(|record| (record.get("account").text(), record))
        .collect();
    let cap = |own: &Json, key: &str| {
        let mut value = num(own.dig(&["max", "jobs", key]));
        let mut above = own.get("account").text();
        let mut seen = BTreeSet::new();
        while value.is_none()
            && seen.insert(above)
            && let Some(account) = of_accounts.get(above)
        {
            value = num(account.dig(&["max", "jobs", key]));
            above = account.get("parent_account").text();
        }
        value
    };
    let running = |account: &str| {
        let jobs = replies.jobs?.records().iter();
        let runs = jobs.filter(|job| {
            job.get("user_name").text() == who
                && job.get("account").text() == account
                && names(job.get("job_state")).any(|state| state == "RUNNING")
        });
        i64::try_from(runs.count()).ok()
    };
    let own = records.iter().filter(|record| {
        record.get("user").text() == who
            && !record.get("partition").truthy()
            && order.is_job_account(record.get("account").text())
    });
    let mut found: Vec<Account> = own
        .filter_map(|record| {
            let (running_limit, submit_limit) = (cap(record, "active"), cap(record, "total"));
            let name = text(record.get("account"));
            (running_limit.is_some() || submit_limit.is_some()).then(|| Account {
                running: running(&name),
                name,
                running_limit,
                submit_limit,
            })
        })
        .collect();
    found.sort_by_cached_key(|account| place(&account.name, &order.accounts));
    found
}

/// Which `QoS` the associations grant.
#[derive(Default)]
struct Granted {
    /// To the person.
    mine: BTreeSet<String>,
    /// To anybody but root.
    anyone: BTreeSet<String>,
    /// The person's default in each account.
    defaults: IndexMap<String, String>,
}

impl Granted {
    fn of(associations: &Reply, who: &str) -> Self {
        let mut found = Granted::default();
        for record in associations.records() {
            let user = record.get("user").text();
            let granted = || names(record.get("qos")).map(str::to_owned);
            if user == who {
                found.mine.extend(granted());
                let default = record.dig(&["default", "qos"]).text();
                if !default.is_empty() && !record.get("partition").truthy() {
                    let account = text(record.get("account"));
                    found.defaults.insert(account, default.to_owned());
                }
            }
            if !user.is_empty() && user != "root" {
                found.anyone.extend(granted());
            }
        }
        found
    }
}

/// The `QoS` in the site's one order, those it does not name after them as Slurm lists them.
fn ordered<'a>(qos: &'a Reply, order: &[String]) -> Vec<&'a Json> {
    let mut found: Vec<&Json> = qos.records().iter().collect();
    found.sort_by_key(|qos| {
        let name = qos.get("name").text();
        order
            .iter()
            .position(|own| own == name)
            .unwrap_or(order.len())
    });
    found
}

/// What stands around a `QoS` that its row tells of.
struct Beside<'a> {
    partitions: Partitions,
    threads: BTreeMap<&'a str, i64>,
    /// The place of each `QoS` in the table.
    rank: IndexMap<&'a str, usize>,
    preempted_by: IndexMap<&'a str, Vec<&'a str>>,
    /// None where the jobs were not read.
    used: Option<GpusUsed>,
}

impl Beside<'_> {
    fn ranked<'b>(&self, names: impl Iterator<Item = &'b str>) -> Vec<String> {
        let mut names: Vec<&str> = names.collect();
        let rank = |name: &str| self.rank.get(name).copied().unwrap_or(self.rank.len());
        names.sort_by_key(|&name| (rank(name), name));
        names.into_iter().map(str::to_owned).collect()
    }

    fn row(&self, qos: &Json, mine: bool, types: &[String]) -> Row {
        let name = qos.get("name").text();
        let limits = qos.get("limits");
        let quotas = gpu_limits(qos);
        let quota = |kind: &String| {
            let used = self.used.as_ref().map(|used| {
                let key = (name.to_owned(), kind.clone());
                used.get(&key).copied().unwrap_or(0)
            });
            let limit = quotas.get(kind).copied();
            (kind.clone(), Quota { used, limit })
        };
        let wall = num(limits.dig(&["max", "wall_clock", "per", "job"]));
        let partitions = self.partitions.taking(name);
        let over =
            names(qos.get("flags")).any(|flag| flag.to_uppercase() == "PARTITION_TIME_LIMIT");
        let longest = if over {
            wall
        } else {
            self.partitions.time(&partitions, wall)
        };
        let set = |value: &Json| num(value).filter(|&seconds| seconds != 0);
        let seconds = |minutes: Option<i64>| minutes.filter(|&n| n != 0).map(|n| n * 60);
        let threads = partitions
            .iter()
            .filter_map(|name| self.threads.get(name.as_str()));
        let description = qos.get("description").text();
        let above = self.preempted_by.get(name).into_iter().flatten().copied();
        Row {
            name: name.to_owned(),
            description: if description == name { "" } else { description }.to_owned(),
            threads: threads.copied().max().unwrap_or(1),
            partitions: Some(partitions),
            over_partition_time: over,
            priority: num(qos.get("priority")).unwrap_or(0),
            preempts: self.ranked(names(qos.dig(&["preempt", "list"]))),
            preempted_by: self.ranked(above),
            mine,
            gpu: types.iter().map(quota).collect(),
            max_wall_seconds: seconds(wall),
            max_time_seconds: seconds(longest),
            exempt_seconds: set(qos.dig(&["preempt", "exempt_time"])),
            grace_seconds: set(limits.get("grace_time")),
            per_user: listed(limits.dig(&["max", "tres", "per", "user"])),
            running_jobs: num(limits.dig(&["max", "jobs", "active_jobs", "per", "user"])),
            submitted_jobs: num(limits.dig(&["max", "jobs", "per", "user"])),
        }
    }
}

impl Model {
    pub(super) fn build(replies: &Replies, asks: &Asks) -> Self {
        let granted = Granted::of(replies.associations, asks.who);
        // With nothing read of them, a filter by them would hide every one.
        let show_all = asks.show_all || granted.anyone.is_empty();
        let list = ordered(replies.qos, &asks.order.qos);
        let mut preempted_by: IndexMap<&str, Vec<&str>> = IndexMap::new();
        for qos in &list {
            for victim in names(qos.dig(&["preempt", "list"])) {
                let above = preempted_by.entry(victim).or_default();
                above.push(qos.get("name").text());
            }
        }
        let types: IndexSet<String> = list
            .iter()
            .flat_map(|qos| gpu_limits(qos).into_keys())
            .collect();
        let mut types: Vec<String> = types.into_iter().collect();
        types.sort_by_cached_key(|kind| gpu_place(kind));
        let numbered = list.iter().enumerate();
        let beside = Beside {
            partitions: Partitions::of(replies.partitions, show_all),
            threads: threads(replies.nodes),
            rank: numbered
                .map(|(i, qos)| (qos.get("name").text(), i))
                .collect(),
            preempted_by,
            used: replies.jobs.map(gpu_used),
        };
        let mut partition_qos = IndexMap::new();
        let (mut rows, mut hidden) = (Vec::new(), 0);
        for qos in &list {
            let name = qos.get("name").text();
            let mine = granted.mine.contains(name);
            if let Some(partitions) = beside.partitions.assigned.get(name).filter(|_| !mine) {
                let per_user = listed(qos.dig(&["limits", "max", "tres", "per", "user"]));
                let own = Own {
                    partitions: partitions.clone(),
                    per_user,
                };
                partition_qos.insert(name.to_owned(), own);
            } else if asks.mine_only && !mine {
            } else if !show_all && !granted.anyone.contains(name) {
                hidden += 1;
            } else {
                let row = beside.row(qos, mine, &types);
                let read = replies.partitions.is_some();
                rows.push(Row {
                    partitions: row.partitions.filter(|_| read),
                    ..row
                });
            }
        }
        Model {
            user: asks.who.to_owned(),
            accounts: accounts(replies, asks.who, asks.order),
            default_qos: granted.defaults,
            gpu_types: types,
            usage: replies.jobs.is_some(),
            hidden,
            rows,
            partitions_shown: replies.partitions.is_some() && beside.partitions.restrict(),
            partition_qos,
            usage_error: None,
        }
    }

    pub(super) fn to_json(&self) -> Json {
        let defaults = self.default_qos.iter();
        let own = self.partition_qos.iter();
        object([
            ("user", self.user.as_str().into()),
            (
                "accounts",
                Json::List(self.accounts.iter().map(Account::to_json).collect()),
            ),
            (
                "default_qos",
                Json::Map(
                    defaults
                        .map(|(account, qos)| (account.as_str(), qos.as_str().into()))
                        .collect(),
                ),
            ),
            ("gpu_types", self.gpu_types.clone().into()),
            ("usage", self.usage.into()),
            ("hidden", self.hidden.into()),
            (
                "qos",
                Json::List(self.rows.iter().map(Row::to_json).collect()),
            ),
            ("partitions_shown", self.partitions_shown.into()),
            (
                "partition_qos",
                Json::Map(
                    own.map(|(name, own)| (name.as_str(), own.to_json()))
                        .collect(),
                ),
            ),
            (
                "usage_error",
                self.usage_error.as_deref().unwrap_or_default().into(),
            ),
        ])
    }
}

fn tres_json(tres: &Tres) -> Json {
    let pairs = tres
        .iter()
        .map(|(key, count)| (key.as_str(), count.clone()));
    Json::Map(pairs.collect::<Map>())
}

impl Account {
    fn to_json(&self) -> Json {
        object([
            ("account", self.name.as_str().into()),
            ("running_limit", self.running_limit.into()),
            ("submit_limit", self.submit_limit.into()),
            ("running", self.running.into()),
        ])
    }
}

impl Own {
    fn to_json(&self) -> Json {
        object([
            ("partitions", self.partitions.clone().into()),
            ("per_user", tres_json(&self.per_user)),
        ])
    }
}

impl Row {
    fn to_json(&self) -> Json {
        let quota = |(kind, quota): &(String, Quota)| {
            let quota = object([("used", quota.used.into()), ("limit", quota.limit.into())]);
            (kind.as_str().to_owned(), quota)
        };
        object([
            ("name", self.name.as_str().into()),
            ("description", self.description.as_str().into()),
            ("partitions", self.partitions.clone().into()),
            ("threads", self.threads.into()),
            ("over_partition_time", self.over_partition_time.into()),
            ("priority", self.priority.into()),
            ("preempts", self.preempts.clone().into()),
            ("preempted_by", self.preempted_by.clone().into()),
            ("mine", self.mine.into()),
            ("gpu", Json::Map(self.gpu.iter().map(quota).collect())),
            ("max_wall_seconds", self.max_wall_seconds.into()),
            ("max_time_seconds", self.max_time_seconds.into()),
            ("exempt_seconds", self.exempt_seconds.into()),
            ("grace_seconds", self.grace_seconds.into()),
            (
                "per_user",
                object([
                    ("tres", tres_json(&self.per_user)),
                    ("running_jobs", self.running_jobs.into()),
                    ("submitted_jobs", self.submitted_jobs.into()),
                ]),
            ),
        ])
    }
}
