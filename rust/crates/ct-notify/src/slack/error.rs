//! What went wrong with a call, by what its caller can do about it.

use ct_sys::exits::Failure;

/// Why a message to a person reached no one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Undelivered {
    /// The person is not linked to Slack.
    Unlinked,
    /// It was printed, not sent.
    DryRun,
    /// The cluster tells no one, and there is no record to write it in.
    TellsNobody,
    /// There is nothing to send it with.
    Off,
}

impl Undelivered {
    /// The word for it in a state file and a reply.
    pub fn code(self) -> &'static str {
        match self {
            Undelivered::Unlinked => "unlinked",
            Undelivered::DryRun => "dry_run",
            Undelivered::TellsNobody => "none",
            Undelivered::Off => "off",
        }
    }
}

/// A call that did not do what was asked; its text names the method and why.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// Slack refused, or this client did before anything was sent. The code is Slack's own, or
    /// the client's; none where a rule of [`super::Post`] was broken.
    #[error("{said}")]
    Refused { said: String, code: Option<String> },
    /// Slack gave no answer (a timeout, a reset, an answer cut short, HTTP 5xx): the call may or
    /// may not have taken effect.
    #[error("{0}")]
    NoAnswer(String),
    /// A message that reached no one, so that no caller records a person as told.
    #[error("{said}")]
    NotDelivered { said: String, why: Undelivered },
    /// This host's own fault, or a stop asked for: its output, its clock's wait.
    #[error(transparent)]
    Host(#[from] Failure),
}

impl Error {
    pub(crate) fn refused(said: impl Into<String>) -> Self {
        Error::Refused {
            said: said.into(),
            code: None,
        }
    }

    pub(crate) fn coded(said: impl Into<String>, code: impl Into<String>) -> Self {
        Error::Refused {
            said: said.into(),
            code: Some(code.into()),
        }
    }

    /// Slack's word for a refusal, or this client's; None when no answer came.
    pub fn code(&self) -> Option<&str> {
        match self {
            Error::Refused { code, .. } => code.as_deref(),
            Error::NotDelivered { why, .. } => Some(why.code()),
            Error::NoAnswer(_) | Error::Host(_) => None,
        }
    }

    /// Whether the refusal is one of these words of Slack's.
    pub(crate) fn says(&self, words: &[&str]) -> bool {
        let said = self.to_string();
        words.iter().any(|word| said.contains(word))
    }

    /// The message is not there any more, or not to be edited.
    pub fn is_gone(&self) -> bool {
        self.says(&[
            "message_not_found",
            "thread_not_found",
            "cant_update_message",
        ])
    }

    /// The token may not read the channel's history.
    pub(crate) fn is_no_history(&self) -> bool {
        self.says(&["missing_scope", "not_in_channel"])
    }

    /// The program was asked to stop: nothing goes on after it.
    pub fn is_stop(&self) -> bool {
        matches!(self, Error::Host(Failure::Stopped { .. } | Failure::Closed))
    }
}

/// For a program that has nothing else to do about it: Slack is a source that did not answer.
impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        match error {
            Error::Host(failure) => failure,
            other => Failure::NoAnswer(other.to_string()),
        }
    }
}
