//! The alerts that name the person who can act, and what each says of them.
//!
//! An alert about something one person runs says so in its rule file: the label `user_rule` names
//! the rule it is, `user` the person. This reads the alerts Prometheus holds firing, so what a
//! person is told and the alert are one judgement. A message goes only of what was done; what
//! still runs is the administrators', and shown to the person by `usage`.

mod item;

use std::cell::OnceCell;
use std::collections::{BTreeSet, HashMap};

use ct_prom::api::{At, Error, Prometheus, host_of, value};
use ct_site::Site;
use ct_site::rules::BARRED;
use ct_slurm::states::UNRUNNABLE_KO;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::number::{general, truncate};

pub use self::item::rule_of;
use crate::io_report::quoted;
use crate::rules::{self, NOTHING, Part, Row, State, Unread};

/// What was done about the thing an alert names, by its label of this name.
const OUTCOME: &str = "outcome";
/// Its label where a job was submitted before what places jobs last changed
/// ([`ct_slurm::placing::of_before`]).
const LEFT: &str = "left_by_change";
const RUNS: &str = "실행 중";
const WAITING: &str = "대기 중";
/// The outcome of a job a rule cancelled.
const CANCELLED: &str = "cancelled";
/// Containers of a person nobody's job started, that run past the grace period.
const CONTAINERS: &str =
    "sum by (host, user) (host_evidence_docker_unmanaged_stale{state=\"running\", user!=\"\"})";
/// A person's processes in no job, on a host that is for jobs alone.
const OUTSIDE: &str = "sum by (host, user) (host_evidence_outside_job_processes)";
/// The memory limit of each person's logins, and of everyone's together.
const LOGIN_MAX: &str = "host_evidence_user_memory_max_bytes";
const PEOPLE_MAX: &str = "host_evidence_people_memory_max_bytes";
/// The GPUs each job holds on each node, as the alert counts them.
const JOB_NODE_GPUS: &str =
    "count by (job_id, node) (host_device:slurm_gpu_allocated:max{user!=\"root\"})";
/// The counts a job may hold on a node, bit N for N GPUs; 0 where any is allowed.
const COUNTS_MASK: &str = "deepops_slurm_gpus_per_node_allowed_mask";
const CONNECTION_LIMIT: &str = "egress_policy_connection_user_limit";
const CONNECTION_BURST: &str = "egress_policy_connection_user_burst";

/// The rules an alert here can be of.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Container,
    Tunnel,
    GpuOutsideJob,
    ProcessOutsideJob,
    LoginLeftovers,
    LoginLoad,
    OutboundConnections,
    GpuPerNode,
    UnrunnableJob,
    LoginLimits,
}

impl Kind {
    pub const ALL: [Kind; 10] = [
        Kind::Container,
        Kind::Tunnel,
        Kind::GpuOutsideJob,
        Kind::ProcessOutsideJob,
        Kind::LoginLeftovers,
        Kind::LoginLoad,
        Kind::OutboundConnections,
        Kind::GpuPerNode,
        Kind::UnrunnableJob,
        Kind::LoginLimits,
    ];

    /// The rule's id.
    pub fn id(self) -> &'static str {
        match self {
            Kind::Container => "container-outside-slurm",
            Kind::Tunnel => "tunnel",
            Kind::GpuOutsideJob => "gpu-outside-job",
            Kind::ProcessOutsideJob => "process-outside-job",
            Kind::LoginLeftovers => "login-leftovers",
            Kind::LoginLoad => "login-load",
            Kind::OutboundConnections => "outbound-connections",
            Kind::GpuPerNode => "gpu-per-node",
            Kind::UnrunnableJob => "unrunnable-job",
            Kind::LoginLimits => "login-limits",
        }
    }

    pub fn of(id: &str) -> Option<Self> {
        Kind::ALL.into_iter().find(|kind| kind.id() == id)
    }

    /// Whether the rule forbids what its alert names; else it limits an amount.
    pub fn forbids(self) -> bool {
        matches!(
            self,
            Kind::Container | Kind::Tunnel | Kind::GpuOutsideJob | Kind::ProcessOutsideJob
        )
    }

    /// The rule's level as `usage` shows it: forbidden, or the limit with the figures the hosts
    /// publish.
    pub fn limit(
        self,
        prometheus: Option<&Prometheus>,
        language: Language,
    ) -> Result<String, Error> {
        let words = match self {
            Kind::LoginLeftovers => "로그인 노드 정리 기준",
            Kind::LoginLoad => "로그인 노드 부하 기준",
            Kind::LoginLimits => "로그인 노드 메모리 한도",
            Kind::UnrunnableJob => UNRUNNABLE_KO,
            Kind::GpuPerNode => return counts_level(prometheus, language),
            Kind::OutboundConnections => return connections_level(prometheus, language),
            _ => BARRED,
        };
        Ok(say(language, words).to_owned())
    }
}

/// A limit of new outbound connections to one address, and how many more pass at once.
#[derive(Debug, Clone, PartialEq)]
struct Connections {
    rate: f64,
    per: &'static str,
    burst: f64,
}

