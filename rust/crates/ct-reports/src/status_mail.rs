//! The state of the cluster, mailed once a day: what fires now, how full the shared storage is,
//! and how the nodes and machines do, all from Prometheus.

mod figures;
mod page;

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_notify::mail::{self, Mail, Refused, Smtp};
use ct_prom::Prometheus;
use ct_prom::api::Error;
use ct_site::Site;
use ct_site::config::{Keys, Kind, require};
use ct_site::facts::names;
use ct_sys::exits::{AT_RISK, Failure, OK};
use ct_sys::files::write_atomic;
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::number::truncate;

use crate::words;

pub use figures::size;
use figures::{alerts, gpu_nodes, machines, slurm, storage};
use page::{html, text};

const KEYS: Keys<'static> = Keys {
    needed: &[
        ("prometheus", Kind::Text),
        ("dir", Kind::Text),
        ("sender", Kind::Text),
        ("recipients", Kind::List),
        ("smtp", Kind::Map),
        ("slurm_nodes", Kind::List),
        ("mounts", Kind::List),
    ],
    optional: &[],
    retired: &[],
};
const ANSWER: Duration = Duration::from_secs(30);

struct Config {
    recipients: Vec<String>,
    smtp: Smtp,
    /// Whom the mail is from.
    sender: String,
    prometheus: String,
    slurm_nodes: Vec<String>,
    /// The mounts of the machines that are no compute node.
    mounts: Vec<String>,
    directory: PathBuf,
}

impl Config {
    /// The settings in a file, checked.
    fn load(path: &str) -> Result<Self, Failure> {
        let given = Json::Map(require(path, KEYS)?);
        let wrong = |why: &str| Failure::CannotRun(format!("{path}: {why}"));
        let list = |key: &str| -> Result<Vec<String>, Failure> {
            let items = given.get(key).items().iter();
            let texts = items.map(|item| {
                item.as_str()
                    .filter(|text| !text.is_empty())
                    .map(str::to_owned)
            });
            let texts: Option<Vec<String>> = texts.collect();
            texts.ok_or_else(|| wrong(&format!("{key} holds a name that is no text")))
        };
        let recipients = list("recipients")?;
        let (slurm_nodes, mounts) = (list("slurm_nodes")?, list("mounts")?);
        if recipients.is_empty() {
            return Err(wrong("recipients is empty: the mail would go to nobody"));
        }
        let text = |key: &str| given.get(key).text().to_owned();
        let smtp = Smtp::read(given.get("smtp"), path)?;
        let sender = smtp.sender(given.get("sender").text()).to_owned();
        if sender.is_empty() {
            return Err(wrong("sender, or smtp.user, says whom the mail is from"));
        }
        Ok(Config {
            recipients,
            smtp,
            sender,
            prometheus: text("prometheus"),
            slurm_nodes,
            mounts,
            directory: text("dir").into(),
        })
    }
}

/// How bad a thing is.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Level {
    Ok,
    Warning,
    Critical,
}

impl Level {
    /// Its class on the page.
    fn class(self) -> &'static str {
        match self {
            Level::Ok => "ok",
            Level::Warning => "warning",
            Level::Critical => "critical",
        }
    }

    fn word(self) -> &'static str {
        match self {
            Level::Ok => "정상",
            Level::Warning => "주의",
            Level::Critical => "위험",
        }
    }
}

/// One line of the verdict: how bad, what, and more on it.
struct Said {
    level: Level,
    what: String,
    detail: String,
}

/// A table of the mail.
struct Table {
    title: &'static str,
    heads: &'static [&'static str],
    rows: Vec<Vec<String>>,
}

struct Model {
    level: Level,
    verdict: Vec<Said>,
    /// How many alerts that ask for nothing are left out.
    info: usize,
    tables: Vec<Table>,
}

