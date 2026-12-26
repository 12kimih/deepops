//! Every rule that warns, limits or cancels, measured for one person by its enforcer's own
//! code, so a person sees the numbers the enforcer acts on.
//!
//! The thresholds are the settings the enforcers read, in the rules file of every node. A part
//! the site does not run is not in it, and its rule is off.

mod row;

use std::io;

use ct_prom::Prometheus;
use ct_site::Site;
use ct_site::rules::NEAR;
use ct_slurm::Slurm;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::Map;

pub use row::{NOTHING, Part, Row, State, document, exit_status, grouped};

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

/// Why a rule's source gave nothing, as the person who reads it is told: never the error
/// itself, with its number, path or address.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Unread {
    Slurm,
    Prometheus,
    /// No Prometheus is named to ask.
    NoPrometheus,
    /// A file this account may not read.
    Forbidden,
    NoFile,
    Other,
}

impl Unread {
    /// The message, for [`Row::unknown`].
    pub fn why(self) -> &'static str {
        match self {
            Unread::Slurm => "Slurm 응답 없음",
            Unread::Prometheus => "Prometheus 응답 없음",
            Unread::NoPrometheus => "Prometheus 주소 없음",
            Unread::Forbidden => "이 계정으로 읽기 불가",
            Unread::NoFile => "이 노드에 파일 없음",
            Unread::Other => "확인 실패",
        }
    }
}

impl From<ct_slurm::Error> for Unread {
    fn from(_: ct_slurm::Error) -> Self {
        Unread::Slurm
    }
}

impl From<ct_prom::api::Error> for Unread {
    fn from(_: ct_prom::api::Error) -> Self {
        Unread::Prometheus
    }
}

impl From<io::Error> for Unread {
    fn from(error: io::Error) -> Self {
        match error.kind() {
            io::ErrorKind::PermissionDenied => Unread::Forbidden,
            io::ErrorKind::NotFound => Unread::NoFile,
            _ => Unread::Other,
        }
    }
}

impl From<ct_site::config::Error> for Unread {
    fn from(error: ct_site::config::Error) -> Self {
        match error {
            ct_site::config::Error::Unread { error, .. } => error.into(),
            ct_site::config::Error::Wrong { .. } => Unread::Other,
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