/// "초당" of "second".
fn per_words(per: &str) -> Option<&'static str> {
    Some(match per {
        "second" => "초당",
        "minute" => "분당",
        "hour" => "시간당",
        "day" => "하루",
        _ => return None,
    })
}

impl Connections {
    /// The burst only lets more through, so no text says it.
    fn words(&self, language: Language) -> String {
        say(language, "같은 주소로 {per} {rate:g}번")
            .replace("{per}", say(language, self.per))
            .replace("{rate:g}", &general(self.rate, 6))
    }
}

/// The figure of the host or the job that an alert's line states.
#[derive(Debug, Clone, Default, PartialEq)]
enum Figure {
    #[default]
    None,
    Count(f64),
    Connections(Connections),
    /// The memory limit reached: the person's own, else everyone's together.
    Memory {
        own: Option<f64>,
        everyone: Option<f64>,
    },
}

impl Figure {
    /// A count that says something: none is no figure.
    fn count(&self) -> Option<f64> {
        match self {
            Figure::Count(count) if *count != 0.0 => Some(*count),
            _ => None,
        }
    }
}

/// A firing alert that names a person.
#[derive(Debug, Clone, PartialEq)]
pub struct Item {
    pub kind: Kind,
    pub user: String,
    pub host: String,
    labels: Json,
    /// What was done about it ("ended", "refused", "cancelled"); "" while it runs.
    pub outcome: String,
    figure: Figure,
    /// For a job that was cancelled, the limit it was over.
    pub limit: Option<String>,
}

/// A figure by host and person, or by job and node.
type Figures = HashMap<(String, String), f64>;

fn figures(prometheus: &Prometheus, expression: &str, by: [&str; 2]) -> Result<Figures, Error> {
    let samples = prometheus.query(expression, At::Now)?;
    let named = |metric: &Json, label: &str| match label {
        "host" => host_of(metric).to_owned(),
        label => metric.get(label).text().to_owned(),
    };
    let each = samples.iter().filter_map(|sample| {
        let metric = sample.get("metric");
        Some(((named(metric, by[0]), named(metric, by[1])), value(sample)?))
    });
    Ok(each.collect())
}

fn connection_limits(prometheus: &Prometheus) -> Result<HashMap<String, Connections>, Error> {
    let burst = prometheus.query(CONNECTION_BURST, At::Now)?;
    let burst: HashMap<&str, f64> = burst
        .iter()
        .filter_map(|sample| Some((host_of(sample.get("metric")), value(sample)?)))
        .collect();
    let limits = prometheus.query(CONNECTION_LIMIT, At::Now)?;
    let each = limits.iter().filter_map(|sample| {
        let metric = sample.get("metric");
        let host = host_of(metric);
        let limit = Connections {
            rate: value(sample)?,
            per: per_words(metric.get("per").text())?,
            burst: *burst.get(host)?,
        };
        Some((host.to_owned(), limit))
    });
    Ok(each.collect())
}

/// The figures of one reading, each kind asked for once and only when an alert states it.
struct Asked<'p> {
    prometheus: &'p Prometheus,
    counts: HashMap<&'static str, Figures>,
    connections: Option<HashMap<String, Connections>>,
}

impl Asked<'_> {
    fn count(
        &mut self,
        expression: &'static str,
        by: [&str; 2],
        key: (&str, &str),
    ) -> Result<Option<f64>, Error> {
        if !self.counts.contains_key(expression) {
            let found = figures(self.prometheus, expression, by)?;
            self.counts.insert(expression, found);
        }
        let found = self.counts.get(expression);
        let key = (key.0.to_owned(), key.1.to_owned());
        Ok(found.and_then(|found| found.get(&key)).copied())
    }

    fn figure(&mut self, kind: Kind, metric: &Json, user: &str) -> Result<Figure, Error> {
        let host = host_of(metric);
        let by_person = ["host", "user"];
        let count = |found: Option<f64>| found.map_or(Figure::None, Figure::Count);
        Ok(match kind {
            Kind::Container => count(self.count(CONTAINERS, by_person, (host, user))?),
            Kind::ProcessOutsideJob if metric.get(OUTCOME).text().is_empty() => {
                count(self.count(OUTSIDE, by_person, (host, user))?)
            }
            Kind::GpuPerNode => {
                let at = (metric.get("job_id").text(), metric.get("node").text());
                count(self.count(JOB_NODE_GPUS, ["job_id", "node"], at)?)
            }
            Kind::LoginLimits => Figure::Memory {
                own: self.count(LOGIN_MAX, by_person, (host, user))?,
                everyone: self.count(PEOPLE_MAX, ["host", ""], (host, ""))?,
            },
            Kind::OutboundConnections => {
                if self.connections.is_none() {
                    self.connections = Some(connection_limits(self.prometheus)?);
                }
                let limit = self
                    .connections
                    .as_ref()
                    .and_then(|limits| limits.get(host));
                limit.cloned().map_or(Figure::None, Figure::Connections)
            }
            _ => Figure::None,
        })
    }
}

