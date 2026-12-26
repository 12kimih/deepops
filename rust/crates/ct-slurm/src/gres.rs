//! Generic resources: a node's gres, a job's `gres_detail`, their indexes.

use std::collections::BTreeSet;

use ct_sys::output;
use ct_text::Json;
use ct_text::number::parse_int;
use ct_text::text::all_digits;
use indexmap::IndexMap;

use crate::hosts::{expand_ranges, hostnames};

/// One item of a GRES string: gpu:a10:2(IDX:0,2).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Item {
    pub name: String,
    /// "" for an item without a type.
    pub kind: String,
    /// None when the item gives none.
    pub count: Option<i64>,
    /// What its parentheses hold.
    pub extra: String,
}

/// The items of a GRES string. Commas inside the parentheses belong to the item.
pub fn items(text: &str) -> Vec<Item> {
    let mut found = Vec::new();
    let mut token = String::new();
    let mut depth = 0;
    for c in text.chars().chain([',']) {
        match c {
            '(' => depth += 1,
            ')' => depth -= 1,
            ',' if depth == 0 => {
                if !token.is_empty() {
                    found.push(item(&token));
                }
                token.clear();
                continue;
            }
            _ => {}
        }
        token.push(c);
    }
    found
}

fn item(token: &str) -> Item {
    let (head, extra) = token.split_once('(').unwrap_or((token, ""));
    let mut parts: Vec<&str> = head.split(':').collect();
    let name = parts.remove(0).to_owned();
    let count = parts.pop_if(|last| all_digits(last)).and_then(parse_int);
    Item {
        name,
        kind: parts.join(":"),
        count,
        extra: extra.trim_end_matches(')').to_owned(),
    }
}

/// The count of each type of GPU configured on a node; "" for those without a type.
pub fn node_gpus(gres: &str) -> IndexMap<String, i64> {
    let mut counts = IndexMap::new();
    for item in items(gres).into_iter().filter(|item| item.name == "gpu") {
        if let Some(count) = item.count.filter(|&count| count != 0) {
            let held: &mut i64 = counts.entry(item.kind).or_insert(0);
            *held = held.saturating_add(count);
        }
    }
    counts
}

/// The (type, index) pairs of a GRES that a string with IDX names; IDX:N/A is none.
pub fn slots(text: &str, name: &str) -> Vec<(String, i64)> {
    let mut found = Vec::new();
    for item in items(text).into_iter().filter(|item| item.name == name) {
        if let Some(spec) = item
            .extra
            .strip_prefix("IDX:")
            .filter(|spec| *spec != "N/A")
        {
            found.extend(
                expand_ranges(spec)
                    .unwrap_or_default()
                    .into_iter()
                    .map(|index| (item.kind.clone(), index)),
            );
        }
    }
    found
}

/// The indexes of a GRES in use that a string names.
pub fn indexes(text: &str, name: &str) -> BTreeSet<i64> {
    slots(text, name)
        .into_iter()
        .map(|(_, index)| index)
        .collect()
}

/// A GPU a job holds.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Held {
    pub host: String,
    pub index: i64,
    pub kind: String,
}

/// The GPUs of a job from `gres_detail`, which has one entry per allocated node. A detail list
/// that does not match the node list attributes nothing rather than guessing which node holds
/// what.
pub fn of_job(job: &Json) -> Vec<Held> {
    let hosts = hostnames(job.get("nodes").text());
    let details = job.get("gres_detail").items();
    if !details.is_empty() && details.len() != hosts.len() {
        output::say(&format!(
            "job {}: {} GRES entries for {} nodes; GPUs not attributed",
            job.get("job_id").repr(),
            details.len(),
            hosts.len()
        ));
        return Vec::new();
    }
    let on = |(host, detail): (&String, &Json)| -> Vec<Held> {
        let held = slots(detail.text(), "gpu").into_iter();
        held.map(|(kind, index)| Held {
            host: host.clone(),
            index,
            kind,
        })
        .collect()
    };
    hosts.iter().zip(details).flat_map(on).collect()
}
