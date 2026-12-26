//! What the alerts read of the nodes (`node_exporter`'s textfile collector).

use ct_prom::textfile::line;
use ct_site::enforcement::Mode;
use ct_text::number::truncate;

use super::config::Config;
use super::state::{Kept, Record};
use crate::stamp::Stamp;

/// A family of series, one line a node; None for a node without one.
struct Family<'a> {
    name: &'static str,
    kind: &'static str,
    help: &'static str,
    of: &'a dyn Fn(&Record) -> Option<i64>,
}

pub(super) fn text(kept: &Kept, config: &Config, now: f64) -> String {
    let head = |name: &str, kind: &str, help: &str| {
        format!("# HELP {name} {help}\n# TYPE {name} {kind}\n")
    };
    let single = |name: &str, help: &str, value: i64| {
        head(name, "gauge", help) + &line::<&str, &str>(name, &[], &value.to_string()) + "\n"
    };
    let many = |family: &Family<'_>| {
        let lines = kept.iter().filter_map(|(node, record)| {
            let value = (family.of)(record)?;
            Some(line(family.name, &[("node", node)], &value.to_string()) + "\n")
        });
        head(family.name, family.kind, family.help) + &lines.collect::<String>()
    };
    let at = |stamp: Stamp| (!stamp.is_never()).then(|| truncate(stamp.seconds()));
    let count = |n: usize| i64::try_from(n).unwrap_or(i64::MAX);
    let status = "node_recovery_status";
    let statuses = kept.iter().filter_map(|(node, record)| {
        let labels = [("node", node.as_str()), ("status", record.status?.word())];
        Some(line(status, &labels, "1") + "\n")
    });
    [
        single(
            "node_recovery_last_success_timestamp_seconds",
            "When node-recovery last looked at every node.",
            truncate(now),
        ),
        single(
            "node_recovery_enforced",
            "1 when node-recovery power-cycles (enforce), 0 when it only reports.",
            i64::from(config.mode == Mode::Enforce),
        ),
        many(&Family {
            name: "node_recovery_not_responding_since_seconds",
            kind: "gauge",
            help: "Since when Slurm has had the node NOT_RESPONDING.",
            of: &|record| record.since.and_then(at),
        }),
        head(
            status,
            "gauge",
            "1 for what the last run found for a node NOT_RESPONDING past the threshold.",
        ) + &statuses.collect::<String>(),
        many(&Family {
            name: "node_recovery_cycles_total",
            kind: "counter",
            help: "Power cycles node-recovery has done on the node.",
            of: &|record| Some(record.total),
        }),
        many(&Family {
            name: "node_recovery_window_cycles",
            kind: "gauge",
            help: "Power cycles of the node within the window the cap counts.",
            of: &|record| Some(count(record.recent(now, config.window).len())),
        }),
        many(&Family {
            name: "node_recovery_last_cycle_timestamp_seconds",
            kind: "gauge",
            help: "When node-recovery last power-cycled the node.",
            of: &|record| at(record.last),
        }),
    ]
    .concat()
}
