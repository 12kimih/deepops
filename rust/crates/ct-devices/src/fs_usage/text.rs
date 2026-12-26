//! The textfile, and the report of a run of some seconds.

use ct_prom::textfile::line;
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{self, Map, object};
use ct_text::number::general;
use indexmap::IndexMap;

use super::RESTART_AT;
use super::source::LABELS;
use super::tally::{Row, Tally, directions, operations};

/// The labels of a source's key with their names.
fn labels(key: &str) -> Vec<(&'static str, String)> {
    let values = json::parse(key).unwrap_or_default();
    let values = values.items().iter().map(|value| value.text().to_owned());
    LABELS.into_iter().zip(values).collect()
}

/// The lines of the file, family by family.
#[derive(Default)]
struct Lines(Vec<String>);

impl Lines {
    fn family(&mut self, name: &str, kind: &str, help: &str) {
        self.0.push(format!("# HELP {name} {help}"));
        self.0.push(format!("# TYPE {name} {kind}"));
    }

    fn single(&mut self, name: &str, kind: &str, help: &str, value: &str) {
        self.family(name, kind, help);
        self.0.push(format!("{name} {value}"));
    }
}

/// The totals of every source, in the order of their keys.
fn sorted(totals: IndexMap<String, Row>) -> Vec<(String, Row)> {
    let mut rows: Vec<_> = totals.into_iter().collect();
    rows.sort_by(|(one, _), (other, _)| one.cmp(other));
    rows
}

pub(super) fn textfile(tally: &Tally, totals: IndexMap<String, Row>) -> String {
    let rows: Vec<_> = sorted(totals)
        .into_iter()
        .map(|(key, row)| (labels(&key), row))
        .collect();
    let mut out = Lines::default();
    for direction in directions() {
        let name = format!("fs_usage_{direction}_bytes_total");
        let help = format!("Bytes the source's processes {direction} on the filesystem (VFS).");
        out.family(&name, "counter", &help);
        for (labels, row) in &rows {
            if let Some(bytes) = row.bytes.get(direction) {
                out.0.push(line(&name, labels, &bytes.to_string()));
            }
        }
    }
    let name = "fs_usage_operations_total";
    let help = "Operations the source's processes asked of the filesystem (VFS).";
    out.family(name, "counter", help);
    for (labels, row) in &rows {
        for operation in operations() {
            if let Some(count) = row.operations.get(operation) {
                let mut labels = labels.clone();
                labels.push(("op", operation.to_owned()));
                out.0.push(line(name, &labels, &count.to_string()));
            }
        }
    }
    let name = "fs_usage_operation_seconds_total";
    let help = "Time the operations on the filesystem took on this host.";
    out.family(name, "counter", help);
    for ((mount, fstype, operation), seconds) in tally.waited() {
        let labels = [("mountpoint", mount), ("fstype", fstype), ("op", operation)];
        out.0.push(line(name, &labels, &general(seconds, 9)));
    }
    out.single(
        "fs_usage_keys",
        "gauge",
        &format!("Keys in the program's fullest map (it restarts past {RESTART_AT})."),
        &tally.fullest().to_string(),
    );
    out.single(
        "fs_usage_restarts_total",
        "counter",
        "Times the program was started again (a map near its bound, or it stopped).",
        &tally.restarts.to_string(),
    );
    out.single(
        "fs_usage_up",
        "gauge",
        "Whether the filesystem probe prints.",
        "1",
    );
    out.single(
        "fs_usage_last_success_timestamp_seconds",
        "gauge",
        "When fs-usage last wrote its counts.",
        &time::seconds_now().to_string(),
    );
    out.0.join("\n") + "\n"
}

/// The totals as JSON, with what the program was started with.
pub(super) fn report(
    tally: &Tally,
    totals: IndexMap<String, Row>,
    level: &str,
    magics: &[String],
) -> Json {
    let source = |(key, row): (String, Row)| {
        let labels = labels(&key).into_iter();
        let labels = labels.map(|(name, value)| (name, Json::from(value)));
        Json::Map(labels.chain(row.entries()).collect::<Map>())
    };
    let waited = tally.waited().into_iter();
    let waited = waited.map(|((mount, fstype, operation), seconds)| {
        object([
            ("mountpoint", mount.into()),
            ("fstype", fstype.into()),
            ("op", operation.into()),
            ("seconds", seconds.into()),
        ])
    });
    object([
        ("level", level.into()),
        ("magics", magics.to_vec().into()),
        (
            "totals",
            Json::List(sorted(totals).into_iter().map(source).collect()),
        ),
        ("time", Json::List(waited.collect())),
    ])
}
