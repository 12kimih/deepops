//! The alerts that name the person who can act, and what each says of them.
//!
//! An alert about something one person runs says so in its rule file: the label `user_rule` names
//! the rule it is, `user` the person. This reads the alerts Prometheus holds firing, so what a
//! person is told and the alert are one judgement. A message goes only of what was done; what
//! still runs is the administrators', and shown to the person by `usage`.

use std::cell::OnceCell;
use std::collections::{BTreeSet, HashMap};

use ct_notify::slack::text::escape_code;
use ct_prom::api::{At, Error, Prometheus, host_of, value};
use ct_site::enforcement::REPORT_ONLY;
use ct_site::rules::{BARRED, MUST_STOP, RULE};
use ct_slurm::states::UNRUNNABLE_KO;
use ct_term::measure::size;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::json::object;
use ct_text::number::{general, truncate};

use crate::io_report::quoted;
use crate::rules::{self, NOTHING, Part, Row, State, Unread};

/// What was done about the thing an alert names, by its label of this name.
const OUTCOME: &str = "outcome";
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
const JOB_NODE_GPUS: &str = "count by (job_id, node) (slurm_gpu_allocated{user!=\"root\"})";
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
pub fn collect(prometheus: &Prometheus, user: Option<&str>) -> Result<Vec<Item>, Error> {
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
        (item.kind.id(), item.host.clone(), item.user.clone(), fact)
    });
    Ok(found)
}

impl Item {
    /// A label between backticks: a process's name is whatever its program called itself.
    fn code(&self, label: &str) -> String {
        format!("`{}`", escape_code(self.labels.get(label).text()))
    }

