//! Trackable resources (TRES), as strings and as JSON lists.

use ct_text::{Json, number};
use indexmap::IndexMap;

/// Resources by their whole names: gres/gpu never answers for gres/gpu:a10.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Tres(IndexMap<String, String>);

impl Tres {
    /// {"cpu": "8", "mem": "64G"} of cpu=8,mem=64G.
    pub fn parse(text: &str) -> Self {
        let parts = text.split(',').filter_map(|part| part.split_once('='));
        Tres(
            parts
                .map(|(key, value)| (key.to_owned(), value.to_owned()))
                .collect(),
        )
    }

    pub fn get(&self, key: &str) -> &str {
        self.0.get(key).map_or("", String::as_str)
    }

    /// A count; 0 for none, or one that is no whole number.
    pub fn count(&self, key: &str) -> i64 {
        number::parse_int(self.get(key)).unwrap_or(0)
    }

    pub fn keys(&self) -> impl Iterator<Item = &str> {
        self.0.keys().map(String::as_str)
    }

    /// The count of each type of a GRES (gres/gpu:a10=4 is a10: 4), those of none left out.
    pub fn typed(&self, gres: &str) -> IndexMap<String, i64> {
        let head = format!("gres/{gres}:");
        let kinds = self.keys().filter_map(|key| {
            key.strip_prefix(&head)
                .map(|kind| (kind.to_owned(), self.count(key)))
        });
        kinds.filter(|&(_, count)| count != 0).collect()
    }
}

/// {"gres/gpu:a10": 6} of a JSON TRES list ([{"type", "name", "count"}]).
pub fn listed(items: &Json) -> IndexMap<String, Json> {
    let mut out = IndexMap::new();
    for item in items.items() {
        let (kind, name, count) = (
            item.get("type").text(),
            item.get("name").text(),
            item.get("count"),
        );
        let key = if name.is_empty() {
            kind.to_owned()
        } else {
            format!("{kind}/{name}")
        };
        if !key.is_empty() && *count != Json::Null {
            out.insert(key, count.clone());
        }
    }
    out
}

/// Which figure over a step's tasks.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stat {
    Max,
    Min,
    Average,
    Total,
}

/// What a step of the accounting query used: sacct's `TRESUsageIn` figures, which Slurm's JSON
/// keeps under tres.requested. Memory counts bytes, cpu milliseconds.
pub fn step_usage(step: &Json, stat: Stat) -> IndexMap<String, Json> {
    let stat = match stat {
        Stat::Max => "max",
        Stat::Min => "min",
        Stat::Average => "average",
        Stat::Total => "total",
    };
    listed(step.dig(&["tres", "requested", stat]))
}
