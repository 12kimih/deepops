//! What a firing alert says of a person: the row, the message and the key of its notice.

use ct_notify::slack::text::escape_code;
use ct_site::enforcement::REPORT_ONLY;
use ct_site::rules::{BARRED, MUST_STOP, RULE};
use ct_term::measure::size;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::number::general;

use super::{CANCELLED, Figure, Item, Kind, LEFT, RUNS, WAITING};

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
                let why = if self.is_left() {
                    say(
                        language,
                        ", 제출 후 클러스터 설정이 바뀌어 실행 불가, 다시 제출 필요",
                    )
                } else {
                    ""
                };
                format!("{} {state}{why}", self.job(language))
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
    /// nothing from anyone. But one that could run until the cluster changed is told of: its
    /// person did nothing wrong and waits for it.
    pub fn is_told(&self) -> bool {
        match self.kind {
            Kind::UnrunnableJob if !self.is_left() => false,
            Kind::OutboundConnections => true,
            _ => !self.outcome.is_empty(),
        }
    }

    fn is_left(&self) -> bool {
        !self.labels.get(LEFT).text().is_empty()
    }

    /// The job an alert names, "" for one of something else.
    pub fn job_id(&self) -> &str {
        self.labels.get("job_id").text()
    }

    /// The item of a job that can never run; `left`: a change of the cluster left it behind, which
    /// its person did nothing for and is told.
    pub fn unrunnable(user: &str, host: &str, job: &str, left: bool) -> Self {
        let left = left.then(|| (LEFT, "yes".into()));
        Item {
            kind: Kind::UnrunnableJob,
            user: user.to_owned(),
            host: host.to_owned(),
            labels: Json::Map([("job_id", job.into())].into_iter().chain(left).collect()),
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