    /// What came of the thing: what was done about it, or that it runs.
    fn state(&self, language: Language) -> &'static str {
        let words = match self.outcome.as_str() {
            "ended" => "자동 종료",
            "refused" => "차단",
            CANCELLED => "자동 취소",
            _ => RUNS,
        };
        say(language, words)
    }

    /// What the alert says of the person, without the host.
    pub fn fact(&self, language: Language) -> String {
        let state = self.state(language);
        let fill = |message: &str| say(language, message).replace("{state}", state);
        match self.kind {
            Kind::Container => self.container(language),
            Kind::Tunnel if self.outcome == "refused" => fill("터널 서비스 접속 {state}"),
            Kind::Tunnel => {
                fill("터널 프로그램 {name} {state}").replace("{name}", &self.code("process"))
            }
            Kind::GpuOutsideJob => fill("Slurm 잡 밖 GPU 프로세스 {name} {state} ({device})")
                .replace("{name}", &self.code("process"))
                .replace("{device}", &self.code("device")),
            Kind::ProcessOutsideJob if !self.outcome.is_empty() => {
                fill("Slurm 잡 밖 프로세스 {name} {state}").replace("{name}", &self.code("process"))
            }
            Kind::ProcessOutsideJob => match self.figure.count() {
                Some(n) => {
                    fill("Slurm 잡 밖 프로세스 {n:g}개 {state}").replace("{n:g}", &general(n, 6))
                }
                None => fill("Slurm 잡 밖 프로세스 {state}"),
            },
            Kind::LoginLeftovers => self.of_login(leftover_kind(self.about()), language),
            Kind::LoginLoad => self.of_login(load_kind(self.about()), language),
            Kind::OutboundConnections => match &self.figure {
                Figure::Connections(limit) => say(language, "외부 새 접속 거부 중 ({words} 초과)")
                    .replace("{words}", &limit.words(language)),
                _ => say(language, "외부 새 접속 빈도 초과, 새 접속 거부 중").to_owned(),
            },
            Kind::GpuPerNode => self.gpus(language),
            Kind::UnrunnableJob => {
                let state = if self.outcome.is_empty() {
                    say(language, WAITING)
                } else {
                    state
                };
                format!("{} {state}", self.job(language))
            }
            Kind::LoginLimits => fill("{limit} 도달로 로그인 프로세스 {state}")
                .replace("{limit}", &self.memory(language)),
        }
    }

    fn about(&self) -> &str {
        self.labels.get("kind").text()
    }

    fn container(&self, language: Language) -> String {
        if self.outcome == "ended" {
            return say(language, "Slurm 잡 밖 Docker 컨테이너 {name} 자동 삭제")
                .replace("{name}", &self.code("process"));
        }
        let runs = say(language, RUNS);
        match self.figure.count() {
            Some(n) => say(language, "Slurm 잡 밖 Docker 컨테이너 {n:g}개 {state}")
                .replace("{n:g}", &general(n, 6)),
            None => say(language, "Slurm 잡 밖 Docker 컨테이너 {state}").to_owned(),
        }
        .replace("{state}", runs)
    }

    /// What a rule of the login nodes says of one program.
    fn of_login(&self, kind: &str, language: Language) -> String {
        let reported = self.outcome.is_empty() && self.labels.get("mode").text() == "report";
        let (message, state) = if reported {
            ("{kind} {name}: {state}", say(language, REPORT_ONLY))
        } else {
            ("{kind} {name} {state}", self.state(language))
        };
        say(language, message)
            .replace("{state}", state)
            .replace("{kind}", say(language, kind))
            .replace("{name}", &self.code("process"))
    }

    fn job(&self, language: Language) -> String {
        say(language, "잡 {id}").replace("{id}", &self.code("job_id"))
    }

    fn gpus(&self, language: Language) -> String {
        let held = match self.figure.count() {
            Some(n) => say(language, "GPU {n:g}장 할당").replace("{n:g}", &general(n, 6)),
            None => say(language, "GPU 할당").to_owned(),
        };
        let job = self.job(language);
        if self.outcome.is_empty() {
            format!("{job} {held}")
        } else {
            format!("{job} {}: {held}", self.state(language))
        }
    }

    fn memory(&self, language: Language) -> String {
        let (own, everyone) = match self.figure {
            Figure::Memory { own, everyone } => (own, everyone),
            _ => (None, None),
        };
        let (message, limit) = match (own.unwrap_or(0.0), everyone.unwrap_or(0.0)) {
            (0.0, 0.0) => ("메모리 한도", 0.0),
            (0.0, everyone) => ("전체 사용자 메모리 한도 {size}", everyone),
            (own, _) => ("메모리 한도 {size}", own),
        };
        say(language, message).replace("{size}", &size(limit))
    }

    /// Whether the person is sent a message: only of what was done, or of new connections
    /// refused while the alert fires; never of a job Slurm judged never to run, which took
    /// nothing from anyone.
    pub fn is_told(&self) -> bool {
        match self.kind {
            Kind::UnrunnableJob => false,
            Kind::OutboundConnections => true,
            _ => !self.outcome.is_empty(),
        }
    }

    /// The job an alert names, "" for one of something else.
    pub fn job_id(&self) -> &str {
        self.labels.get("job_id").text()
    }

    /// The item of a job Slurm judged never to run.
    pub fn unrunnable(user: &str, host: &str, job: &str) -> Self {
        Item {
            kind: Kind::UnrunnableJob,
            user: user.to_owned(),
            host: host.to_owned(),
            labels: object([("job_id", job.into())]),
            outcome: String::new(),
            figure: Figure::None,
            limit: None,
        }
    }

    /// The item once its job was cancelled, with the limit it was over where that is known.
    #[must_use]
    pub fn cancelled(self, limit: Option<String>) -> Self {
        Item {
            outcome: CANCELLED.to_owned(),
            limit,
            ..self
        }
    }

    /// What the person has to do: one that still runs though it is forbidden has to stop.
    pub fn follows(&self, language: Language) -> &'static str {
        if self.kind.forbids() && self.outcome.is_empty() {
            say(language, MUST_STOP)
        } else {
            ""
        }
    }

    /// Its key in the record of the notices, its rule first, so each thing is told once.
    pub fn key(&self) -> String {
        let label = |name| self.labels.get(name).text();
        let words = [
            self.kind.id(),
            &self.host,
            &self.user,
            label("process"),
            label("device"),
            label("job_id"),
            label("kind"),
            &self.outcome,
        ];
        let words: Vec<&str> = words.into_iter().filter(|word| !word.is_empty()).collect();
        words.join(" ")
    }

    /// The message: the host and the fact, then what the rule says of it.
    pub fn message(&self) -> String {
        let korean = Language::Korean;
        let text = format!("`{}` {}", escape_code(&self.host), self.fact(korean));
        let rule = if self.kind.forbids() {
            let follows = self.follows(korean);
            Some(if follows.is_empty() { BARRED } else { follows })
        } else {
            self.limit.as_deref().filter(|limit| !limit.is_empty())
        };
        rule.map_or_else(|| text.clone(), |rule| format!("{text}\n{RULE} {rule}"))
    }
}

/// The rule of a key.
pub fn rule_of(key: &str) -> &str {
    key.split(' ').next().unwrap_or_default()
}

fn leftover_kind(kind: &str) -> &'static str {
    match kind {
        "former" => "종료된 계정의 프로세스",
        "stopped" => "장시간 정지된 프로세스(Ctrl-Z)",
        "ide" => "접속이 끊긴 에디터 서버",
        "multiplexer" => "장시간 미접속 tmux/screen 세션",
        "idle" => "로그아웃 뒤 남은 유휴 프로세스",
        "zombie" => "부모 프로세스가 회수하지 않은 좀비 프로세스",
        _ => "로그인 노드 잔여 프로세스",
    }
}

fn load_kind(kind: &str) -> &'static str {
    match kind {
        "polling" => "Slurm 반복 조회 프로그램",
        "tree-size" => "공유 스토리지 용량 측정 프로그램",
        _ => "로그인 노드 과부하 프로그램",
    }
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
    fn of(&self, prometheus: &Prometheus, user: &str) -> Result<&[Item], Error> {
        let found = self.0.get_or_init(|| collect(prometheus, Some(user)));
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
    let mine = firing.of(prometheus, asked.user)?.iter();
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
