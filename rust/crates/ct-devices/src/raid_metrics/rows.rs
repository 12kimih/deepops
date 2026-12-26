//! The rows of storcli's answers, for the metrics and for the policy.

use ct_text::Json;
use ct_text::chars::{decimal, is_space};
use ct_text::json::Map;

use crate::said::said;

/// The number a value begins with ("47", 47, "30C (86.00 F)"), None when it holds none.
pub(crate) fn number(value: &Json) -> Option<f64> {
    if *value == Json::Null {
        return None;
    }
    let text = said(value);
    let text = text.trim_start_matches(is_space);
    let (sign, digits) = text
        .strip_prefix('-')
        .map_or(("", text), |digits| ("-", digits));
    let run = |text: &str| -> String {
        text.chars()
            .map_while(|c| decimal(c).and_then(|digit| char::from_digit(digit, 10)))
            .collect()
    };
    let whole = run(digits);
    if whole.is_empty() {
        return None;
    }
    let rest: String = digits.chars().skip(whole.len()).collect();
    let fraction = rest.strip_prefix('.').map(run).unwrap_or_default();
    format!("{sign}{whole}.{fraction}0").parse().ok()
}

/// The Controller Properties of a `show patrolread` or `show cc`, by their names.
pub(crate) fn properties(data: Option<&Json>) -> Json {
    let rows = data.map(|data| data.get("Controller Properties").items());
    let named = rows.unwrap_or_default().iter().filter_map(|row| {
        let name = row.find("Ctrl_Prop")?;
        Some((said(name), row.get("Value").clone()))
    });
    Json::Map(named.collect::<Map>())
}

/// The percent of a `show prrate` (ccrate, ...): the one row whose name says rate, its value a
/// number ("30", "30%").
pub(crate) fn rate(shown: &Json) -> Option<f64> {
    let mut found = shown
        .as_map()
        .into_iter()
        .flatten()
        .filter(|(name, _)| name.to_lowercase().contains("rate"))
        .filter_map(|(_, value)| number(value));
    let first = found.next();
    first.filter(|_| found.next().is_none())
}

/// The "VD Operation Status" rows of a `/cN/vall show cc` (bgi); None when it holds none that
/// read so.
pub(crate) fn operations(data: Option<&Json>) -> Option<&[Json]> {
    let Json::List(rows) = data?.get("VD Operation Status") else {
        return None;
    };
    rows.iter()
        .all(|row| row.find("VD").is_some())
        .then_some(rows.as_slice())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_is_what_a_value_begins_with() {
        let of = |text: &str| number(&text.into());
        assert_eq!(of("30C (86.00 F)"), Some(30.0));
        assert_eq!(of(" -3.25x"), Some(-3.25));
        assert_eq!((of("x3"), of("-"), number(&Json::Null)), (None, None, None));
        assert_eq!(number(&Json::Int(47)), Some(47.0));
    }
}
