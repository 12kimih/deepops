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

/// The mark of an alert's severity, by its label ([`crate::cards::Severity`]).
pub(crate) fn alert(severity: &str) -> &'static str {
    word(ALERT, severity).unwrap_or_default()
}

/// The mark of an alert that is over.
pub fn resolved() -> &'static str {
    alert("resolved")
}