/// Reads every part; one Prometheus cannot answer for is said, and the others stand.
fn collect(config: &Config, now: f64) -> Model {
    let api = Prometheus::new(&config.prometheus, ANSWER, "");
    let mut broken: Vec<Said> = Vec::new();
    let mut part = |title: &str, error: Error| {
        broken.push(Said {
            level: Level::Critical,
            what: "모니터링 조회 실패".to_owned(),
            detail: format!("{title}: {error}"),
        });
    };
    let found = alerts(&api)
        .map_err(|error| part("경보", error))
        .unwrap_or_default();
    let space = storage(&api, &config.mounts).map_err(|error| part("스토리지", error));
    let state = slurm(&api)
        .map_err(|error| part("Slurm", error))
        .unwrap_or_default();
    let hosts = "관리 서버와 로그인 노드";
    let machines = machines(&api, &config.slurm_nodes, now).map_err(|error| part(hosts, error));
    let gpus = gpu_nodes(&api).map_err(|error| part("GPU 노드", error));
    let table = |title, heads, rows| Table { title, heads, rows };
    let tables = vec![
        table(
            "스토리지",
            &["위치", "전체", "사용", "남음", "사용률", "파일 수 사용률"],
            space.unwrap_or_default(),
        ),
        table("Slurm 노드", &["상태", "노드 수"], state.nodes),
        table("Slurm 잡", &["상태", "잡 수"], state.jobs),
        table(
            hosts,
            &["서버", "상태", "1분 부하", "메모리 사용률", "가동 시간"],
            machines.unwrap_or_default(),
        ),
        table(
            "GPU 노드",
            &[
                "노드",
                "인식된 GPU",
                "GPU 온도",
                "할당된 GPU",
                "활성 IB 링크",
                "소비 전력",
            ],
            gpus.unwrap_or_default(),
        ),
    ];
    let worst = found.said.first().map_or(Level::Ok, |said| said.level);
    let level = if broken.is_empty() {
        worst
    } else {
        Level::Critical
    };
    let mut verdict = broken;
    verdict.extend(found.said);
    if verdict.is_empty() {
        verdict.push(Said {
            level: Level::Ok,
            what: "발생 중인 경보 없음".to_owned(),
            detail: String::new(),
        });
    }
    Model {
        level,
        verdict,
        info: found.info,
        tables,
    }
}

/// Writes the status of now to a file, and mails it.
fn run(config: &Config, dry_run: bool) -> Result<(), Failure> {
    let now = time::now();
    let model = collect(config, now);
    let site = Site::load();
    let named = names(site.get("name").text(), site.get("title").text());
    let (title, org) = match named {
        Ok(Some(names)) => {
            let org = names.title.strip_suffix(" cluster").unwrap_or_default();
            (names.title_ko.clone(), org.to_owned())
        }
        _ => ("클러스터".to_owned(), String::new()),
    };
    let org = if org.is_empty() { "cluster" } else { &org };
    let when = time::minute(time::local(truncate(now)));
    let host = nix::unistd::gethostname().unwrap_or_default();
    let host = host.to_string_lossy();
    let page = html(
        &model,
        &title,
        &when,
        host.split('.').next().unwrap_or_default(),
    );
    let path = config.directory.join("latest.html");
    write_atomic(&path, &page, 0o600)?;
    let level = model.level.word();
    if dry_run {
        let path = path.display();
        return output::write(&format!(
            "status mail: {level}; written to {path}, not sent\n"
        ));
    }
    let mail = Mail {
        subject: format!("[{org}][{level}] 클러스터 상태 리포트 {when}"),
        sender: config.sender.clone(),
        recipients: config.recipients.clone(),
        text: text(&model, &title, &when),
        page,
        attachments: Vec::new(),
        message_id: String::new(),
    };
    let refused = mail::send(&config.smtp, &mail)?;
    if !refused.is_empty() {
        return Err(Refused(refused).into());
    }
    let count = config.recipients.len();
    output::write(&format!("status mail: {level}; sent to {count}\n"))
}

const PROGRAM: &str = "status-mail";

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || {
        let about = "status_mail: the cluster's state in one mail a day, for those who do not read the alert";
        let preview = Arg::flag(&["--dry-run"]).help("write dir/latest.html and send nothing");
        let given =
            Parser::new(PROGRAM, about, vec![Arg::word("config"), preview]).parse(&arguments)?;
        let config = match Config::load(given.text("config").unwrap_or_default()) {
            Ok(config) => config,
            Err(why) => {
                output::say(&format!("{PROGRAM}: ConfigError: {why}"));
                return Ok(AT_RISK);
            }
        };
        match run(&config, given.on("dry_run")) {
            Ok(()) => Ok(OK),
            Err(ended @ (Failure::Stopped { .. } | Failure::Closed)) => Err(ended),
            Err(failure @ Failure::File { .. }) => {
                output::say(&format!("{PROGRAM}: {}", words::with_kind(&failure)));
                Ok(AT_RISK)
            }
            Err(failure) => {
                output::say(&format!("{PROGRAM}: {failure}"));
                Ok(AT_RISK)
            }
        }
    })
}
