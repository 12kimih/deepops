//! What the commands of a run answer, within one budget of time.
//!
//! The textfile is written at the run's end, so what hangs costs its own part, never the unit's
//! start timeout and with it every rule the run enforces.

use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use ct_prom::textfile::Series;
use ct_sys::output;
use ct_text::number::{parse_float, truncate};

use super::Report;
use crate::ask;
use crate::forbidden::Values;

/// How long one command may take, and all of a run's together: past it the commands left are
/// not started and their parts said unanswered.
const TIMEOUT: Duration = Duration::from_secs(15);
const BUDGET: Duration = Duration::from_secs(25);

#[derive(Debug, Default)]
pub(super) struct Answers {
    spent: Duration,
    /// Whether every command of a part answered.
    parts: BTreeMap<&'static str, bool>,
}

impl Answers {
    /// A command's output, or None (which is said) when it fails or hangs; noted as the part's.
    pub(super) fn ask(&mut self, argv: &[&str], part: &'static str) -> Option<String> {
        let began = Instant::now();
        let left = BUDGET.saturating_sub(self.spent);
        let answer = if left.is_zero() {
            Err(ask::out_of_time(argv, BUDGET))
        } else {
            ask::answer(argv, TIMEOUT.min(left))
        };
        if let Err(error) = &answer {
            output::say(&format!("host-evidence: {part}: {error}"));
        }
        self.spent += began.elapsed();
        let whole = self.parts.entry(part).or_insert(true);
        *whole &= answer.is_ok();
        answer.ok()
    }

    /// Notes a part whose source is no command as one that did not answer, and says why.
    pub(super) fn unanswered(&mut self, part: &'static str, why: &str) {
        output::say(&format!("host-evidence: {part}: {why}"));
        self.parts.insert(part, false);
    }

    /// When each part last answered: now for one that did, else what the last textfile holds,
    /// else now, since when it has not.
    pub(super) fn report(&self, kept: &Values, now: f64, report: &mut Report) {
        for (part, answered) in &self.parts {
            let name = "host_evidence_part_last_success_timestamp_seconds";
            let labels = [("part", *part)];
            let last = kept.get(&Series::new(name, &labels)).filter(|_| !answered);
            let at = last.and_then(|last| parse_float(last)).unwrap_or(now);
            report.put(name, &labels, truncate(at));
        }
    }
}
