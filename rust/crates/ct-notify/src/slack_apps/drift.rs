//! Where Slack's copy of an app's manifest is not ours.

use std::cmp::Ordering;
use std::collections::BTreeSet;

use ct_text::Json;
use ct_text::json::{Style, dumps};

/// A value that says as little as its absence.
fn is_empty(value: &Json) -> bool {
    match value {
        Json::Null | Json::Bool(false) => true,
        Json::Str(text) => text.is_empty(),
        Json::List(items) => items.is_empty(),
        Json::Map(map) => map.is_empty(),
        _ => false,
    }
}

/// Whether two values are one setting, as Python compares them: a number and a flag may be.
fn is_same(ours: &Json, theirs: &Json) -> bool {
    let number = |value: &Json| match value {
        Json::Bool(on) => Some(f64::from(u8::from(*on))),
        value => value.as_float(),
    };
    match (number(ours), number(theirs)) {
        (Some(ours), Some(theirs)) => ours.partial_cmp(&theirs) == Some(Ordering::Equal),
        _ => ours == theirs,
    }
}

/// The dotted paths where Slack's copy of a manifest differs from ours. A key one side lacks
/// counts as empty there: Slack states settings ours leaves at their default, and adds its
/// `_metadata`. A list is a set (scopes, addresses and commands in any order).
pub(super) fn drift(ours: &Json, theirs: &Json, path: &str) -> Vec<String> {
    let differs = |differs: bool| {
        if differs {
            vec![path.to_owned()]
        } else {
            Vec::new()
        }
    };
    match (ours, theirs) {
        (Json::Map(own), Json::Map(other)) => {
            let names: BTreeSet<&str> = own.keys().chain(other.keys()).collect();
            let names = names
                .into_iter()
                .filter(|name| !(path.is_empty() && *name == "_metadata"));
            let below = names.flat_map(|name| {
                let place = if path.is_empty() {
                    name.to_owned()
                } else {
                    format!("{path}.{name}")
                };
                match (own.get(name), other.get(name)) {
                    (Some(own), Some(other)) => drift(own, other, &place),
                    (Some(one), None) | (None, Some(one)) if !is_empty(one) => vec![place],
                    _ => Vec::new(),
                }
            });
            below.collect()
        }
        (Json::List(own), Json::List(other)) => {
            let sorted = |items: &[Json]| {
                let style = Style {
                    sort_keys: true,
                    ..Style::default()
                };
                let mut texts: Vec<String> = items.iter().map(|item| dumps(item, style)).collect();
                texts.sort();
                texts
            };
            differs(sorted(own) != sorted(other))
        }
        _ if is_empty(ours) && is_empty(theirs) => Vec::new(),
        _ => differs(!is_same(ours, theirs)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ct_text::json::parse;

    #[test]
    fn what_a_side_leaves_out_is_its_default() {
        let ours = parse(r#"{"a": {"on": false, "scopes": ["x", "y"]}, "b": 1}"#).unwrap();
        let theirs = parse(r#"{"_metadata": {}, "a": {"scopes": ["y", "x"]}, "b": true}"#).unwrap();
        assert_eq!(drift(&ours, &theirs, ""), Vec::<String>::new());
        let theirs = parse(r#"{"a": {"on": true, "scopes": ["x"]}, "c": "new"}"#).unwrap();
        assert_eq!(drift(&ours, &theirs, ""), ["a.on", "a.scopes", "b", "c"]);
    }
}
