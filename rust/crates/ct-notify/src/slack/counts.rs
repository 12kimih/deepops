//! What a sender's messages came to, for Prometheus.

use std::collections::BTreeMap;
use std::path::PathBuf;

use ct_prom::textfile::{self, Change, Series};
use ct_sys::exits::{Failure, numbered};
use ct_sys::{output, time};
use ct_text::text::repr;

/// What a DM came to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    Sent,
    Failed,
    /// The administrators' log did not take it.
    LogFailed,
    /// In the log alone: the cluster tells no one.
    Recorded,
}

impl Outcome {
    fn name(self) -> &'static str {
        match self {
            Outcome::Sent => "sent",
            Outcome::Failed => "failed",
            Outcome::LogFailed => "log_failed",
            Outcome::Recorded => "recorded",
        }
    }
}

/// The counters of one sender, in a textfile of its own. A count that cannot be written is said
/// on standard error and never stops a message.
#[derive(Debug, Clone)]
pub struct Counts {
    path: PathBuf,
    sender: String,
}

impl Counts {
    pub fn new(path: impl Into<PathBuf>, sender: &str) -> Self {
        Counts {
            path: path.into(),
            sender: sender.to_owned(),
        }
    }

    pub fn add(&self, kind: &str, outcome: Outcome) {
        let labels = [("kind", kind), ("result", outcome.name())];
        self.count("slack_dm_messages_total", &labels);
    }

    /// A message meant for a person not linked to Slack.
    pub fn unlinked(&self, kind: &str, login: &str) {
        self.count(
            "slack_dm_unlinked_total",
            &[("kind", kind), ("login", login)],
        );
    }

    pub(super) fn posted(&self, role: &str, class: &str, place: &str) {
        let labels = [("channel_role", role), ("class", class), ("place", place)];
        self.count("slack_posts_total", &labels);
    }

    /// The last run of a sender that runs on a timer, so that one that stops shows.
    pub fn ran(&self, now: Option<i64>) {
        let now = now.unwrap_or_else(time::seconds_now).to_string();
        let series = self.series("slack_dm_last_success_timestamp_seconds", &[]);
        self.write(Change {
            put: BTreeMap::from([(series, now)]),
            ..Change::default()
        });
    }

    fn series(&self, name: &str, labels: &[(&str, &str)]) -> Series {
        let mut labels = labels.to_vec();
        labels.push(("sender", &self.sender));
        Series::new(name, &labels)
    }

    fn count(&self, name: &str, labels: &[(&str, &str)]) {
        self.write(Change {
            add: BTreeMap::from([(self.series(name, labels), 1)]),
            ..Change::default()
        });
    }

    fn write(&self, change: Change) {
        if let Err(failure) = textfile::count(&self.path, change) {
            output::say(&format!(
                "slack: the DM counts were not written to {}: {}",
                self.path.display(),
                as_raised(&failure)
            ));
        }
    }
}

/// `str(error)` of an `OSError`, the file it was about at its end.
pub(crate) fn as_raised(failure: &Failure) -> String {
    match failure {
        Failure::File {
            path: Some(path),
            error,
        } => format!("{}: {}", numbered(error), repr(&path.to_string_lossy())),
        other => other.to_string(),
    }
}
