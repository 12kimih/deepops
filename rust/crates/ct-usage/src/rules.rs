//! Every rule that warns, limits or cancels, measured for one person by its enforcer's own
//! code, so a person sees the numbers the enforcer acts on.
//!
//! The thresholds are the settings the enforcers read, in the rules file of every node. A part
//! the site does not run is not in it, and its rule is off.

mod jobs;
mod login;
mod overview;
mod row;
mod told;

use std::io;

use ct_prom::Prometheus;
use ct_site::Site;
use ct_site::rules::{NEAR, by_id};
use ct_slurm::Slurm;
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::json::Map;

pub use jobs::{queued, running};
pub use login::login;
pub use overview::{Measured, overview};
pub use row::{NOTHING, Part, Row, State, document, exit_status, grouped};
pub use told::{membership, scratch};

/// Who the rules are measured for, by what, and in whose language.
#[derive(Clone, Copy)]
pub struct Asked<'a> {
    /// English in a terminal, Korean in a message.
    pub language: Language,
    pub user: &'a str,
    pub uid: u32,
    pub site: &'a Site,
    /// The rules file.
    pub rules: &'a Map,
    /// None where neither the rules file nor the site facts name one.
    pub prometheus: Option<&'a Prometheus>,
    pub slurm: &'a Slurm,
    pub now: f64,
}

impl<'a> Asked<'a> {
    /// A rule's part of the rules file; None where the site does not run it.
    pub fn part(&self, name: &str) -> Option<&'a Json> {
        self.rules.get(name).filter(|part| part.truthy())
    }
}

/// Why a rule was not measured.
///
/// In a list of rules it is said as a short reason, never the error itself with its number, path
/// or address. A command about this rule alone ends with its source's own words ([`Failure`]).
#[derive(Debug)]
pub enum Unread {
    Slurm(ct_slurm::Error),
    Prometheus(ct_prom::api::Error),
    /// No Prometheus is named to ask.
    NoPrometheus,
    /// A file, or what this account may read of it.
    File(Failure),
    /// A cleanup that has not run for days.
    Silent,
    Other,
}

impl Unread {
    /// The reason, a message for [`Row::unknown`].
    pub fn why(&self) -> &'static str {
        let kind = match self {
            Unread::File(Failure::File { error, .. }) => Some(error.kind()),
            _ => None,
        };
        match (self, kind) {
            (Unread::Slurm(_), _) => "Slurm 응답 없음",
            (Unread::Prometheus(_), _) => "Prometheus 응답 없음",
            (Unread::NoPrometheus, _) => "Prometheus 주소 없음",
            (Unread::Silent, _) => "정리 작업 이틀 넘게 미실행",
            (_, Some(io::ErrorKind::PermissionDenied)) => "이 계정으로 읽기 불가",
            (_, Some(io::ErrorKind::NotFound)) => "이 노드에 파일 없음",
            _ => "확인 실패",
        }
    }

    /// The rule as unknown where no source failed: none to ask, or one that says nothing of now.
    /// Else the failure, which ends a command that stands on this source.
    pub fn row(self, language: Language, rule: &'static str) -> Result<Row, Failure> {
        match self {
            Unread::NoPrometheus | Unread::Silent => Ok(Row::unknown(language, rule, self.why())),
            failed => Err(failed.into()),
        }
    }
}

impl From<ct_slurm::Error> for Unread {
    fn from(error: ct_slurm::Error) -> Self {
        Unread::Slurm(error)
    }
}

impl From<ct_prom::api::Error> for Unread {
    fn from(error: ct_prom::api::Error) -> Self {
        Unread::Prometheus(error)
    }
}

impl From<Failure> for Unread {
    fn from(failure: Failure) -> Self {
        Unread::File(failure)
    }
}

/// The source's own words, for a command that stands on it.
impl From<Unread> for Failure {
    fn from(why: Unread) -> Self {
        match why {
            Unread::Slurm(error) => error.into(),
            Unread::Prometheus(error) => error.into(),
            Unread::File(failure) => failure,
            Unread::NoPrometheus | Unread::Silent | Unread::Other => {
                Failure::NoAnswer(why.why().to_owned())
            }
        }
    }
}

/// Whether the cluster of a rules file tells a person of a rule. Where nobody is told, no row
/// says that a notice comes, only what the enforcer does and when.
pub fn tells(rules: &Map) -> bool {
    rules
        .get("notify_medium")
        .is_none_or(|medium| medium.text() != "none")
}

/// Whether the cluster has caps of Slurm's on a person's jobs to measure.
pub fn has_caps(rules: &Map) -> bool {
    rules.get("queued").is_none_or(Json::truthy)
}

/// How full a limit is a warning, as a share of it.
pub fn near(rules: &Map) -> f64 {
    rules
        .get("warn_fraction")
        .and_then(Json::as_float)
        .unwrap_or(NEAR)
}

/// So many of what is counted one by one.
fn pieces(language: Language, n: i64) -> String {
    say(language, "{n:,}개").replace("{n:,}", &ct_text::number::grouped(n))
}

/// The page of a rule in the user docs, "" where the site publishes none.
pub fn doc_link(site: &Site, rule: &str) -> String {
    let docs = site.get("docs_url").text();
    match by_id(rule) {
        Some(rule) if !docs.is_empty() => {
            format!("{}/{}", docs.trim_end_matches('/'), rule.anchor)
        }
        _ => String::new(),
    }
}
