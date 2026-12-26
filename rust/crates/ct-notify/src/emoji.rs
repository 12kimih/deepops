//! Every emoji the cluster shows in Slack, by what it marks: a usage report's title, a rule's state
//! or a row that needs a look, an alert's severity. Nothing else has one.

use ct_slurm::states::word;

pub use crate::tables::REPORT;
use crate::tables::{ALERT, STATE};

/// The mark of a rule's state with the space after it; "" for a state that needs nothing.
pub fn mark(state: &str) -> String {
    let mark = word(STATE, state).filter(|mark| !mark.is_empty());
    mark.map(|mark| format!("{mark} ")).unwrap_or_default()
}

/// What an alert is marked as.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Alert {
    Critical,
    Warning,
    Resolved,
}

impl Alert {
    pub fn mark(self) -> &'static str {
        let key = match self {
            Alert::Critical => "critical",
            Alert::Warning => "warning",
            Alert::Resolved => "resolved",
        };
        word(ALERT, key).unwrap_or_default()
    }
}
