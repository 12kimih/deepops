//! Figures as Python's format strings write them.

use ct_text::number::grouped;

/// `f"{value:,.{places}f}"`: groups of three digits, so many decimals.
pub(crate) fn with_commas(value: f64, places: usize) -> String {
    let plain = format!("{value:.places$}");
    let (sign, digits) = match plain.strip_prefix('-') {
        Some(digits) => ("-", digits),
        None => ("", plain.as_str()),
    };
    let (whole, rest) = match digits.split_once('.') {
        Some((whole, rest)) => (whole, format!(".{rest}")),
        None => (digits, String::new()),
    };
    // One past 64 bits, which no figure here is, stays without its groups.
    let whole = whole
        .parse()
        .map_or_else(|_| whole.to_owned(), |number: i64| grouped(number));
    format!("{sign}{whole}{rest}")
}

/// `100 * value / total`, 0 of nothing.
pub(crate) fn percent_of(value: f64, total: f64) -> f64 {
    if total > 0.0 {
        100.0 * value / total
    } else {
        0.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_figure_has_its_groups_and_decimals() {
        for (value, places, text) in [
            (0.0, 2, "0.00"),
            (-0.001, 2, "-0.00"),
            (1234.565, 2, "1,234.57"),
            (-1_234_567.0, 1, "-1,234,567.0"),
            (999.995, 2, "1,000.00"),
            (2.5, 0, "2"),
        ] {
            assert_eq!(with_commas(value, places), text);
        }
    }
}
