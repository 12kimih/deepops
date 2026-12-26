//! What the alerts read of the diagnoses (`node_exporter`'s textfile collector).

use std::collections::BTreeMap;

use ct_prom::textfile::line;
use ct_sys::exits::Failure;
use ct_sys::files::write_atomic;
use ct_text::number::truncate;

use super::NAME;
use super::config::{Config, DAY};
use super::state::State;
use crate::ended::unplanned;
use crate::folders;
use crate::stamp::Stamp;

fn head(name: &str, help: &str) -> String {
    format!("# HELP {name} {help}\n# TYPE {name} gauge\n")
}

fn single(name: &str, help: &str, value: i64) -> String {
    head(name, help) + &line::<&str, &str>(name, &[], &value.to_string()) + "\n"
}

/// A series of times, one a node.
fn times<'a>(name: &str, help: &str, times: impl Iterator<Item = (&'a String, Stamp)>) -> String {
    let lines =
        times.map(|(node, at)| line(name, &[("node", node)], &at.whole().to_string()) + "\n");
    head(name, help) + &lines.collect::<String>()
}

/// When the last look ended, and of each GPU node its last diagnosis, the result of its last
/// try, since when it waits for one, and when a reservation of it begins; with the age past which
/// a node is overdue, which the alert compares.
fn text(state: &State, config: &Config) -> Result<String, Failure> {
    let diagnosed: BTreeMap<&String, Stamp> = state
        .nodes
        .iter()
        .map(|(name, record)| (name, record.diagnosed()))
        .filter(|(_, at)| !at.is_never())
        .collect();
    let waiting = state
        .seen
        .iter()
        .map(|(name, &seen)| (name, state.waiting_since(name, seen)));
    let reserved = state.reserved.iter().map(|(name, &start)| (name, start));
    let result = "gpu_diag_idle_result";
    let mut results = String::new();
    for (name, record) in &state.nodes {
        let Some(word) = record.result_word() else {
            return Err(unplanned(NAME, "'result'"));
        };
        let failed = record.failed().join(",");
        let labels = [
            ("node", name.as_str()),
            ("result", word),
            ("tests", &failed),
            ("drained", if record.drained() { "yes" } else { "no" }),
        ];
        results += &line(result, &labels, "1");
        results.push('\n');
    }
    Ok([
        single(
            "gpu_diag_idle_last_success_timestamp_seconds",
            "When the last look at the GPU nodes ended (0: none yet).",
            state.looked.unwrap_or(Stamp::NEVER).whole(),
        ),
        single(
            "gpu_diag_idle_overdue_after_seconds",
            "How long a GPU node may go without a diagnosis.",
            truncate(config.overdue_days * DAY),
        ),
        times(
            "gpu_diag_idle_node_last_success_timestamp_seconds",
            "When a node's GPUs were last diagnosed (pass, fail or flaky).",
            diagnosed.into_iter(),
        ),
        times(
            "gpu_diag_idle_node_waiting_since_seconds",
            "When a node's GPUs were last diagnosed, or the node first seen.",
            waiting,
        ),
        times(
            "gpu_diag_idle_node_reserved_from_seconds",
            "When a node's reservation for its diagnosis begins: its jobs end by then.",
            reserved,
        ),
        head(
            result,
            "1 for the result of a node's last try; tests names the failed ones.",
        ),
        results,
    ]
    .concat())
}

/// Writes the metrics to the copy on disk and to the textfile.
pub(super) fn publish(state: &State, config: &Config) -> Result<(), Failure> {
    let text = text(state, config)?;
    for path in [&config.kept, &config.textfile] {
        if let Some(directory) = path.parent() {
            folders::make(directory, 0o777)?;
        }
        write_atomic(path, &text, 0o644)?;
    }
    Ok(())
}
