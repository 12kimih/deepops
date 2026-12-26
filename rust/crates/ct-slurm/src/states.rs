//! Slurm's own words for the states of nodes and jobs and for pending reasons.
//!
//! Every tool classifies through these functions, so a state or a reason reads the same in
//! each of them.

use ct_text::Json;
use ct_text::text::glob_matches;

use crate::tables::{
    BASE, DOWN, DRAIN, JOB_CODES, JOB_FINISHED, JOB_HOLDS, JOB_STATE_KO, OPEN_CLASSES, REASON_RULES,
};
pub use crate::tables::{
    ENDED_REASONS, IO_OVER, IO_SHARE, NODE_CLASSES, NODE_HELP, OUTSIDE_SLURM, OVER_CPU_LIMIT, PAST,
    REASON_CLASSES, REASON_CODES, REASON_HELP, REASON_JOIN, REASON_TITLE, RULE_CANCEL_MARK,
    UNRUNNABLE, UNRUNNABLE_KO,
};

/// The word a table has for a key.
pub fn word(table: &[(&'static str, &'static str)], key: &str) -> Option<&'static str> {
    table
        .iter()
        .find(|(listed, _)| *listed == key)
        .map(|&(_, word)| word)
}

/// The flags of a state, upper case; UNKNOWN for none.
fn flags(state: &Json) -> Vec<String> {
    let listed: Vec<String> = match state {
        // Slurm's text output joins them (MIXED+DRAIN), its JSON lists them.
        Json::Str(joined) => joined.split('+').map(str::to_uppercase).collect(),
        other => other
            .items()
            .iter()
            .map(|flag| flag.text().to_uppercase())
            .collect(),
    };
    let named: Vec<String> = listed.into_iter().filter(|flag| !flag.is_empty()).collect();
    if named.is_empty() {
        vec!["UNKNOWN".to_owned()]
    } else {
        named
    }
}

fn any_in(flags: &[String], table: &[&str]) -> bool {
    flags.iter().any(|flag| table.contains(&flag.as_str()))
}

/// The state of a node or a partition.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NodeState {
    flags: Vec<String>,
}

impl NodeState {
    pub fn of(state: &Json) -> Self {
        NodeState {
            flags: flags(state),
        }
    }

    /// One of `NODE_CLASSES`, "" for a partition that is UP. The flag that decides availability
    /// wins over occupancy, and a state never met before is down: it is never offered as
    /// capacity.
    pub fn class(&self) -> &'static str {
        let first = self.flags.first().map_or("", String::as_str);
        if first == "UP" && self.flags.len() == 1 {
            ""
        } else if any_in(&self.flags, DOWN) {
            "down"
        } else if any_in(&self.flags, DRAIN) {
            "drain"
        } else if self.flags.iter().any(|flag| flag == "MAINTENANCE") {
            "maint"
        } else {
            word(BASE, first).unwrap_or("down")
        }
    }

    /// Whether a new job can start there: the one definition every tool uses.
    pub fn open(&self) -> bool {
        OPEN_CLASSES.contains(&self.class())
    }

    /// The full state as scontrol prints it, lower case: mixed+drain.
    pub fn full(&self) -> String {
        self.flags.join("+").to_lowercase()
    }

    /// Slurm's base state, lower case.
    pub fn base(&self) -> String {
        self.flags
            .first()
            .map(|flag| flag.to_lowercase())
            .unwrap_or_default()
    }

    /// Every flag, upper case, as Slurm's JSON writes them.
    pub fn flags(&self) -> &[String] {
        &self.flags
    }

    /// Whether the drain flag is set, whatever the base state is.
    pub fn draining(&self) -> bool {
        any_in(&self.flags, &["DRAIN", "DRAINING", "DRAINED"])
    }

    /// What has taken a node out: down, fail, draining or drained; None for one that is up or
    /// merely slow to answer. A draining node still runs jobs, a drained one is empty.
    pub fn unavailable(&self) -> Option<&'static str> {
        let has = |flag| any_in(&self.flags, &[flag]);
        if has("DOWN") {
            Some("down")
        } else if has("FAIL") {
            Some("fail")
        } else if has("DRAIN") {
            Some(
                if any_in(&self.flags, &["ALLOCATED", "MIXED", "COMPLETING"]) {
                    "draining"
                } else {
                    "drained"
                },
            )
        } else {
            None
        }
    }
}

/// A node's reason as first set, without the messages slurmctld added to it later: whoever set
/// that part decided the node is out.
pub fn node_reason(reason: &str) -> &str {
    reason
        .split_once(REASON_JOIN)
        .map_or(reason, |(first, _)| first)
}

/// Whether slurmctld added a message: the recorded setter is then its own user.
pub fn node_reason_joined(reason: &str) -> bool {
    reason.contains(REASON_JOIN)
}

/// The state of a job: its base state, then flags such as COMPLETING.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JobState {
    flags: Vec<String>,
}

impl JobState {
    pub fn of(state: &Json) -> Self {
        JobState {
            flags: state
                .items()
                .iter()
                .map(|flag| flag.text().to_uppercase())
                .collect(),
        }
    }

    pub fn has(&self, flag: &str) -> bool {
        self.flags.iter().any(|own| own == flag)
    }

    /// squeue's code: CG and CF win over the base state.
    pub fn code(&self) -> String {
        let winner = ["COMPLETING", "CONFIGURING"]
            .into_iter()
            .find(|flag| self.has(flag));
        let state = winner
            .or(self.flags.first().map(String::as_str))
            .unwrap_or("UNKNOWN");
        code_of(state).to_owned()
    }

    /// Whether the job still owns its allocation. A finished one keeps a stale allocation until
    /// the controller forgets it, so counting every allocation would count too many.
    pub fn holds(&self) -> bool {
        any_in(&self.flags, JOB_HOLDS)
    }

    /// Whether squeue lists it by default: not finished, or still completing.
    pub fn active(&self) -> bool {
        self.has("COMPLETING") || !any_in(&self.flags, JOB_FINISHED)
    }
}

/// squeue's code for a state's name; a name it has none for as it is.
pub fn code_of(state: &str) -> &str {
    word(JOB_CODES, state).unwrap_or(state)
}

/// The place of a state's code in the queue: pending 0, holding resources 1, the rest 2.
pub fn rank(code: &str) -> u8 {
    match code {
        "PD" => 0,
        "R" | "CG" | "S" | "ST" | "CF" | "RS" | "SI" | "SO" => 1,
        _ => 2,
    }
}

/// A job's state as a Korean sentence says it, "CANCELLED by 0" read by its first word.
pub fn state_ko(state: &str) -> &str {
    let first = ct_text::text::words(state)
        .first()
        .copied()
        .unwrap_or_default();
    word(JOB_STATE_KO, first).unwrap_or(state)
}

/// The family of a pending reason's code, or "other".
pub fn reason_family(code: &str) -> &'static str {
    let matching = |(_, patterns): &&(&str, &[&str])| {
        patterns.iter().any(|pattern| glob_matches(code, pattern))
    };
    REASON_RULES
        .iter()
        .find(matching)
        .map_or("other", |&(family, _)| family)
}

/// The `AdminComment` that marks a job the cluster cancels under a rule and tells its owner of
/// itself. Only a Slurm administrator may set it, so nobody can forge the mark.
pub fn rule_cancel_comment(rule: &str) -> String {
    format!("{RULE_CANCEL_MARK} {rule}")
}

pub fn rule_cancelled(admin_comment: &str) -> bool {
    admin_comment.split(' ').next() == Some(RULE_CANCEL_MARK)
}