/// The firing alerts that name a person and a rule (`user`'s alone when given), by rule, host
/// and person. One of a rule nobody here knows is left out: a rule file newer than this.
pub fn collect(
    prometheus: &Prometheus,
    user: Option<&str>,
    site: &Site,
) -> Result<Vec<Item>, Error> {
    let user = user.filter(|user| !user.is_empty());
    let own = user.map_or_else(String::new, |user| format!(", user={}", quoted(user)));
    let expression = format!("ALERTS{{alertstate=\"firing\", user_rule!=\"\"{own}}}");
    let mut asked = Asked {
        prometheus,
        counts: HashMap::new(),
        connections: None,
    };
    let mut found = Vec::new();
    for sample in prometheus.query(&expression, At::Now)? {
        let metric = sample.get("metric");
        let named = metric.get("user").text();
        let state = metric.find("alertstate").map_or("firing", Json::text);
        let Some(kind) = Kind::of(metric.get("user_rule").text()) else {
            continue;
        };
        if state != "firing" || named.is_empty() || user.is_some_and(|user| user != named) {
            continue;
        }
        let figure = asked.figure(kind, metric, named)?;
        found.push(Item {
            kind,
            user: named.to_owned(),
            host: host_of(metric).to_owned(),
            labels: metric.clone(),
            outcome: metric.get(OUTCOME).text().to_owned(),
            figure,
            limit: None,
        });
    }
    found.sort_by_cached_key(|item| {
        let fact = item.fact(Language::Korean);
        let host = site.host_key(&item.host);
        (item.kind.id(), host, item.user.clone(), fact)
    });
    Ok(found)
}

/// The counts of GPUs a node's job may hold, where every limit names the same ones.
fn counts_level(prometheus: Option<&Prometheus>, language: Language) -> Result<String, Error> {
    let found = match prometheus {
        Some(prometheus) => prometheus.query(COUNTS_MASK, At::Now)?,
        None => Vec::new(),
    };
    let masks = found.iter().filter_map(value).map(truncate);
    let masks: BTreeSet<i64> = masks.filter(|mask| *mask != 0).collect();
    let mask = masks.first().copied().filter(|_| masks.len() == 1);
    let counts: Vec<String> = (1..63)
        .filter(|n| mask.is_some_and(|mask| mask >> n & 1 == 1))
        .map(|n| n.to_string())
        .collect();
    Ok(if counts.is_empty() {
        say(language, "노드당 GPU 수 제한").to_owned()
    } else {
        say(language, "노드당 GPU {counts}장").replace("{counts}", &counts.join(", "))
    })
}

/// The limit of new connections, where every host has the same.
fn connections_level(prometheus: Option<&Prometheus>, language: Language) -> Result<String, Error> {
    let limits = match prometheus {
        Some(prometheus) => connection_limits(prometheus)?,
        None => HashMap::new(),
    };
    let mut limits = limits.into_values();
    let first = limits
        .next()
        .filter(|first| limits.all(|limit| limit == *first));
    Ok(match first {
        Some(limit) => {
            say(language, "새 접속: {words}까지").replace("{words}", &limit.words(language))
        }
        None => say(language, "같은 주소로의 새 접속 빈도 제한").to_owned(),
    })
}

/// The alerts firing for one person, asked for once and only when a rule needs them: a list of
/// all rules has nine that do.
#[derive(Default)]
pub struct Firing(OnceCell<Result<Vec<Item>, Error>>);

impl Firing {
    fn of(&self, prometheus: &Prometheus, user: &str, site: &Site) -> Result<&[Item], Error> {
        let found = self.0.get_or_init(|| collect(prometheus, Some(user), site));
        found.as_deref().map_err(Clone::clone)
    }
}

/// A person under one of the rules an alert enforces by naming them: the alerts firing for them
/// now, a part for each host, read as the messages are.
pub fn measure(asked: &rules::Asked<'_>, kind: Kind, firing: &Firing) -> Result<Row, Unread> {
    let (language, rule) = (asked.language, kind.id());
    let run = asked
        .part("person_alerts")
        .map(Json::items)
        .unwrap_or_default();
    if !run.iter().any(|id| id.text() == rule) {
        return Ok(Row::off(language, rule));
    }
    let Some(prometheus) = asked.prometheus else {
        let why = Unread::NoPrometheus.why();
        return Ok(Row::unknown(language, rule, why));
    };
    let limit = kind.limit(Some(prometheus), language)?;
    let mine = firing.of(prometheus, asked.user, asked.site)?.iter();
    let mine: Vec<&Item> = mine.filter(|item| item.kind == kind).collect();
    if mine.is_empty() {
        let none = say(language, NOTHING);
        return Ok(Row::new(language, rule, none, limit, State::Ok));
    }
    let part = |item: &&Item| {
        let state = if item.outcome.is_empty() {
            State::Warn
        } else {
            State::Act
        };
        let part = Part::new(&item.host, item.fact(language), &limit, state);
        part.when(item.follows(language))
    };
    Ok(Row::places(language, rule, mine.iter().map(part).collect()))
}
